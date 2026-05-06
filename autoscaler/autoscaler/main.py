"""Autoscaler service entry point.

FastAPI app exposing ``/metrics`` (ci_fleet_autoscaler_*) and
``/healthz``, plus an asyncio decision loop that polls
``github-runner-exporter`` every ``poll_interval`` seconds and
applies the watermark logic from ``decisions.py``.

Subprocess work (ansible-playbook, nuke-runner.sh, the
prometheus-targets refresh) runs in a background task spawned from
the loop; the loop itself never blocks. ``/healthz`` returns 503 if
either:
  - the signal source has been unreachable for more than
    ``signal_stale_after``, or
  - an in-flight scale operation has been running for more than
    ``stuck_after`` seconds.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    generate_latest,
)
from pydantic import BaseModel

from .actions import ActionRunnerConfig, FleetActions
from .decisions import (
    AutoscalerConfig,
    Decision,
    RunnerSnapshot,
    decide_action,
)
from .metrics import AutoscalerMetrics
from .runner_exporter_client import RunnerExporterClient
from .state import AutoscalerState, StateStore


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
    return structlog.get_logger("autoscaler")


log = _configure_logging()


class Settings(BaseModel):
    listen_addr: str = "127.0.0.1"
    listen_port: int = 9303
    exporter_url: str = "http://10.50.0.6:9200"
    state_path: Path = Path("/var/lib/ci-fleet/autoscaler/state.json")

    min_light: int = 2
    max_light: int = 8
    scale_up_idle_threshold: int = 1
    scale_up_for: int = 60
    scale_down_idle_threshold: int = 3
    scale_down_for: int = 600
    static_range_lo: int = 1
    static_range_hi: int = 4
    dynamic_range_lo: int = 5
    dynamic_range_hi: int = 99
    poll_interval: int = 15

    repo_dir: Path = Path("/opt/ci-fleet")
    inventory_dir: Path = Path("/opt/ci-fleet/ansible/inventory/production")
    nuke_runner_script: Path = Path("/opt/ci-fleet/scripts/nuke-runner.sh")
    ansible_playbook_bin: str = "/usr/bin/ansible-playbook"
    sudo_bin: str = "/usr/bin/sudo"
    ansible_local_temp: str = "/var/tmp/ci-fleet-autoscaler-ansible"  # noqa: S108

    runner_profile: str = "ci-light"
    runner_labels: str = "self-hosted,linux,app1,light"

    # Health thresholds.
    signal_stale_after: int = 90  # seconds
    stuck_after: int = 300  # 5 min — matches the alert threshold

    # Run a scale loop tick at startup. Tests opt out so they can
    # drive the loop deterministically.
    run_loop_on_startup: bool = True

    @classmethod
    def from_env(cls) -> Settings:
        def _envint(name: str, default: int) -> int:
            v = os.environ.get(name)
            return int(v) if v else default

        def _envstr(name: str, default: str) -> str:
            return os.environ.get(name, default)

        def _envpath(name: str, default: Path) -> Path:
            v = os.environ.get(name)
            return Path(v) if v else default

        return cls(
            listen_addr=_envstr("LISTEN_ADDR", "127.0.0.1"),
            listen_port=_envint("LISTEN_PORT", 9303),
            exporter_url=_envstr("EXPORTER_URL", "http://10.50.0.6:9200"),
            state_path=_envpath(
                "STATE_PATH", Path("/var/lib/ci-fleet/autoscaler/state.json")
            ),
            min_light=_envint("MIN_LIGHT", 2),
            max_light=_envint("MAX_LIGHT", 8),
            scale_up_idle_threshold=_envint("SCALE_UP_IDLE_THRESHOLD", 1),
            scale_up_for=_envint("SCALE_UP_FOR", 60),
            scale_down_idle_threshold=_envint("SCALE_DOWN_IDLE_THRESHOLD", 3),
            scale_down_for=_envint("SCALE_DOWN_FOR", 600),
            static_range_lo=_envint("STATIC_RANGE_LO", 1),
            static_range_hi=_envint("STATIC_RANGE_HI", 4),
            dynamic_range_lo=_envint("DYNAMIC_RANGE_LO", 5),
            dynamic_range_hi=_envint("DYNAMIC_RANGE_HI", 99),
            poll_interval=_envint("POLL_INTERVAL", 15),
            repo_dir=_envpath("REPO_DIR", Path("/opt/ci-fleet")),
            inventory_dir=_envpath(
                "INVENTORY_DIR",
                Path("/opt/ci-fleet/ansible/inventory/production"),
            ),
            nuke_runner_script=_envpath(
                "NUKE_RUNNER_SCRIPT",
                Path("/opt/ci-fleet/scripts/nuke-runner.sh"),
            ),
            ansible_playbook_bin=_envstr(
                "ANSIBLE_PLAYBOOK_BIN", "/usr/bin/ansible-playbook"
            ),
            sudo_bin=_envstr("SUDO_BIN", "/usr/bin/sudo"),
            ansible_local_temp=_envstr(
                "ANSIBLE_LOCAL_TEMP",
                "/var/tmp/ci-fleet-autoscaler-ansible",  # noqa: S108
            ),
            runner_profile=_envstr("RUNNER_PROFILE", "ci-light"),
            runner_labels=_envstr(
                "RUNNER_LABELS", "self-hosted,linux,app1,light"
            ),
            signal_stale_after=_envint("SIGNAL_STALE_AFTER", 90),
            stuck_after=_envint("STUCK_AFTER", 300),
        )

    def to_autoscaler_config(self) -> AutoscalerConfig:
        return AutoscalerConfig(
            min_light=self.min_light,
            max_light=self.max_light,
            scale_up_idle_threshold=self.scale_up_idle_threshold,
            scale_up_for=self.scale_up_for,
            scale_down_idle_threshold=self.scale_down_idle_threshold,
            scale_down_for=self.scale_down_for,
            static_range=(self.static_range_lo, self.static_range_hi),
            dynamic_range=(self.dynamic_range_lo, self.dynamic_range_hi),
            poll_interval=self.poll_interval,
        )

    def to_action_config(self) -> ActionRunnerConfig:
        return ActionRunnerConfig(
            repo_dir=self.repo_dir,
            inventory_dir=self.inventory_dir,
            ansible_playbook_bin=self.ansible_playbook_bin,
            nuke_runner_script=self.nuke_runner_script,
            sudo_bin=self.sudo_bin,
            ansible_local_temp=self.ansible_local_temp,
            runner_profile=self.runner_profile,
            runner_labels=self.runner_labels,
        )


class AutoscalerLoop:
    """Owns the polling + decision + (delegated) action loop.

    The loop runs ``tick()`` every ``poll_interval`` seconds. A
    scale event is dispatched to ``_apply_decision`` on a separate
    asyncio task so the metrics gauges keep updating during a
    multi-minute ansible-playbook run. ``_in_flight_lock`` plus the
    state's ``in_flight_*`` counters double-protect against the
    "two adjacent low-idle polls double-spawn" race.
    """

    def __init__(
        self,
        settings: Settings,
        exporter: RunnerExporterClient,
        actions: FleetActions,
        store: StateStore,
        metrics: AutoscalerMetrics,
    ) -> None:
        self._settings = settings
        self._exporter = exporter
        self._actions = actions
        self._store = store
        self._metrics = metrics
        self._stop = asyncio.Event()
        self._state: AutoscalerState = store.load()
        self._last_signal_at: float | None = None
        self._last_signal_ok: bool = False
        self._in_flight_lock = asyncio.Lock()

    @property
    def state(self) -> AutoscalerState:
        return self._state

    @property
    def last_signal_ok(self) -> bool:
        return self._last_signal_ok

    @property
    def last_signal_at(self) -> float | None:
        return self._last_signal_at

    def stuck(self, now: float | None = None) -> bool:
        if not self._state.in_flight or self._state.in_flight_started_at is None:
            return False
        now = now if now is not None else time.time()
        return now - self._state.in_flight_started_at > self._settings.stuck_after

    def signal_fresh(self, now: float | None = None) -> bool:
        if self._last_signal_at is None:
            return False
        now = now if now is not None else time.monotonic()
        return now - self._last_signal_at <= self._settings.signal_stale_after

    async def tick(self) -> Decision:
        """Run one iteration of the loop. Returns the decision the
        watermark logic produced; emitted as a metric label.
        """
        config = self._settings.to_autoscaler_config()
        ts = time.monotonic()

        try:
            exporter_snap = await self._exporter.fetch()
            self._last_signal_at = ts
            self._last_signal_ok = True
        except Exception as exc:  # noqa: BLE001
            self._last_signal_ok = False
            log.warning("autoscaler.signal_unavailable", error=str(exc))
            self._metrics.decisions.labels(
                action="error",
                reason="signal_unavailable",
            ).inc()
            return Decision(action="no_change", reason="signal_unavailable")

        snapshot = RunnerSnapshot(runners=exporter_snap.runners, timestamp=ts)
        self._update_observation_metrics(snapshot)

        self._state.pressure.record(snapshot, config)
        decision = decide_action(
            snapshot=snapshot,
            config=config,
            history=self._state.pressure,
            in_flight=self._state.in_flight,
        )
        self._metrics.decisions.labels(
            action=decision.action, reason=decision.reason
        ).inc()
        log.info(
            "autoscaler.decision",
            action=decision.action,
            reason=decision.reason,
            target_slot=decision.target_slot,
            total=snapshot.total,
            idle=snapshot.idle_count,
            busy=snapshot.busy_count,
        )

        target = self._target_count(snapshot, decision, config)
        self._metrics.target_light_count.set(target)

        if decision.action in {"scale_up", "scale_down"}:
            asyncio.create_task(self._apply_decision(decision))

        self._store.save(self._state)
        return decision

    def _target_count(
        self,
        snapshot: RunnerSnapshot,
        decision: Decision,
        config: AutoscalerConfig,
    ) -> int:
        if decision.action == "scale_up":
            return min(snapshot.total + 1, config.max_light)
        if decision.action == "scale_down":
            return max(snapshot.total - 1, config.min_light)
        return snapshot.total

    def _update_observation_metrics(self, snapshot: RunnerSnapshot) -> None:
        self._metrics.current_light_count.set(snapshot.total)
        self._metrics.idle_light_count.set(snapshot.idle_count)
        self._metrics.busy_light_count.set(snapshot.busy_count)

    async def _apply_decision(self, decision: Decision) -> None:
        """Subprocess work for a scale event. Runs out-of-band from
        the tick loop so /metrics keeps updating during ansible-
        playbook's ~30s setup overhead.
        """
        async with self._in_flight_lock:
            slot = decision.target_slot
            if slot is None:
                return
            runner_name = f"runner-light-{slot:02d}"
            kind = decision.action
            self._state.in_flight_kind = kind
            self._state.in_flight_started_at = time.time()
            if kind == "scale_up":
                self._state.in_flight_creations += 1
            else:
                self._state.in_flight_deletions += 1
            self._metrics.in_flight.set(1)
            self._store.save(self._state)
            log.info(
                "autoscaler.scale.start",
                kind=kind,
                runner_name=runner_name,
            )

            try:
                if kind == "scale_up":
                    result = await self._actions.create_runner(runner_name)
                    metric = self._metrics.runner_creations
                else:
                    result = await self._actions.delete_runner(runner_name)
                    metric = self._metrics.runner_deletions

                if result.ok:
                    metric.labels(result="success").inc()
                    self._metrics.last_scale_event.set(time.time())
                    if kind == "scale_up":
                        self._state.last_scale_up = time.time()
                    else:
                        self._state.last_scale_down = time.time()
                    # Fold a successful event back into pressure
                    # history so the cooldown timer for the *opposite*
                    # direction restarts: we don't want a scale-up
                    # immediately followed by a scale-down because
                    # idle just went above the high-water mark.
                    self._state.pressure.scale_up_breach_since = None
                    self._state.pressure.scale_down_breach_since = None
                    log.info(
                        "autoscaler.scale.ok",
                        kind=kind,
                        runner_name=runner_name,
                    )
                    targets = await self._actions.refresh_prometheus_targets()
                    if not targets.ok:
                        log.warning(
                            "autoscaler.targets_refresh_failed",
                            stderr=targets.stderr[-512:],
                        )
                else:
                    metric.labels(result="error").inc()
                    log.error(
                        "autoscaler.scale.fail",
                        kind=kind,
                        runner_name=runner_name,
                        rc=result.rc,
                        stderr=result.stderr[-512:],
                    )
            finally:
                if kind == "scale_up":
                    self._state.in_flight_creations = max(
                        0, self._state.in_flight_creations - 1
                    )
                else:
                    self._state.in_flight_deletions = max(
                        0, self._state.in_flight_deletions - 1
                    )
                if not self._state.in_flight:
                    self._metrics.in_flight.set(0)
                    self._state.in_flight_started_at = None
                    self._state.in_flight_kind = None
                self._store.save(self._state)

    async def run(self) -> None:
        log.info(
            "autoscaler.loop.start",
            poll_interval=self._settings.poll_interval,
            min_light=self._settings.min_light,
            max_light=self._settings.max_light,
        )
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001
                # The tick itself shouldn't raise (signal failure is
                # caught inside) but a coding bug should not crash
                # the supervising loop. Emit a metric and keep going.
                log.exception("autoscaler.tick_unhandled", error=str(exc))
                self._metrics.decisions.labels(
                    action="error", reason="loop_exception"
                ).inc()
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self._settings.poll_interval,
                )
            except TimeoutError:
                continue

    def stop(self) -> None:
        self._stop.set()


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ANN201
    settings: Settings = app.state.settings
    http_client: httpx.AsyncClient = app.state.http_client
    metrics: AutoscalerMetrics = app.state.metrics

    exporter = RunnerExporterClient(settings.exporter_url, http_client)
    actions = FleetActions(settings.to_action_config())
    store = StateStore(settings.state_path)
    loop = AutoscalerLoop(settings, exporter, actions, store, metrics)
    app.state.loop = loop

    if settings.run_loop_on_startup:
        loop_task: asyncio.Task | None = asyncio.create_task(loop.run())
    else:
        loop_task = None

    try:
        yield
    finally:
        loop.stop()
        if loop_task is not None:
            loop_task.cancel()
            try:
                await loop_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                # Shutdown path; the loop's exceptions have already been
                # logged by tick(). Swallowing here keeps lifespan from
                # masking the original shutdown signal with a tear-down
                # error.
                pass
        await http_client.aclose()


def create_app(
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
    registry: CollectorRegistry | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    http_client = http_client or httpx.AsyncClient(timeout=10.0)
    registry = registry or CollectorRegistry()
    metrics = AutoscalerMetrics(registry)

    app = FastAPI(
        title="ci-fleet autoscaler",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.http_client = http_client
    app.state.registry = registry
    app.state.metrics = metrics

    @app.get("/healthz")
    async def healthz() -> Response:
        loop: AutoscalerLoop = app.state.loop
        now = time.time()
        signal_ok = loop.signal_fresh()
        stuck = loop.stuck(now=now)
        ok = signal_ok and not stuck
        body: dict[str, Any] = {
            "status": "ok" if ok else "degraded",
            "signal_fresh": signal_ok,
            "stuck": stuck,
            "in_flight": loop.state.in_flight,
            "in_flight_kind": loop.state.in_flight_kind,
            "last_signal_ok": loop.last_signal_ok,
            "last_scale_up": loop.state.last_scale_up,
            "last_scale_down": loop.state.last_scale_down,
            "now": _utcnow().isoformat(),
        }
        return JSONResponse(content=body, status_code=200 if ok else 503)

    @app.get("/metrics")
    async def metrics_endpoint() -> Response:
        return Response(
            content=generate_latest(app.state.registry),
            media_type=CONTENT_TYPE_LATEST,
        )

    return app


def _module_app() -> FastAPI:
    if "AUTOSCALER_PRODUCTION" in os.environ:
        return create_app()
    placeholder = FastAPI()

    @placeholder.get("/healthz")
    async def _stub() -> JSONResponse:
        return JSONResponse(
            content={
                "status": "unconfigured",
                "detail": "autoscaler not configured (set AUTOSCALER_PRODUCTION=1)",
            },
            status_code=503,
        )

    return placeholder


app = _module_app()


def cli() -> None:
    import uvicorn

    settings = Settings.from_env()
    os.environ["AUTOSCALER_PRODUCTION"] = "1"
    uvicorn.run(
        "autoscaler.main:app",
        host=settings.listen_addr,
        port=settings.listen_port,
        log_level="info",
    )


if __name__ == "__main__":
    cli()
