"""Watermark logic for the light-runner autoscaler.

Pure functions over a runner snapshot. No I/O, no time.time(); the
caller threads the current time in so tests can advance deterministically.
The output is one of three discrete actions — ``no_change``,
``scale_up``, ``scale_down`` — plus a structured reason string for
the metrics labels.

The pressure-history mechanism is what makes the asymmetric
``scale_up_for`` / ``scale_down_for`` cooldowns work: callers append
each poll's ``RunnerSnapshot`` and ask
``decide_action`` whether the watermark has been breached for long
enough. ADR-0022 has the rationale for the watermark model and the
asymmetric values.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

# A runner-light-NN name. Anchored to keep the autoscaler from ever
# allocating slots that don't match the inventory's naming convention
# (and from being fooled by an LXC named runner-light-bogus).
LIGHT_NAME_RE = re.compile(r"^runner-light-(\d{2,3})$")


@dataclass(frozen=True)
class AutoscalerConfig:
    """Inventory-supplied knobs. Immutable so tests can build many."""

    min_light: int = 2
    max_light: int = 8
    scale_up_idle_threshold: int = 1
    scale_up_for: int = 60
    scale_down_idle_threshold: int = 3
    scale_down_for: int = 600
    static_range: tuple[int, int] = (1, 4)
    dynamic_range: tuple[int, int] = (5, 99)
    poll_interval: int = 15

    def is_static_slot(self, slot: int) -> bool:
        lo, hi = self.static_range
        return lo <= slot <= hi

    def is_dynamic_slot(self, slot: int) -> bool:
        lo, hi = self.dynamic_range
        return lo <= slot <= hi


@dataclass(frozen=True)
class LightRunner:
    name: str
    online: bool
    busy: bool

    @property
    def slot(self) -> int | None:
        m = LIGHT_NAME_RE.match(self.name)
        return int(m.group(1)) if m else None

    @property
    def idle(self) -> bool:
        return self.online and not self.busy


@dataclass(frozen=True)
class RunnerSnapshot:
    """One poll's worth of runner state plus the timestamp it was
    captured. ``timestamp`` is monotonic seconds — ``time.monotonic()``
    in production, an int counter in tests.
    """

    runners: tuple[LightRunner, ...]
    timestamp: float

    @property
    def total(self) -> int:
        return len(self.runners)

    @property
    def idle_count(self) -> int:
        return sum(1 for r in self.runners if r.idle)

    @property
    def busy_count(self) -> int:
        return sum(1 for r in self.runners if r.online and r.busy)

    @property
    def online_count(self) -> int:
        return sum(1 for r in self.runners if r.online)


@dataclass
class PressureHistory:
    """Sliding record of how long the latest watermark has been
    breached. ``decide_action`` calls ``record(snapshot, config)``
    on every poll; the history's two timestamps then drive the
    "sustained for N seconds?" check.

    Independent timers for up vs down (rather than a single "current
    direction") so the loop doesn't reset progress when load oscillates
    just over the watermark mid-cooldown.
    """

    scale_up_breach_since: float | None = None
    scale_down_breach_since: float | None = None
    last_snapshot: RunnerSnapshot | None = field(default=None)

    def record(self, snapshot: RunnerSnapshot, config: AutoscalerConfig) -> None:
        self.last_snapshot = snapshot
        if _scale_up_signal(snapshot, config):
            if self.scale_up_breach_since is None:
                self.scale_up_breach_since = snapshot.timestamp
        else:
            self.scale_up_breach_since = None

        if _scale_down_signal(snapshot, config):
            if self.scale_down_breach_since is None:
                self.scale_down_breach_since = snapshot.timestamp
        else:
            self.scale_down_breach_since = None

    def to_dict(self) -> dict[str, float | None]:
        return {
            "scale_up_breach_since": self.scale_up_breach_since,
            "scale_down_breach_since": self.scale_down_breach_since,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> PressureHistory:
        if not data:
            return cls()
        return cls(
            scale_up_breach_since=data.get("scale_up_breach_since"),
            scale_down_breach_since=data.get("scale_down_breach_since"),
        )


def _scale_up_signal(snapshot: RunnerSnapshot, config: AutoscalerConfig) -> bool:
    return (
        snapshot.idle_count < config.scale_up_idle_threshold
        and snapshot.total < config.max_light
    )


def _scale_down_signal(snapshot: RunnerSnapshot, config: AutoscalerConfig) -> bool:
    if snapshot.total <= config.min_light:
        return False
    if snapshot.idle_count <= config.scale_down_idle_threshold:
        return False
    # Only scale down if there is a *dynamic-range* runner that is
    # currently idle. Static runners are protected. If every idle
    # runner is in the static range, we can't safely remove anyone.
    return any(_is_dynamic_idle(r, config) for r in snapshot.runners)


def _is_dynamic_idle(runner: LightRunner, config: AutoscalerConfig) -> bool:
    slot = runner.slot
    if slot is None:
        return False
    return runner.idle and config.is_dynamic_slot(slot)


@dataclass(frozen=True)
class Decision:
    action: str  # "no_change" | "scale_up" | "scale_down"
    reason: str
    target_slot: int | None = None  # populated on scale_up / scale_down


def decide_action(
    snapshot: RunnerSnapshot,
    config: AutoscalerConfig,
    history: PressureHistory,
    in_flight: bool,
) -> Decision:
    """Return the action the loop should take this tick.

    ``in_flight`` short-circuits scale events while a previous one is
    still running. The mitigation for the "two adjacent low-idle
    polls double-spawn" race called out in the Phase 8b plan.
    """
    if in_flight:
        return Decision(action="no_change", reason="in_flight")

    # Scale-up takes priority over scale-down: under transient load
    # we'd rather over-provision than thrash the cooldown.
    up_since = history.scale_up_breach_since
    if up_since is not None and snapshot.total < config.max_light:
        elapsed = snapshot.timestamp - up_since
        if elapsed >= config.scale_up_for and _scale_up_signal(snapshot, config):
            slot = next_dynamic_slot(snapshot.runners, config)
            if slot is None:
                return Decision(
                    action="no_change", reason="no_dynamic_slot_available"
                )
            return Decision(action="scale_up", reason="idle_below_low_watermark", target_slot=slot)

    down_since = history.scale_down_breach_since
    if down_since is not None and snapshot.total > config.min_light:
        elapsed = snapshot.timestamp - down_since
        if elapsed >= config.scale_down_for and _scale_down_signal(snapshot, config):
            victim = pick_scale_down_victim(snapshot.runners, config)
            if victim is None:
                return Decision(
                    action="no_change", reason="no_dynamic_idle_runner"
                )
            return Decision(
                action="scale_down",
                reason="idle_above_high_watermark",
                target_slot=victim.slot,
            )

    return Decision(action="no_change", reason="watermarks_satisfied")


def next_dynamic_slot(
    runners: Iterable[LightRunner], config: AutoscalerConfig
) -> int | None:
    """Sequential slot allocation, preferring re-use of gaps.

    Returns the lowest unused integer in the dynamic range. Static
    slots are always considered "occupied" for this allocation even if
    no runner is currently registered for them, so the autoscaler
    doesn't accidentally try to claim ``runner-light-03`` before the
    static role has applied.
    """
    occupied: set[int] = set()
    for r in runners:
        if r.slot is not None:
            occupied.add(r.slot)
    lo, hi = config.dynamic_range
    static_lo, static_hi = config.static_range
    for s in range(lo, hi + 1):
        if static_lo <= s <= static_hi:
            continue
        if s not in occupied:
            return s
    return None


def pick_scale_down_victim(
    runners: Iterable[LightRunner], config: AutoscalerConfig
) -> LightRunner | None:
    """Pick the dynamic-range idle runner with the highest slot.

    Highest-slot-first means the newest runner goes; the autoscaler
    behaves like a stack rather than churning slot ids. Static range
    is filtered out before selection, regardless of busy/idle state.
    """
    candidates = [
        r
        for r in runners
        if r.slot is not None and config.is_dynamic_slot(r.slot) and r.idle
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda r: r.slot or 0)
