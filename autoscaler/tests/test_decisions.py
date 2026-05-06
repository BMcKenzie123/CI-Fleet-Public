"""Decision-logic unit tests."""

from __future__ import annotations

from autoscaler.decisions import (
    AutoscalerConfig,
    LightRunner,
    PressureHistory,
    decide_action,
    next_dynamic_slot,
    pick_scale_down_victim,
)

from .conftest import make_runner, make_snapshot


def static_only_fleet() -> tuple[LightRunner, ...]:
    """The Phase 7 steady-state fleet: 4 idle static-range runners."""
    return tuple(
        make_runner(f"runner-light-{n:02d}", online=True, busy=False) for n in range(1, 5)
    )


# ----- next_dynamic_slot -----


def test_next_dynamic_slot_starts_at_05_when_only_static_runners(config: AutoscalerConfig) -> None:
    slot = next_dynamic_slot(static_only_fleet(), config)
    assert slot == 5


def test_next_dynamic_slot_skips_existing_dynamic_slots(config: AutoscalerConfig) -> None:
    runners = (*static_only_fleet(), make_runner("runner-light-05"), make_runner("runner-light-07"))
    assert next_dynamic_slot(runners, config) == 6


def test_next_dynamic_slot_returns_none_at_max(config: AutoscalerConfig) -> None:
    # Squeeze the dynamic range to one slot so we can exercise exhaustion.
    cfg = AutoscalerConfig(**{**config.__dict__, "dynamic_range": (5, 5)})
    runners = (*static_only_fleet(), make_runner("runner-light-05"))
    assert next_dynamic_slot(runners, cfg) is None


def test_next_dynamic_slot_never_picks_static_range(config: AutoscalerConfig) -> None:
    # Even if a static runner is missing, the autoscaler refuses to
    # claim a static slot — that range is owned by inventory.
    runners = (make_runner("runner-light-02"),)  # 01, 03, 04 absent
    assert next_dynamic_slot(runners, config) == 5


# ----- pick_scale_down_victim -----


def test_scale_down_victim_picks_highest_dynamic_slot(config: AutoscalerConfig) -> None:
    runners = (
        *static_only_fleet(),
        make_runner("runner-light-05"),
        make_runner("runner-light-06"),
        make_runner("runner-light-07"),
    )
    victim = pick_scale_down_victim(runners, config)
    assert victim is not None
    assert victim.name == "runner-light-07"


def test_scale_down_victim_skips_busy_dynamic(config: AutoscalerConfig) -> None:
    runners = (
        *static_only_fleet(),
        make_runner("runner-light-05"),
        make_runner("runner-light-06", busy=True),
    )
    victim = pick_scale_down_victim(runners, config)
    assert victim is not None
    assert victim.name == "runner-light-05"


def test_scale_down_victim_never_picks_static(config: AutoscalerConfig) -> None:
    # No dynamic runners; only idle static runners. Must return None
    # so the watermark doesn't trigger a destructive op on inventory.
    runners = static_only_fleet()
    assert pick_scale_down_victim(runners, config) is None


# ----- decide_action: scale-up -----


