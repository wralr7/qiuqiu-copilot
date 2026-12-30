from __future__ import annotations

import ast
import dataclasses
import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from qiuqiu.device.phone_match_control import (
    DEFAULT_END_XY,
    DEFAULT_SAFE_REGION,
    DEFAULT_START_XY,
    PHONE_CHANGE_CROP,
    PHONE_CHANGE_CROP_NORM,
    PHONE_MOVE_END_NORM,
    PHONE_MOVE_START_NORM,
    PhoneBasicControlConfig,
    PhoneBasicControlConfigError,
    PhoneControlCleanupError,
    PhoneFrameSample,
    PhoneHudGateCheck,
    PhoneMatchStateGateSource,
    PhoneTouchBackend,
    ScrcpyPhoneTouchBackend,
    check_phone_fresh_hud_result,
    phone_playfield_change_ratio,
    run_phone_basic_control,
)
from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneMatchGateReason,
    PhoneMatchGateResult,
    PhoneMatchStateConfig,
    PhoneMatchStateGate,
    PhoneMatchStateObservation,
    PhoneMatchStateReason,
    PhoneMatchUiState,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTROL_MODULE = (
    REPO_ROOT / "src" / "qiuqiu" / "device" / "phone_match_control.py"
)

WHITE = (240, 240, 240)
BRIGHT_GREEN = (10, 230, 10)
DARK_GREEN = (30, 80, 30)
BLUE_PANEL = (180, 90, 20)


class FakeClock:
    def __init__(self, now_s: float = 100.0) -> None:
        self.now_s = now_s
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now_s

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(float(seconds))
        self.now_s += max(0.0, float(seconds))


def allowed_check(**overrides: Any) -> PhoneHudGateCheck:
    values: dict[str, Any] = {
        "allowed": True,
        "state": PhoneMatchUiState.IN_MATCH_HUD.value,
        "confidence": 0.75,
        "reason": "ok",
        "timestamp_ms": 1000.0,
        "frame_age_ms": 20.0,
        "checked_at_ms": 1020.0,
        "age_at_check_ms": 20.0,
        "evidence": {"minimap_green_fraction": 0.05},
        "frame_bgr": object(),
        "frame_geometry": "raw_2712x1224",
    }
    values.update(overrides)
    return PhoneHudGateCheck(**values)


def blocked_check(
    *,
    state: str = "unknown",
    reason: str = "not_in_match_hud",
    **overrides: Any,
) -> PhoneHudGateCheck:
    values: dict[str, Any] = {
        "allowed": False,
        "state": state,
        "confidence": 0.0,
        "reason": reason,
        "timestamp_ms": 1000.0,
        "frame_age_ms": 20.0,
        "checked_at_ms": 1020.0,
        "age_at_check_ms": 20.0,
        "evidence": {},
        "frame_bgr": object(),
        "frame_geometry": "raw_2712x1224",
    }
    values.update(overrides)
    return PhoneHudGateCheck(**values)


class FakeGateSource:
    def __init__(
        self,
        *,
        blocks: dict[str, PhoneHudGateCheck] | None = None,
        raises: set[str] | None = None,
        preflight_sequence: list[PhoneHudGateCheck] | None = None,
        default: PhoneHudGateCheck | None = None,
    ) -> None:
        self.blocks = dict(blocks or {})
        self.raises = set(raises or set())
        self.preflight_sequence = list(preflight_sequence or [])
        self.default = default or allowed_check()
        self.calls: list[tuple[str, float]] = []

    def latest(self, *, phase: str, timeout_s: float) -> PhoneHudGateCheck:
        self.calls.append((phase, float(timeout_s)))
        if phase in self.raises:
            raise RuntimeError("gate exploded")
        if phase == "preflight" and self.preflight_sequence:
            return self.preflight_sequence.pop(0)
        if phase in self.blocks:
            return self.blocks[phase]
        return self.default


class FakeBackend:
    def __init__(
        self,
        *,
        raise_on: dict[str, int] | None = None,
        stop_all_raises: bool = False,
    ) -> None:
        self.raise_on = dict(raise_on or {})
        self.stop_all_raises = stop_all_raises
        self.calls: list[tuple[Any, ...]] = []
        self.active: set[int] = set()
        self.stop_all_calls = 0
        self.counts: dict[str, int] = {"down": 0, "move": 0, "up": 0}

    def _maybe_raise(self, method: str) -> None:
        limit = self.raise_on.get(method)
        if limit is not None and self.counts[method] == limit:
            raise RuntimeError(f"{method} exploded")

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("down", pointer_id, x, y))
        self._maybe_raise("down")
        self.counts["down"] += 1
        if pointer_id in self.active:
            raise RuntimeError("pointer already active")
        self.active.add(pointer_id)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("move", pointer_id, x, y))
        self._maybe_raise("move")
        self.counts["move"] += 1
        if pointer_id not in self.active:
            raise RuntimeError("pointer not active")

    def up(self, pointer_id: int) -> None:
        self.calls.append(("up", pointer_id))
        self._maybe_raise("up")
        self.counts["up"] += 1
        if pointer_id not in self.active:
            raise RuntimeError("pointer not active")
        self.active.discard(pointer_id)

    def stop_all(self) -> None:
        self.calls.append(("stop_all",))
        self.stop_all_calls += 1
        if self.stop_all_raises:
            raise RuntimeError("stop_all exploded")
        self.active.clear()


def base_config(**overrides: Any) -> PhoneBasicControlConfig:
    values: dict[str, Any] = {
        "max_attempts": 3,
        "hold_ms": 300,
        "gate_poll_ms": 60,
        "post_attempt_observe_ms": 200,
        "post_attempt_poll_ms": 100,
        "preflight_timeout_ms": 1000,
        "preflight_poll_ms": 20,
        "preflight_stable_samples": 2,
        "gate_timeout_s": 0.15,
        "max_age_ms": 500,
        "min_confidence": 0.60,
        "visible_change_threshold": 0.20,
    }
    values.update(overrides)
    return PhoneBasicControlConfig(**values)


