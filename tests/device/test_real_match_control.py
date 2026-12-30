from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from qiuqiu.device.real_match_control import (
    BasicControlConfig,
    BasicControlConfigError,
    HudGateCheck,
    ScrcpyBasicTouchBackend,
    check_fresh_hud_result,
    playfield_change_ratio,
    run_basic_control,
)
from qiuqiu.vision.match_state import (
    MatchGateReason,
    MatchStateGateResult,
    MatchStateObservation,
    MatchStateReason,
    MatchUiState,
)


class FakeClock:
    def __init__(self, now_s: float = 100.0) -> None:
        self.now_s = now_s
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now_s

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(float(seconds))
        self.now_s += max(0.0, float(seconds))


def allowed_check(**overrides: Any) -> HudGateCheck:
    values: dict[str, Any] = {
        "allowed": True,
        "state": MatchUiState.IN_MATCH_HUD.value,
        "confidence": 0.68,
        "reason": "ok",
        "timestamp_ms": 1000.0,
        "frame_age_ms": 20.0,
        "checked_at_ms": 1020.0,
        "age_at_check_ms": 20.0,
        "m3j_reason": "unknown_state",
        "evidence": {"minimap_border_green_fraction": 0.37},
        "frame_bgr": object(),
    }
    values.update(overrides)
    return HudGateCheck(**values)


def blocked_check(
    *,
    state: str = "unknown",
    reason: str = "not_in_match_hud",
    **overrides: Any,
) -> HudGateCheck:
    values: dict[str, Any] = {
        "allowed": False,
        "state": state,
        "confidence": 0.0,
        "reason": reason,
        "timestamp_ms": 1000.0,
        "frame_age_ms": 20.0,
        "checked_at_ms": 1020.0,
        "age_at_check_ms": 20.0,
        "m3j_reason": "unknown_state",
        "evidence": {},
        "frame_bgr": object(),
    }
    values.update(overrides)
    return HudGateCheck(**values)


class FakeGateSource:
    def __init__(
        self,
        *,
        blocks: dict[str, HudGateCheck] | None = None,
        raises: set[str] | None = None,
        preflight_sequence: list[HudGateCheck] | None = None,
        default: HudGateCheck | None = None,
    ) -> None:
        self.blocks = dict(blocks or {})
        self.raises = set(raises or set())
        self.preflight_sequence = list(preflight_sequence or [])
        self.default = default or allowed_check()
        self.calls: list[tuple[str, float]] = []

    def latest(self, *, phase: str, timeout_s: float) -> HudGateCheck:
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


def base_config(**overrides: Any) -> BasicControlConfig:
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
        "visible_change_threshold": 0.05,
    }
    values.update(overrides)
    return BasicControlConfig(**values)


def run(
    source: FakeGateSource,
    backend: FakeBackend,
    *,
    config: BasicControlConfig | None = None,
    change: float = 0.20,
    frame_observer: Any = None,
) -> dict[str, Any]:
    clock = FakeClock()
    return run_basic_control(
        gate_source=source,
        backend=backend,
        config=config or base_config(),
        clock_s=clock,
        sleep_s=clock.sleep,
        frame_observer=frame_observer,
        change_metric=lambda _before, _after: change,
    )


def test_basic_control_success_three_attempts_gated_and_no_buttons() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "completed_max_attempts"
    assert report["completed_attempts"] == 3
    assert report["max_attempts"] == 3
    assert report["abort_code"] is None
    assert report["cleanup_error"] is None
    assert report["stop_all_calls"] == 1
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
    assert [command.get("x") for command in report["commands"] if command["method"] == "down"] == [
        960,
        960,
        960,
    ]
    assert [command.get("x") for command in report["commands"] if command["method"] == "move"] == [
        1200,
        1200,
        1200,
    ]
    assert {call[0] for call in backend.calls} <= {"down", "move", "up", "stop_all"}
    phases = [check["phase"] for check in report["gate_checks"]]
    for attempt in range(1, 4):
        assert f"attempt_{attempt}_before_down" in phases
        assert f"attempt_{attempt}_before_move" in phases
        assert f"attempt_{attempt}_before_up" in phases
    assert {check["state"] for check in report["gate_checks"]} == {"in_match_hud"}
    assert all(check["confidence"] >= 0.60 for check in report["gate_checks"])
    assert all(
        attempt["visible_change_before_up"] == 0.2 for attempt in report["attempts"]
    )