def test_decide_no_change_in_steady_state(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    snap = make_snapshot(*static_only_fleet(), t=0)
    history.record(snap, config)
    decision = decide_action(snap, config, history, in_flight=False)
    # 4 idle, 0 busy → comfortably above scale_up threshold, comfortably
    # at floor → no action.
    assert decision.action == "no_change"


def test_decide_scale_up_triggers_after_sustained_pressure(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    busy = tuple(
        make_runner(f"runner-light-{n:02d}", online=True, busy=True) for n in range(1, 5)
    )
    # First poll @ t=0: idle below threshold, but cooldown not satisfied.
    s0 = make_snapshot(*busy, t=0)
    history.record(s0, config)
    d0 = decide_action(s0, config, history, in_flight=False)
    assert d0.action == "no_change"

    # Second poll @ t=60s: cooldown elapsed, scale up.
    s1 = make_snapshot(*busy, t=60)
    history.record(s1, config)
    d1 = decide_action(s1, config, history, in_flight=False)
    assert d1.action == "scale_up"
    assert d1.target_slot == 5


def test_decide_no_scale_up_when_at_max(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    # 8 runners (max), all busy → idle == 0 but ceiling reached.
    runners = tuple(
        make_runner(f"runner-light-{n:02d}", online=True, busy=True) for n in range(1, 9)
    )
    s0 = make_snapshot(*runners, t=0)
    history.record(s0, config)
    s1 = make_snapshot(*runners, t=60)
    history.record(s1, config)
    decision = decide_action(s1, config, history, in_flight=False)
    assert decision.action == "no_change"


def test_decide_in_flight_blocks_scale_up(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    busy = tuple(
        make_runner(f"runner-light-{n:02d}", online=True, busy=True) for n in range(1, 5)
    )
    s0 = make_snapshot(*busy, t=0)
    history.record(s0, config)
    s1 = make_snapshot(*busy, t=120)
    history.record(s1, config)
    decision = decide_action(s1, config, history, in_flight=True)
    assert decision.action == "no_change"
    assert decision.reason == "in_flight"


# ----- decide_action: scale-down -----


def test_decide_scale_down_after_sustained_idle(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    fleet = (
        *static_only_fleet(),
        make_runner("runner-light-05"),
        make_runner("runner-light-06"),
    )
    s0 = make_snapshot(*fleet, t=0)
    history.record(s0, config)
    s1 = make_snapshot(*fleet, t=600)
    history.record(s1, config)
    decision = decide_action(s1, config, history, in_flight=False)
    assert decision.action == "scale_down"
    # Highest dynamic slot first.
    assert decision.target_slot == 6


def test_decide_no_scale_down_at_min(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    # 2 light runners (min); both idle. Still no scale-down.
    fleet = (
        make_runner("runner-light-01"),
        make_runner("runner-light-02"),
    )
    s0 = make_snapshot(*fleet, t=0)
    history.record(s0, config)
    s1 = make_snapshot(*fleet, t=600)
    history.record(s1, config)
    decision = decide_action(s1, config, history, in_flight=False)
    assert decision.action == "no_change"


def test_decide_no_scale_down_when_only_static_idle(config: AutoscalerConfig) -> None:
    """Initial-deploy state from the plan: 4 light runners exist, all
    in static range 01-04. ``current=4 ≥ min=2; no dynamic-range
    runners exist; no action needed`` — the static-range protection
    must prevent the watermark from picking 01-04 as a scale-down
    victim.
    """
    history = PressureHistory()
    fleet = static_only_fleet()
    s0 = make_snapshot(*fleet, t=0)
    history.record(s0, config)
    s1 = make_snapshot(*fleet, t=600)
    history.record(s1, config)
    decision = decide_action(s1, config, history, in_flight=False)
    assert decision.action == "no_change"


def test_decide_scale_down_skips_busy_dynamic_runners(config: AutoscalerConfig) -> None:
    history = PressureHistory()
    # 4 idle static + 1 busy dynamic + 1 idle dynamic. Only the idle
    # dynamic is a valid victim, and the high-watermark count still
    # fires (4 idle > 3).
    fleet = (
        *static_only_fleet(),
        make_runner("runner-light-05", busy=True),
        make_runner("runner-light-06"),
    )
    s0 = make_snapshot(*fleet, t=0)
    history.record(s0, config)
    s1 = make_snapshot(*fleet, t=600)
    history.record(s1, config)
    decision = decide_action(s1, config, history, in_flight=False)
    assert decision.action == "scale_down"
    assert decision.target_slot == 6


# ----- flap suppression -----


def test_pressure_history_resets_when_signal_falls_back_under(config: AutoscalerConfig) -> None:
    """Asymmetric scale-for is meaningful only if the timer resets
    when the watermark stops being breached. This test mimics a quick
    burst → calm → burst sequence: the cooldown should *not* span the
    calm period.
    """
    history = PressureHistory()
    busy = tuple(
        make_runner(f"runner-light-{n:02d}", online=True, busy=True) for n in range(1, 5)
    )
    idle = tuple(
        make_runner(f"runner-light-{n:02d}", online=True, busy=False) for n in range(1, 5)
    )

    history.record(make_snapshot(*busy, t=0), config)
    history.record(make_snapshot(*idle, t=30), config)
    # Burst returns: timer must restart at t=40.
    history.record(make_snapshot(*busy, t=40), config)
    s = make_snapshot(*busy, t=99)  # 59s after the second burst started
    history.record(s, config)
    decision = decide_action(s, config, history, in_flight=False)
    assert decision.action == "no_change", "scale-up fired before sustained 60s"

    # 60s after the second burst started: scale-up fires.
    s2 = make_snapshot(*busy, t=100)
    history.record(s2, config)
    decision = decide_action(s2, config, history, in_flight=False)
    assert decision.action == "scale_up"