def run_control(
    source: Any,
    backend: Any,
    *,
    config: PhoneBasicControlConfig | None = None,
    change: float = 0.50,
    frame_observer: Any = None,
) -> dict[str, Any]:
    clock = FakeClock()
    return run_phone_basic_control(
        gate_source=source,
        backend=backend,
        config=config or base_config(),
        clock_s=clock,
        sleep_s=clock.sleep,
        frame_observer=frame_observer,
        change_metric=lambda _before, _after: change,
    )


def make_hud_frame() -> np.ndarray:
    frame = np.full((PHONE_HEIGHT, PHONE_WIDTH, 3), 130, dtype=np.uint8)
    frame[120:530, 2200:2630] = BRIGHT_GREEN
    frame[130:520, 2210:2620] = DARK_GREEN
    frame[25:85, 90:330] = WHITE
    frame[140:290, 130:230] = WHITE
    frame[20:70, 2260:2540] = WHITE
    return frame


def make_raw_hud_frame() -> np.ndarray:
    raw = np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8)
    raw[0:2] = 255
    raw[2:1222] = make_hud_frame()
    raw[1222:1224] = 255
    return raw


def make_result_frame() -> np.ndarray:
    frame = np.full((PHONE_HEIGHT, PHONE_WIDTH, 3), 130, dtype=np.uint8)
    frame[200:930, 420:2100] = BLUE_PANEL
    frame[60:140, 950:1800] = WHITE
    frame[560:680, 1100:1600] = (240, 240, 220)
    return frame


