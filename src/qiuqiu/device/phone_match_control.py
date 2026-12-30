"""M6H phone 2712x1220 HUD-gated basic move/stop control runner (offline).

This module is deliberately narrow and device-agnostic:

* It can only send one finger's (pointer 0) ``down``/``move``/``up`` and
  ``stop_all`` to an injected touch backend. It never exposes or calls action
  buttons and never defines split/spit/feed/attack commands.
* Every input (before down, before move, during hold polls, before up and
  after-release observation) requires a fresh, high-confidence phone
  ``IN_MATCH_HUD`` check sourced from the M6G ``PhoneMatchStateGate`` (raw
  2712x1224 scrcpy frames are cropped by the gate to 2712x1220; already
  cropped 2712x1220 frames are also accepted). Any blocked result (result /
  overlay / loading / unknown / stale / future / low-confidence / duplicate /
  regression / unsupported geometry) or exception immediately stops all
  pointers and aborts.
* No device, ADB, scrcpy, socket, subprocess, network, LLM or action-button
  code is imported here. Tests drive fakes; a device CLI must inject a real
  frame provider/controller in a separate device task.
* ``PhoneControlConfig`` uses explicit phone-frame pixel coordinates/region
  away from the top-right minimap, top-left shield/mic, top-right remain
  counter and bottom-right action buttons; it never reuses unverified
  emulator coordinates or scales frames.
* Cleanup semantics are explicit: ``stop_all`` is always called once in
  ``finally``; backend/gate-source exceptions are re-raised only after cleanup;
  cleanup failure raises ``PhoneControlCleanupError`` carrying the partial
  report and any primary error (the injected backend should keep ``stop_all``
  idempotent/retryable).
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

import numpy as np

from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneMatchGateReason,
    PhoneMatchGateResult,
    PhoneMatchStateGate,
    PhoneMatchStateObservation,
    PhoneMatchStateReason,
    PhoneMatchUiState,
)

PHONE_MOVE_START_NORM = (0.50, 0.72)
PHONE_MOVE_END_NORM = (0.68, 0.72)
DEFAULT_START_XY = (1356, 878)
DEFAULT_END_XY = (1844, 878)
DEFAULT_SAFE_REGION = (600, 2000, 450, 890)

# Playfield change crop on the effective 2712x1220 frame: excludes top HUD,
# top-right minimap, top-left shield/mic, bottom-right action buttons and
# bottom joystick area. Coordinates are (x0, x1, y0, y1).
PHONE_CHANGE_CROP_NORM = (0.20, 0.72, 0.25, 0.70)
PHONE_CHANGE_CROP = (
    int(PHONE_WIDTH * PHONE_CHANGE_CROP_NORM[0]),
    int(PHONE_WIDTH * PHONE_CHANGE_CROP_NORM[1]),
    int(PHONE_HEIGHT * PHONE_CHANGE_CROP_NORM[2]),
    int(PHONE_HEIGHT * PHONE_CHANGE_CROP_NORM[3]),
)

# Inclusive forbidden touch rectangles (x0, x1, y0, y1) on 2712x1220:
# top-left shield/mic, top-right minimap/remain, bottom-right action buttons.
_FORBIDDEN_TOUCH_BOXES: tuple[tuple[int, int, int, int], ...] = (
    (0, 500, 0, 420),
    (2100, PHONE_WIDTH, 0, 620),
    (1800, PHONE_WIDTH, 900, PHONE_HEIGHT),
)


class PhoneBasicControlConfigError(ValueError):
    """Invalid phone basic-control configuration."""


class PhoneControlAbort(RuntimeError):
    """Typed abort inside the phone HUD-gated control runner."""

    def __init__(
        self,
        code: str,
        reason: str,
        *,
        gate_check: PhoneHudGateCheck | None = None,
    ) -> None:
        self.code = str(code)
        self.reason = str(reason)
        self.gate_check = gate_check
        super().__init__(f"{self.code}: {self.reason}")


class PhoneControlCleanupError(RuntimeError):
    """Raised when ``stop_all`` fails; carries partial report/primary error."""

    def __init__(
        self,
        *,
        report: dict[str, Any],
        cleanup_error: str,
        primary_error: BaseException | None = None,
    ) -> None:
        self.report = dict(report)
        self.cleanup_error = str(cleanup_error)
        self.primary_error = primary_error
        primary = (
            f" primary_error={type(primary_error).__name__}: {primary_error}"
            if primary_error is not None
            else ""
        )
        super().__init__(f"cleanup failed: {cleanup_error}{primary}")


@dataclass(frozen=True)
class PhoneHudGateCheck:
    """JSON-friendly phone gate check (raw frame excluded from ``to_dict``)."""

    allowed: bool
    state: str
    confidence: float
    reason: str
    timestamp_ms: float | None = None
    frame_age_ms: float | None = None
    checked_at_ms: float | None = None
    age_at_check_ms: float | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    frame_bgr: Any | None = field(default=None, repr=False, compare=False)
    frame_geometry: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": bool(self.allowed),
            "state": self.state,
            "confidence": round(float(self.confidence), 6),
            "reason": self.reason,
            "timestamp_ms": self.timestamp_ms,
            "frame_age_ms": self.frame_age_ms,
            "checked_at_ms": self.checked_at_ms,
            "age_at_check_ms": self.age_at_check_ms,
            "frame_geometry": self.frame_geometry,
            "evidence": dict(self.evidence),
        }


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _blocked_check(
    *,
    reason: str,
    now_ms: float | None,
    state: str = "unknown",
    confidence: float = 0.0,
    timestamp_ms: float | None = None,
    frame_age_ms: float | None = None,
    evidence: dict[str, Any] | None = None,
    frame_bgr: Any | None = None,
    frame_geometry: str | None = None,
) -> PhoneHudGateCheck:
    return PhoneHudGateCheck(
        allowed=False,
        state=state,
        confidence=confidence,
        reason=reason,
        timestamp_ms=timestamp_ms,
        frame_age_ms=frame_age_ms,
        checked_at_ms=now_ms,
        age_at_check_ms=(
            None
            if timestamp_ms is None or now_ms is None
            else round(float(now_ms) - float(timestamp_ms), 3)
        ),
        evidence=dict(evidence or {}),
        frame_bgr=frame_bgr,
        frame_geometry=frame_geometry,
    )


def _classify_frame_geometry(frame_bgr: Any) -> str:
    if (
        isinstance(frame_bgr, np.ndarray)
        and frame_bgr.dtype == np.uint8
        and frame_bgr.ndim == 3
        and frame_bgr.shape[2] == 3
    ):
        shape = tuple(int(part) for part in frame_bgr.shape[:2])
        if shape == (PHONE_VIDEO_HEIGHT, PHONE_WIDTH):
            return "raw_2712x1224"
        if shape == (PHONE_HEIGHT, PHONE_WIDTH):
            return "effective_2712x1220"
    return "invalid_or_unsupported"


def check_phone_fresh_hud_result(
    result: Any,
    *,
    now_ms: float,
    max_age_ms: int,
    min_confidence: float,
    frame_bgr: Any | None = None,
    frame_geometry: str | None = None,
    diagnostic_observation: PhoneMatchStateObservation | None = None,
) -> PhoneHudGateCheck:
    """Re-validate a ``PhoneMatchGateResult`` and enforce fresh high-conf HUD.

    The M6G gate is already fail-closed; this second check protects the runner
    from stale/mismatched/forged-looking results and requires a matching
    ``IN_MATCH_HUD`` observation, ``hud_layout_matched`` reason, confidence
    >= min_confidence and both result/current ages in ``[0, max_age_ms]``.
    """

    diagnostic_state = (
        diagnostic_observation.state.value
        if isinstance(diagnostic_observation, PhoneMatchStateObservation)
        else "unknown"
    )
    diagnostic_confidence = (
        float(diagnostic_observation.confidence)
        if isinstance(diagnostic_observation, PhoneMatchStateObservation)
        else 0.0
    )
    diagnostic_evidence = (
        dict(diagnostic_observation.evidence)
        if isinstance(diagnostic_observation, PhoneMatchStateObservation)
        and isinstance(diagnostic_observation.evidence, dict)
        else {}
    )
    if not _is_finite_number(now_ms) or float(now_ms) < 0.0:
        return _blocked_check(
            reason="invalid_now_ms",
            now_ms=None,
            state=diagnostic_state,
            confidence=diagnostic_confidence,
            evidence=diagnostic_evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    now = float(now_ms)
    if not isinstance(result, PhoneMatchGateResult):
        return _blocked_check(
            reason="invalid_gate_result",
            now_ms=now,
            state=diagnostic_state,
            confidence=diagnostic_confidence,
            evidence=diagnostic_evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    timestamp = result.timestamp_ms
    frame_age = result.frame_age_ms
    age = (
        round(now - float(timestamp), 3)
        if _is_finite_number(timestamp)
        else None
    )
    observation = result.observation
    base_evidence = (
        dict(observation.evidence)
        if isinstance(observation, PhoneMatchStateObservation)
        and isinstance(observation.evidence, dict)
        else {}
    )
    evidence = diagnostic_evidence or base_evidence
    if result.allowed is not True:
        return _blocked_check(
            reason=result.reason.value,
            now_ms=now,
            state=(
                diagnostic_state
                if diagnostic_observation is not None
                else result.state.value
            ),
            confidence=(
                diagnostic_confidence
                if diagnostic_observation is not None
                else float(result.confidence)
            ),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if (
        result.state is not PhoneMatchUiState.IN_MATCH_HUD
        or result.reason is not PhoneMatchGateReason.OK
    ):
        return _blocked_check(
            reason="gate_result_inconsistent",
            now_ms=now,
            state=result.state.value,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if (
        not _is_finite_number(timestamp)
        or float(timestamp) < 0.0
        or not _is_finite_number(frame_age)
    ):
        return _blocked_check(
            reason="invalid_gate_timestamp",
            now_ms=now,
            state=result.state.value,
            confidence=float(result.confidence),
            timestamp_ms=(
                float(timestamp) if _is_finite_number(timestamp) else None
            ),
            frame_age_ms=(
                float(frame_age) if _is_finite_number(frame_age) else None
            ),
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if not isinstance(observation, PhoneMatchStateObservation):
        return _blocked_check(
            reason="invalid_gate_observation",
            now_ms=now,
            state=result.state.value,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if (
        observation.state is not PhoneMatchUiState.IN_MATCH_HUD
        or observation.reason is not PhoneMatchStateReason.HUD_LAYOUT_MATCHED
        or not _is_finite_number(observation.timestamp_ms)
        or not math.isclose(
            float(observation.timestamp_ms),
            float(timestamp),
            rel_tol=0.0,
            abs_tol=1e-6,
        )
        or not _is_finite_number(observation.confidence)
        or not math.isclose(
            float(observation.confidence),
            float(result.confidence),
            rel_tol=0.0,
            abs_tol=1e-6,
        )
    ):
        return _blocked_check(
            reason="gate_result_inconsistent",
            now_ms=now,
            state=observation.state.value,
            confidence=float(observation.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if float(observation.confidence) < float(min_confidence):
        return _blocked_check(
            reason="low_confidence",
            now_ms=now,
            state=observation.state.value,
            confidence=float(observation.confidence),
            timestamp_ms=float(timestamp),
            frame_age_ms=float(frame_age),
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if float(frame_age) < 0.0:
        return _blocked_check(
            reason="future",
            now_ms=now,
            state=observation.state.value,
            confidence=float(observation.confidence),
            timestamp_ms=float(timestamp),
            frame_age_ms=float(frame_age),
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if float(frame_age) > float(max_age_ms):
        return _blocked_check(
            reason="stale",
            now_ms=now,
            state=observation.state.value,
            confidence=float(observation.confidence),
            timestamp_ms=float(timestamp),
            frame_age_ms=float(frame_age),
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    assert age is not None
    if age < 0.0:
        return _blocked_check(
            reason="future",
            now_ms=now,
            state=observation.state.value,
            confidence=float(observation.confidence),
            timestamp_ms=float(timestamp),
            frame_age_ms=float(frame_age),
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    if age > float(max_age_ms):
        return _blocked_check(
            reason="stale",
            now_ms=now,
            state=observation.state.value,
            confidence=float(observation.confidence),
            timestamp_ms=float(timestamp),
            frame_age_ms=float(frame_age),
            evidence=evidence,
            frame_bgr=frame_bgr,
            frame_geometry=frame_geometry,
        )
    return PhoneHudGateCheck(
        allowed=True,
        state=PhoneMatchUiState.IN_MATCH_HUD.value,
        confidence=float(observation.confidence),
        reason="ok",
        timestamp_ms=float(timestamp),
        frame_age_ms=float(frame_age),
        checked_at_ms=now,
        age_at_check_ms=age,
        evidence=evidence,
        frame_bgr=frame_bgr,
        frame_geometry=frame_geometry,
    )


@dataclass(frozen=True)
class PhoneFrameSample:
    """Latest phone frame plus explicit frame timestamp and local now_ms."""

    frame_bgr: Any
    timestamp_ms: float
    now_ms: float


class PhoneFrameProvider(Protocol):
    """Device line supplies newest raw 2712x1224 or effective 2712x1220 frame."""

    def latest_frame(self, *, phase: str, timeout_s: float) -> PhoneFrameSample: ...


class PhoneMatchStateGateSource:
    """Gate-source adapter that evaluates M6G ``PhoneMatchStateGate`` per frame."""

    def __init__(
        self,
        gate: PhoneMatchStateGate,
        frame_provider: PhoneFrameProvider,
    ) -> None:
        if not isinstance(gate, PhoneMatchStateGate):
            raise TypeError("gate must be a PhoneMatchStateGate")
        if not callable(getattr(frame_provider, "latest_frame", None)):
            raise TypeError("frame_provider must implement latest_frame()")
        self._gate = gate
        self._frame_provider = frame_provider

    def latest(self, *, phase: str, timeout_s: float) -> PhoneHudGateCheck:
        sample = self._frame_provider.latest_frame(
            phase=phase, timeout_s=float(timeout_s)
        )
        if not isinstance(sample, PhoneFrameSample):
            return _blocked_check(
                reason="invalid_frame_sample",
                now_ms=None,
                frame_geometry="invalid",
            )
        frame = sample.frame_bgr
        geometry = _classify_frame_geometry(frame)
        if geometry == "raw_2712x1224":
            result = self._gate.evaluate_video_frame(
                frame,
                timestamp_ms=sample.timestamp_ms,
                now_ms=sample.now_ms,
            )
        else:
            result = self._gate.evaluate_frame(
                frame,
                timestamp_ms=sample.timestamp_ms,
                now_ms=sample.now_ms,
            )
        return check_phone_fresh_hud_result(
            result,
            now_ms=sample.now_ms,
            max_age_ms=self._gate.max_age_ms,
            min_confidence=self._gate.config.min_confidence,
            frame_bgr=frame,
            frame_geometry=geometry,
        )


@dataclass(frozen=True)
class PhoneBasicControlConfig:
    """Bounded phone basic-movement configuration (2712x1220 effective)."""

    pointer_id: int = 0
    start_xy: tuple[int, int] = DEFAULT_START_XY
    end_xy: tuple[int, int] = DEFAULT_END_XY
    hold_ms: int = 300
    max_attempts: int = 3
    gate_poll_ms: int = 60
    post_attempt_observe_ms: int = 600
    post_attempt_poll_ms: int = 100
    preflight_timeout_ms: int = 20000
    preflight_poll_ms: int = 100
    preflight_stable_samples: int = 2
    gate_timeout_s: float = 0.15
    max_age_ms: int = 500
    min_confidence: float = 0.60
    visible_change_threshold: float = 0.20
    safe_region: tuple[int, int, int, int] = DEFAULT_SAFE_REGION

    def __post_init__(self) -> None:
        if isinstance(self.pointer_id, bool) or not isinstance(self.pointer_id, int):
            raise PhoneBasicControlConfigError("pointer_id must be an int")
        if self.pointer_id != 0:
            raise PhoneBasicControlConfigError(
                "pointer_id must be 0 (only pointer 0 basic move/stop is allowed)"
            )
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or not 1 <= self.max_attempts <= 3
        ):
            raise PhoneBasicControlConfigError("max_attempts must be an int in [1, 3]")
        if (
            isinstance(self.hold_ms, bool)
            or not isinstance(self.hold_ms, int)
            or not 300 <= self.hold_ms <= 500
        ):
            raise PhoneBasicControlConfigError("hold_ms must be an int in [300, 500]")
        if (
            isinstance(self.gate_poll_ms, bool)
            or not isinstance(self.gate_poll_ms, int)
            or not 20 <= self.gate_poll_ms <= 200
        ):
            raise PhoneBasicControlConfigError("gate_poll_ms must be an int in [20, 200]")
        if (
            isinstance(self.post_attempt_observe_ms, bool)
            or not isinstance(self.post_attempt_observe_ms, int)
            or not 100 <= self.post_attempt_observe_ms <= 2000
        ):
            raise PhoneBasicControlConfigError(
                "post_attempt_observe_ms must be an int in [100, 2000]"
            )
        if (
            isinstance(self.post_attempt_poll_ms, bool)
            or not isinstance(self.post_attempt_poll_ms, int)
            or not 20 <= self.post_attempt_poll_ms <= 500
            or self.post_attempt_poll_ms > self.post_attempt_observe_ms
        ):
            raise PhoneBasicControlConfigError("invalid post_attempt_poll_ms")
        if (
            isinstance(self.preflight_timeout_ms, bool)
            or not isinstance(self.preflight_timeout_ms, int)
            or not 100 <= self.preflight_timeout_ms <= 30000
        ):
            raise PhoneBasicControlConfigError(
                "preflight_timeout_ms must be an int in [100, 30000]"
            )
        if (
            isinstance(self.preflight_poll_ms, bool)
            or not isinstance(self.preflight_poll_ms, int)
            or not 20 <= self.preflight_poll_ms <= 500
        ):
            raise PhoneBasicControlConfigError("invalid preflight_poll_ms")
        if (
            isinstance(self.preflight_stable_samples, bool)
            or not isinstance(self.preflight_stable_samples, int)
            or not 1 <= self.preflight_stable_samples <= 5
        ):
            raise PhoneBasicControlConfigError(
                "preflight_stable_samples must be an int in [1, 5]"
            )
        if not _is_finite_number(self.gate_timeout_s) or not 0.02 <= float(
            self.gate_timeout_s
        ) <= 1.0:
            raise PhoneBasicControlConfigError("gate_timeout_s must be in [0.02, 1.0]")
        if (
            isinstance(self.max_age_ms, bool)
            or not isinstance(self.max_age_ms, int)
            or not 1 <= self.max_age_ms <= 500
        ):
            raise PhoneBasicControlConfigError("max_age_ms must be an int in [1, 500]")
        if not _is_finite_number(self.min_confidence) or not 0.60 <= float(
            self.min_confidence
        ) <= 1.0:
            raise PhoneBasicControlConfigError("min_confidence must be in [0.60, 1.0]")
        if not _is_finite_number(self.visible_change_threshold) or not 0.0 <= float(
            self.visible_change_threshold
        ) <= 1.0:
            raise PhoneBasicControlConfigError(
                "visible_change_threshold must be in [0, 1]"
            )
        if (
            not isinstance(self.safe_region, tuple)
            or len(self.safe_region) != 4
            or any(
                isinstance(value, bool) or not isinstance(value, int)
                for value in self.safe_region
            )
        ):
            raise PhoneBasicControlConfigError("safe_region must be four ints")
        x_min, x_max, y_min, y_max = self.safe_region
        if not (
            0 <= x_min < x_max <= PHONE_WIDTH
            and 0 <= y_min < y_max <= PHONE_HEIGHT
        ):
            raise PhoneBasicControlConfigError("safe_region is outside the phone screen")
        safe_rect = (x_min, x_max, y_min, y_max)
        for box in _FORBIDDEN_TOUCH_BOXES:
            if _rectangles_overlap(safe_rect, box):
                raise PhoneBasicControlConfigError(
                    "safe_region must avoid HUD and action-button regions"
                )
        for name, point in (("start_xy", self.start_xy), ("end_xy", self.end_xy)):
            if (
                not isinstance(point, tuple)
                or len(point) != 2
                or any(
                    isinstance(value, bool) or not isinstance(value, int)
                    for value in point
                )
            ):
                raise PhoneBasicControlConfigError(f"{name} must be a pair of ints")
            if not (x_min <= point[0] <= x_max and y_min <= point[1] <= y_max):
                raise PhoneBasicControlConfigError(
                    f"{name} must be inside the safe basic-movement region"
                )
            if any(_point_in_box(point, box) for box in _FORBIDDEN_TOUCH_BOXES):
                raise PhoneBasicControlConfigError(
                    f"{name} must avoid HUD and action-button regions"
                )
        if self.start_xy == self.end_xy:
            raise PhoneBasicControlConfigError("start_xy and end_xy must differ")


def _rectangles_overlap(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
) -> bool:
    ax0, ax1, ay0, ay1 = a
    bx0, bx1, by0, by1 = b
    return ax0 < bx1 and bx0 < ax1 and ay0 < by1 and by0 < ay1


def _point_in_box(
    point: tuple[int, int],
    box: tuple[int, int, int, int],
) -> bool:
    x, y = point
    x0, x1, y0, y1 = box
    return x0 <= x <= x1 and y0 <= y <= y1


class PhoneTouchBackend(Protocol):
    def down(self, pointer_id: int, x: int, y: int) -> None: ...

    def move(self, pointer_id: int, x: int, y: int) -> None: ...

    def up(self, pointer_id: int) -> None: ...

    def stop_all(self) -> None: ...


class ScrcpyPhoneTouchBackend:
    """Audit wrapper around a scrcpy touch controller; pointer 0 only.

    It only delegates down/move/up/release_all (release_all -> stop_all) and
    never exposes action buttons. ``stop_all`` is idempotent until the next
    touch command; a failed release leaves the wrapper retryable and records
    the cleanup error.
    """

    def __init__(self, controller: Any) -> None:
        for method in ("down", "move", "up", "release_all"):
            if not callable(getattr(controller, method, None)):
                raise TypeError(f"controller must implement {method}()")
        self._controller = controller
        self.commands: list[dict[str, Any]] = []
        self.stop_all_calls = 0
        self.released_pointer_ids: list[int] = []
        self.cleanup_errors: list[str] = []
        self.active_pointer_ids: set[int] = set()
        self._stopped = True

    def _require_pointer0(self, pointer_id: int) -> None:
        if type(pointer_id) is not int or pointer_id != 0:
            raise ValueError("only pointer_id 0 is supported")

    def _call(
        self,
        method: str,
        pointer_id: int,
        x: int | None = None,
        y: int | None = None,
    ) -> None:
        self._require_pointer0(pointer_id)
        record: dict[str, Any] = {
            "method": method,
            "pointer_id": pointer_id,
            "x": x,
            "y": y,
            "ok": False,
            "error": None,
        }
        try:
            if method == "down":
                self._controller.down(pointer_id, x, y)
            elif method == "move":
                self._controller.move(pointer_id, x, y)
            elif method == "up":
                self._controller.up(pointer_id)
            else:
                raise ValueError(f"unsupported method {method}")
            record["ok"] = True
        except BaseException as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.commands.append(record)
        if method == "down":
            self.active_pointer_ids.add(pointer_id)
        elif method == "up":
            self.active_pointer_ids.discard(pointer_id)
        self._stopped = False

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self._call("down", pointer_id, x, y)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self._call("move", pointer_id, x, y)

    def up(self, pointer_id: int) -> None:
        self._call("up", pointer_id)

    def stop_all(self) -> None:
        if self._stopped and not self.active_pointer_ids:
            return
        self.stop_all_calls += 1
        try:
            released = self._controller.release_all()
        except BaseException as exc:
            self.cleanup_errors.append(f"{type(exc).__name__}: {exc}")
            raise
        self.released_pointer_ids.extend(int(pid) for pid in released)
        self.active_pointer_ids.clear()
        self._stopped = True


def phone_playfield_change_ratio(before: Any, after: Any) -> float:
    """Phone playfield change fraction used only for continuation.

    Uses the explicit phone crop ``PHONE_CHANGE_CROP`` on effective
    2712x1220 frames (raw 2712x1224 inputs are cropped rows [2,1222) first),
    stride 4, max-channel diff > 20. Invalid/mismatched frames return 0.0 so
    the runner stops rather than repeating a move without visual evidence.

    Calibration on the ignored M6F real HUD capture with zero game input:
    adjacent frames p50 ~0.0045 / p95 ~0.0495; lag-10 frames (~0.33 s)
    p50 ~0.035 / p90 ~0.159 / p95 ~0.300. The default continuation threshold
    0.20 is therefore only a conservative continuation signal, **not** proof
    of character displacement; other players/animation can dominate it.
    """

    try:
        left = _effective_phone_frame(before)
        right = _effective_phone_frame(after)
        if left is None or right is None or left.shape != right.shape:
            return 0.0
        x0, x1, y0, y1 = PHONE_CHANGE_CROP
        a = left[y0:y1:4, x0:x1:4].astype(np.int16)
        b = right[y0:y1:4, x0:x1:4].astype(np.int16)
        diff = np.abs(a - b).max(axis=2)
        return float((diff > 20).mean())
    except Exception:  # noqa: BLE001 - invalid visual evidence means stop
        return 0.0


def _effective_phone_frame(frame: Any) -> np.ndarray | None:
    if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8:
        return None
    if frame.ndim != 3 or frame.shape[2] != 3:
        return None
    if tuple(frame.shape[:2]) == (PHONE_VIDEO_HEIGHT, PHONE_WIDTH):
        return frame[2 : 2 + PHONE_HEIGHT]
    if tuple(frame.shape[:2]) == (PHONE_HEIGHT, PHONE_WIDTH):
        return frame
    return None


def _fresh_hud_check_passes(
    check: PhoneHudGateCheck,
    config: PhoneBasicControlConfig,
) -> bool:
    return (
        check.allowed is True
        and check.state == PhoneMatchUiState.IN_MATCH_HUD.value
        and check.reason == "ok"
        and _is_finite_number(check.confidence)
        and float(check.confidence) >= float(config.min_confidence)
        and _is_finite_number(check.timestamp_ms)
        and float(check.timestamp_ms) >= 0.0
        and _is_finite_number(check.frame_age_ms)
        and _is_finite_number(check.age_at_check_ms)
        and 0.0 <= float(check.frame_age_ms) <= float(config.max_age_ms)
        and 0.0 <= float(check.age_at_check_ms) <= float(config.max_age_ms)
    )


def run_phone_basic_control(
    *,
    gate_source: Any,
    backend: PhoneTouchBackend,
    config: PhoneBasicControlConfig | None = None,
    clock_s: Callable[[], float],
    sleep_s: Callable[[float], None],
    frame_observer: Callable[[str, PhoneHudGateCheck], None] | None = None,
    change_metric: Callable[[Any, Any], float] = phone_playfield_change_ratio,
) -> dict[str, Any]:
    """Run at most ``max_attempts`` gated phone short moves and always release.

    Structured gate blocks/preflight timeout/no visible displacement return a
    report dict with status ``aborted_gate_blocked`` /
    ``aborted_preflight_timeout`` / ``stopped_no_visible_displacement``.
    Gate-source or backend exceptions are re-raised only after ``stop_all``;
    cleanup failure always raises ``PhoneControlCleanupError`` carrying the
    partial report and primary error.
    """

    cfg = config or PhoneBasicControlConfig()
    if not isinstance(cfg, PhoneBasicControlConfig):
        raise TypeError("config must be a PhoneBasicControlConfig or None")
    if not callable(clock_s):
        raise TypeError("clock_s must be callable")
    if not callable(sleep_s):
        raise TypeError("sleep_s must be callable")
    if not callable(change_metric):
        raise TypeError("change_metric must be callable")
    start_s = float(clock_s())

    gate_checks: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    status = "aborted_exception"
    abort_code: str | None = None
    abort_reason: str | None = None
    blocked_gate: dict[str, Any] | None = None
    cleanup_error: str | None = None
    cleanup_exception: BaseException | None = None
    raw_exception: BaseException | None = None
    stop_all_invocations = 0

    def elapsed_ms() -> float:
        return round(max(0.0, float(clock_s()) - start_s) * 1000.0, 3)

    def record_gate(phase: str, check: PhoneHudGateCheck) -> None:
        entry = check.to_dict()
        entry["phase"] = phase
        entry["elapsed_ms"] = elapsed_ms()
        gate_checks.append(entry)
        if frame_observer is not None:
            frame_observer(phase, check)

    def next_gate(phase: str, timeout_s: float) -> PhoneHudGateCheck:
        try:
            check = gate_source.latest(phase=phase, timeout_s=timeout_s)
        except BaseException as exc:
            raise PhoneControlAbort(
                "gate_exception", f"{type(exc).__name__}: {exc}"
            ) from exc
        if not isinstance(check, PhoneHudGateCheck):
            raise PhoneControlAbort(
                "invalid_gate_check",
                f"expected PhoneHudGateCheck, got {type(check).__name__}",
            )
        record_gate(phase, check)
        return check

    def require_fresh_hud(phase: str) -> PhoneHudGateCheck:
        check = next_gate(phase, cfg.gate_timeout_s)
        if not _fresh_hud_check_passes(check, cfg):
            raise PhoneControlAbort(
                "gate_blocked",
                f"{check.state}:{check.reason}",
                gate_check=check,
            )
        return check

    def send_command(
        phase: str,
        method: str,
        pointer_id: int,
        x: int | None = None,
        y: int | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "phase": phase,
            "method": method,
            "pointer_id": pointer_id,
            "x": x,
            "y": y,
            "ok": False,
            "at_ms": elapsed_ms(),
        }
        commands.append(record)
        try:
            if method == "down":
                backend.down(pointer_id, x, y)
            elif method == "move":
                backend.move(pointer_id, x, y)
            elif method == "up":
                backend.up(pointer_id)
            else:
                raise ValueError(f"unsupported command {method}")
        except BaseException as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            raise PhoneControlAbort(
                "backend_error", f"{method}: {type(exc).__name__}: {exc}"
            ) from exc
        record["ok"] = True
        record["finished_ms"] = elapsed_ms()

    try:
        # Preflight is strictly read-only. Any blocked check aborts
        # immediately; only consecutive fresh HUD samples arm the first input.
        preflight_deadline = float(clock_s()) + cfg.preflight_timeout_ms / 1000.0
        stable_count = 0
        while True:
            check = next_gate("preflight", cfg.gate_timeout_s)
            if not _fresh_hud_check_passes(check, cfg):
                raise PhoneControlAbort(
                    "gate_blocked",
                    f"{check.state}:{check.reason}",
                    gate_check=check,
                )
            stable_count += 1
            if stable_count >= cfg.preflight_stable_samples:
                break
            now_s = float(clock_s())
            if now_s >= preflight_deadline:
                raise PhoneControlAbort(
                    "preflight_timeout",
                    "no fresh high-confidence IN_MATCH_HUD before input",
                    gate_check=check,
                )
            sleep_s(
                min(
                    cfg.preflight_poll_ms / 1000.0,
                    max(0.0, preflight_deadline - now_s),
                )
            )
            if float(clock_s()) >= preflight_deadline:
                raise PhoneControlAbort(
                    "preflight_timeout",
                    "no fresh high-confidence IN_MATCH_HUD before input",
                    gate_check=check,
                )

        for attempt_index in range(1, cfg.max_attempts + 1):
            attempt: dict[str, Any] = {
                "attempt": attempt_index,
                "started_ms": elapsed_ms(),
                "down_ms": None,
                "move_ms": None,
                "up_ms": None,
                "hold_elapsed_ms": None,
                "visible_change_before_up": None,
                "visible_change_after_release": None,
            }
            attempts.append(attempt)
            before_down = require_fresh_hud(
                f"attempt_{attempt_index}_before_down"
            )
            send_command(
                f"attempt_{attempt_index}_down",
                "down",
                cfg.pointer_id,
                cfg.start_xy[0],
                cfg.start_xy[1],
            )
            attempt["down_ms"] = elapsed_ms()
            require_fresh_hud(f"attempt_{attempt_index}_before_move")
            send_command(
                f"attempt_{attempt_index}_move",
                "move",
                cfg.pointer_id,
                cfg.end_xy[0],
                cfg.end_xy[1],
            )
            attempt["move_ms"] = elapsed_ms()

            release_at_s = float(clock_s()) + cfg.hold_ms / 1000.0
            while True:
                now_s = float(clock_s())
                if now_s >= release_at_s:
                    break
                sleep_s(min(cfg.gate_poll_ms / 1000.0, release_at_s - now_s))
                if float(clock_s()) >= release_at_s:
                    break
                require_fresh_hud(f"attempt_{attempt_index}_hold")

            before_up = require_fresh_hud(f"attempt_{attempt_index}_before_up")
            send_command(f"attempt_{attempt_index}_up", "up", cfg.pointer_id)
            attempt["up_ms"] = elapsed_ms()
            attempt["hold_elapsed_ms"] = round(
                max(0.0, float(attempt["up_ms"]) - float(attempt["move_ms"])),
                3,
            )
            try:
                change_before_up = float(
                    change_metric(before_down.frame_bgr, before_up.frame_bgr)
                )
            except Exception:  # noqa: BLE001 - missing visual evidence stops loop
                change_before_up = 0.0
            if not math.isfinite(change_before_up):
                change_before_up = 0.0
            attempt["visible_change_before_up"] = round(change_before_up, 6)

            observe_until_s = (
                float(clock_s()) + cfg.post_attempt_observe_ms / 1000.0
            )
            after_release_frame: Any | None = None
            while True:
                now_s = float(clock_s())
                if now_s >= observe_until_s:
                    break
                sleep_s(
                    min(
                        cfg.post_attempt_poll_ms / 1000.0,
                        observe_until_s - now_s,
                    )
                )
                if float(clock_s()) >= observe_until_s:
                    break
                post_check = require_fresh_hud(
                    f"attempt_{attempt_index}_post_release"
                )
                if after_release_frame is None:
                    after_release_frame = post_check.frame_bgr
            try:
                change_after = float(
                    change_metric(before_down.frame_bgr, after_release_frame)
                )
            except Exception:  # noqa: BLE001
                change_after = 0.0
            if not math.isfinite(change_after):
                change_after = 0.0
            attempt["visible_change_after_release"] = round(change_after, 6)

            if max(change_before_up, change_after) < float(
                cfg.visible_change_threshold
            ):
                status = "stopped_no_visible_displacement"
                break
        else:
            status = "completed_max_attempts"
    except PhoneControlAbort as exc:
        abort_code = exc.code
        abort_reason = exc.reason
        if exc.gate_check is not None:
            blocked_gate = exc.gate_check.to_dict()
        if exc.code == "gate_blocked":
            status = "aborted_gate_blocked"
        elif exc.code in {"gate_exception", "backend_error"}:
            status = f"aborted_{exc.code}"
            raw_exception = exc.__cause__ or exc
        elif exc.code == "invalid_gate_check":
            status = "aborted_invalid_gate_check"
            raw_exception = exc
        elif exc.code == "preflight_timeout":
            status = "aborted_preflight_timeout"
        else:
            status = f"aborted_{exc.code}"
            raw_exception = exc
    except BaseException as exc:  # noqa: BLE001 - always stop and re-raise
        abort_code = "exception"
        abort_reason = f"{type(exc).__name__}: {exc}"
        status = "aborted_exception"
        raw_exception = exc
    finally:
        try:
            stop_all_invocations += 1
            backend.stop_all()
        except BaseException as exc:  # noqa: BLE001 - cleanup must be reported
            cleanup_exception = exc
            cleanup_error = f"{type(exc).__name__}: {exc}"
            status = "aborted_cleanup_error"
            abort_code = abort_code or "cleanup_error"
            abort_reason = abort_reason or cleanup_error

    finished_s = float(clock_s())
    completed_attempts = sum(
        1 for attempt in attempts if attempt.get("up_ms") is not None
    )
    report: dict[str, Any] = {
        "status": status,
        "abort_code": abort_code,
        "abort_reason": abort_reason,
        "blocked_gate": blocked_gate,
        "completed_attempts": completed_attempts,
        "max_attempts": cfg.max_attempts,
        "attempts": attempts,
        "commands": commands,
        "gate_checks": gate_checks,
        "stop_all_calls": stop_all_invocations,
        "cleanup_error": cleanup_error,
        "error_count": 1 if cleanup_error else 0,
        "config": asdict(cfg),
        "screen_width": PHONE_WIDTH,
        "screen_height": PHONE_HEIGHT,
        "raw_video_height": PHONE_VIDEO_HEIGHT,
        "started_monotonic_s": start_s,
        "finished_monotonic_s": finished_s,
        "elapsed_s": round(max(0.0, finished_s - start_s), 3),
    }
    if cleanup_exception is not None:
        raise PhoneControlCleanupError(
            report=report,
            cleanup_error=cleanup_error or "",
            primary_error=raw_exception,
        ) from cleanup_exception
    if raw_exception is not None:
        with contextlib.suppress(Exception):
            raw_exception.phone_control_report = report  # type: ignore[attr-defined]
        raise raw_exception
    return report
