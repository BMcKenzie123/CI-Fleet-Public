"""Shared autoscaler test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from autoscaler.decisions import AutoscalerConfig, LightRunner, RunnerSnapshot
from autoscaler.state import StateStore


@pytest.fixture
def config() -> AutoscalerConfig:
    return AutoscalerConfig(
        min_light=2,
        max_light=8,
        scale_up_idle_threshold=1,
        scale_up_for=60,
        scale_down_idle_threshold=3,
        scale_down_for=600,
        static_range=(1, 4),
        dynamic_range=(5, 99),
        poll_interval=15,
    )


def make_runner(name: str, *, online: bool = True, busy: bool = False) -> LightRunner:
    return LightRunner(name=name, online=online, busy=busy)


def make_snapshot(*runners: LightRunner, t: float = 0.0) -> RunnerSnapshot:
    return RunnerSnapshot(runners=tuple(runners), timestamp=t)


@pytest.fixture
def make_runner_fixture():
    return make_runner


@pytest.fixture
def make_snapshot_fixture():
    return make_snapshot


@pytest.fixture
def state_store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "state.json")