def make_queue_frame() -> np.ndarray:
    frame = np.empty((PHONE_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8)
    frame[...] = (170, 200, 130)
    return frame


class FakeFrameProvider:
    def __init__(
        self,
        samples: list[Any],
        *,
        raise_exc: BaseException | None = None,
    ) -> None:
        self.samples = list(samples)
        self.raise_exc = raise_exc
        self.calls: list[tuple[str, float]] = []

    def latest_frame(self, *, phase: str, timeout_s: float) -> Any:
        self.calls.append((phase, float(timeout_s)))
        if self.raise_exc is not None:
            raise self.raise_exc
        if not self.samples:
            raise RuntimeError("no more samples")
        return self.samples.pop(0)


def make_observation(
    timestamp_ms: float = 1000.0,
    confidence: float = 0.75,
    *,
    state: PhoneMatchUiState = PhoneMatchUiState.IN_MATCH_HUD,
    reason: PhoneMatchStateReason = PhoneMatchStateReason.HUD_LAYOUT_MATCHED,
) -> PhoneMatchStateObservation:
    return PhoneMatchStateObservation(
        timestamp_ms=timestamp_ms,
        state=state,
        confidence=confidence,
        reason=reason,
        evidence={"minimap_green_fraction": 0.05},
    )


def make_gate_result(
    *,
    allowed: bool = True,
    state: PhoneMatchUiState = PhoneMatchUiState.IN_MATCH_HUD,
    confidence: float = 0.75,
    reason: PhoneMatchGateReason = PhoneMatchGateReason.OK,
    timestamp_ms: float | None = 1000.0,
    frame_age_ms: float | None = 20.0,
    observation: PhoneMatchStateObservation | None = None,
) -> PhoneMatchGateResult:
    if observation is None and allowed and state is PhoneMatchUiState.IN_MATCH_HUD:
        observation = make_observation(
            timestamp_ms=float(timestamp_ms or 0.0),
            confidence=confidence,
        )
    return PhoneMatchGateResult(
        allowed=allowed,
        state=state,
        confidence=confidence,
        reason=reason,
        timestamp_ms=timestamp_ms,
        frame_age_ms=frame_age_ms,
        observation=observation,
    )


def test_config_defaults_and_validation() -> None:
    config = PhoneBasicControlConfig()
    assert config.pointer_id == 0
    assert config.start_xy == DEFAULT_START_XY == (1356, 878)
    assert config.end_xy == DEFAULT_END_XY == (1844, 878)
    assert config.hold_ms == 300
    assert config.max_attempts == 3
    assert config.safe_region == DEFAULT_SAFE_REGION == (600, 2000, 450, 890)
    assert config.max_age_ms == 500
    assert config.min_confidence == 0.60
    assert config.visible_change_threshold == 0.20
    assert round(PHONE_MOVE_START_NORM[0] * PHONE_WIDTH) == DEFAULT_START_XY[0]
    assert round(PHONE_MOVE_START_NORM[1] * PHONE_HEIGHT) == DEFAULT_START_XY[1]
    assert round(PHONE_MOVE_END_NORM[0] * PHONE_WIDTH) == DEFAULT_END_XY[0]
    assert round(PHONE_MOVE_END_NORM[1] * PHONE_HEIGHT) == DEFAULT_END_XY[1]
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.pointer_id = 1  # type: ignore[misc]
    valid_custom = PhoneBasicControlConfig(
        start_xy=(1000, 700),
        end_xy=(1500, 700),
        safe_region=(600, 2000, 450, 890),
    )
    assert valid_custom.start_xy == (1000, 700)
    bad_overrides: list[dict[str, Any]] = [
        {"pointer_id": 1},
        {"pointer_id": -1},
        {"pointer_id": True},
        {"pointer_id": "0"},
        {"max_attempts": 0},
        {"max_attempts": 4},
        {"max_attempts": True},
        {"hold_ms": 299},
        {"hold_ms": 501},
        {"hold_ms": True},
        {"gate_poll_ms": 19},
        {"gate_poll_ms": 201},
        {"post_attempt_observe_ms": 99},
        {"post_attempt_observe_ms": 2001},
        {"post_attempt_poll_ms": 19},
        {"post_attempt_poll_ms": 501},
        {"post_attempt_observe_ms": 100, "post_attempt_poll_ms": 200},
        {"preflight_timeout_ms": 99},
        {"preflight_timeout_ms": 30001},
        {"preflight_poll_ms": 19},
        {"preflight_poll_ms": 501},
        {"preflight_stable_samples": 0},
        {"preflight_stable_samples": 6},
        {"gate_timeout_s": 0.01},
        {"gate_timeout_s": 1.01},
        {"gate_timeout_s": float("nan")},
        {"gate_timeout_s": True},
        {"max_age_ms": 0},
        {"max_age_ms": 501},
        {"max_age_ms": True},
        {"min_confidence": 0.59},
        {"min_confidence": 1.01},
        {"min_confidence": float("nan")},
        {"visible_change_threshold": -0.1},
        {"visible_change_threshold": 1.1},
        {"visible_change_threshold": float("inf")},
        {"safe_region": (600, 2000, 450)},
        {"safe_region": ("600", 2000, 450, 890)},
        {"safe_region": (2100, 2600, 100, 500)},
        {"safe_region": (100, 400, 100, 300)},
        {"safe_region": (1900, 2600, 950, 1100)},
        {"safe_region": (600, 2900, 450, 890)},
        {"start_xy": (500, 700)},
        {"start_xy": (1356, 878), "end_xy": (1356, 878)},
        {"start_xy": (1000,)},
        {"end_xy": (True, 700)},
    ]
    for overrides in bad_overrides:
        with pytest.raises(PhoneBasicControlConfigError):
            PhoneBasicControlConfig(**overrides)


def test_safe_coordinates_and_change_crop_avoid_hud() -> None:
    config = PhoneBasicControlConfig()
    x0, x1, y0, y1 = config.safe_region
    for point in (config.start_xy, config.end_xy):
        assert x0 <= point[0] <= x1
        assert y0 <= point[1] <= y1
        assert not (point[0] >= 2100 and point[1] <= 620)
        assert not (point[0] <= 500 and point[1] <= 420)
        assert not (point[0] >= 1800 and point[1] >= 900)
    cx0, cx1, cy0, cy1 = PHONE_CHANGE_CROP
    assert PHONE_CHANGE_CROP_NORM == (0.20, 0.72, 0.25, 0.70)
    assert 0 <= cx0 < cx1 <= PHONE_WIDTH
    assert 0 <= cy0 < cy1 <= PHONE_HEIGHT
    assert cx0 > 500
    assert cx1 < 2100
    assert cy1 < 900
    forbidden_tap_coords = {
        (2594, 68),
        (2525, 685),
        (1325, 560),
        (1467, 905),
        (1250, 905),
        (1352, 1022),
    }
    assert config.start_xy not in forbidden_tap_coords
    assert config.end_xy not in forbidden_tap_coords


def test_basic_control_success_three_attempts_gated_pointer0_only() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    observed: list[tuple[str, PhoneHudGateCheck]] = []
    report = run_control(
        source,
        backend,
        frame_observer=lambda phase, check: observed.append((phase, check)),
    )
    assert report["status"] == "completed_max_attempts"
    assert report["completed_attempts"] == 3
    assert report["max_attempts"] == 3
    assert report["abort_code"] is None
    assert report["cleanup_error"] is None
    assert report["stop_all_calls"] == 1
    assert report["screen_width"] == PHONE_WIDTH
    assert report["screen_height"] == PHONE_HEIGHT
    assert report["raw_video_height"] == PHONE_VIDEO_HEIGHT
    assert backend.active == set()
    assert backend.stop_all_calls == 1
    assert len(report["attempts"]) == 3
    assert len(report["commands"]) == 9
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
        "up",
        "down",
        "move",
        "up",
        "down",
        "move",
        "up",
    ]
    assert all(command["ok"] is True for command in report["commands"])
    assert all(command["pointer_id"] == 0 for command in report["commands"])
    assert [
        command.get("x")
        for command in report["commands"]
        if command["method"] == "down"
    ] == [DEFAULT_START_XY[0]] * 3
    assert [
        command.get("x")
        for command in report["commands"]
        if command["method"] == "move"
    ] == [DEFAULT_END_XY[0]] * 3
    assert [
        command.get("y")
        for command in report["commands"]
        if command["method"] == "down"
    ] == [DEFAULT_START_XY[1]] * 3
    assert [
        command.get("y")
        for command in report["commands"]
        if command["method"] == "move"
    ] == [DEFAULT_END_XY[1]] * 3
    assert {call[0] for call in backend.calls} <= {
        "down",
        "move",
        "up",
        "stop_all",
    }
    expected_backend_calls = 3 * 3 + 1
    assert len(backend.calls) == expected_backend_calls
    phases = [check["phase"] for check in report["gate_checks"]]
    assert phases.count("preflight") == 2
    hold_phases = [phase for phase in phases if phase.endswith("_hold")]
    assert len(hold_phases) >= 3
    for attempt in range(1, 4):
        assert f"attempt_{attempt}_before_down" in phases
        assert f"attempt_{attempt}_before_move" in phases
        assert f"attempt_{attempt}_before_up" in phases
        assert f"attempt_{attempt}_post_release" in phases
    assert {check["state"] for check in report["gate_checks"]} == {
        "in_match_hud"
    }
    assert all(check["confidence"] >= 0.60 for check in report["gate_checks"])
    assert all(
        attempt["visible_change_before_up"] == 0.5
        for attempt in report["attempts"]
    )
    assert len(observed) == len(report["gate_checks"])
    assert all(isinstance(check, PhoneHudGateCheck) for _p, check in observed)