def test_preflight_waits_for_two_consecutive_fresh_hud_samples() -> None:
    source = FakeGateSource(
        preflight_sequence=[
            blocked_check(state="loading_or_menu", reason="not_in_match_hud"),
            allowed_check(),
            blocked_check(state="unknown", reason="stale", frame_age_ms=600.0, age_at_check_ms=600.0),
            allowed_check(),
            allowed_check(),
        ]
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "completed_max_attempts"
    preflight_checks = [
        check for check in report["gate_checks"] if check["phase"] == "preflight"
    ]
    assert len(preflight_checks) == 5
    assert [check["allowed"] for check in preflight_checks] == [
        False,
        True,
        False,
        True,
        True,
    ]
    assert report["commands"][0]["method"] == "down"


def test_block_before_down_sends_no_input_and_calls_stop_all() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_before_down": blocked_check(
                state="unknown", reason="not_in_match_hud"
            )
        }
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert report["abort_code"] == "gate_blocked"
    assert "not_in_match_hud" in report["abort_reason"]
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]
    assert backend.active == set()
    assert report["blocked_gate"]["state"] == "unknown"


def test_block_before_move_releases_down_pointer_without_move_or_up() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_before_move": blocked_check(
                state="result_or_overlay", reason="not_in_match_hud", confidence=0.63
            )
        }
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert report["blocked_gate"]["state"] == "result_or_overlay"
    assert [command["method"] for command in report["commands"]] == ["down"]
    assert [call[0] for call in backend.calls] == ["down", "stop_all"]
    assert backend.active == set()
    assert report["attempts"][0]["up_ms"] is None


def test_block_during_hold_stops_immediately_without_normal_up() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_hold": blocked_check(
                state="result_or_overlay", reason="not_in_match_hud"
            )
        }
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == ["down", "move"]
    assert [call[0] for call in backend.calls] == ["down", "move", "stop_all"]
    assert backend.active == set()
    assert report["completed_attempts"] == 0


def test_block_before_up_uses_stop_all_instead_of_normal_up() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_before_up": blocked_check(
                state="result_or_overlay", reason="not_in_match_hud"
            )
        }
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert [command["method"] for command in report["commands"]] == ["down", "move"]
    assert [call[0] for call in backend.calls] == ["down", "move", "stop_all"]
    assert backend.active == set()
    assert report["completed_attempts"] == 0
    assert report["attempts"][0]["up_ms"] is None


def test_result_overlay_during_post_release_aborts_next_attempt() -> None:
    source = FakeGateSource(
        blocks={
            "attempt_1_post_release": blocked_check(
                state="result_or_overlay", reason="not_in_match_hud", confidence=0.63
            )
        }
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_gate_blocked"
    assert report["blocked_gate"]["state"] == "result_or_overlay"
    assert [command["method"] for command in report["commands"]] == [
        "down",
        "move",
        "up",
    ]
    assert [call[0] for call in backend.calls] == ["down", "move", "up", "stop_all"]
    assert backend.active == set()
    assert report["completed_attempts"] == 1
    assert len(report["attempts"]) == 1
    assert not any(
        phase.startswith("attempt_2_")
        for phase, _timeout in source.calls
    )


def test_preflight_timeout_sends_no_input_and_stops_all() -> None:
    blocked = blocked_check(state="loading_or_menu", reason="not_in_match_hud")
    source = FakeGateSource(default=blocked)
    backend = FakeBackend()
    report = run(
        source,
        backend,
        config=base_config(
            preflight_timeout_ms=200,
            preflight_poll_ms=50,
        ),
    )
    assert report["status"] == "aborted_preflight_timeout"
    assert report["abort_code"] == "preflight_timeout"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]
    assert backend.active == set()
    assert report["gate_checks"]
    assert all(check["allowed"] is False for check in report["gate_checks"])


