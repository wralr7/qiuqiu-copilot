"""M6C HUD-gated basic move/stop control runner.

This module is intentionally narrow: it can only send one finger's
``down``/``move``/``up`` and ``stop_all``.  It never clicks action buttons and
never calls the touch controller for split/spit/merge/attack.  Every command
is preceded by a fresh, high-confidence M6B ``IN_MATCH_HUD`` gate result; any
blocked gate, result/loading/unknown/stale frame, read/gate exception or
backend error immediately stops all known pointers and aborts further input.

The runner is device-agnostic.  The real match session, M6B frame source and
scrcpy controller are injected by the device CLI; no-device tests use fakes.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

import numpy as np

from qiuqiu.vision.match_state import (
    MatchGateReason,
    MatchStateGateResult,
    MatchStateObservation,
    MatchUiState,
)

SCREEN_WIDTH = 1920
SCREEN_HEIGHT = 1080


class BasicControlConfigError(ValueError):
    """Invalid basic-control configuration."""


class BasicControlAbort(RuntimeError):
    """Typed abort inside the HUD-gated control runner."""

    def __init__(
        self,
        code: str,
        reason: str,
        *,
        gate_check: HudGateCheck | None = None,
    ) -> None:
        self.code = str(code)
        self.reason = str(reason)
        self.gate_check = gate_check
        super().__init__(f"{self.code}: {self.reason}")


@dataclass(frozen=True)
class HudGateCheck:
    """JSON-friendly gate result plus optional raw frame for ignored evidence."""

    allowed: bool
    state: str
    confidence: float
    reason: str
    timestamp_ms: float | None = None
    frame_age_ms: float | None = None
    checked_at_ms: float | None = None
    age_at_check_ms: float | None = None
    m3j_reason: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    frame_bgr: Any | None = field(default=None, repr=False, compare=False)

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
            "m3j_reason": self.m3j_reason,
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
    m3j_reason: str | None = None,
    evidence: dict[str, Any] | None = None,
    frame_bgr: Any | None = None,
) -> HudGateCheck:
    return HudGateCheck(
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
        m3j_reason=m3j_reason,
        evidence=dict(evidence or {}),
        frame_bgr=frame_bgr,
    )


def check_fresh_hud_result(
    result: Any,
    *,
    now_ms: float,
    max_age_ms: int,
    min_confidence: float,
    frame_bgr: Any | None = None,
    m3j_reason: str | None = None,
    diagnostic_observation: MatchStateObservation | None = None,
) -> HudGateCheck:
    """Re-validate a gate result and enforce fresh high-confidence HUD.

    The source gate is already fail-closed, but this second check protects the
    runner from stale/high-confidence-looking synthetic results and from a
    mismatched state or confidence.  It never treats a non-HUD state as HUD.
    """

    diagnostic_state = (
        diagnostic_observation.state.value
        if isinstance(diagnostic_observation, MatchStateObservation)
        else "unknown"
    )
    diagnostic_confidence = (
        float(diagnostic_observation.confidence)
        if isinstance(diagnostic_observation, MatchStateObservation)
        else 0.0
    )
    diagnostic_evidence = (
        dict(diagnostic_observation.evidence)
        if isinstance(diagnostic_observation, MatchStateObservation)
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
            m3j_reason=m3j_reason,
        )
    now = float(now_ms)
    if not isinstance(result, MatchStateGateResult):
        return _blocked_check(
            reason="invalid_gate_result",
            now_ms=now,
            state=diagnostic_state,
            confidence=diagnostic_confidence,
            evidence=diagnostic_evidence,
            frame_bgr=frame_bgr,
            m3j_reason=m3j_reason,
        )
    timestamp = result.timestamp_ms
    frame_age = result.frame_age_ms
    age = (
        round(now - float(timestamp), 3)
        if _is_finite_number(timestamp)
        else None
    )
    base_evidence = dict(result.observation.evidence) if (
        isinstance(result.observation, MatchStateObservation)
        and isinstance(result.observation.evidence, dict)
    ) else {}
    evidence = diagnostic_evidence or base_evidence
    if result.allowed is not True:
        return _blocked_check(
            reason=result.reason.value,
            now_ms=now,
            state=diagnostic_state,
            confidence=(
                diagnostic_confidence
                if diagnostic_observation is not None
                else float(result.confidence)
            ),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            m3j_reason=m3j_reason,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    state = result.state.value
    if result.state is not MatchUiState.IN_MATCH_HUD or result.reason is not MatchGateReason.OK:
        return _blocked_check(
            reason="gate_result_inconsistent",
            now_ms=now,
            state=diagnostic_state or state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            m3j_reason=m3j_reason,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    if not _is_finite_number(timestamp) or not _is_finite_number(frame_age):
        return _blocked_check(
            reason="invalid_gate_timestamp",
            now_ms=now,
            state=state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            m3j_reason=m3j_reason,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    if float(result.confidence) < float(min_confidence):
        return _blocked_check(
            reason="low_confidence",
            now_ms=now,
            state=state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            m3j_reason=m3j_reason,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    if float(frame_age) < 0.0:
        return _blocked_check(
            reason="future",
            now_ms=now,
            state=state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    if float(frame_age) > float(max_age_ms):
        return _blocked_check(
            reason="stale",
            now_ms=now,
            state=state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    assert age is not None
    if age < 0.0:
        return _blocked_check(
            reason="future",
            now_ms=now,
            state=state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    if age > float(max_age_ms):
        return _blocked_check(
            reason="stale",
            now_ms=now,
            state=state,
            confidence=float(result.confidence),
            timestamp_ms=timestamp,
            frame_age_ms=frame_age,
            evidence=evidence,
            frame_bgr=frame_bgr,
        )
    return HudGateCheck(
        allowed=True,
        state=state,
        confidence=float(result.confidence),
        reason="ok",
        timestamp_ms=float(timestamp),
        frame_age_ms=float(frame_age),
        checked_at_ms=now,
        age_at_check_ms=age,
        m3j_reason=m3j_reason,
        evidence=evidence,
        frame_bgr=frame_bgr,
    )


@dataclass(frozen=True)
class BasicControlConfig:
    """Bounded basic-movement configuration; defaults are the M6C recipe."""

    pointer_id: int = 0
    start_xy: tuple[int, int] = (960, 777)
    end_xy: tuple[int, int] = (1200, 777)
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
    visible_change_threshold: float = 0.05
    safe_region: tuple[int, int, int, int] = (350, 1450, 350, 850)

    def __post_init__(self) -> None:
        if isinstance(self.pointer_id, bool) or not isinstance(self.pointer_id, int):
            raise BasicControlConfigError("pointer_id must be an int")
        if not 0 <= self.pointer_id < 10:
            raise BasicControlConfigError("pointer_id must be in [0, 9]")
        if not isinstance(self.max_attempts, int) or not 1 <= self.max_attempts <= 3:
            raise BasicControlConfigError("max_attempts must be an int in [1, 3]")
        if not isinstance(self.hold_ms, int) or not 300 <= self.hold_ms <= 500:
            raise BasicControlConfigError("hold_ms must be an int in [300, 500]")
        if not isinstance(self.gate_poll_ms, int) or not 20 <= self.gate_poll_ms <= 200:
            raise BasicControlConfigError("gate_poll_ms must be an int in [20, 200]")
        if (
            not isinstance(self.post_attempt_observe_ms, int)
            or not 100 <= self.post_attempt_observe_ms <= 2000
        ):
            raise BasicControlConfigError(
                "post_attempt_observe_ms must be an int in [100, 2000]"
            )
        if (
            not isinstance(self.post_attempt_poll_ms, int)
            or not 20 <= self.post_attempt_poll_ms <= 500
            or self.post_attempt_poll_ms > self.post_attempt_observe_ms
        ):
            raise BasicControlConfigError("invalid post_attempt_poll_ms")
        if (
            not isinstance(self.preflight_timeout_ms, int)
            or not 100 <= self.preflight_timeout_ms <= 30000
        ):
            raise BasicControlConfigError(
                "preflight_timeout_ms must be an int in [100, 30000]"
            )
        if (
            not isinstance(self.preflight_poll_ms, int)
            or not 20 <= self.preflight_poll_ms <= 500
        ):
            raise BasicControlConfigError("invalid preflight_poll_ms")
        if (
            not isinstance(self.preflight_stable_samples, int)
            or not 1 <= self.preflight_stable_samples <= 5
        ):
            raise BasicControlConfigError(
                "preflight_stable_samples must be an int in [1, 5]"
            )
        if not _is_finite_number(self.gate_timeout_s) or not 0.02 <= float(
            self.gate_timeout_s
        ) <= 1.0:
            raise BasicControlConfigError("gate_timeout_s must be in [0.02, 1.0]")
        if (
            isinstance(self.max_age_ms, bool)
            or not isinstance(self.max_age_ms, int)
            or not 1 <= self.max_age_ms <= 500
        ):
            raise BasicControlConfigError("max_age_ms must be an int in [1, 500]")
        if not _is_finite_number(self.min_confidence) or not 0.60 <= float(
            self.min_confidence
        ) <= 1.0:
            raise BasicControlConfigError("min_confidence must be in [0.60, 1.0]")
        if not _is_finite_number(self.visible_change_threshold) or not 0.0 <= float(
            self.visible_change_threshold
        ) <= 1.0:
            raise BasicControlConfigError(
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
            raise BasicControlConfigError("safe_region must be four ints")
        x_min, x_max, y_min, y_max = self.safe_region
        if not (0 <= x_min < x_max <= SCREEN_WIDTH and 0 <= y_min < y_max <= SCREEN_HEIGHT):
            raise BasicControlConfigError("safe_region is outside the screen")
        for name, point in (("start_xy", self.start_xy), ("end_xy", self.end_xy)):
            if (
                not isinstance(point, tuple)
                or len(point) != 2
                or any(isinstance(value, bool) or not isinstance(value, int) for value in point)
            ):
                raise BasicControlConfigError(f"{name} must be a pair of ints")
            if not (x_min <= point[0] <= x_max and y_min <= point[1] <= y_max):
                raise BasicControlConfigError(
                    f"{name} must be inside the safe basic-movement region "
                    "(away from HUD/action buttons)"
                )
        if self.start_xy == self.end_xy:
            raise BasicControlConfigError("start_xy and end_xy must differ")


class HudGateSource(Protocol):
    def latest(self, *, phase: str, timeout_s: float) -> HudGateCheck: ...


class BasicTouchBackend(Protocol):
    def down(self, pointer_id: int, x: int, y: int) -> None: ...
    def move(self, pointer_id: int, x: int, y: int) -> None: ...
    def up(self, pointer_id: int) -> None: ...
    def stop_all(self) -> None: ...


class ScrcpyBasicTouchBackend:
    """Audit wrapper around a scrcpy touch controller; no extra actions."""

    def __init__(self, controller: Any) -> None:
        for method in ("down", "move", "up", "release_all"):
            if not callable(getattr(controller, method, None)):
                raise TypeError(f"controller must implement {method}()")
        self._controller = controller
        self.commands: list[dict[str, Any]] = []
        self.stop_all_calls = 0
        self.released_pointer_ids: list[int] = []
        self.cleanup_errors: list[str] = []

    def _call(self, method: str, pointer_id: int, x: int | None = None, y: int | None = None) -> None:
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

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self._call("down", pointer_id, x, y)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self._call("move", pointer_id, x, y)

    def up(self, pointer_id: int) -> None:
        self._call("up", pointer_id)

    def stop_all(self) -> None:
        self.stop_all_calls += 1
        try:
            released = self._controller.release_all()
        except BaseException as exc:
            self.cleanup_errors.append(f"{type(exc).__name__}: {exc}")
            raise
        self.released_pointer_ids.extend(int(pid) for pid in released)


def playfield_change_ratio(before: Any, after: Any) -> float:
    """Conservative playfield change fraction used only for continuation.

    Static M6A frames (15/20/25/30 s apart pairs) had <=0.0039 changed-pixel
    ratio in this interior playfield crop.  The default continuation threshold
    is 0.05 (about 12x that baseline).  Invalid/missing frames return 0.0, so
    the runner stops rather than blindly repeating a move without evidence.
    """

    if not isinstance(before, np.ndarray) or not isinstance(after, np.ndarray):
        return 0.0
    if before.shape != after.shape or before.ndim != 3 or before.shape[2] != 3:
        return 0.0
    height, width = before.shape[:2]
    if height < 32 or width < 32:
        return 0.0
    x0 = int(width * 0.15)
    x1 = int(width * 0.75)
    y0 = int(height * 0.21)
    y1 = int(height * 0.86)
    try:
        a = before[y0:y1:4, x0:x1:4].astype(np.int16)
        b = after[y0:y1:4, x0:x1:4].astype(np.int16)
        diff = np.abs(a - b).max(axis=2)
        return float((diff > 20).mean())
    except Exception:  # noqa: BLE001 - invalid visual evidence means stop
        return 0.0


def _fresh_hud_check_passes(check: HudGateCheck, config: BasicControlConfig) -> bool:
    return (
        check.allowed is True
        and check.state == MatchUiState.IN_MATCH_HUD.value
        and check.reason == "ok"
        and _is_finite_number(check.confidence)
        and float(check.confidence) >= float(config.min_confidence)
        and _is_finite_number(check.timestamp_ms)
        and _is_finite_number(check.frame_age_ms)
        and _is_finite_number(check.age_at_check_ms)
        and 0.0 <= float(check.frame_age_ms) <= float(config.max_age_ms)
        and 0.0 <= float(check.age_at_check_ms) <= float(config.max_age_ms)
    )


def run_basic_control(
    *,
    gate_source: HudGateSource,
    backend: BasicTouchBackend,
    config: BasicControlConfig | None = None,
    clock_s: Callable[[], float],
    sleep_s: Callable[[float], None],
    frame_observer: Callable[[str, HudGateCheck], None] | None = None,
    change_metric: Callable[[Any, Any], float] = playfield_change_ratio,
) -> dict[str, Any]:
    """Run at most ``max_attempts`` gated short moves and always release."""

    cfg = config or BasicControlConfig()
    if not callable(clock_s):
        raise TypeError("clock_s must be callable")
    if not callable(sleep_s):
        raise TypeError("sleep_s must be callable")
    start_s = float(clock_s())

    gate_checks: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    status = "aborted_exception"
    abort_code: str | None = None
    abort_reason: str | None = None
    blocked_gate: dict[str, Any] | None = None
    cleanup_error: str | None = None
    stop_all_invocations = 0

    def elapsed_ms() -> float:
        return round(max(0.0, float(clock_s()) - start_s) * 1000.0, 3)

    def record_gate(phase: str, check: HudGateCheck) -> None:
        entry = check.to_dict()
        entry["phase"] = phase
        entry["elapsed_ms"] = elapsed_ms()
        gate_checks.append(entry)
        if frame_observer is not None:
            frame_observer(phase, check)

    def next_gate(phase: str, timeout_s: float) -> HudGateCheck:
        try:
            check = gate_source.latest(phase=phase, timeout_s=timeout_s)
        except BaseException as exc:
            raise BasicControlAbort(
                "gate_exception", f"{type(exc).__name__}: {exc}"
            ) from exc
        if not isinstance(check, HudGateCheck):
            raise BasicControlAbort(
                "invalid_gate_check", f"expected HudGateCheck, got {type(check).__name__}"
            )
        record_gate(phase, check)
        return check

    def require_fresh_hud(phase: str) -> HudGateCheck:
        check = next_gate(phase, cfg.gate_timeout_s)
        if not _fresh_hud_check_passes(check, cfg):
            raise BasicControlAbort(
                "gate_blocked",
                f"{check.state}:{check.reason}",
                gate_check=check,
            )
        return check

    def send_command(phase: str, method: str, pointer_id: int, x: int | None = None, y: int | None = None) -> None:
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
            raise BasicControlAbort(
                "backend_error", f"{method}: {type(exc).__name__}: {exc}"
            ) from exc
        record["ok"] = True
        record["finished_ms"] = elapsed_ms()

    try:
        # Preflight is strictly read-only: wait for two consecutive fresh HUD
        # samples before arming the first input.  No pointer is active here.
        preflight_deadline = float(clock_s()) + cfg.preflight_timeout_ms / 1000.0
        stable_count = 0
        while True:
            check = next_gate("preflight", cfg.gate_timeout_s)
            if _fresh_hud_check_passes(check, cfg):
                stable_count += 1
                if stable_count >= cfg.preflight_stable_samples:
                    break
            else:
                stable_count = 0
                fatal_preflight = (
                    check.state == MatchUiState.RESULT_OR_OVERLAY.value
                    or check.reason.startswith("read_error:")
                    or check.reason in {"gate_exception", "invalid_gate_result"}
                )
                if fatal_preflight:
                    raise BasicControlAbort(
                        "preflight_blocked", f"{check.state}:{check.reason}", gate_check=check
                    )
            now_s = float(clock_s())
            if now_s >= preflight_deadline:
                raise BasicControlAbort(
                    "preflight_timeout",
                    "no fresh high-confidence IN_MATCH_HUD before input",
                    gate_check=check,
                )
            sleep_s(
                min(cfg.preflight_poll_ms / 1000.0, max(0.0, preflight_deadline - now_s))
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
            before_down = require_fresh_hud(f"attempt_{attempt_index}_before_down")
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
                max(0.0, float(attempt["up_ms"]) - float(attempt["move_ms"])), 3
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

            observe_until_s = float(clock_s()) + cfg.post_attempt_observe_ms / 1000.0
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
    except BasicControlAbort as exc:
        abort_code = exc.code
        abort_reason = exc.reason
        if exc.gate_check is not None:
            blocked_gate = exc.gate_check.to_dict()
        status = (
            "aborted_gate_blocked"
            if exc.code == "gate_blocked"
            else f"aborted_{exc.code}"
        )
    except BaseException as exc:  # noqa: BLE001 - always stop and report
        abort_code = "exception"
        abort_reason = f"{type(exc).__name__}: {exc}"
        status = "aborted_exception"
    finally:
        try:
            stop_all_invocations += 1
            backend.stop_all()
        except BaseException as exc:  # noqa: BLE001
            cleanup_error = f"{type(exc).__name__}: {exc}"
            status = "aborted_cleanup_error"
            abort_code = abort_code or "cleanup_error"
            abort_reason = abort_reason or cleanup_error

    finished_s = float(clock_s())
    completed_attempts = sum(
        1 for attempt in attempts if attempt.get("up_ms") is not None
    )
    return {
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
        "started_monotonic_s": start_s,
        "finished_monotonic_s": finished_s,
        "elapsed_s": round(max(0.0, finished_s - start_s), 3),
    }