def test_preflight_branch_waits_two_consecutive_samples() -> None:
    source = FakeGateSource(
        preflight_sequence=[allowed_check(), allowed_check()]
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    preflight = [
        check
        for check in report["gate_checks"]
        if check["phase"] == "preflight"
    ]
    assert len(preflight) == 2
    assert all(check["allowed"] for check in preflight)
    assert report["status"] == "completed_max_attempts"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("result_or_overlay", "not_in_match_hud"),
        ("loading_or_menu", "not_in_match_hud"),
        ("unknown", "no_rule_matched"),
        ("unknown", "unknown_match_state"),
        ("unknown", "stale"),
        ("unknown", "future"),
        ("unknown", "low_confidence"),
        ("unknown", "duplicate_timestamp"),
        ("unknown", "timestamp_regression"),
        ("unknown", "clock_regression"),
        ("unknown", "unsupported_frame_geometry"),
        ("unknown", "gate_result_inconsistent"),
    ],
)
def test_every_blocked_category_aborts_before_any_touch_and_stops_all(
    state: str,
    reason: str,
) -> None:
    source = FakeGateSource(
        default=blocked_check(state=state, reason=reason)
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert report["abort_code"] == "gate_blocked"
    assert reason in report["abort_reason"]
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]
    assert backend.active == set()
    assert report["stop_all_calls"] == 1
    assert report["completed_attempts"] == 0
    assert report["blocked_gate"] is not None
    assert report["blocked_gate"]["state"] == state
    assert report["blocked_gate"]["reason"] == reason
    assert len(report["gate_checks"]) == 1


def test_preflight_second_blocked_aborts_without_input() -> None:
    source = FakeGateSource(
        preflight_sequence=[
            allowed_check(),
            blocked_check(
                state="result_or_overlay",
                reason="not_in_match_hud",
            ),
        ]
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]
    preflight = [
        check
        for check in report["gate_checks"]
        if check["phase"] == "preflight"
    ]
    assert [check["allowed"] for check in preflight] == [True, False]
    assert report["blocked_gate"]["state"] == "result_or_overlay"


def test_preflight_timeout_sends_no_input_and_calls_stop_all() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    report = run_control(
        source,
        backend,
        config=base_config(
            preflight_stable_samples=5,
            preflight_timeout_ms=100,
            preflight_poll_ms=50,
        ),
    )
    assert report["status"] == "aborted_preflight_timeout"
    assert report["abort_code"] == "preflight_timeout"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]
    assert backend.active == set()
    assert len(report["gate_checks"]) == 2
    assert all(check["allowed"] for check in report["gate_checks"])


def test_block_before_down_sends_no_input_and_calls_stop_all() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_before_down": blocked_check(
                state="result_or_overlay",
                reason="not_in_match_hud",
            )
        }
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]
    assert backend.active == set()
    assert report["blocked_gate"]["state"] == "result_or_overlay"


def test_block_before_move_releases_down_pointer_without_move_or_up() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_before_move": blocked_check(
                state="result_or_overlay",
                reason="not_in_match_hud",
                confidence=0.63,
            )
        }
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == ["down"]
    assert [call[0] for call in backend.calls] == ["down", "stop_all"]
    assert backend.active == set()
    assert report["attempts"][0]["up_ms"] is None
    assert report["completed_attempts"] == 0


def test_block_during_hold_stops_immediately_without_normal_up() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_hold": blocked_check(
                state="result_or_overlay",
                reason="not_in_match_hud",
            )
        }
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
    ]
    assert [call[0] for call in backend.calls] == ["down", "move", "stop_all"]
    assert backend.active == set()
    assert report["completed_attempts"] == 0
    assert any(
        check["phase"] == "attempt_1_hold"
        and check["allowed"] is False
        for check in report["gate_checks"]
    )


def test_block_before_up_uses_stop_all_instead_of_normal_up() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_before_up": blocked_check(
                state="unknown",
                reason="stale",
            )
        }
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
    ]
    assert [call[0] for call in backend.calls] == ["down", "move", "stop_all"]
    assert backend.active == set()
    assert report["attempts"][0]["up_ms"] is None


def test_result_overlay_during_post_release_aborts_next_attempt() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_post_release": blocked_check(
                state="result_or_overlay",
                reason="not_in_match_hud",
                confidence=0.63,
            )
        }
    )
    backend = FakeBackend()
    report = run_control(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
        "up",
    ]
    assert [call[0] for call in backend.calls] == [
        "down",
        "move",
        "up",
        "stop_all",
    ]
    assert backend.active == set()
    assert report["completed_attempts"] == 1
    assert len(report["attempts"]) == 1
    assert not any(
        phase.startswith("attempt_2_") for phase, _timeout in source.calls
    )


def test_gate_exception_is_re_raised_after_stop_all() -> None:
    source = FakeGateSource(raises={"attempt_1_before_move"})
    backend = FakeBackend()
    with pytest.raises(RuntimeError, match="gate exploded") as exc_info:
        run_control(source, backend)
    assert [call[0] for call in backend.calls] == ["down", "stop_all"]
    assert backend.active == set()
    report = exc_info.value.phone_control_report  # type: ignore[attr-defined]
    assert report["status"] == "aborted_gate_exception"
    assert report["abort_code"] == "gate_exception"
    assert [command["method"] for command in report["commands"]] == ["down"]
    assert report["attempts"][0]["up_ms"] is None


def test_backend_exception_is_re_raised_after_stop_all() -> None:
    source = FakeGateSource()
    backend = FakeBackend(raise_on={"move": 0})
    with pytest.raises(RuntimeError, match="move exploded") as exc_info:
        run_control(source, backend)
    assert [call[0] for call in backend.calls] == [
        "down",
        "move",
        "stop_all",
    ]
    assert backend.active == set()
    report = exc_info.value.phone_control_report  # type: ignore[attr-defined]
    assert report["status"] == "aborted_backend_error"
    assert report["abort_code"] == "backend_error"
    assert report["commands"][-1]["ok"] is False
    assert report["attempts"][0]["up_ms"] is None


