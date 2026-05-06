"""On-disk autoscaler state.

The loop persists scale-event timestamps and the current pressure
history to ``/var/lib/ci-fleet/autoscaler/state.json``. On restart the
state is reloaded so a service bounce does not reset the cooldown
clock — otherwise a flap during deploy could cause an immediate
double scale-up.

Atomic write via ``.tmp`` + ``rename``: a half-written JSON file
would crash the loop on next reload. The same pattern auth-helper
uses for its installation-token cache.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .decisions import PressureHistory


@dataclass
class AutoscalerState:
    last_scale_up: float | None = None
    last_scale_down: float | None = None
    in_flight_creations: int = 0
    in_flight_deletions: int = 0
    pressure: PressureHistory = field(default_factory=PressureHistory)
    # Wall-clock timestamp the in-flight operation started, so
    # /healthz can return 503 if it's been stuck for too long.
    in_flight_started_at: float | None = None
    in_flight_kind: str | None = None  # "scale_up" | "scale_down" | None

    def to_dict(self) -> dict:
        return {
            "last_scale_up": self.last_scale_up,
            "last_scale_down": self.last_scale_down,
            "in_flight_creations": self.in_flight_creations,
            "in_flight_deletions": self.in_flight_deletions,
            "pressure": self.pressure.to_dict(),
            "in_flight_started_at": self.in_flight_started_at,
            "in_flight_kind": self.in_flight_kind,
        }

    @classmethod
    def from_dict(cls, data: dict) -> AutoscalerState:
        return cls(
            last_scale_up=data.get("last_scale_up"),
            last_scale_down=data.get("last_scale_down"),
            in_flight_creations=data.get("in_flight_creations", 0),
            in_flight_deletions=data.get("in_flight_deletions", 0),
            pressure=PressureHistory.from_dict(data.get("pressure")),
            in_flight_started_at=data.get("in_flight_started_at"),
            in_flight_kind=data.get("in_flight_kind"),
        )

    @property
    def in_flight(self) -> bool:
        return self.in_flight_creations > 0 or self.in_flight_deletions > 0


class StateStore:
    """Atomic JSON file with safe defaults on missing / corrupt input."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> AutoscalerState:
        if not self.path.exists():
            return AutoscalerState()
        try:
            data = json.loads(self.path.read_text())
            return AutoscalerState.from_dict(data)
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            # Corrupt state is treated as "no state": better to start
            # cold than to crash the loop on unparseable JSON. The
            # next save overwrites the bad file in place.
            return AutoscalerState()

    def save(self, state: AutoscalerState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Use NamedTemporaryFile in the same directory so the rename is
        # atomic on the same filesystem. tempfile creates with mode 0600
        # by default; we leave that — the file holds no secrets but a
        # restrictive default doesn't hurt.
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=self.path.name + ".",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(state.to_dict(), f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            # Best-effort cleanup. If replace already moved the file,
            # the unlink fails harmlessly.
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


# Re-export PressureHistory's asdict for symmetry with the state's
# nested shape; some callers serialise it independently when logging.
def pressure_to_dict(pressure: PressureHistory) -> dict:
    return asdict(pressure)
