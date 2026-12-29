from __future__ import annotations

import struct

import numpy as np
import pytest

from qiuqiu.device.training_visual import (
    EXPECTED_FRAME_HEIGHT,
    EXPECTED_FRAME_WIDTH,
    TrainingVisualError,
    TrainingVisualOutcome,
    accepted_for_round,
    classify_training_frame,
    parse_screencap_raw,
)
from tests.device.visual_fixtures import (
    GOLD,
    completion_frame,
    no_result_frame,
    ready_frame,
    success_frame,
    uncertain_frame,
)


def test_success_toast_positive_frame_is_confident() -> None:
    result = classify_training_frame(success_frame())
    assert result.outcome is TrainingVisualOutcome.SUCCESS_TOAST
    assert result.confidence == "high"
    assert result.confident
    assert result.metrics["gold_pixels"] >= 1500
    assert 250 <= result.metrics["gold_bbox_width"] <= 700
    assert "signed success-toast geometry" in result.reasons[0]


def test_completion_page_positive_frame_is_confident() -> None:
    result = classify_training_frame(completion_frame())
    assert result.outcome is TrainingVisualOutcome.COMPLETION
    assert result.confidence == "high"
    assert result.metrics["green_badge_pixels"] >= 15000
    assert result.metrics["green_button_pixels"] >= 15000
    assert "completion" in result.reasons[0]


def test_ready_negative_frame_is_not_success() -> None:
    result = classify_training_frame(ready_frame())
    assert result.outcome is TrainingVisualOutcome.TRAINING_READY
    assert result.metrics["gold_pixels"] == 0
    assert result.metrics["bright_text_pixels"] >= 1000
    assert not accepted_for_round(result, 1)
    assert not accepted_for_round(result, 3)


def test_no_result_and_uncertain_negative_frames_are_not_accepted() -> None:
    no_result = classify_training_frame(no_result_frame())
    uncertain = classify_training_frame(uncertain_frame())
    assert no_result.outcome is TrainingVisualOutcome.NO_RESULT
    assert uncertain.outcome is TrainingVisualOutcome.UNCERTAIN
    assert uncertain.confidence == "none"
    assert uncertain.reasons
    for outcome in (no_result, uncertain):
        assert not accepted_for_round(outcome, 1)
        assert not accepted_for_round(outcome, 2)
        assert not accepted_for_round(outcome, 3)


def test_wide_gold_without_completion_badge_is_uncertain_not_toast() -> None:
    frame = success_frame()
    frame[150:260, 420:1320] = GOLD
    result = classify_training_frame(frame)
    assert result.outcome is TrainingVisualOutcome.UNCERTAIN
    assert result.metrics["gold_bbox_width"] > 700
    assert not accepted_for_round(result, 1)


def test_completion_requires_badge_and_button() -> None:
    frame = completion_frame()
    frame[910:1010, 800:1120] = (10, 12, 28)
    result = classify_training_frame(frame)
    assert result.outcome is TrainingVisualOutcome.UNCERTAIN
    assert result.metrics["green_button_pixels"] == 0
    assert not accepted_for_round(result, 3)


def test_invalid_frame_shape_and_dtype_fail_closed() -> None:
    wrong_shape = classify_training_frame(np.zeros((10, 10, 3), dtype=np.uint8))
    wrong_dtype = classify_training_frame(
        np.zeros(
            (EXPECTED_FRAME_HEIGHT, EXPECTED_FRAME_WIDTH, 3),
            dtype=np.float32,
        )
    )
    assert wrong_shape.outcome is TrainingVisualOutcome.INVALID
    assert wrong_dtype.outcome is TrainingVisualOutcome.INVALID
    assert wrong_shape.confidence == "none"
    assert wrong_shape.reasons


def test_round_acceptance_requires_completion_only_on_round_three() -> None:
    success = classify_training_frame(success_frame())
    completion = classify_training_frame(completion_frame())
    assert accepted_for_round(success, 1)
    assert accepted_for_round(success, 2)
    assert not accepted_for_round(success, 3)
    assert not accepted_for_round(completion, 1)
    assert accepted_for_round(completion, 3)
    assert not accepted_for_round(success, 0)


def _raw_screencap(pixel_format: int, pixel: tuple[int, int, int, int]) -> bytes:
    data = bytearray(12 + EXPECTED_FRAME_WIDTH * EXPECTED_FRAME_HEIGHT * 4)
    struct.pack_into(
        "<III",
        data,
        0,
        EXPECTED_FRAME_WIDTH,
        EXPECTED_FRAME_HEIGHT,
        pixel_format,
    )
    data[12:16] = bytes(pixel)
    return bytes(data)


def test_parse_screencap_raw_rgba_and_bgra() -> None:
    rgba = parse_screencap_raw(_raw_screencap(1, (1, 2, 3, 255)))
    bgra = parse_screencap_raw(_raw_screencap(5, (3, 2, 1, 255)))
    assert rgba.shape == (EXPECTED_FRAME_HEIGHT, EXPECTED_FRAME_WIDTH, 3)
    assert tuple(rgba[0, 0]) == (1, 2, 3)
    assert tuple(bgra[0, 0]) == (1, 2, 3)


def test_parse_screencap_raw_rejects_bad_header_or_truncation() -> None:
    with pytest.raises(TrainingVisualError, match="shorter"):
        parse_screencap_raw(b"short")
    bad_format = bytearray(_raw_screencap(99, (1, 2, 3, 255)))
    struct.pack_into("<I", bad_format, 8, 99)
    with pytest.raises(TrainingVisualError, match="pixel format"):
        parse_screencap_raw(bytes(bad_format))
    truncated = _raw_screencap(1, (1, 2, 3, 255))[:-1]
    with pytest.raises(TrainingVisualError, match="truncated"):
        parse_screencap_raw(truncated)
    wrong_size = bytearray(_raw_screencap(1, (1, 2, 3, 255)))
    struct.pack_into("<I", wrong_size, 0, 1280)
    with pytest.raises(TrainingVisualError, match="expected"):
        parse_screencap_raw(bytes(wrong_size))
