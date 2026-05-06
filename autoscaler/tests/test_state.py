"""State persistence tests."""

from __future__ import annotations

import json
from pathlib import Path

from autoscaler.decisions import PressureHistory
from autoscaler.state import AutoscalerState, StateStore


def test_store_load_returns_default_when_missing(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    state = store.load()
    assert state.last_scale_up is None
    assert state.in_flight_creations == 0


def test_store_load_returns_default_on_corrupt_json(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    p.write_text("{not json")
    state = StateStore(p).load()
    assert isinstance(state, AutoscalerState)
    assert state.last_scale_up is None


def test_store_save_then_load_roundtrips(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    store = StateStore(p)
    state = AutoscalerState(
        last_scale_up=1700000000.0,
        last_scale_down=1700000900.0,
        in_flight_creations=1,
        in_flight_deletions=0,
        pressure=PressureHistory(scale_up_breach_since=999.0),
        in_flight_started_at=1700000050.0,
        in_flight_kind="scale_up",
    )
    store.save(state)

    reloaded = store.load()
    assert reloaded.last_scale_up == 1700000000.0
    assert reloaded.last_scale_down == 1700000900.0
    assert reloaded.in_flight_creations == 1
    assert reloaded.pressure.scale_up_breach_since == 999.0
    assert reloaded.in_flight_kind == "scale_up"


def test_store_save_is_atomic_no_tmp_left_behind(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    store = StateStore(p)
    state = AutoscalerState(last_scale_up=1.0)
    store.save(state)

    # No leftover .tmp* siblings: atomic rename succeeded cleanly.
    siblings = sorted(tmp_path.iterdir())
    assert siblings == [p]


def test_store_save_writes_valid_json(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    store = StateStore(p)
    store.save(AutoscalerState(last_scale_up=42.0))
    data = json.loads(p.read_text())
    assert data["last_scale_up"] == 42.0


def test_in_flight_property(tmp_path: Path) -> None:
    s = AutoscalerState(in_flight_creations=1)
    assert s.in_flight is True

    s2 = AutoscalerState(in_flight_deletions=1)
    assert s2.in_flight is True

    s3 = AutoscalerState()
    assert s3.in_flight is False