def test_unexpected_observer_exception_is_re_raised_after_stop_all() -> None:
    source = FakeGateSource()
    backend = FakeBackend()

    def observer(_phase: str, _check: PhoneHudGateCheck) -> None:
        raise RuntimeError("observer exploded")

    with pytest.raises(RuntimeError, match="observer exploded"):
        run_control(source, backend, frame_observer=observer)
    assert backend.calls == [("stop_all",)]
    assert backend.active == set()


def test_no_visible_displacement_stops_after_one_attempt() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    report = run_control(source, backend, change=0.01)
    assert report["status"] == "stopped_no_visible_displacement"
    assert report["completed_attempts"] == 1
    assert len(report["attempts"]) == 1
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
        "up",
    ]
    assert backend.calls[-1] == ("stop_all",)
    assert backend.active == set()
    assert not any(
        phase.startswith("attempt_2_") for phase, _timeout in source.calls
    )


def test_cleanup_error_on_normal_path_raises_with_report() -> None:
    source = FakeGateSource()
    backend = FakeBackend(stop_all_raises=True)
    with pytest.raises(PhoneControlCleanupError) as exc_info:
        run_control(source, backend)
    error = exc_info.value
    assert error.cleanup_error == "RuntimeError: stop_all exploded"
    assert error.primary_error is None
    assert error.report["status"] == "aborted_cleanup_error"
    assert error.report["abort_code"] == "cleanup_error"
    assert error.report["cleanup_error"] == "RuntimeError: stop_all exploded"
    assert len(error.report["commands"]) == 9


def test_cleanup_error_preserves_gate_block_primary_report() -> None:
    source = FakeGateSource(
        default=blocked_check(
            state="result_or_overlay",
            reason="not_in_match_hud",
        )
    )
    backend = FakeBackend(stop_all_raises=True)
    with pytest.raises(PhoneControlCleanupError) as exc_info:
        run_control(source, backend)
    error = exc_info.value
    assert error.primary_error is None
    assert error.report["status"] == "aborted_cleanup_error"
    assert error.report["abort_code"] == "gate_blocked"
    assert "not_in_match_hud" in error.report["abort_reason"]
    assert error.report["blocked_gate"]["state"] == "result_or_overlay"
    assert error.report["commands"] == []
    assert error.report["cleanup_error"] == "RuntimeError: stop_all exploded"


def test_cleanup_error_with_primary_backend_exception_keeps_both() -> None:
    source = FakeGateSource()
    backend = FakeBackend(raise_on={"move": 0}, stop_all_raises=True)
    with pytest.raises(PhoneControlCleanupError) as exc_info:
        run_control(source, backend)
    error = exc_info.value
    assert isinstance(error.primary_error, RuntimeError)
    assert "move exploded" in str(error.primary_error)
    assert error.cleanup_error == "RuntimeError: stop_all exploded"
    assert error.report["status"] == "aborted_cleanup_error"
    assert error.report["abort_code"] == "backend_error"
    assert [command["method"] for command in error.report["commands"]] == [
        "down",
        "move",
    ]
    assert error.__cause__ is not None
    assert "stop_all exploded" in str(error.__cause__)
    assert backend.active == {0}


