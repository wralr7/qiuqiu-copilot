"""Safety primitives shared by skill executors and the macro state machine."""

from __future__ import annotations

from enum import Enum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from qiuqiu.world.geometry import NormalizedPoint, Vec2
from qiuqiu.world.models import GameUiState, WorldSnapshot

__all__ = [
    "AbortReason",
    "InputBackend",
    "SafetyConfig",
    "StopLatch",
    "check_snapshot",
]


@runtime_checkable
class InputBackend(Protocol):
    """Bounded input surface. Every implementation must make stop_all idempotent."""

    def move_vector(self, vector: Vec2) -> None: ...

    def split(self) -> None: ...

    def spit_pulse(self) -> None: ...

    def spit_hold(self, duration_ms: int) -> None: ...

    def tap(self, point: NormalizedPoint) -> None: ...

    def stop_all(self) -> None: ...


class AbortReason(str, Enum):
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    STALE_SNAPSHOT = "stale_snapshot"
    SNAPSHOT_MISSING = "snapshot_missing"
    LOW_CONFIDENCE = "low_confidence"
    INVALID_UI_STATE = "invalid_ui_state"
    PROFILE_MISSING = "profile_missing"
    PROFILE_UNVERIFIED = "profile_unverified"
    TECHNIQUE_NOT_EXECUTABLE = "technique_not_executable"
    ALIGNMENT_FAILED = "alignment_failed"
    EXECUTION_FAILED = "execution_failed"
    VERIFICATION_FAILED = "verification_failed"
    EXCEPTION = "exception"
    STEP_BUDGET_EXCEEDED = "step_budget_exceeded"


class SafetyConfig(BaseModel):
    """Explicit, caller-provided bounds; there are no invented defaults."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    max_snapshot_age_ms: int = Field(gt=0)
    min_confidence: float = Field(ge=0.0, le=1.0)
    timeout_ms: int = Field(gt=0)


class StopLatch:
    """Call ``backend.stop_all()`` once; retry only if the release failed.

    Repeated triggers after a successful release are no-ops, which makes
    repeated ``stop`` requests idempotent.
    """

    def __init__(self, backend: InputBackend) -> None:
        self._backend = backend
        self._latched = False
        self._released = False
        self._stop_calls = 0
        self.last_error: BaseException | None = None

    @property
    def latched(self) -> bool:
        return self._latched

    @property
    def released(self) -> bool:
        return self._released

    @property
    def stop_calls(self) -> int:
        return self._stop_calls

    def trigger(self) -> bool:
        if self._released:
            return False
        self._latched = True
        self._stop_calls += 1
        try:
            self._backend.stop_all()
        except BaseException as exc:
            self.last_error = exc
            raise
        self._released = True
        return True


def check_snapshot(
    snapshot: WorldSnapshot | None,
    now_ms: int,
    config: SafetyConfig,
) -> AbortReason | None:
    """Return the first safety reason that forbids acting on ``snapshot``."""
    if snapshot is None:
        return AbortReason.SNAPSHOT_MISSING
    if snapshot.is_stale(now_ms, config.max_snapshot_age_ms):
        return AbortReason.STALE_SNAPSHOT
    if snapshot.confidence < config.min_confidence:
        return AbortReason.LOW_CONFIDENCE
    if snapshot.ui_state is not GameUiState.ALIVE:
        return AbortReason.INVALID_UI_STATE
    if snapshot.game_profile is None:
        return AbortReason.PROFILE_MISSING
    if not snapshot.game_profile.validated:
        return AbortReason.PROFILE_UNVERIFIED
    return None
