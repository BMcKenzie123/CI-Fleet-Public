"""End-to-end tick-loop tests with a fake exporter and fake actions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import respx
from prometheus_client import CollectorRegistry, generate_latest

from autoscaler.actions import ActionResult
from autoscaler.main import AutoscalerLoop, Settings
from autoscaler.metrics import AutoscalerMetrics
from autoscaler.runner_exporter_client import RunnerExporterClient
from autoscaler.state import StateStore


def light_runner_metric(name: str, *, online: int, busy: int) -> str:
    label = f'name="{name}",runner_class="light",labels="app1,light,linux,self-hosted"'
    return (
        f"ci_fleet_runner_online{{{label}}} {online}.0\n"
        f"ci_fleet_runner_busy{{{label}}} {busy}.0\n"
    )


def fleet_payload(specs: list[tuple[str, int, int]]) -> str:
    body = "".join(
        light_runner_metric(name, online=on, busy=bz) for name, on, bz in specs
    )
    body += "ci_fleet_runner_status_last_updated_timestamp_seconds 1700000000.0\n"
    return body


@dataclass
class FakeFleetActions:
    create_results: list[ActionResult] = field(default_factory=list)
    delete_results: list[ActionResult] = field(default_factory=list)
    refresh_results: list[ActionResult] = field(default_factory=list)
    create_calls: list[str] = field(default_factory=list)
    delete_calls: list[str] = field(default_factory=list)
    refresh_calls: int = 0

    async def create_runner(self, runner_name: str) -> ActionResult:
        self.create_calls.append(runner_name)
        if self.create_results:
            return self.create_results.pop(0)
        return ActionResult(ok=True, rc=0, stdout="", stderr="")

    async def delete_runner(self, runner_name: str) -> ActionResult:
        self.delete_calls.append(runner_name)
        if self.delete_results:
            return self.delete_results.pop(0)
        return ActionResult(ok=True, rc=0, stdout="", stderr="")

    async def refresh_prometheus_targets(self) -> ActionResult:
        self.refresh_calls += 1
        if self.refresh_results:
            return self.refresh_results.pop(0)
        return ActionResult(ok=True, rc=0, stdout="", stderr="")


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        listen_addr="127.0.0.1",
        listen_port=9303,
        exporter_url="http://10.50.0.6:9200",
        state_path=tmp_path / "state.json",
        run_loop_on_startup=False,
        scale_up_for=60,
        scale_down_for=600,
    )
    base.update(overrides)
    return Settings(**base)


async def build_loop(
    tmp_path: Path,
    fake_actions: FakeFleetActions,
    settings: Settings | None = None,
) -> tuple[AutoscalerLoop, AutoscalerMetrics, CollectorRegistry, httpx.AsyncClient]:
    settings = settings or make_settings(tmp_path)
    http = httpx.AsyncClient(timeout=5.0)
    exporter = RunnerExporterClient(settings.exporter_url, http)
    registry = CollectorRegistry()
    metrics = AutoscalerMetrics(registry)
    store = StateStore(settings.state_path)
    loop = AutoscalerLoop(settings, exporter, fake_actions, store, metrics)  # type: ignore[arg-type]
    return loop, metrics, registry, http


@pytest.mark.asyncio
async def test_steady_state_no_action(tmp_path: Path) -> None:
    """4 idle static runners; no scale event ever fires."""
    fake = FakeFleetActions()
    loop, metrics, registry, http = await build_loop(tmp_path, fake)
    try:
        with respx.mock:
            respx.get("http://10.50.0.6:9200/metrics").respond(
                200,
                text=fleet_payload(
                    [
                        ("runner-light-01", 1, 0),
                        ("runner-light-02", 1, 0),
                        ("runner-light-03", 1, 0),
                        ("runner-light-04", 1, 0),
                    ]
                ),
            )
            d1 = await loop.tick()
            d2 = await loop.tick()
        assert d1.action == "no_change"
        assert d2.action == "no_change"
        assert fake.create_calls == []
        assert fake.delete_calls == []

        body = generate_latest(registry).decode()
        assert "ci_fleet_autoscaler_current_light_count 4.0" in body
        assert "ci_fleet_autoscaler_target_light_count 4.0" in body
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_load_burst_triggers_scale_up_after_cooldown(tmp_path: Path) -> None:
    fake = FakeFleetActions()
    loop, metrics, registry, http = await build_loop(tmp_path, fake)

    # We cheat ``time.monotonic`` by calling tick(), then forcing the
    # pressure history clock into the future. tick() pulls
    # ``time.monotonic()`` itself, but we can use a longer-than-cooldown
    # initial breach by pre-populating breach_since to a value
    # `scale_up_for + 1` seconds ago.
    payload = fleet_payload(
        [
            ("runner-light-01", 1, 1),
            ("runner-light-02", 1, 1),
            ("runner-light-03", 1, 1),
            ("runner-light-04", 1, 1),
        ]
    )
    try:
        with respx.mock:
            respx.get("http://10.50.0.6:9200/metrics").respond(200, text=payload)
            await loop.tick()  # First tick: starts cooldown timer.
            # Backdate the breach so the cooldown is satisfied on the
            # next tick without sleeping.
            assert loop.state.pressure.scale_up_breach_since is not None
            loop.state.pressure.scale_up_breach_since -= 120
            await loop.tick()
            # Wait a moment for the scheduled subprocess task.
            for _ in range(20):
                if fake.create_calls:
                    break
                await asyncio.sleep(0.01)
        assert fake.create_calls == ["runner-light-05"]
        assert fake.refresh_calls >= 1
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_idle_drift_triggers_scale_down_after_cooldown(tmp_path: Path) -> None:
    fake = FakeFleetActions()
    loop, metrics, registry, http = await build_loop(tmp_path, fake)

    payload = fleet_payload(
        [
            ("runner-light-01", 1, 0),
            ("runner-light-02", 1, 0),
            ("runner-light-03", 1, 0),
            ("runner-light-04", 1, 0),
            ("runner-light-05", 1, 0),
            ("runner-light-06", 1, 0),
        ]
    )
    try:
        with respx.mock:
            respx.get("http://10.50.0.6:9200/metrics").respond(200, text=payload)
            await loop.tick()  # First tick: starts cooldown.
            assert loop.state.pressure.scale_down_breach_since is not None
            loop.state.pressure.scale_down_breach_since -= 700
            await loop.tick()
            for _ in range(20):
                if fake.delete_calls:
                    break
                await asyncio.sleep(0.01)
        # Highest dynamic slot first.
        assert fake.delete_calls == ["runner-light-06"]
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_signal_unavailable_emits_metric(tmp_path: Path) -> None:
    fake = FakeFleetActions()
    loop, metrics, registry, http = await build_loop(tmp_path, fake)
    try:
        with respx.mock:
            respx.get("http://10.50.0.6:9200/metrics").respond(503, text="bad")
            decision = await loop.tick()
        assert decision.action == "no_change"
        assert decision.reason == "signal_unavailable"
        assert loop.last_signal_ok is False
        body = generate_latest(registry).decode()
        assert (
            'ci_fleet_autoscaler_decisions_total{action="error",reason="signal_unavailable"} 1.0'
            in body
        )
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_in_flight_blocks_second_scale_event(tmp_path: Path) -> None:
    """Race mitigation: two adjacent low-idle polls must not double-spawn."""
    fake = FakeFleetActions()

    # Make the first scale-up subprocess hang long enough that the
    # second tick fires while in_flight is still set.
    create_done = asyncio.Event()

    async def slow_create(name: str) -> ActionResult:
        fake.create_calls.append(name)
        await create_done.wait()
        return ActionResult(ok=True, rc=0, stdout="", stderr="")

    fake.create_runner = slow_create  # type: ignore[assignment]

    loop, metrics, registry, http = await build_loop(tmp_path, fake)
    payload = fleet_payload(
        [
            ("runner-light-01", 1, 1),
            ("runner-light-02", 1, 1),
            ("runner-light-03", 1, 1),
            ("runner-light-04", 1, 1),
        ]
    )
    try:
        with respx.mock:
            respx.get("http://10.50.0.6:9200/metrics").respond(200, text=payload)
            await loop.tick()
            assert loop.state.pressure.scale_up_breach_since is not None
            loop.state.pressure.scale_up_breach_since -= 120
            d2 = await loop.tick()
            # Wait until the in_flight gauge flips on.
            for _ in range(50):
                if loop.state.in_flight:
                    break
                await asyncio.sleep(0.01)
            assert d2.action == "scale_up"

            d3 = await loop.tick()
            assert d3.action == "no_change"
            assert d3.reason == "in_flight"

            create_done.set()
            # Drain the spawned task so the test exits cleanly.
            await asyncio.sleep(0.05)
        assert fake.create_calls == ["runner-light-05"]
    finally:
        await http.aclose()
