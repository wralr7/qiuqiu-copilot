from __future__ import annotations

import numpy as np

from qiuqiu.device.training_verification import TrainingRoundVerifier
from qiuqiu.device.training_visual import TrainingVisualOutcome
from tests.device.visual_fixtures import (
    completion_frame,
    no_result_frame,
    ready_frame,
    success_frame,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


def _scripted(
    frames: list[np.ndarray],
    *,
    capture_cost_s: float = 0.02,
):
    clock = FakeClock()
    iterator = iter(frames)
    calls = {"count": 0}

    def capture() -> np.ndarray:
        clock.advance(capture_cost_s)
        calls["count"] += 1
        return next(iterator)

    def sleep(delay_s: float) -> None:
        clock.advance(delay_s)

    verifier = TrainingRoundVerifier(
        capture,
        clock=clock,
        sleep=sleep,
        poll_interval_s=0.1,
        timeout_s=2.0,
        ready_persist_s=0.3,
    )
    return verifier, clock, calls


def test_round_one_requires_persisted_toast_then_persisted_ready_ui() -> None:
    frames = [
        success_frame(),
        success_frame(),
        ready_frame(),
        no_result_frame(),
        ready_frame(),
        ready_frame(),
        ready_frame(),
        ready_frame(),
    ]
    verifier, _clock, calls = _scripted(frames)
    result = verifier.verify_round(1)
    assert result.confirmed is True
    assert result.accepted_outcome is TrainingVisualOutcome.SUCCESS_TOAST
    assert result.success_seen_at_s is not None
    assert result.ready_seen_since_s is not None
    assert result.frames == calls["count"]
    assert result.frames >= 6
    assert "success toast persisted" in result.reason


def test_transient_success_ready_blip_is_not_enough() -> None:
    frames = [
        success_frame(),
        success_frame(),
        ready_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
        no_result_frame(),
    ]
    verifier, _clock, _calls = _scripted(frames)
    result = verifier.verify_round(1)
    assert result.confirmed is False
    assert result.success_seen_at_s is not None
    assert result.last_result is not None
    assert result.last_result.outcome is TrainingVisualOutcome.NO_RESULT
    assert "did not persist" in result.reason


def test_round_three_requires_two_consecutive_completion_pages() -> None:
    frames = [
        success_frame(),
        success_frame(),
        completion_frame(),
        completion_frame(),
    ]
    verifier, _clock, _calls = _scripted(frames)
    result = verifier.verify_round(3)
    assert result.confirmed is True
    assert result.accepted_outcome is TrainingVisualOutcome.COMPLETION
    assert result.completion_seen_at_s is not None
    assert result.frames == 4


def test_round_three_does_not_accept_success_toast_alone() -> None:
    frames = [success_frame()] * 20
    verifier, _clock, _calls = _scripted(frames)
    result = verifier.verify_round(3)
    assert result.confirmed is False
    assert result.accepted_outcome is None
    assert result.last_result is not None
    assert result.last_result.outcome is TrainingVisualOutcome.SUCCESS_TOAST
    assert "completion page was not confirmed" in result.reason


def test_round_times_out_without_success() -> None:
    frames = [no_result_frame()] * 20
    verifier, _clock, _calls = _scripted(frames)
    result = verifier.verify_round(1)
    assert result.confirmed is False
    assert result.success_seen_at_s is None
    assert "success toast was not confirmed" in result.reason


def test_invalid_frame_aborts_immediately() -> None:
    frames = [np.zeros((10, 10, 3), dtype=np.uint8)] + [success_frame()] * 5
    verifier, _clock, _calls = _scripted(frames)
    result = verifier.verify_round(1)
    assert result.confirmed is False
    assert result.frames == 1
    assert "invalid frame" in result.reason


def test_capture_error_fails_closed() -> None:
    clock = FakeClock()

    def capture() -> np.ndarray:
        clock.advance(0.02)
        raise RuntimeError("adb screencap failed")

    verifier = TrainingRoundVerifier(
        capture,
        clock=clock,
        sleep=clock.advance,
        timeout_s=1.0,
    )
    result = verifier.verify_round(1)
    assert result.confirmed is False
    assert result.frames == 0
    assert "frame capture failed" in result.reason
