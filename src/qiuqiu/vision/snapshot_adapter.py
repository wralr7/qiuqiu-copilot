"""Fail-closed adapter from page-level vision observations to ``WorldSnapshot``.

This module bridges the M3C/M3J page-level ``ScreenObservation`` /
``LiveVisionFrameResult`` to the world snapshot contract. It is deliberately
strict and entity-free:

* Only an explicitly **accepted** live frame result, or a directly supplied
  known, high-confidence, fresh ``ScreenObservation``, can produce a snapshot
  whose ``ui_state`` is anything other than ``UNKNOWN``.
* Accepted snapshots always use ``provider=StateProviderKind.VISION`` and
  ``provider_verified=False``, carry ``entities=[]`` (never an Entity/Cell,
  UID, coordinate, health, teammate/enemy/spike/edible claim), and never guess
  a game mode: ``mode`` stays ``"unknown"`` unless an explicitly validated
  ``GameProfileRef`` is supplied, in which case mode comes from that profile.
* Every rejection (unknown page/UI, low confidence, stale/future frame,
  negative frame age, geometry/decode/clock rejection, timestamp mismatch,
  profile mismatch/required profile missing, malformed input/clock) returns
  ``accepted=False`` with an ``UNKNOWN`` + ``stale=True`` snapshot
  (``confidence=0.0``, ``entities=[]``, ``mode="unknown"``,
  ``game_profile=None``) and an explicit reason. Rejected snapshots never
  reuse or leak an older known state.
* The module never accesses a device, socket, network, subprocess, thread or
  voice component; ``now_ms`` / clock and all inputs are injected by callers.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from qiuqiu.vision.live_state import LiveFrameReason, LiveVisionFrameResult
from qiuqiu.vision.screen_state import (
    ScreenObservation,
    ScreenPage,
    ui_state_for_page,
)
from qiuqiu.world.models import (
    GameProfileRef,
    GameUiState,
    StateProviderKind,
    WorldSnapshot,
)

__all__ = [
    "DEFAULT_MAX_AGE_MS",
    "DEFAULT_MIN_CONFIDENCE",
    "VisionSnapshotAdapter",
    "VisionSnapshotConfigError",
    "VisionSnapshotReason",
    "VisionSnapshotResult",
    "VisionStateProvider",
    "observation_to_world_snapshot",
]

DEFAULT_MAX_AGE_MS = 500
DEFAULT_MIN_CONFIDENCE = 0.60


class VisionSnapshotConfigError(ValueError):
    """Raised when static adapter configuration is invalid."""


class VisionSnapshotReason(str, Enum):
    """Explicit acceptance/rejection reason for the snapshot adapter."""

    OK = "ok"
    LIVE_REJECTED = "live_rejected"
    UNKNOWN_STATE = "unknown_state"
    LOW_CONFIDENCE = "low_confidence"
    STALE = "stale"
    FUTURE = "future"
    GEOMETRY = "geometry"
    DECODE_ERROR = "decode_error"
    PTS_ERROR = "pts_error"
    CLOCK_REGRESSION = "clock_regression"
    INVALID_INPUT = "invalid_input"
    INVALID_NOW = "invalid_now"
    INVALID_MAX_AGE = "invalid_max_age"
    INVALID_MIN_CONFIDENCE = "invalid_min_confidence"
    TIMESTAMP_MISMATCH = "timestamp_mismatch"
    INCONSISTENT_OBSERVATION = "inconsistent_observation"
    PROFILE_REQUIRED = "profile_required"
    PROFILE_MISMATCH = "profile_mismatch"


@dataclass(frozen=True)
class VisionSnapshotResult:
    """Immutable snapshot + adapter decision; rejected snapshots are UNKNOWN/stale."""

    snapshot: WorldSnapshot
    accepted: bool
    reason: VisionSnapshotReason
    detail: str = ""


def _is_real_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _is_nonnegative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _source_timestamp_int(source: Any) -> int | None:
    raw: Any = None
    if isinstance(source, ScreenObservation):
        raw = source.timestamp_ms
    elif isinstance(source, LiveVisionFrameResult):
        raw = source.pts_ms
        if not _is_real_number(raw):
            observation = source.observation
            if isinstance(observation, ScreenObservation):
                raw = observation.timestamp_ms
    if not _is_real_number(raw):
        return None
    value = float(raw)
    if not math.isfinite(value) or value < 0.0:
        return None
    return round(value)


def _rejected(
    source: Any,
    *,
    now_ms: Any,
    reason: VisionSnapshotReason,
    detail: str,
) -> VisionSnapshotResult:
    timestamp_ms = _source_timestamp_int(source)
    if timestamp_ms is None:
        timestamp_ms = int(now_ms) if _is_nonnegative_int(now_ms) else 0
    snapshot = WorldSnapshot(
        timestamp_ms=timestamp_ms,
        ui_state=GameUiState.UNKNOWN,
        mode="unknown",
        game_profile=None,
        entities=[],
        confidence=0.0,
        provider=StateProviderKind.VISION,
        provider_verified=False,
        stale=True,
    )
    return VisionSnapshotResult(
        snapshot=snapshot,
        accepted=False,
        reason=reason,
        detail=detail,
    )


def _profiles_match(profile: GameProfileRef, expected: GameProfileRef) -> bool:
    return (
        profile.validated
        and profile.profile_id == expected.profile_id
        and profile.game_version == expected.game_version
        and profile.mode == expected.mode
        and profile.ui_layout_hash == expected.ui_layout_hash
    )


def _map_live_reason(reason: LiveFrameReason) -> VisionSnapshotReason:
    mapping = {
        LiveFrameReason.FRAME_STALE: VisionSnapshotReason.STALE,
        LiveFrameReason.FUTURE_PTS: VisionSnapshotReason.FUTURE,
        LiveFrameReason.GEOMETRY_MISMATCH: VisionSnapshotReason.GEOMETRY,
        LiveFrameReason.ROTATION_MISMATCH: VisionSnapshotReason.GEOMETRY,
        LiveFrameReason.DECODE_ERROR: VisionSnapshotReason.DECODE_ERROR,
        LiveFrameReason.DECODER_FAILED: VisionSnapshotReason.DECODE_ERROR,
        LiveFrameReason.NO_FRAME_DECODED: VisionSnapshotReason.DECODE_ERROR,
        LiveFrameReason.UNEXPECTED_FRAME_COUNT: VisionSnapshotReason.DECODE_ERROR,
        LiveFrameReason.PTS_DUPLICATE: VisionSnapshotReason.PTS_ERROR,
        LiveFrameReason.PTS_REGRESSION: VisionSnapshotReason.PTS_ERROR,
        LiveFrameReason.CLOCK_REGRESSION: VisionSnapshotReason.CLOCK_REGRESSION,
        LiveFrameReason.LOW_CONFIDENCE: VisionSnapshotReason.LOW_CONFIDENCE,
        LiveFrameReason.UNKNOWN_STATE: VisionSnapshotReason.UNKNOWN_STATE,
    }
    return mapping.get(reason, VisionSnapshotReason.LIVE_REJECTED)


def observation_to_world_snapshot(
    source: ScreenObservation | LiveVisionFrameResult,
    *,
    now_ms: int,
    max_age_ms: int = DEFAULT_MAX_AGE_MS,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    profile: GameProfileRef | None = None,
    expected_profile: GameProfileRef | None = None,
    require_profile: bool = False,
) -> VisionSnapshotResult:
    """Convert one accepted/known page observation into an entity-free snapshot.

    All invalid inputs and rejected observations return ``accepted=False`` with
    an ``UNKNOWN``/``stale=True`` snapshot; this function never raises for bad
    source/clock/threshold values and never reuses an earlier snapshot.
    """
    if not isinstance(require_profile, bool):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_INPUT,
            detail="require_profile must be a bool",
        )
    if profile is not None and not isinstance(profile, GameProfileRef):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_INPUT,
            detail="profile must be a GameProfileRef or None",
        )
    if expected_profile is not None and not isinstance(expected_profile, GameProfileRef):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_INPUT,
            detail="expected_profile must be a GameProfileRef or None",
        )
    if not _is_nonnegative_int(now_ms):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_NOW,
            detail=f"now_ms must be a non-negative integer, got {now_ms!r}",
        )
    if not _is_nonnegative_int(max_age_ms):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_MAX_AGE,
            detail=f"max_age_ms must be a non-negative integer, got {max_age_ms!r}",
        )
    if (
        not _is_real_number(min_confidence)
        or not math.isfinite(float(min_confidence))
        or not 0.0 <= float(min_confidence) <= 1.0
    ):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_MIN_CONFIDENCE,
            detail=f"min_confidence must be finite in [0, 1], got {min_confidence!r}",
        )
    threshold = float(min_confidence)

    observation: ScreenObservation
    if isinstance(source, LiveVisionFrameResult):
        observation = source.observation
        if not isinstance(observation, ScreenObservation):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="LiveVisionFrameResult.observation must be a ScreenObservation",
            )
        if not isinstance(source.accepted, bool) or not isinstance(
            source.reason, LiveFrameReason
        ):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="LiveVisionFrameResult has invalid accepted/reason fields",
            )
        if not source.accepted:
            return _rejected(
                source,
                now_ms=now_ms,
                reason=_map_live_reason(source.reason),
                detail=f"live frame rejected: {source.reason.value}",
            )
        if source.reason is not LiveFrameReason.OK:
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.LIVE_REJECTED,
                detail=(
                    "inconsistent live result: accepted=True but reason="
                    f"{source.reason.value}"
                ),
            )
        if (
            not _is_real_number(source.pts_ms)
            or not math.isfinite(float(source.pts_ms))
            or float(source.pts_ms) < 0.0
        ):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="source.pts_ms must be a finite non-negative number",
            )
        source_ts = float(source.pts_ms)
        if not _is_real_number(source.now_ms) or not math.isfinite(float(source.now_ms)):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="source.now_ms must be a finite number",
            )
        if not _is_real_number(source.frame_age_ms) or not math.isfinite(
            float(source.frame_age_ms)
        ):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="source.frame_age_ms must be a finite number",
            )
        if not math.isclose(
            float(source.frame_age_ms),
            float(source.now_ms) - source_ts,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="source.frame_age_ms does not match source.now_ms - source.pts_ms",
            )
        if not math.isclose(
            float(observation.timestamp_ms),
            source_ts,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.TIMESTAMP_MISMATCH,
                detail=(
                    f"observation timestamp {observation.timestamp_ms} != "
                    f"frame pts_ms {source_ts}"
                ),
            )
        if float(source.frame_age_ms) < 0.0:
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.FUTURE,
                detail=f"source frame_age_ms is negative: {source.frame_age_ms}",
            )
        if float(source.frame_age_ms) > float(max_age_ms):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.STALE,
                detail=(
                    f"source frame_age_ms {source.frame_age_ms} > max_age_ms {max_age_ms}"
                ),
            )
    elif isinstance(source, ScreenObservation):
        observation = source
        source_ts = float(observation.timestamp_ms)
        if not math.isfinite(source_ts) or source_ts < 0.0:
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.INVALID_INPUT,
                detail="observation timestamp must be finite and non-negative",
            )
    else:
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INVALID_INPUT,
            detail=(
                "source must be ScreenObservation or LiveVisionFrameResult, got "
                f"{type(source).__name__}"
            ),
        )

    timestamp_ms = max(round(source_ts), 0)
    age_raw = float(now_ms) - source_ts
    age_int = int(now_ms) - timestamp_ms
    if age_raw < 0.0 or age_int < 0:
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.FUTURE,
            detail=f"source timestamp {source_ts} is in the future (now_ms={now_ms})",
        )
    if age_raw > float(max_age_ms) or age_int > int(max_age_ms):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.STALE,
            detail=(
                f"age_ms={age_raw} (rounded {age_int}) > max_age_ms={max_age_ms}"
            ),
        )

    if (
        observation.ui_state is GameUiState.UNKNOWN
        or observation.page is ScreenPage.UNKNOWN
    ):
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.UNKNOWN_STATE,
            detail="observation page/ui_state is unknown",
        )
    expected_ui = ui_state_for_page(observation.page)
    if observation.ui_state is not expected_ui:
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.INCONSISTENT_OBSERVATION,
            detail=(
                f"page {observation.page.value} maps to {expected_ui.value}, "
                f"got ui_state {observation.ui_state.value}"
            ),
        )
    confidence = float(observation.confidence)
    if confidence < threshold:
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.LOW_CONFIDENCE,
            detail=f"confidence {confidence} < min_confidence {threshold}",
        )

    if require_profile and profile is None:
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.PROFILE_REQUIRED,
            detail="a validated GameProfileRef is required",
        )
    if expected_profile is not None and profile is None:
        return _rejected(
            source,
            now_ms=now_ms,
            reason=VisionSnapshotReason.PROFILE_MISMATCH,
            detail="expected_profile was supplied but no profile was supplied",
        )
    if profile is not None:
        if not profile.validated:
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.PROFILE_MISMATCH,
                detail="profile is not validated",
            )
        if expected_profile is not None and not _profiles_match(profile, expected_profile):
            return _rejected(
                source,
                now_ms=now_ms,
                reason=VisionSnapshotReason.PROFILE_MISMATCH,
                detail="profile does not match expected_profile",
            )

    mode = profile.mode if profile is not None else "unknown"
    snapshot = WorldSnapshot(
        timestamp_ms=timestamp_ms,
        ui_state=observation.ui_state,
        mode=mode,
        game_profile=profile,
        entities=[],
        confidence=confidence,
        provider=StateProviderKind.VISION,
        provider_verified=False,
        stale=False,
    )
    return VisionSnapshotResult(
        snapshot=snapshot,
        accepted=True,
        reason=VisionSnapshotReason.OK,
        detail="",
    )


@runtime_checkable
class VisionStateProvider(Protocol):
    """Read-only protocol exposing snapshot()/observe; no device or thread."""

    def observe(
        self,
        source: ScreenObservation | LiveVisionFrameResult,
        *,
        now_ms: int | None = None,
    ) -> VisionSnapshotResult: ...

    def snapshot(
        self,
        source: ScreenObservation | LiveVisionFrameResult,
        *,
        now_ms: int | None = None,
    ) -> WorldSnapshot: ...


class VisionSnapshotAdapter:
    """Stateful clock-gated wrapper around ``observation_to_world_snapshot``.

    Only the monotonic high-water mark of ``now_ms`` is retained; no previous
    observation or accepted snapshot is cached, so rejected calls can never
    fall back to or leak an older known state.
    """

    def __init__(
        self,
        *,
        max_age_ms: int = DEFAULT_MAX_AGE_MS,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        profile: GameProfileRef | None = None,
        expected_profile: GameProfileRef | None = None,
        require_profile: bool = False,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        if not _is_nonnegative_int(max_age_ms):
            raise VisionSnapshotConfigError("max_age_ms must be a non-negative integer")
        if (
            not _is_real_number(min_confidence)
            or not math.isfinite(float(min_confidence))
            or not 0.0 <= float(min_confidence) <= 1.0
        ):
            raise VisionSnapshotConfigError("min_confidence must be finite in [0, 1]")
        if not isinstance(require_profile, bool):
            raise VisionSnapshotConfigError("require_profile must be a bool")
        if profile is not None and not isinstance(profile, GameProfileRef):
            raise VisionSnapshotConfigError("profile must be a GameProfileRef or None")
        if expected_profile is not None and not isinstance(expected_profile, GameProfileRef):
            raise VisionSnapshotConfigError(
                "expected_profile must be a GameProfileRef or None"
            )
        if now_ms is not None and not callable(now_ms):
            raise TypeError("now_ms must be callable or None")
        self._max_age_ms = int(max_age_ms)
        self._min_confidence = float(min_confidence)
        self._profile = profile
        self._expected_profile = expected_profile
        self._require_profile = require_profile
        self._now_ms = now_ms
        self._last_now_ms: int | None = None

    @property
    def max_age_ms(self) -> int:
        return self._max_age_ms

    @property
    def min_confidence(self) -> float:
        return self._min_confidence

    @property
    def profile(self) -> GameProfileRef | None:
        return self._profile

    @property
    def expected_profile(self) -> GameProfileRef | None:
        return self._expected_profile

    @property
    def require_profile(self) -> bool:
        return self._require_profile

    @property
    def last_now_ms(self) -> int | None:
        return self._last_now_ms

    def _convert(self, source: Any, resolved_now: Any) -> VisionSnapshotResult:
        return observation_to_world_snapshot(
            source,
            now_ms=resolved_now,
            max_age_ms=self._max_age_ms,
            min_confidence=self._min_confidence,
            profile=self._profile,
            expected_profile=self._expected_profile,
            require_profile=self._require_profile,
        )

    def observe(
        self,
        source: ScreenObservation | LiveVisionFrameResult,
        *,
        now_ms: int | None = None,
    ) -> VisionSnapshotResult:
        """Observe one source with injected/explicit now_ms and fail-closed gates."""
        if now_ms is None:
            if self._now_ms is None:
                return _rejected(
                    source,
                    now_ms=None,
                    reason=VisionSnapshotReason.INVALID_NOW,
                    detail="no now_ms argument or injected clock was supplied",
                )
            try:
                resolved: Any = self._now_ms()
            except Exception as exc:  # noqa: BLE001 - clock failure fails closed
                return _rejected(
                    source,
                    now_ms=None,
                    reason=VisionSnapshotReason.INVALID_NOW,
                    detail=f"injected clock failed: {type(exc).__name__}: {exc}",
                )
        else:
            resolved = now_ms
        if not _is_nonnegative_int(resolved):
            return self._convert(source, resolved)
        if self._last_now_ms is not None and resolved < self._last_now_ms:
            return _rejected(
                source,
                now_ms=resolved,
                reason=VisionSnapshotReason.CLOCK_REGRESSION,
                detail=f"now_ms {resolved} < last_now_ms {self._last_now_ms}",
            )
        self._last_now_ms = int(resolved)
        return self._convert(source, int(resolved))

    def snapshot(
        self,
        source: ScreenObservation | LiveVisionFrameResult,
        *,
        now_ms: int | None = None,
    ) -> WorldSnapshot:
        """Return only the ``WorldSnapshot`` part of ``observe`` (same gates)."""
        return self.observe(source, now_ms=now_ms).snapshot