def test_preflight_result_or_read_error_aborts_without_waiting() -> None:
    source = FakeGateSource(
        default=blocked_check(state="result_or_overlay", reason="not_in_match_hud")
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_preflight_blocked"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]

    source = FakeGateSource(
        default=blocked_check(state="unknown", reason="read_error:eof")
    )
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_preflight_blocked"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]


def test_gate_exception_after_down_stops_all_and_aborts() -> None:
    source = FakeGateSource(raises={"attempt_1_before_move"})
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_gate_exception"
    assert report["abort_code"] == "gate_exception"
    assert [command["method"] for command in report["commands"]] == ["down"]
    assert [call[0] for call in backend.calls] == ["down", "stop_all"]
    assert backend.active == set()
    assert report["attempts"][0]["up_ms"] is None


def test_backend_exception_stops_all_and_aborts() -> None:
    source = FakeGateSource()
    backend = FakeBackend(raise_on={"move": 0})
    report = run(source, backend)
    assert report["status"] == "aborted_backend_error"
    assert report["abort_code"] == "backend_error"
    assert [command["method"] for command in report["commands"]] == ["down", "move"]
    assert report["commands"][-1]["ok"] is False
    assert [call[0] for call in backend.calls] == ["down", "move", "stop_all"]
    assert backend.active == set()
    assert report["attempts"][0]["up_ms"] is None


def test_no_visible_displacement_stops_after_one_completed_attempt() -> None:
    source = FakeGateSource()
    backend = FakeBackend()
    report = run(source, backend, change=0.01)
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
    assert not any(phase.startswith("attempt_2_") for phase, _timeout in source.calls)


def test_cleanup_error_is_reported() -> None:
    source = FakeGateSource()
    backend = FakeBackend(stop_all_raises=True)
    report = run(source, backend)
    assert report["status"] == "aborted_cleanup_error"
    assert report["cleanup_error"] == "RuntimeError: stop_all exploded"
    assert report["abort_code"] == "cleanup_error"


def test_runner_rejects_allowed_flag_that_is_stale_or_low_confidence() -> None:
    stale = allowed_check(frame_age_ms=600.0, age_at_check_ms=600.0)
    source = FakeGateSource(default=stale)
    backend = FakeBackend()
    report = run(
        source,
        backend,
        config=base_config(preflight_timeout_ms=200, preflight_poll_ms=50),
    )
    assert report["status"] == "aborted_preflight_timeout"
    assert report["commands"] == []
    assert backend.calls == [("stop_all",)]

    low = allowed_check(confidence=0.59)
    source = FakeGateSource(default=low)
    backend = FakeBackend()
    report = run(source, backend)
    assert report["status"] == "aborted_preflight_timeout"
    assert report["commands"] == []


def test_check_fresh_hud_result_stale_future_low_and_inconsistent() -> None:
    def gate_result(**overrides: Any) -> MatchStateGateResult:
        values: dict[str, Any] = {
            "allowed": True,
            "state": MatchUiState.IN_MATCH_HUD,
            "confidence": 0.70,
            "reason": MatchGateReason.OK,
            "timestamp_ms": 1000.0,
            "frame_age_ms": 20.0,
            "observation": None,
        }
        values.update(overrides)
        return MatchStateGateResult(**values)

    ok = check_fresh_hud_result(
        gate_result(),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert ok.allowed is True
    assert ok.state == "in_match_hud"
    assert ok.age_at_check_ms == 20.0

    stale = check_fresh_hud_result(
        gate_result(),
        now_ms=1501.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert stale.allowed is False
    assert stale.reason == "stale"

    future = check_fresh_hud_result(
        gate_result(),
        now_ms=999.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert future.allowed is False
    assert future.reason == "future"

    low = check_fresh_hud_result(
        gate_result(confidence=0.50),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert low.allowed is False
    assert low.reason == "low_confidence"

    inconsistent = check_fresh_hud_result(
        gate_result(state=MatchUiState.RESULT_OR_OVERLAY),
        now_ms=1020.0,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert inconsistent.allowed is False
    assert inconsistent.reason == "gate_result_inconsistent"

    blocked_result = MatchStateGateResult(
        allowed=False,
        state=MatchUiState.UNKNOWN,
        confidence=0.0,
        reason=MatchGateReason.NOT_IN_MATCH_HUD,
        timestamp_ms=1000.0,
        frame_age_ms=20.0,
        observation=None,
    )
    diagnostic = MatchStateObservation(
        timestamp_ms=1000.0,
        state=MatchUiState.RESULT_OR_OVERLAY,
        confidence=0.64,
        reason=MatchStateReason.RESULT_PANEL_MATCHED,
        evidence={"top_white_fraction": 0.16},
    )
    blocked = check_fresh_hud_result(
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


def test_playfield_change_ratio_detects_changed_playfield() -> None:
    before = np.zeros((1080, 1920, 3), dtype=np.uint8)
    same = before.copy()
    changed = before.copy()
    changed[300:800, 400:1200] = 120
    assert playfield_change_ratio(before, same) == 0.0
    assert playfield_change_ratio(before, changed) > 0.05
    assert playfield_change_ratio(None, changed) == 0.0
    assert playfield_change_ratio(before, changed[:100]) == 0.0


def test_scrcpy_backend_delegates_only_touch_methods_and_releases() -> None:
    class FakeController:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []
            self.active: set[int] = set()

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
            released = sorted(self.active)
            self.active.clear()
            return released

    controller = FakeController()
    backend = ScrcpyBasicTouchBackend(controller)
    backend.down(0, 960, 777)
    backend.move(0, 1200, 777)
    backend.up(0)
    backend.stop_all()
    assert controller.calls == [
        ("down", 0, 960, 777),
        ("move", 0, 1200, 777),
        ("up", 0),
        ("release_all",),
    ]
    assert backend.stop_all_calls == 1
    assert backend.commands[0]["method"] == "down"
    assert backend.commands[-1]["method"] == "up"
    assert controller.active == set()


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_attempts": 0},
        {"max_attempts": 4},
        {"hold_ms": 299},
        {"hold_ms": 501},
        {"pointer_id": -1},
        {"start_xy": (1700, 970)},
        {"end_xy": (1700, 970)},
        {"start_xy": (960, 777), "end_xy": (960, 777)},
        {"min_confidence": 0.59},
        {"max_age_ms": 501},
    ],
)
def test_config_rejects_unsafe_or_out_of_bound_values(overrides: dict[str, Any]) -> None:
    with pytest.raises(BasicControlConfigError):
        base_config(**overrides)