def test_check_phone_fresh_hud_result_stale_future_low_inconsistent() -> None:
    ok = check_phone_fresh_hud_result(
        make_gate_result(),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert ok.allowed is True
    assert ok.state == "in_match_hud"
    assert ok.age_at_check_ms == 20.0
    assert ok.frame_geometry is None
    stale = check_phone_fresh_hud_result(
        make_gate_result(),
        now_ms=1501.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert stale.allowed is False
    assert stale.reason == "stale"
    future = check_phone_fresh_hud_result(
        make_gate_result(),
        now_ms=999.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert future.allowed is False
    assert future.reason == "future"
    low = check_phone_fresh_hud_result(
        make_gate_result(confidence=0.50),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert low.allowed is False
    assert low.reason == "low_confidence"
    inconsistent_state = check_phone_fresh_hud_result(
        make_gate_result(
            state=PhoneMatchUiState.RESULT_OR_OVERLAY,
            reason=PhoneMatchGateReason.NOT_IN_MATCH_HUD,
            observation=None,
        ),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert inconsistent_state.allowed is False
    assert inconsistent_state.reason == "gate_result_inconsistent"
    missing_obs = PhoneMatchGateResult.model_construct(
        allowed=True,
        state=PhoneMatchUiState.IN_MATCH_HUD,
        confidence=0.75,
        reason=PhoneMatchGateReason.OK,
        timestamp_ms=1000.0,
        frame_age_ms=20.0,
        observation=None,
    )
    inconsistent_obs = check_phone_fresh_hud_result(
        missing_obs,
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert inconsistent_obs.allowed is False
    assert inconsistent_obs.reason == "invalid_gate_observation"
    mismatched_ts = check_phone_fresh_hud_result(
        make_gate_result(
            observation=make_observation(timestamp_ms=999.0),
        ),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert mismatched_ts.allowed is False
    assert mismatched_ts.reason == "gate_result_inconsistent"
    blocked_result = make_gate_result(
        allowed=False,
        state=PhoneMatchUiState.UNKNOWN,
        confidence=0.0,
        reason=PhoneMatchGateReason.NOT_IN_MATCH_HUD,
        observation=None,
    )
    diagnostic = make_observation(
        1000.0,
        0.64,
        state=PhoneMatchUiState.RESULT_OR_OVERLAY,
        reason=PhoneMatchStateReason.RESULT_PANEL_MATCHED,
    )
    blocked = check_phone_fresh_hud_result(
        blocked_result,
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
        diagnostic_observation=diagnostic,
    )
    assert blocked.allowed is False
    assert blocked.state == "result_or_overlay"
    assert blocked.confidence == 0.64
    assert blocked.reason == "not_in_match_hud"
    for bad_now in (-1.0, float("nan"), True, "1020"):
        invalid_now = check_phone_fresh_hud_result(
            make_gate_result(),
            now_ms=bad_now,
            max_age_ms=500,
            min_confidence=0.60,
        )
        assert invalid_now.allowed is False
        assert invalid_now.reason == "invalid_now_ms"
    wrong_type = check_phone_fresh_hud_result(
        {"bad": True},
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert wrong_type.allowed is False
    assert wrong_type.reason == "invalid_gate_result"
    bad_timestamp = check_phone_fresh_hud_result(
        PhoneMatchGateResult.model_construct(
            allowed=True,
            state=PhoneMatchUiState.IN_MATCH_HUD,
            confidence=0.75,
            reason=PhoneMatchGateReason.OK,
            timestamp_ms=float("nan"),
            frame_age_ms=20.0,
            observation=make_observation(),
        ),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert bad_timestamp.allowed is False
    assert bad_timestamp.reason == "invalid_gate_timestamp"
    frame_future = check_phone_fresh_hud_result(
        make_gate_result(frame_age_ms=-1.0),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert frame_future.allowed is False
    assert frame_future.reason == "future"
    frame_stale = check_phone_fresh_hud_result(
        make_gate_result(frame_age_ms=501.0),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert frame_stale.allowed is False
    assert frame_stale.reason == "stale"


def test_phone_gate_source_raw_effective_and_blocked_cases() -> None:
    raw_hud = make_raw_hud_frame()
    effective_hud = make_hud_frame()
    raw_sample = PhoneFrameSample(raw_hud, 1000.0, 1000.0)
    gate = PhoneMatchStateGate()
    source = PhoneMatchStateGateSource(
        gate,
        FakeFrameProvider([raw_sample]),
    )
    check = source.latest(phase="preflight", timeout_s=0.15)
    assert check.allowed is True
    assert check.state == "in_match_hud"
    assert check.reason == "ok"
    assert check.confidence >= 0.60
    assert check.frame_geometry == "raw_2712x1224"
    assert check.frame_bgr is raw_hud
    assert "minimap_green_fraction" in check.evidence
    gate_effective = PhoneMatchStateGate()
    source_effective = PhoneMatchStateGateSource(
        gate_effective,
        FakeFrameProvider(
            [PhoneFrameSample(effective_hud, 1100.0, 1110.0)]
        ),
    )
    effective_check = source_effective.latest(phase="preflight", timeout_s=0.1)
    assert effective_check.allowed is True
    assert effective_check.frame_geometry == "effective_2712x1220"
    assert effective_check.frame_age_ms == 10.0

    blocked_frames = [
        (make_result_frame(), "not_in_match_hud"),
        (make_queue_frame(), "not_in_match_hud"),
        (np.full((PHONE_HEIGHT, PHONE_WIDTH, 3), 130, dtype=np.uint8), "unknown_match_state"),
        (np.zeros((1080, 1920, 3), dtype=np.uint8), "unsupported_frame_geometry"),
    ]
    for frame, expected_reason in blocked_frames:
        fresh_gate = PhoneMatchStateGate()
        blocked_source = PhoneMatchStateGateSource(
            fresh_gate,
            FakeFrameProvider([PhoneFrameSample(frame, 1000.0, 1000.0)]),
        )
        blocked = blocked_source.latest(phase="preflight", timeout_s=0.1)
        assert blocked.allowed is False
        assert blocked.reason == expected_reason
        assert blocked.frame_geometry in {
            "raw_2712x1224",
            "effective_2712x1220",
            "invalid_or_unsupported",
        }

    stale_source = PhoneMatchStateGateSource(
        PhoneMatchStateGate(),
        FakeFrameProvider([PhoneFrameSample(raw_hud, 1000.0, 1600.0)]),
    )
    assert stale_source.latest(phase="p", timeout_s=0.1).reason == "stale"
    future_source = PhoneMatchStateGateSource(
        PhoneMatchStateGate(),
        FakeFrameProvider([PhoneFrameSample(raw_hud, 1000.0, 999.0)]),
    )
    assert future_source.latest(phase="p", timeout_s=0.1).reason == "future"
    duplicate_source = PhoneMatchStateGateSource(
        PhoneMatchStateGate(),
        FakeFrameProvider(
            [
                PhoneFrameSample(raw_hud, 1000.0, 1000.0),
                PhoneFrameSample(raw_hud, 1000.0, 1010.0),
            ]
        ),
    )
    assert duplicate_source.latest(phase="p", timeout_s=0.1).allowed is True
    duplicate = duplicate_source.latest(phase="p", timeout_s=0.1)
    assert duplicate.allowed is False
    assert duplicate.reason == "duplicate_timestamp"
    regression_source = PhoneMatchStateGateSource(
        PhoneMatchStateGate(),
        FakeFrameProvider(
            [
                PhoneFrameSample(raw_hud, 1000.0, 1000.0),
                PhoneFrameSample(raw_hud, 900.0, 1010.0),
            ]
        ),
    )
    assert regression_source.latest(phase="p", timeout_s=0.1).allowed is True
    regression = regression_source.latest(phase="p", timeout_s=0.1)
    assert regression.allowed is False
    assert regression.reason == "timestamp_regression"
    clock_source = PhoneMatchStateGateSource(
        PhoneMatchStateGate(),
        FakeFrameProvider(
            [
                PhoneFrameSample(raw_hud, 1000.0, 1000.0),
                PhoneFrameSample(raw_hud, 1100.0, 900.0),
            ]
        ),
    )
    assert clock_source.latest(phase="p", timeout_s=0.1).allowed is True
    clock_regression = clock_source.latest(phase="p", timeout_s=0.1)
    assert clock_regression.allowed is False
    assert clock_regression.reason == "clock_regression"
    low_gate = PhoneMatchStateGate(
        config=PhoneMatchStateConfig(min_confidence=1.0)
    )
    low_source = PhoneMatchStateGateSource(
        low_gate,
        FakeFrameProvider([PhoneFrameSample(raw_hud, 1000.0, 1000.0)]),
    )
    low = low_source.latest(phase="p", timeout_s=0.1)
    assert low.allowed is False
    assert low.reason == "low_confidence"


def test_phone_gate_source_invalid_samples_and_provider_exception() -> None:
    gate = PhoneMatchStateGate()
    invalid_source = PhoneMatchStateGateSource(
        gate,
        FakeFrameProvider([{"not": "a sample"}]),
    )
    invalid = invalid_source.latest(phase="p", timeout_s=0.1)
    assert invalid.allowed is False
    assert invalid.reason == "invalid_frame_sample"
    raising_source = PhoneMatchStateGateSource(
        PhoneMatchStateGate(),
        FakeFrameProvider([], raise_exc=RuntimeError("provider exploded")),
    )
    with pytest.raises(RuntimeError, match="provider exploded"):
        raising_source.latest(phase="p", timeout_s=0.1)
    with pytest.raises(TypeError):
        PhoneMatchStateGateSource({"bad": True}, FakeFrameProvider([]))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        PhoneMatchStateGateSource(PhoneMatchStateGate(), object())


class AutoHudProvider:
    def __init__(
        self,
        *,
        raw_frame: np.ndarray,
        switch_to_result_after: int | None = None,
        result_frame: np.ndarray | None = None,
    ) -> None:
        self.raw_frame = raw_frame
        self.switch_to_result_after = switch_to_result_after
        self.result_frame = result_frame
        self.calls = 0

    def latest_frame(self, *, phase: str, timeout_s: float) -> PhoneFrameSample:
        self.calls += 1
        timestamp_ms = 1000.0 + self.calls * 20.0
        if (
            self.switch_to_result_after is not None
            and self.calls > self.switch_to_result_after
            and self.result_frame is not None
        ):
            return PhoneFrameSample(
                self.result_frame,
                timestamp_ms,
                timestamp_ms,
            )
        return PhoneFrameSample(self.raw_frame, timestamp_ms, timestamp_ms)


def test_runner_with_real_phone_gate_source_end_to_end() -> None:
    raw_hud = make_raw_hud_frame()
    provider = AutoHudProvider(raw_frame=raw_hud)
    gate = PhoneMatchStateGate()
    source = PhoneMatchStateGateSource(gate, provider)
    clock = FakeClock()
    backend = FakeBackend()
    report = run_phone_basic_control(
        gate_source=source,
        backend=backend,
        config=base_config(
            max_attempts=1,
            preflight_stable_samples=1,
            gate_poll_ms=200,
            post_attempt_observe_ms=100,
            post_attempt_poll_ms=50,
        ),
        clock_s=clock,
        sleep_s=clock.sleep,
        change_metric=phone_playfield_change_ratio,
    )
    assert report["status"] == "stopped_no_visible_displacement"
    assert report["completed_attempts"] == 1
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
        "up",
    ]
    assert report["commands"][0]["x"] == DEFAULT_START_XY[0]
    assert report["commands"][0]["y"] == DEFAULT_START_XY[1]
    assert report["commands"][1]["x"] == DEFAULT_END_XY[0]
    assert report["commands"][1]["y"] == DEFAULT_END_XY[1]
    assert all(check["allowed"] for check in report["gate_checks"])
    assert {check["state"] for check in report["gate_checks"]} == {
        "in_match_hud"
    }
    assert all(
        check["frame_geometry"] == "raw_2712x1224"
        for check in report["gate_checks"]
    )
    assert backend.active == set()
    assert backend.calls[-1] == ("stop_all",)
    assert "frame_bgr" not in json.dumps(report, ensure_ascii=False)


def test_runner_with_real_gate_aborts_mid_hold_on_result_frame() -> None:
    raw_hud = make_raw_hud_frame()
    result_raw = make_result_frame()
    provider = AutoHudProvider(
        raw_frame=raw_hud,
        switch_to_result_after=3,
        result_frame=result_raw,
    )
    gate = PhoneMatchStateGate()
    source = PhoneMatchStateGateSource(gate, provider)
    clock = FakeClock()
    backend = FakeBackend()
    report = run_phone_basic_control(
        gate_source=source,
        backend=backend,
        config=base_config(
            max_attempts=1,
            preflight_stable_samples=1,
            gate_poll_ms=200,
            post_attempt_observe_ms=100,
            post_attempt_poll_ms=50,
        ),
        clock_s=clock,
        sleep_s=clock.sleep,
        change_metric=phone_playfield_change_ratio,
    )
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
    ]
    assert [call[0] for call in backend.calls] == [
        "down",
        "move",
        "stop_all",
    ]
    assert backend.active == set()
    assert report["blocked_gate"]["reason"] == "not_in_match_hud"


def test_scrcpy_phone_touch_backend_is_pointer0_only_and_idempotent() -> None:
    class FakeController:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []
            self.active: set[int] = set()
            self.fail_release_once = False

        def down(self, pointer_id: int, x: int, y: int) -> None:
            self.calls.append(("down", pointer_id, x, y))
            self.active.add(pointer_id)

        def move(self, pointer_id: int, x: int, y: int) -> None:
            self.calls.append(("move", pointer_id, x, y))

        def up(self, pointer_id: int) -> None:
            self.calls.append(("up", pointer_id))
            self.active.discard(pointer_id)

        def release_all(self) -> list[int]:
            self.calls.append(("release_all",))
            if self.fail_release_once:
                self.fail_release_once = False
                raise RuntimeError("release failed")
            released = sorted(self.active)
            self.active.clear()
            return released

    controller = FakeController()
    backend = ScrcpyPhoneTouchBackend(controller)
    assert set(PhoneTouchBackend.__dict__) >= {
        "down",
        "move",
        "up",
        "stop_all",
    }
    backend.down(0, 1356, 878)
    backend.move(0, 1844, 878)
    backend.up(0)
    backend.stop_all()
    assert controller.calls == [
        ("down", 0, 1356, 878),
        ("move", 0, 1844, 878),
        ("up", 0),
        ("release_all",),
    ]
    assert backend.stop_all_calls == 1
    assert backend.released_pointer_ids == []
    assert backend.active_pointer_ids == set()
    backend.stop_all()
    assert backend.stop_all_calls == 1
    assert controller.calls.count(("release_all",)) == 1
    for bad_pointer in (1, -1, True, "0"):
        with pytest.raises(ValueError):
            backend.down(bad_pointer, 1, 1)  # type: ignore[arg-type]
    backend.down(0, 10, 20)
    controller.fail_release_once = True
    with pytest.raises(RuntimeError, match="release failed"):
        backend.stop_all()
    assert backend.cleanup_errors == ["RuntimeError: release failed"]
    assert backend.active_pointer_ids == {0}
    assert controller.active == {0}
    backend.stop_all()
    assert backend.active_pointer_ids == set()
    assert controller.active == set()
    assert backend.released_pointer_ids == [0]
    assert backend.stop_all_calls == 3
    with pytest.raises(TypeError):
        ScrcpyPhoneTouchBackend(object())


def test_phone_playfield_change_ratio_crops_padding_and_fails_closed() -> None:
    effective = np.zeros((PHONE_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8)
    same = effective.copy()
    assert phone_playfield_change_ratio(effective, same) == 0.0
    changed = effective.copy()
    x0, x1, y0, y1 = PHONE_CHANGE_CROP
    changed[y0:y1, x0:x1] = 120
    ratio = phone_playfield_change_ratio(effective, changed)
    assert ratio > 0.20
    raw_same_padding_diff = np.zeros(
        (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8
    )
    raw_same_padding_diff[0:2] = 255
    raw_same_padding_diff[1222:1224] = 255
    raw_same_padding_diff[2:1222] = effective
    assert phone_playfield_change_ratio(effective, raw_same_padding_diff) == 0.0
    changed_raw = raw_same_padding_diff.copy()
    changed_raw[2:1222][y0:y1, x0:x1] = 120
    raw_ratio = phone_playfield_change_ratio(effective, changed_raw)
    assert raw_ratio == pytest.approx(ratio)
    assert phone_playfield_change_ratio(None, changed) == 0.0
    assert phone_playfield_change_ratio(effective, changed[:100]) == 0.0
    assert (
        phone_playfield_change_ratio(
            effective.astype(np.float32), changed
        )
        == 0.0
    )


def test_phone_control_module_has_no_device_network_or_action_imports() -> None:
    tree = ast.parse(CONTROL_MODULE.read_text(encoding="utf-8"))
    forbidden_prefixes = (
        "qiuqiu.device.adb",
        "qiuqiu.device.scrcpy",
        "qiuqiu.device.contracts",
        "qiuqiu.control",
        "qiuqiu.voice",
        "qiuqiu.llm",
        "qiuqiu.world",
        "socket",
        "subprocess",
        "requests",
        "httpx",
        "urllib",
        "http",
        "adb",
        "scrcpy",
        "openai",
        "anthropic",
        "av",
        "cv2",
        "os",
    )
    forbidden_calls = {
        "split",
        "spit",
        "feed",
        "attack",
        "click",
        "tap",
        "key",
        "popen",
        "Popen",
        "urlopen",
        "eval",
        "exec",
        "os.system",
    }
    imported: set[str] = set()
    calls: set[str] = set()
    function_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                calls.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name):
                    calls.add(f"{node.func.value.id}.{node.func.attr}")
                else:
                    calls.add(node.func.attr)
        elif isinstance(node, ast.FunctionDef):
            function_names.add(node.name)
    for module_name in imported:
        assert not module_name.startswith(forbidden_prefixes), (
            f"imports forbidden module {module_name}"
        )
    assert not (calls & forbidden_calls)
    assert not (function_names & forbidden_calls)
    assert {
        "down",
        "move",
        "up",
        "stop_all",
    } <= set(PhoneTouchBackend.__dict__)
    assert not (
        set(PhoneTouchBackend.__dict__) & {"split", "spit", "feed", "attack"}
    )


def test_phone_control_runs_with_network_and_subprocess_blocked() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    original_socket = socket.socket
    original_popen = subprocess.Popen
    original_run = subprocess.run
    original_sleep = time.sleep

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network/subprocess/sleep must not be used")

    try:
        socket.socket = forbidden  # type: ignore[misc, assignment]
        subprocess.Popen = forbidden  # type: ignore[misc, assignment]
        subprocess.run = forbidden  # type: ignore[misc, assignment]
        time.sleep = forbidden  # type: ignore[misc, assignment]
        report = run_control(source, backend, change=0.01)
        assert report["status"] == "stopped_no_visible_displacement"
    finally:
        socket.socket = original_socket  # type: ignore[misc]
        subprocess.Popen = original_popen  # type: ignore[misc]
        subprocess.run = original_run  # type: ignore[misc]
        time.sleep = original_sleep  # type: ignore[misc]


def test_runner_report_is_sanitized_and_serializable() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    report = run_control(source, backend)
    dumped = json.dumps(report, ensure_ascii=False, allow_nan=False)
    assert "frame_bgr" not in dumped
    assert "raw_image" not in dumped
    assert "D:\\" not in dumped
    assert "C:\\" not in dumped
    assert {command["method"] for command in report["commands"]} <= {
        "down",
        "move",
        "up",
    }
    assert all(command["pointer_id"] == 0 for command in report["commands"])
    assert report["blocked_gate"] is None
    assert report["cleanup_error"] is None
    assert report["error_count"] == 0
    assert set(report["config"]) >= {
        "pointer_id",
        "start_xy",
        "end_xy",
        "hold_ms",
        "max_attempts",
        "visible_change_threshold",
        "safe_region",
    }
