"""Auth-helper FastAPI app.

Mints GitHub Actions runner registration tokens via a GitHub App.

Auth chain:
  1. Sign a JWT (10 min exp, RS256) with the App private key.
  2. Exchange the JWT for an installation access token (≤ 1 h TTL).
  3. Exchange the installation token for a runner registration token
     (60 s TTL).

Registration tokens are org-scoped, not group-scoped: the runner picks
its group at ``./config.sh`` time via ``--runnergroup``. The helper does
not look up runner-group IDs.

The installation token is cached in memory until ~5 minutes before its
expiry; runner registration tokens are minted on every request.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import structlog
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from pydantic import BaseModel

GITHUB_API = "https://api.github.com"
JWT_TTL_SECONDS = 9 * 60  # GitHub allows up to 10; pad for clock skew.
INSTALLATION_TOKEN_REFRESH_BUFFER = timedelta(minutes=5)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _configure_logging() -> structlog.stdlib.BoundLogger:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(20),
        cache_logger_on_first_use=True,
    )
    return structlog.get_logger("auth_helper")


log = _configure_logging()


class Settings(BaseModel):
    app_id: str
    installation_id: str
    org_name: str
    private_key_path: Path = Path("/app/keys/gh-app.pem")
    listen_addr: str = "0.0.0.0"  # noqa: S104
    listen_port: int = 8080
    # Eagerly exchange a JWT for an installation token at startup so
    # /healthz reflects real readiness immediately. Tests opt out
    # because the lifespan runs before the per-test respx mock is
    # active.
    warmup_on_startup: bool = True

    @classmethod
    def from_env(cls) -> Settings:
        try:
            return cls(
                app_id=os.environ["APP_ID"],
                installation_id=os.environ["INSTALLATION_ID"],
                org_name=os.environ["ORG_NAME"],
                private_key_path=Path(
                    os.environ.get("PRIVATE_KEY_PATH", "/app/keys/gh-app.pem")
                ),
                listen_addr=os.environ.get("LISTEN_ADDR", "0.0.0.0"),  # noqa: S104
                listen_port=int(os.environ.get("LISTEN_PORT", "8080")),
            )
        except KeyError as exc:
            raise RuntimeError(f"missing required env var: {exc.args[0]}") from exc


class TokenRequest(BaseModel):
    """Body of POST /registration-token.

    ``runner_group`` is accepted for forward compatibility and currently
    ignored: GitHub Actions registration tokens are org-scoped, not
    group-scoped, and runners select their group at ``./config.sh`` time
    via ``--runnergroup``. Sending the field is harmless; omitting it is
    fine.
    """

    runner_group: str = "default"


class TokenResponse(BaseModel):
    token: str
    expires_at: str


class HealthResponse(BaseModel):
    status: str
    app_id: str
    installation_valid: bool


class InstallationToken(BaseModel):
    token: str
    expires_at: datetime

    def is_fresh(self, now: datetime | None = None) -> bool:
        now = now or _utcnow()
        return now + INSTALLATION_TOKEN_REFRESH_BUFFER < self.expires_at


class AuthHelperMetrics:
    """Prometheus collectors for the auth-helper.

    Constructed against a private registry so tests can assert on a
    clean instance and the production app can hold its own registry
    per ``create_app`` call. All metric names are prefixed
    ``ci_fleet_auth_helper_*`` per the Phase 7 namespacing rule.
    """

    def __init__(self, registry: CollectorRegistry) -> None:
        self.token_requests = Counter(
            "ci_fleet_auth_helper_token_requests_total",
            "Registration token requests served by the auth-helper.",
            ["result"],
            registry=registry,
        )
        self.token_request_duration = Histogram(
            "ci_fleet_auth_helper_token_request_duration_seconds",
            "Duration of /registration-token handlers.",
            ["result"],
            registry=registry,
        )
        self.installation_token_refreshes = Counter(
            "ci_fleet_auth_helper_installation_token_refreshes_total",
            "Number of installation-token exchange round-trips.",
            registry=registry,
        )
        self.github_api_requests = Counter(
            "ci_fleet_auth_helper_github_api_requests_total",
            "GitHub API requests issued by the auth-helper.",
            ["result"],
            registry=registry,
        )
        self.installation_token_expires_at = Gauge(
            "ci_fleet_auth_helper_installation_token_expires_timestamp_seconds",
            "Unix timestamp at which the cached installation token expires.",
            registry=registry,
        )


class GitHubAppClient:
    """Holds the App private key, signs JWTs, exchanges for tokens.

    The instance is created at app startup and shared across requests
    via ``app.state``. A single asyncio lock serialises installation
    token refresh so concurrent requests share one network round-trip.
    """

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient,
        metrics: AuthHelperMetrics | None = None,
    ) -> None:
        self._settings = settings
        self._http = http_client
        self._metrics = metrics
        self._private_key: bytes | None = None
        self._installation_token: InstallationToken | None = None
        self._lock = asyncio.Lock()
        self._installation_valid: bool = False

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def installation_valid(self) -> bool:
        return self._installation_valid

    def _load_private_key(self) -> bytes:
        if self._private_key is None:
            self._private_key = self._settings.private_key_path.read_bytes()
        return self._private_key

    def mint_jwt(self, now: float | None = None) -> str:
        now = now if now is not None else time.time()
        payload = {
            "iat": int(now) - 30,
            "exp": int(now) + JWT_TTL_SECONDS,
            "iss": self._settings.app_id,
        }
        return jwt.encode(payload, self._load_private_key(), algorithm="RS256")

    async def get_installation_token(self) -> InstallationToken:
        async with self._lock:
            if self._installation_token and self._installation_token.is_fresh():
                return self._installation_token

            jwt_token = self.mint_jwt()
            url = (
                f"{GITHUB_API}/app/installations/"
                f"{self._settings.installation_id}/access_tokens"
            )
            log.info("installation_token.refresh", url=url)
            api_result = "error"
            try:
                resp = await self._http.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {jwt_token}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                )
            except Exception:
                if self._metrics is not None:
                    self._metrics.github_api_requests.labels(result="error").inc()
                raise
            if resp.status_code >= 400:
                self._installation_valid = False
                if self._metrics is not None:
                    self._metrics.github_api_requests.labels(result="error").inc()
                log.error(
                    "installation_token.error",
                    status=resp.status_code,
                    body=resp.text[:512],
                )
                raise HTTPException(
                    status_code=502,
                    detail="failed to obtain installation token",
                )
            api_result = "success"
            if self._metrics is not None:
                self._metrics.github_api_requests.labels(result=api_result).inc()
                self._metrics.installation_token_refreshes.inc()

            data = resp.json()
            token = InstallationToken(
                token=data["token"],
                expires_at=_parse_iso8601(data["expires_at"]),
            )
            self._installation_token = token
            self._installation_valid = True
            if self._metrics is not None:
                self._metrics.installation_token_expires_at.set(
                    token.expires_at.timestamp()
                )
            return token

    async def get_registration_token(self) -> tuple[str, datetime]:
        installation = await self.get_installation_token()
        url = (
            f"{GITHUB_API}/orgs/{self._settings.org_name}"
            f"/actions/runners/registration-token"
        )
        try:
            resp = await self._http.post(
                url,
                headers={
                    "Authorization": f"token {installation.token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        except Exception:
            if self._metrics is not None:
                self._metrics.github_api_requests.labels(result="error").inc()
            raise
        if resp.status_code >= 400:
            if self._metrics is not None:
                self._metrics.github_api_requests.labels(result="error").inc()
            log.error(
                "registration_token.error",
                status=resp.status_code,
                body=resp.text[:512],
            )
            raise HTTPException(
                status_code=502, detail="failed to mint registration token"
            )
        if self._metrics is not None:
            self._metrics.github_api_requests.labels(result="success").inc()
        data = resp.json()
        return data["token"], _parse_iso8601(data["expires_at"])


def _parse_iso8601(value: str) -> datetime:
    # GitHub returns "2024-01-01T00:00:00Z"; fromisoformat needs "+00:00".
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ANN201
    settings: Settings = app.state.settings
    http_client: httpx.AsyncClient = app.state.http_client
    metrics: AuthHelperMetrics = app.state.metrics
    client = GitHubAppClient(settings, http_client, metrics)
    app.state.gh = client
    log.info("auth_helper.startup", app_id=settings.app_id, org=settings.org_name)

    if settings.warmup_on_startup:
        # Eagerly exchange a JWT for an installation token so /healthz
        # reflects whether the auth chain actually works. Failures are
        # logged but do not abort startup — operators can still hit
        # /healthz to see installation_valid=false and triage.
        try:
            await client.get_installation_token()
        except Exception as exc:  # noqa: BLE001
            log.error("auth_helper.startup_warmup_failed", error=str(exc))

    try:
        yield
    finally:
        await http_client.aclose()
        log.info("auth_helper.shutdown")


def create_app(
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
    registry: CollectorRegistry | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    http_client = http_client or httpx.AsyncClient(timeout=10.0)
    registry = registry or CollectorRegistry()
    metrics = AuthHelperMetrics(registry)

    app = FastAPI(
        title="ci-fleet auth-helper",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.http_client = http_client
    app.state.registry = registry
    app.state.metrics = metrics

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        gh: GitHubAppClient = app.state.gh
        return HealthResponse(
            status="ok",
            app_id=gh.settings.app_id,
            installation_valid=gh.installation_valid,
        )

    @app.post("/registration-token", response_model=TokenResponse)
    async def registration_token(req: TokenRequest | None = None) -> TokenResponse:
        body = req or TokenRequest()
        gh: GitHubAppClient = app.state.gh
        m: AuthHelperMetrics = app.state.metrics

        started = time.monotonic()
        result = "error"
        try:
            token, expires_at = await gh.get_registration_token()
            result = "success"
        finally:
            elapsed = time.monotonic() - started
            m.token_requests.labels(result=result).inc()
            m.token_request_duration.labels(result=result).observe(elapsed)

        log.info(
            "registration_token.minted",
            runner_group=body.runner_group,
            expires_at=expires_at.isoformat(),
        )
        return TokenResponse(
            token=token,
            expires_at=expires_at.isoformat(),
        )

    @app.get("/metrics")
    async def metrics_endpoint() -> Response:
        return Response(
            content=generate_latest(app.state.registry),
            media_type=CONTENT_TYPE_LATEST,
        )

    return app


# Module-level app for `uvicorn auth_helper.main:app`.
# Created lazily so importing the module (e.g. in tests) doesn't require
# the production env vars to be set.
def _module_app() -> FastAPI:
    if "APP_ID" in os.environ:
        return create_app()
    # Tests construct their own app; expose a stub that fails clearly if
    # someone tries to serve this without configuration.
    placeholder = FastAPI()

    @placeholder.get("/healthz")
    async def _stub() -> dict[str, str]:
        raise HTTPException(
            status_code=503, detail="auth-helper not configured (set APP_ID etc.)"
        )

    return placeholder


app = _module_app()


def cli() -> None:
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(
        "auth_helper.main:app",
        host=settings.listen_addr,
        port=settings.listen_port,
        log_level="info",
    )


if __name__ == "__main__":
    cli()
