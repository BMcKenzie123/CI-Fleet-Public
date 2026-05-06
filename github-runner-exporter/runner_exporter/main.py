"""GitHub Actions runner status exporter.

Polls https://api.github.com/orgs/{org}/actions/runners on a fixed
interval and exposes the state as Prometheus-format metrics.

Auth chain mirrors auth-helper: sign a 10-minute JWT with the App
private key, exchange for an installation access token (cached until
~5 minutes before its expiry), call the runners endpoint with the
installation token. App permissions: actions:read.

Stale-data-on-failure: a poll failure leaves the previous snapshot in
place and increments an error counter. Prometheus rules alert on
`ci_fleet_runner_status_last_updated_timestamp_seconds` going stale.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jwt
import structlog
from fastapi import FastAPI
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
JWT_TTL_SECONDS = 9 * 60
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
    return structlog.get_logger("runner_exporter")


log = _configure_logging()


class Settings(BaseModel):
    app_id: str
    installation_id: str
    org_name: str
    private_key_path: Path = Path("/app/keys/gh-app.pem")
    listen_addr: str = "0.0.0.0"  # noqa: S104
    listen_port: int = 9200
    poll_interval_seconds: float = 30.0
    # Stale-after threshold reported in /healthz. Independent of the
    # Prometheus alert threshold, which lives in RECOMMENDED_ALERTS.yml.
    stale_after_seconds: float = 180.0
    # Eagerly poll once at startup so /metrics has data before the
    # first scrape. Tests opt out so respx mocks can attach first.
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
                listen_port=int(os.environ.get("LISTEN_PORT", "9200")),
                poll_interval_seconds=float(
                    os.environ.get("POLL_INTERVAL_SECONDS", "30")
                ),
            )
        except KeyError as exc:
            raise RuntimeError(f"missing required env var: {exc.args[0]}") from exc


class InstallationToken(BaseModel):
    token: str
    expires_at: datetime

    def is_fresh(self, now: datetime | None = None) -> bool:
        now = now or _utcnow()
        return now + INSTALLATION_TOKEN_REFRESH_BUFFER < self.expires_at


def _classify_runner(labels: list[dict[str, Any]]) -> str:
    """Map a runner's labels onto a low-cardinality runner_class.

    The plan locks `runner_class` to `light` | `heavy` | `unknown`.
    Anything else would push label cardinality up without aiding any
    standard query. Custom labels stay visible via the full ``labels``
    metric label.
    """
    names = {label.get("name", "").lower() for label in labels}
    if "light" in names:
        return "light"
    if "heavy" in names:
        return "heavy"
    return "unknown"


def _runner_labels_string(labels: list[dict[str, Any]]) -> str:
    """Comma-joined label list, sorted for label-set stability."""
    return ",".join(sorted(label.get("name", "") for label in labels))


class RunnerExporterMetrics:
    """Prometheus collectors. Created against a private registry so
    tests can assert on a clean instance and the production app can
    own its own registry instance per ``create_app`` call.
    """

    def __init__(self, registry: CollectorRegistry) -> None:
        self.runner_online = Gauge(
            "ci_fleet_runner_online",
            "1 if the runner is online (registered and reachable), 0 otherwise.",
            ["name", "runner_class", "labels"],
            registry=registry,
        )
        self.runner_busy = Gauge(
            "ci_fleet_runner_busy",
            "1 if the runner is currently executing a job, 0 otherwise.",
            ["name", "runner_class", "labels"],
            registry=registry,
        )
        self.last_updated = Gauge(
            "ci_fleet_runner_status_last_updated_timestamp_seconds",
            "Unix timestamp of the most recent successful poll of the GitHub runners API.",
            registry=registry,
        )
        self.api_requests = Counter(
            "ci_fleet_github_api_requests_total",
            "GitHub API requests issued by the exporter.",
            ["result"],
            registry=registry,
        )
        self.api_duration = Histogram(
            "ci_fleet_github_api_request_duration_seconds",
            "Duration of GitHub API requests issued by the exporter.",
            ["result"],
            registry=registry,
        )


class GitHubAppClient:
    """Mints installation tokens via the App private key.

    Same shape as auth-helper's GitHubAppClient, kept as a separate
    implementation rather than imported because the two services are
    deployed independently and have no shared package surface.
    """

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http_client
        self._private_key: bytes | None = None
        self._installation_token: InstallationToken | None = None
        self._lock = asyncio.Lock()

    @property
    def settings(self) -> Settings:
        return self._settings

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

    async def get_installation_token(self) -> str:
        async with self._lock:
            if self._installation_token and self._installation_token.is_fresh():
                return self._installation_token.token

            jwt_token = self.mint_jwt()
            url = (
                f"{GITHUB_API}/app/installations/"
                f"{self._settings.installation_id}/access_tokens"
            )
            resp = await self._http.post(
                url,
                headers={
                    "Authorization": f"Bearer {jwt_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            self._installation_token = InstallationToken(
                token=data["token"],
                expires_at=_parse_iso8601(data["expires_at"]),
            )
            return self._installation_token.token


def _parse_iso8601(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


class RunnerPoller:
    """Owns the polling loop and the metric snapshot.

    The poller updates Prometheus gauges in place rather than
    rebuilding them per poll. Runners that disappear from the API are
    removed from the gauge so the time series stops emitting (Phase 8
    autoscaling adds and removes runners; the gauge has to follow).
    """

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient,
        gh_client: GitHubAppClient,
        metrics: RunnerExporterMetrics,
    ) -> None:
        self._settings = settings
        self._http = http_client
        self._gh = gh_client
        self._metrics = metrics
        self._known_runner_keys: set[tuple[str, str, str]] = set()
        self._last_poll_ok: bool = False
        self._last_poll_at: datetime | None = None
        self._stop = asyncio.Event()

    @property
    def last_poll_ok(self) -> bool:
        return self._last_poll_ok

    @property
    def last_poll_at(self) -> datetime | None:
        return self._last_poll_at

    async def poll_once(self) -> None:
        url = f"{GITHUB_API}/orgs/{self._settings.org_name}/actions/runners"
        started = time.monotonic()
        result = "error"
        try:
            token = await self._gh.get_installation_token()
            resp = await self._http.get(
                url,
                headers={
                    "Authorization": f"token {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            self._apply_snapshot(payload.get("runners", []))
            self._last_poll_ok = True
            self._last_poll_at = _utcnow()
            self._metrics.last_updated.set(self._last_poll_at.timestamp())
            result = "success"
        except Exception as exc:  # noqa: BLE001
            log.error("runner_poll.error", error=str(exc))
            self._last_poll_ok = False
        finally:
            elapsed = time.monotonic() - started
            self._metrics.api_requests.labels(result=result).inc()
            self._metrics.api_duration.labels(result=result).observe(elapsed)

    def _apply_snapshot(self, runners: list[dict[str, Any]]) -> None:
        seen: set[tuple[str, str, str]] = set()
        for runner in runners:
            name = runner.get("name", "")
            labels = runner.get("labels", [])
            runner_class = _classify_runner(labels)
            labels_str = _runner_labels_string(labels)
            key = (name, runner_class, labels_str)
            seen.add(key)

            online = 0 if runner.get("status") != "online" else 1
            busy = 1 if runner.get("busy") else 0
            self._metrics.runner_online.labels(
                name=name, runner_class=runner_class, labels=labels_str
            ).set(online)
            self._metrics.runner_busy.labels(
                name=name, runner_class=runner_class, labels=labels_str
            ).set(busy)

        # Drop label sets that have disappeared since the last poll
        # (Phase 8 autoscaling removes runners; their series must
        # stop emitting rather than freeze at the last value).
        for stale_key in self._known_runner_keys - seen:
            name, runner_class, labels_str = stale_key
            try:
                self._metrics.runner_online.remove(name, runner_class, labels_str)
                self._metrics.runner_busy.remove(name, runner_class, labels_str)
            except KeyError:
                # Already removed; idempotent.
                pass
        self._known_runner_keys = seen

    async def run(self) -> None:
        while not self._stop.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self._settings.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                continue

    def stop(self) -> None:
        self._stop.set()


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ANN201
    settings: Settings = app.state.settings
    http_client: httpx.AsyncClient = app.state.http_client
    metrics: RunnerExporterMetrics = app.state.metrics
    gh_client = GitHubAppClient(settings, http_client)
    poller = RunnerPoller(settings, http_client, gh_client, metrics)
    app.state.gh = gh_client
    app.state.poller = poller
    log.info(
        "runner_exporter.startup",
        app_id=settings.app_id,
        org=settings.org_name,
        poll_interval=settings.poll_interval_seconds,
    )

    if settings.warmup_on_startup:
        try:
            await poller.poll_once()
        except Exception as exc:  # noqa: BLE001
            log.error("runner_exporter.startup_warmup_failed", error=str(exc))

    poll_task = asyncio.create_task(poller.run())

    try:
        yield
    finally:
        poller.stop()
        poll_task.cancel()
        try:
            await poll_task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        await http_client.aclose()
        log.info("runner_exporter.shutdown")


def create_app(
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
    registry: CollectorRegistry | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    http_client = http_client or httpx.AsyncClient(timeout=10.0)
    registry = registry or CollectorRegistry()
    metrics = RunnerExporterMetrics(registry)

    app = FastAPI(
        title="ci-fleet github-runner-exporter",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.http_client = http_client
    app.state.registry = registry
    app.state.metrics = metrics

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        poller: RunnerPoller = app.state.poller
        last_at = poller.last_poll_at
        stale_seconds: float | None = None
        if last_at is not None:
            stale_seconds = (_utcnow() - last_at).total_seconds()
        return {
            "status": "ok",
            "app_id": settings.app_id,
            "org": settings.org_name,
            "last_poll_ok": poller.last_poll_ok,
            "last_poll_at": last_at.isoformat() if last_at else None,
            "stale_seconds": stale_seconds,
        }

    @app.get("/metrics")
    async def metrics_endpoint() -> Response:
        return Response(
            content=generate_latest(app.state.registry),
            media_type=CONTENT_TYPE_LATEST,
        )

    return app


def _module_app() -> FastAPI:
    if "APP_ID" in os.environ:
        return create_app()
    placeholder = FastAPI()

    @placeholder.get("/healthz")
    async def _stub() -> dict[str, str]:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=503,
            detail="github-runner-exporter not configured (set APP_ID etc.)",
        )

    return placeholder


app = _module_app()


def cli() -> None:
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(
        "runner_exporter.main:app",
        host=settings.listen_addr,
        port=settings.listen_port,
        log_level="info",
    )


if __name__ == "__main__":
    cli()
