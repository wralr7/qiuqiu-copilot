import ast
import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_PAD_BOTTOM_ROWS,
    PHONE_PAD_TOP_ROWS,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneFrameError,
    PhoneMatchGateReason,
    PhoneMatchGateResult,
    PhoneMatchStateClassifier,
    PhoneMatchStateConfig,
    PhoneMatchStateGate,
    PhoneMatchStateObservation,
    PhoneMatchStateReason,
    PhoneMatchUiState,
    crop_phone_video_frame,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PHONE_MODULE = REPO_ROOT / "src" / "qiuqiu" / "vision" / "phone_match_state.py"
BENCH_SCRIPT = (
    REPO_ROOT / "tools" / "vision_bench" / "run_phone_match_state_bench.py"
)
BENCH_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "phone_match_state_bench.json"
)
IGNORED_M6F = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6f")

WHITE = (240, 240, 240)
BRIGHT_GREEN = (10, 230, 10)  # BGR
DARK_GREEN = (30, 80, 30)  # BGR
BLUE_PANEL = (180, 90, 20)  # BGR


def blank_frame() -> np.ndarray:
    return np.full((PHONE_HEIGHT, PHONE_WIDTH, 3), 130, dtype=np.uint8)


def add_hud_chrome(
    frame: np.ndarray,
    *,
    minimap: bool = True,
    dark_green: bool = True,
    shield: bool = True,
    mic: bool = True,
    remain: bool = True,
) -> np.ndarray:
    if minimap:
        frame[120:530, 2200:2630] = BRIGHT_GREEN
    if dark_green:
        frame[130:520, 2210:2620] = DARK_GREEN
    if shield:
        frame[25:85, 90:330] = WHITE
    if mic:
        frame[140:290, 130:230] = WHITE
    if remain:
        frame[20:70, 2260:2540] = WHITE
    return frame


def hud_frame() -> np.ndarray:
    return add_hud_chrome(blank_frame())


def result_frame(*, with_hud: bool = False) -> np.ndarray:
    frame = blank_frame()
    frame[200:930, 420:2100] = BLUE_PANEL
    frame[60:140, 950:1800] = WHITE
    frame[560:680, 1100:1600] = (240, 240, 220)
    if with_hud:
        add_hud_chrome(frame)
    return frame


def queue_frame() -> np.ndarray:
    frame = np.empty((PHONE_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8)
    frame[...] = (170, 200, 130)  # BGR teal/green
    return frame


def loading_frame(*, shield_block: bool = False) -> np.ndarray:
    frame = np.full((PHONE_HEIGHT, PHONE_WIDTH, 3), 10, dtype=np.uint8)
    frame[560:680, 1200:1500] = WHITE
    if shield_block:
        frame[25:85, 90:330] = WHITE
    return frame


def boundary_shield_hud_frame() -> np.ndarray:
    frame = add_hud_chrome(blank_frame(), shield=False)
    frame[20:40, 80:107] = WHITE  # 540 / 21600 == 0.025 exactly
    return frame


def make_observation(
    state: PhoneMatchUiState,
    confidence: float,
    timestamp_ms: float,
    reason: PhoneMatchStateReason,
) -> PhoneMatchStateObservation:
    return PhoneMatchStateObservation(
        timestamp_ms=timestamp_ms,
        state=state,
        confidence=confidence,
        reason=reason,
        evidence={"test": True},
    )


def hud_observation(
    timestamp_ms: float = 1000.0,
    confidence: float = 0.8,
) -> PhoneMatchStateObservation:
    return make_observation(
        PhoneMatchUiState.IN_MATCH_HUD,
        confidence,
        timestamp_ms,
        PhoneMatchStateReason.HUD_LAYOUT_MATCHED,
    )


class CountingClassifier:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[float, tuple[int, ...]]] = []

    def observe(self, frame_bgr: np.ndarray, timestamp_ms: float) -> Any:
        self.calls.append((float(timestamp_ms), tuple(frame_bgr.shape)))
        if isinstance(self.result, Exception):
            raise self.result
        if callable(self.result):
            return self.result(frame_bgr, timestamp_ms)
        return self.result


def load_strict_json(path: Path) -> Any:
    def reject_constant(token: str) -> Any:
        raise AssertionError(f"non-finite JSON constant: {token}")

    return json.loads(
        path.read_text(encoding="utf-8"),
        parse_constant=reject_constant,
    )


def all_json_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(str(key))
            keys |= all_json_keys(child)
    elif isinstance(value, list):
        for child in value:
            keys |= all_json_keys(child)
    return keys


def load_image_bgr(path: Path) -> np.ndarray:
    import av

    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            return frame.to_ndarray(format="bgr24").copy()
    raise AssertionError(f"could not decode {path}")


def test_config_defaults_and_validation() -> None:
    config = PhoneMatchStateConfig()
    assert config.min_confidence == 0.60
    assert config.min_result_panel_blue == 0.70
    assert config.min_result_title_white == 0.09
    assert config.min_result_rank_white == 0.03
    assert config.min_revive_title_green == 0.006
    assert config.min_revive_subtext_white == 0.02
    assert config.max_revive_bright_green == 0.48
    assert config.min_hud_minimap_green == 0.007
    assert config.min_hud_minimap_dark_green == 0.004
    assert config.min_hud_shield_white == 0.025
    assert config.min_hud_mic_white == 0.05
    assert config.min_hud_remain_white == 0.02
    assert config.min_other_bright_green == 0.48
    assert config.min_loading_dark == 0.78
    assert config.min_loading_center_white == 0.015
    assert config.max_loading_remain_white == 0.02
    assert config.max_loading_shield_white == 0.01
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_confidence=1.1)
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_confidence=-0.1)
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_confidence=float("nan"))
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_hud_mic_white=float("inf"))
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_hud_mic_white=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_hud_mic_white="0.05")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig.model_validate(
            {**config.model_dump(), "extra": 1}
        )
    with pytest.raises(ValidationError):
        config.min_confidence = 0.5  # type: ignore[misc]
    with pytest.raises(TypeError):
        PhoneMatchStateClassifier(config={"min_confidence": 0.5})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PhoneMatchStateClassifier(min_confidence=1.5)


def test_observation_and_gate_result_models_contract() -> None:
    observation = hud_observation(timestamp_ms=12.5, confidence=0.75)
    assert observation.is_known is True
    assert observation.is_in_match_hud is True
    assert observation.timestamp_ms == 12.5
    with pytest.raises(ValidationError):
        PhoneMatchStateObservation(
            timestamp_ms=-1.0,
            state=PhoneMatchUiState.UNKNOWN,
            confidence=0.0,
            reason=PhoneMatchStateReason.NO_RULE_MATCHED,
        )
    with pytest.raises(ValidationError):
        PhoneMatchStateObservation(
            timestamp_ms=0.0,
            state=PhoneMatchUiState.IN_MATCH_HUD,
            confidence=1.1,
            reason=PhoneMatchStateReason.HUD_LAYOUT_MATCHED,
        )
    with pytest.raises(ValidationError):
        PhoneMatchStateObservation.model_validate(
            {**observation.model_dump(), "extra": 1}
        )
    with pytest.raises(ValidationError):
        observation.confidence = 0.1  # type: ignore[misc]
    unknown = make_observation(
        PhoneMatchUiState.UNKNOWN,
        0.0,
        0.0,
        PhoneMatchStateReason.NO_RULE_MATCHED,
    )
    assert unknown.is_known is False
    assert unknown.is_in_match_hud is False
    result = PhoneMatchGateResult(
        allowed=True,
        state=PhoneMatchUiState.IN_MATCH_HUD,
        confidence=0.8,
        reason=PhoneMatchGateReason.OK,
        timestamp_ms=1000.0,
        frame_age_ms=10.0,
        observation=observation,
    )
    assert result.hud_gate_open is True
    assert set(result.model_dump()) == {
        "allowed",
        "state",
        "confidence",
        "reason",
        "timestamp_ms",
        "frame_age_ms",
        "observation",
    }
    with pytest.raises(ValidationError):
        PhoneMatchGateResult.model_validate(
            {**result.model_dump(), "action": "move"}
        )
    with pytest.raises(ValidationError):
        result.allowed = False  # type: ignore[misc]


def test_crop_phone_video_frame_contract() -> None:
    raw = np.zeros(
        (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3),
        dtype=np.uint8,
    )
    raw[0:2] = 11
    raw[2:1222] = 33
    raw[1222:1224] = 77
    cropped = crop_phone_video_frame(raw)
    assert cropped.shape == (PHONE_HEIGHT, PHONE_WIDTH, 3)
    assert cropped.dtype == np.uint8
    assert np.all(cropped == 33)
    assert np.array_equal(cropped, raw[2:1222])
    assert PHONE_PAD_TOP_ROWS == 2
    assert PHONE_PAD_BOTTOM_ROWS == 2
    bad_inputs: list[Any] = [
        np.zeros((PHONE_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8),
        np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.float32),
        np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 4), dtype=np.uint8),
        np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH), dtype=np.uint8),
        np.zeros((PHONE_WIDTH, PHONE_HEIGHT, 3), dtype=np.uint8),
        np.zeros((1200, PHONE_WIDTH, 3), dtype=np.uint8),
        None,
        [[1, 2, 3]],
    ]
    for bad in bad_inputs:
        with pytest.raises(PhoneFrameError):
            crop_phone_video_frame(bad)


def test_geometry_and_timestamp_fail_closed() -> None:
    classifier = PhoneMatchStateClassifier()
    frame = hud_frame()
    raw_1224 = np.zeros(
        (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3),
        dtype=np.uint8,
    )
    geometry_cases: list[tuple[Any, list[int]]] = [
        (raw_1224, [PHONE_VIDEO_HEIGHT, PHONE_WIDTH]),
        (np.zeros((1080, 1920, 3), dtype=np.uint8), [1080, 1920]),
        (np.zeros((1200, PHONE_WIDTH, 3), dtype=np.uint8), [1200, PHONE_WIDTH]),
        (np.zeros((PHONE_WIDTH, PHONE_HEIGHT, 3), dtype=np.uint8), [PHONE_WIDTH, PHONE_HEIGHT]),
    ]
    for bad, shape in geometry_cases:
        observation = classifier.observe(bad, 100.0)
        assert observation.state is PhoneMatchUiState.UNKNOWN
        assert observation.reason is PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY
        assert observation.confidence == 0.0
        assert observation.evidence["frame_shape"] == shape
    invalid_frames: list[Any] = [
        None,
        [[0, 0, 0]],
        np.zeros((PHONE_HEIGHT, PHONE_WIDTH), dtype=np.uint8),
        np.zeros((PHONE_HEIGHT, PHONE_WIDTH, 3), dtype=np.float32),
        np.zeros((PHONE_HEIGHT, PHONE_WIDTH, 4), dtype=np.uint8),
    ]
    for bad_frame in invalid_frames:
        observation = classifier.observe(bad_frame, 100.0)
        assert observation.state is PhoneMatchUiState.UNKNOWN
        assert observation.reason is PhoneMatchStateReason.INVALID_FRAME
        assert observation.confidence == 0.0
    for bad_timestamp in (-1.0, float("nan"), float("inf"), True, "100", None):
        observation = classifier.observe(frame, bad_timestamp)
        assert observation.state is PhoneMatchUiState.UNKNOWN
        assert observation.reason is PhoneMatchStateReason.INVALID_TIMESTAMP
        assert observation.timestamp_ms == 0.0
        assert observation.confidence == 0.0
    good = classifier.observe(frame, 123.456)
    assert good.state is PhoneMatchUiState.IN_MATCH_HUD
    assert good.timestamp_ms == 123.456


def test_synthetic_hud_result_queue_loading_classification() -> None:
    classifier = PhoneMatchStateClassifier()
    hud = classifier.observe(hud_frame(), 100.0)
    assert hud.state is PhoneMatchUiState.IN_MATCH_HUD
    assert hud.reason is PhoneMatchStateReason.HUD_LAYOUT_MATCHED
    assert hud.confidence >= 0.60
    assert {
        "minimap_green_fraction",
        "minimap_dark_green_fraction",
        "shield_white_fraction",
        "mic_white_fraction",
        "remain_white_fraction",
        "result_panel_blue_fraction",
        "result_title_white_fraction",
        "result_rank_bright_fraction",
        "loading_center_white_fraction",
        "full_bright_green_fraction",
        "full_dark_fraction",
    } <= set(hud.evidence)
    result = classifier.observe(result_frame(), 100.0)
    assert result.state is PhoneMatchUiState.RESULT_OR_OVERLAY
    assert result.reason is PhoneMatchStateReason.RESULT_PANEL_MATCHED
    assert result.confidence >= 0.60
    queue = classifier.observe(queue_frame(), 100.0)
    assert queue.state is PhoneMatchUiState.LOADING_OR_MENU
    assert queue.reason is PhoneMatchStateReason.QUEUE_OR_MENU_MATCHED
    assert queue.confidence >= 0.60
    loading = classifier.observe(loading_frame(), 100.0)
    assert loading.state is PhoneMatchUiState.LOADING_OR_MENU
    assert loading.reason is PhoneMatchStateReason.LOADING_SCREEN_MATCHED
    assert loading.confidence >= 0.60
    unknown = classifier.observe(blank_frame(), 100.0)
    assert unknown.state is PhoneMatchUiState.UNKNOWN
    assert unknown.reason is PhoneMatchStateReason.NO_RULE_MATCHED
    assert unknown.confidence == 0.0


def test_result_precedes_hud_when_both_signatures_present() -> None:
    classifier = PhoneMatchStateClassifier()
    observation = classifier.observe(result_frame(with_hud=True), 100.0)
    assert observation.state is PhoneMatchUiState.RESULT_OR_OVERLAY
    assert observation.reason is PhoneMatchStateReason.RESULT_PANEL_MATCHED
    assert observation.evidence["minimap_green_fraction"] > 0.007
    assert observation.evidence["shield_white_fraction"] > 0.025
    assert observation.evidence["result_panel_blue_fraction"] > 0.70


def test_hud_negative_single_feature_removal() -> None:
    classifier = PhoneMatchStateClassifier()
    variants = [
        add_hud_chrome(blank_frame(), minimap=False),
        add_hud_chrome(blank_frame(), dark_green=False),
        add_hud_chrome(blank_frame(), shield=False),
        add_hud_chrome(blank_frame(), mic=False),
        add_hud_chrome(blank_frame(), remain=False),
    ]
    for frame in variants:
        observation = classifier.observe(frame, 100.0)
        assert observation.state is not PhoneMatchUiState.IN_MATCH_HUD
        assert observation.state is PhoneMatchUiState.UNKNOWN


def test_loading_guard_and_queue_not_hud() -> None:
    classifier = PhoneMatchStateClassifier()
    guarded = classifier.observe(loading_frame(shield_block=True), 100.0)
    assert guarded.state is PhoneMatchUiState.UNKNOWN
    assert guarded.reason is PhoneMatchStateReason.NO_RULE_MATCHED
    queue_with_white = queue_frame()
    queue_with_white[25:85, 90:330] = WHITE
    queue_with_white[140:290, 130:230] = WHITE
    queue_with_white[20:70, 2260:2540] = WHITE
    observation = classifier.observe(queue_with_white, 100.0)
    assert observation.state is PhoneMatchUiState.LOADING_OR_MENU
    assert observation.state is not PhoneMatchUiState.IN_MATCH_HUD
    tiny_center_loading = np.full(
        (PHONE_HEIGHT, PHONE_WIDTH, 3), 10, dtype=np.uint8
    )
    tiny_center_loading[560:563, 1200:1203] = WHITE
    assert (
        classifier.observe(tiny_center_loading, 100.0).state
        is PhoneMatchUiState.UNKNOWN
    )


def test_confidence_boundary_and_min_confidence_override() -> None:
    default_classifier = PhoneMatchStateClassifier()
    frame = boundary_shield_hud_frame()
    rejected = default_classifier.observe(frame, 100.0)
    assert rejected.state is PhoneMatchUiState.UNKNOWN
    assert rejected.reason is PhoneMatchStateReason.LOW_CONFIDENCE
    assert rejected.confidence == 0.0
    assert rejected.evidence["candidate_state"] == "in_match_hud"
    assert rejected.evidence["shield_white_fraction"] == pytest.approx(
        0.025
    )
    lenient = PhoneMatchStateClassifier(min_confidence=0.5)
    accepted = lenient.observe(frame, 100.0)
    assert accepted.state is PhoneMatchUiState.IN_MATCH_HUD
    assert accepted.confidence == pytest.approx(0.5, abs=1e-4)


def test_classifier_config_threshold_override_can_disable_hud() -> None:
    config = PhoneMatchStateConfig(min_hud_minimap_green=0.99)
    classifier = PhoneMatchStateClassifier(config)
    observation = classifier.observe(hud_frame(), 100.0)
    assert observation.state is PhoneMatchUiState.UNKNOWN
    assert observation.reason is PhoneMatchStateReason.NO_RULE_MATCHED
    tighter = PhoneMatchStateClassifier(
        PhoneMatchStateConfig(
            min_result_panel_blue=0.999,
            min_result_title_white=0.99,
            min_result_rank_white=0.99,
        )
    )
    result_observation = tighter.observe(result_frame(), 100.0)
    assert result_observation.state is not PhoneMatchUiState.RESULT_OR_OVERLAY


def test_observe_video_frame_crops_and_matches_observe() -> None:
    classifier = PhoneMatchStateClassifier()
    effective = hud_frame()
    raw = np.zeros(
        (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8
    )
    raw[0:2] = 255
    raw[2:1222] = effective
    raw[1222:1224] = 255
    raw_observation = classifier.observe_video_frame(raw, 55.0)
    direct = classifier.observe(effective, 55.0)
    assert raw_observation.state is PhoneMatchUiState.IN_MATCH_HUD
    assert raw_observation.state is direct.state
    assert raw_observation.confidence == direct.confidence
    assert raw_observation.reason is direct.reason
    assert raw_observation.evidence == direct.evidence
    wrong_shape = classifier.observe_video_frame(effective, 55.0)
    assert wrong_shape.state is PhoneMatchUiState.UNKNOWN
    assert wrong_shape.reason is PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY
    bad_type = classifier.observe_video_frame(None, 55.0)
    assert bad_type.reason is PhoneMatchStateReason.INVALID_FRAME
    wrong_dtype = classifier.observe_video_frame(
        raw.astype(np.float32), 55.0
    )
    assert wrong_dtype.reason is PhoneMatchStateReason.INVALID_FRAME


def test_classifier_does_not_mutate_input_frame() -> None:
    frame = hud_frame()
    before = frame.copy()
    classifier = PhoneMatchStateClassifier()
    classifier.observe(frame, 10.0)
    assert np.array_equal(frame, before)


def test_gate_allows_fresh_hud_and_age_boundaries() -> None:
    frame = hud_frame()
    gate = PhoneMatchStateGate(max_age_ms=500)
    result = gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=1000.0)
    assert result.allowed is True
    assert result.hud_gate_open is True
    assert result.state is PhoneMatchUiState.IN_MATCH_HUD
    assert result.reason is PhoneMatchGateReason.OK
    assert result.confidence >= 0.60
    assert result.timestamp_ms == 1000.0
    assert result.frame_age_ms == 0.0
    assert result.observation is not None
    assert result.observation.state is PhoneMatchUiState.IN_MATCH_HUD
    gate_boundary = PhoneMatchStateGate(max_age_ms=500)
    boundary = gate_boundary.evaluate_frame(
        frame, timestamp_ms=1000.0, now_ms=1500.0
    )
    assert boundary.allowed is True
    assert boundary.frame_age_ms == 500.0
    gate_stale = PhoneMatchStateGate(max_age_ms=500)
    stale = gate_stale.evaluate_frame(
        frame, timestamp_ms=1000.0, now_ms=1501.0
    )
    assert stale.allowed is False
    assert stale.state is PhoneMatchUiState.UNKNOWN
    assert stale.confidence == 0.0
    assert stale.reason is PhoneMatchGateReason.STALE
    assert stale.timestamp_ms == 1000.0
    assert stale.frame_age_ms == 501.0
    assert stale.observation is None
    gate_zero = PhoneMatchStateGate(max_age_ms=0)
    assert (
        gate_zero.evaluate_frame(
            frame, timestamp_ms=1000.0, now_ms=1000.0
        ).allowed
        is True
    )
    gate_zero_stale = PhoneMatchStateGate(max_age_ms=0)
    assert (
        gate_zero_stale.evaluate_frame(
            frame, timestamp_ms=1000.0, now_ms=1001.0
        ).reason
        is PhoneMatchGateReason.STALE
    )
    gate_future = PhoneMatchStateGate()
    future = gate_future.evaluate_frame(
        frame, timestamp_ms=1000.0, now_ms=999.0
    )
    assert future.reason is PhoneMatchGateReason.FUTURE
    assert future.frame_age_ms == -1.0
    assert future.observation is None


def test_gate_blocks_invalid_clock_and_timestamp() -> None:
    frame = hud_frame()
    gate = PhoneMatchStateGate()
    for bad_now in (-1.0, float("nan"), float("inf"), True, "1000"):
        result = gate.evaluate_frame(
            frame, timestamp_ms=1000.0, now_ms=bad_now
        )
        assert result.reason is PhoneMatchGateReason.INVALID_NOW_MS
        assert result.allowed is False
        assert result.observation is None
    for bad_timestamp in (-1.0, float("nan"), float("inf"), True, "1000"):
        result = gate.evaluate_frame(
            frame, timestamp_ms=bad_timestamp, now_ms=1000.0
        )
        assert result.reason is PhoneMatchGateReason.INVALID_TIMESTAMP_MS
        assert result.allowed is False
        assert result.observation is None
    allowed = gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=1000.0)
    assert allowed.allowed is True


def test_gate_blocks_duplicate_regression_clock_regression_and_reset() -> None:
    frame = hud_frame()
    gate = PhoneMatchStateGate()
    first = gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=1000.0)
    assert first.allowed is True
    duplicate = gate.evaluate_frame(
        frame, timestamp_ms=1000.0, now_ms=1010.0
    )
    assert duplicate.allowed is False
    assert duplicate.reason is PhoneMatchGateReason.DUPLICATE_TIMESTAMP
    assert duplicate.observation is None
    regression = gate.evaluate_frame(
        frame, timestamp_ms=900.0, now_ms=1020.0
    )
    assert regression.allowed is False
    assert regression.reason is PhoneMatchGateReason.TIMESTAMP_REGRESSION
    assert regression.observation is None
    clock_regression = gate.evaluate_frame(
        frame, timestamp_ms=1100.0, now_ms=900.0
    )
    assert clock_regression.allowed is False
    assert clock_regression.reason is PhoneMatchGateReason.CLOCK_REGRESSION
    assert clock_regression.observation is None
    next_ok = gate.evaluate_frame(
        frame, timestamp_ms=1100.0, now_ms=1100.0
    )
    assert next_ok.allowed is True
    gate.reset()
    replayed = gate.evaluate_frame(
        frame, timestamp_ms=1000.0, now_ms=1000.0
    )
    assert replayed.allowed is True


def test_gate_blocks_non_hud_unknown_unsupported_low_and_inconsistent() -> None:
    classifier = PhoneMatchStateClassifier()
    cases = [
        (classifier.observe(result_frame(), 100.0), PhoneMatchGateReason.NOT_IN_MATCH_HUD),
        (classifier.observe(queue_frame(), 100.0), PhoneMatchGateReason.NOT_IN_MATCH_HUD),
        (classifier.observe(loading_frame(), 100.0), PhoneMatchGateReason.NOT_IN_MATCH_HUD),
        (classifier.observe(blank_frame(), 100.0), PhoneMatchGateReason.UNKNOWN_MATCH_STATE),
    ]
    for observation, expected_reason in cases:
        gate = PhoneMatchStateGate()
        result = gate.evaluate_observation(observation, now_ms=100.0)
        assert result.allowed is False
        assert result.state is PhoneMatchUiState.UNKNOWN
        assert result.confidence == 0.0
        assert result.reason is expected_reason
        assert result.observation is None
    gate = PhoneMatchStateGate()
    unsupported = gate.evaluate_frame(
        np.zeros((1080, 1920, 3), dtype=np.uint8),
        timestamp_ms=100.0,
        now_ms=100.0,
    )
    assert unsupported.reason is PhoneMatchGateReason.UNSUPPORTED_FRAME_GEOMETRY
    assert unsupported.allowed is False
    assert unsupported.observation is None
    gate_raw = PhoneMatchStateGate()
    raw_unsupported = gate_raw.evaluate_frame(
        np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8),
        timestamp_ms=100.0,
        now_ms=100.0,
    )
    assert raw_unsupported.reason is PhoneMatchGateReason.UNSUPPORTED_FRAME_GEOMETRY
    low_gate = PhoneMatchStateGate()
    low = low_gate.evaluate_observation(
        hud_observation(timestamp_ms=100.0, confidence=0.5),
        now_ms=100.0,
    )
    assert low.reason is PhoneMatchGateReason.LOW_CONFIDENCE
    assert low.allowed is False
    low_reason = make_observation(
        PhoneMatchUiState.UNKNOWN,
        0.0,
        100.0,
        PhoneMatchStateReason.LOW_CONFIDENCE,
    )
    low_gate2 = PhoneMatchStateGate()
    assert (
        low_gate2.evaluate_observation(low_reason, now_ms=100.0).reason
        is PhoneMatchGateReason.LOW_CONFIDENCE
    )
    unsupported_reason = make_observation(
        PhoneMatchUiState.UNKNOWN,
        0.0,
        100.0,
        PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY,
    )
    unsupported_gate = PhoneMatchStateGate()
    assert (
        unsupported_gate.evaluate_observation(
            unsupported_reason, now_ms=100.0
        ).reason
        is PhoneMatchGateReason.UNSUPPORTED_FRAME_GEOMETRY
    )
    inconsistent = make_observation(
        PhoneMatchUiState.IN_MATCH_HUD,
        0.8,
        100.0,
        PhoneMatchStateReason.NO_RULE_MATCHED,
    )
    inconsistent_gate = PhoneMatchStateGate()
    result = inconsistent_gate.evaluate_observation(inconsistent, now_ms=100.0)
    assert result.reason is PhoneMatchGateReason.UNKNOWN_MATCH_STATE
    assert result.allowed is False


def test_gate_explicit_observation_does_not_call_classifier() -> None:
    fake = CountingClassifier(hud_observation())
    gate = PhoneMatchStateGate(classifier=fake)
    observation = hud_observation(timestamp_ms=1000.0, confidence=0.8)
    result = gate.evaluate_observation(observation, now_ms=1010.0)
    assert result.allowed is True
    assert result.frame_age_ms == 10.0
    assert result.observation is observation
    assert fake.calls == []
    invalid_gate = PhoneMatchStateGate(classifier=fake)
    invalid = invalid_gate.evaluate_observation({"bad": True}, now_ms=1000.0)  # type: ignore[arg-type]
    assert invalid.reason is PhoneMatchGateReason.INVALID_OBSERVATION
    assert fake.calls == []


def test_gate_frame_and_video_frame_paths() -> None:
    gate = PhoneMatchStateGate()
    result = gate.evaluate_frame(hud_frame(), timestamp_ms=100.0, now_ms=100.0)
    assert result.allowed is True
    raw = np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8)
    raw[0:2] = 255
    raw[2:1222] = hud_frame()
    raw[1222:1224] = 255
    gate_video = PhoneMatchStateGate()
    video_result = gate_video.evaluate_video_frame(
        raw, timestamp_ms=100.0, now_ms=100.0
    )
    assert video_result.allowed is True
    assert video_result.state is PhoneMatchUiState.IN_MATCH_HUD
    assert video_result.observation is not None
    assert video_result.frame_age_ms == 0.0
    gate_bad = PhoneMatchStateGate()
    bad = gate_bad.evaluate_video_frame(
        np.zeros((PHONE_VIDEO_HEIGHT, PHONE_WIDTH + 1, 3), dtype=np.uint8),
        timestamp_ms=100.0,
        now_ms=100.0,
    )
    assert bad.reason is PhoneMatchGateReason.UNSUPPORTED_FRAME_GEOMETRY
    assert bad.observation is None
    gate_result = PhoneMatchStateGate()
    non_hud = gate_result.evaluate_frame(
        result_frame(), timestamp_ms=100.0, now_ms=100.0
    )
    assert non_hud.allowed is False
    assert non_hud.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD
    gate_unknown = PhoneMatchStateGate()
    unknown = gate_unknown.evaluate_frame(
        blank_frame(), timestamp_ms=100.0, now_ms=100.0
    )
    assert unknown.allowed is False
    assert unknown.reason is PhoneMatchGateReason.UNKNOWN_MATCH_STATE


def test_gate_classifier_failure_invalid_observation_and_mismatch() -> None:
    frame = hud_frame()
    failing = CountingClassifier(RuntimeError("classifier failure"))
    gate_fail = PhoneMatchStateGate(classifier=failing)
    result = gate_fail.evaluate_frame(frame, timestamp_ms=100.0, now_ms=100.0)
    assert result.reason is PhoneMatchGateReason.CLASSIFIER_ERROR
    assert result.allowed is False
    assert result.observation is None
    wrong_type = CountingClassifier({"bad": True})
    gate_wrong = PhoneMatchStateGate(classifier=wrong_type)
    result_wrong = gate_wrong.evaluate_frame(
        frame, timestamp_ms=100.0, now_ms=100.0
    )
    assert result_wrong.reason is PhoneMatchGateReason.INVALID_OBSERVATION
    assert result_wrong.allowed is False
    wrong_ts = CountingClassifier(hud_observation(timestamp_ms=999.0))
    gate_ts = PhoneMatchStateGate(classifier=wrong_ts)
    result_ts = gate_ts.evaluate_frame(
        frame, timestamp_ms=100.0, now_ms=100.0
    )
    assert result_ts.reason is PhoneMatchGateReason.OBSERVATION_MISMATCH
    assert result_ts.allowed is False


def test_gate_constructor_validation_and_no_action_fields() -> None:
    with pytest.raises(TypeError):
        PhoneMatchStateGate(config={"min_confidence": 0.6})  # type: ignore[arg-type]
    for bad_age in (-1, True, 1.5, "500"):
        with pytest.raises(ValueError):
            PhoneMatchStateGate(max_age_ms=bad_age)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        PhoneMatchStateGate(classifier=object())
    gate = PhoneMatchStateGate(max_age_ms=250)
    assert gate.max_age_ms == 250
    assert isinstance(gate.config, PhoneMatchStateConfig)


def test_gate_does_not_cache_previous_hud_state() -> None:
    frame = hud_frame()
    gate = PhoneMatchStateGate(max_age_ms=500)
    first = gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=1000.0)
    assert first.allowed is True
    stale = gate.evaluate_frame(frame, timestamp_ms=1100.0, now_ms=2000.0)
    assert stale.allowed is False
    assert stale.reason is PhoneMatchGateReason.STALE
    assert stale.observation is None
    assert stale.state is PhoneMatchUiState.UNKNOWN
    recovered = gate.evaluate_frame(
        frame, timestamp_ms=2050.0, now_ms=2200.0
    )
    assert recovered.allowed is True
    assert recovered.frame_age_ms == 150.0
    second_gate = PhoneMatchStateGate(max_age_ms=500)
    isolated = second_gate.evaluate_frame(
        frame, timestamp_ms=1000.0, now_ms=1000.0
    )
    assert isolated.allowed is True


def test_phone_module_and_bench_script_no_device_network_action_imports() -> None:
    forbidden_module_prefixes = (
        "qiuqiu.device",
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
    )
    forbidden_calls = {
        "popen",
        "Popen",
        "urlopen",
        "eval",
        "exec",
        "os.system",
    }
    for path in (PHONE_MODULE, BENCH_SCRIPT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        calls: set[str] = set()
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
                        calls.add(
                            f"{node.func.value.id}.{node.func.attr}"
                        )
                    else:
                        calls.add(node.func.attr)
        for module_name in imported:
            assert not module_name.startswith(forbidden_module_prefixes), (
                f"{path.name} imports forbidden module {module_name}"
            )
        assert not (calls & forbidden_calls)
    phone_tree = ast.parse(PHONE_MODULE.read_text(encoding="utf-8"))
    phone_imports: set[str] = set()
    for node in ast.walk(phone_tree):
        if isinstance(node, ast.Import):
            phone_imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            phone_imports.add(node.module)
    assert not any(
        name == "av" or name.startswith(("av.", "cv2")) for name in phone_imports
    )


def test_phone_classifier_and_gate_run_with_network_blocked() -> None:
    frame = hud_frame()
    observation = PhoneMatchStateClassifier().observe(frame, 0.0)
    assert observation.state is PhoneMatchUiState.IN_MATCH_HUD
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
        classified = PhoneMatchStateClassifier().observe(frame, 10.0)
        assert classified.state is PhoneMatchUiState.IN_MATCH_HUD
        gate = PhoneMatchStateGate()
        result = gate.evaluate_frame(frame, timestamp_ms=10.0, now_ms=10.0)
        assert result.allowed is True
    finally:
        socket.socket = original_socket  # type: ignore[misc]
        subprocess.Popen = original_popen  # type: ignore[misc]
        subprocess.run = original_run  # type: ignore[misc]
        time.sleep = original_sleep  # type: ignore[misc]


def test_committed_phone_benchmark_matches_m6f_benchmark() -> None:
    report = load_strict_json(BENCH_JSON)
    raw_text = BENCH_JSON.read_text(encoding="utf-8")
    assert report["benchmark"] == "M6G-phone-hud-gate"
    assert report["geometry_policy"]
    config = report["config"]
    defaults = PhoneMatchStateConfig().model_dump()
    assert config == defaults
    source = report["source"]
    assert source["h264_bytes"] == 48008989
    assert source["packets_total"] == 2942
    assert source["config_packets"] == 1
    assert source["keyframe_packets"] == 5
    assert source["frame_packets"] == 2941
    assert source["decoded_frames"] == 2941
    assert source["raw_video_width"] == PHONE_WIDTH
    assert source["raw_video_height"] == PHONE_VIDEO_HEIGHT
    assert source["effective_width"] == PHONE_WIDTH
    assert source["effective_height"] == PHONE_HEIGHT
    assert source["padding_top_rows"] == 2
    assert source["padding_bottom_rows"] == 2
    assert source["first_pts_ms"] == 213066.875
    assert source["last_pts_ms"] == 312470.395
    assert source["pts_span_ms"] == 99403.52
    assert source["raw_media_committed"] is False
    assert source["control_socket_present"] is False
    assert source["touch_input_sent"] == 0
    metrics = report["metrics"]
    assert metrics["video_frames"] == 2941
    assert metrics["audited_hud_frames"] == 2649
    assert metrics["hud_detected_as_hud"] == 2649
    assert metrics["hud_accept_rate"] == 1.0
    assert metrics["non_hud_frames"] == 292
    assert metrics["false_hud_on_non_hud"] == 0
    assert metrics["queue_matching_frames"] == 207
    assert metrics["queue_matching_detected_loading_or_menu"] == 207
    assert metrics["loading_dark_frames"] == 11
    assert metrics["loading_dark_detected_loading_or_menu"] == 11
    assert metrics["video_unknown_frames"] == 74
    assert metrics["video_result_or_overlay_frames"] == 0
    assert metrics["result_frames_in_video"] == 0
    phase_other = metrics["phase_other_metrics"]
    assert phase_other["lobby_menu"]["false_hud_frames"] == 0
    assert phase_other["intro_transition"]["false_hud_frames"] == 0
    assert phase_other["queue_matching"]["false_hud_frames"] == 0
    assert phase_other["loading_dark"]["false_hud_frames"] == 0
    assert report["state_counts_video"] == {
        "in_match_hud": 2649,
        "result_or_overlay": 0,
        "revive_or_dead_overlay": 0,
        "loading_or_menu": 218,
        "unknown": 74,
    }
    assert report["video_confusion"] == {
        "lobby_menu": {"unknown": 66},
        "intro_transition": {"unknown": 8},
        "queue_matching": {"loading_or_menu": 207},
        "loading_dark": {"loading_or_menu": 11},
        "hud": {"in_match_hud": 2649},
    }
    segments = report["segments"]
    assert [
        (s["state"], s["start_frame"], s["end_frame"], s["frame_count"])
        for s in segments
    ] == [
        ("unknown", 0, 74, 74),
        ("loading_or_menu", 74, 292, 218),
        ("in_match_hud", 292, 2941, 2649),
    ]
    assert segments[0]["start_elapsed_ms"] == 0.0
    assert segments[0]["end_elapsed_ms"] == 3134.694
    assert segments[1]["start_elapsed_ms"] == 3176.556
    assert segments[1]["end_elapsed_ms"] == 10939.81
    assert segments[2]["start_elapsed_ms"] == 11051.136
    assert segments[2]["end_elapsed_ms"] == 99403.52
    assert segments[2]["duration_ms"] == 88352.384
    assert segments[2]["confidence_min"] == 0.734024
    assert segments[2]["confidence_max"] == 0.883938
    assert segments[1]["reasons"] == [
        "loading_screen_matched",
        "queue_or_menu_matched",
    ]
    transitions = report["transitions"]
    assert [
        (t["from_state"], t["to_state"], t["from_frame"], t["to_frame"])
        for t in transitions
    ] == [
        ("unknown", "loading_or_menu", 73, 74),
        ("loading_or_menu", "in_match_hud", 291, 292),
    ]
    assert transitions[0]["gap_ms"] == 41.862
    assert transitions[1]["gap_ms"] == 111.326
    latency = report["latency_ms"]
    assert latency["count"] == 2941
    assert latency["p50"] > 0.0
    assert latency["p95"] >= latency["p50"]
    assert latency["min"] <= latency["p50"] <= latency["max"]
    assert latency["mean"] > 0.0
    screenshots = report["screenshots"]["summary"]
    assert screenshots["total_defined"] == 20
    assert screenshots["available"] == 20
    assert screenshots["hud_screenshots"] == 4
    assert screenshots["hud_detected_as_hud"] == 4
    assert screenshots["hud_missed"] == 0
    assert screenshots["result_screenshots"] == 1
    assert screenshots["result_detected_as_result"] == 1
    assert screenshots["false_hud_on_result_screenshots"] == 0
    assert screenshots["false_result_on_hud_screenshots"] == 0
    assert screenshots["revive_screenshots"] == 3
    assert screenshots["revive_detected_as_revive"] == 3
    assert screenshots["false_hud_on_revive_screenshots"] == 0
    assert screenshots["false_result_on_revive_screenshots"] == 0
    assert screenshots["other_screenshots"] == 12
    assert screenshots["false_hud_on_other_screenshots"] == 0
    assert screenshots["other_screenshots_unsupported_geometry"] == 2
    assert screenshots["false_result_on_other_screenshots"] == 0
    entries = {
        entry["alias"]: entry
        for entry in report["screenshots"]["entries"]
        if entry.get("available")
    }
    assert entries["classic_observe_00"]["predicted_state"] == "loading_or_menu"
    for alias in (
        "classic_observe_01",
        "classic_observe_02",
        "classic_observe_03",
        "classic_observe_04",
    ):
        assert entries[alias]["predicted_state"] == "in_match_hud"
    for alias in (
        "classic_observe_05",
        "classic_observe_06",
        "classic_observe_07",
    ):
        assert entries[alias]["expected_family"] == "revive"
        assert entries[alias]["predicted_state"] == "revive_or_dead_overlay"
    assert entries["classic_observe_08"]["predicted_state"] == "result_or_overlay"
    assert entries["classic_observe_08"]["intended_label"] == (
        "result_overlay_4th_place"
    )
    assert entries["root_06"]["predicted_state"] == "loading_or_menu"
    assert entries["root_10"]["predicted_state"] == "unknown"
    assert entries["root_00"]["width"] == 1220
    assert entries["root_00"]["height"] == 2712
    assert entries["root_00"]["supported_geometry"] is False
    assert "D:\\" not in raw_text
    assert "C:\\" not in raw_text
    assert "QiuQiuCopilot" not in raw_text
    assert "artifacts" not in raw_text
    assert "classic_capture.h264" not in raw_text
    assert "08_after_wait" not in raw_text
    forbidden_keys = {
        "action",
        "touch",
        "command",
        "path",
        "h264_path",
        "image",
        "raw_image",
        "uid",
        "nickname",
    }
    for key in all_json_keys(report):
        assert key not in forbidden_keys
    assert isinstance(report["limitations"], list) and report["limitations"]


def test_real_m6f_phone_screenshots_conditional_smoke() -> None:
    classic = IGNORED_M6F / "classic_observe"
    required = [
        classic / "00_after_start.png",
        classic / "01_queue_15s.png",
        classic / "04_near_end.png",
        classic / "05_after_recording.png",
        classic / "06_result_check.png",
        classic / "07_final_result.png",
        classic / "08_after_wait.png",
        IGNORED_M6F / "10_classic_lobby_phone.png",
        IGNORED_M6F / "06_mode_selector_phone.png",
        IGNORED_M6F / "00_after_reboot_lock.png",
    ]
    if not all(path.is_file() for path in required):
        pytest.skip("ignored M6F phone screenshots not available")
    classifier = PhoneMatchStateClassifier()
    cases = [
        (classic / "00_after_start.png", PhoneMatchUiState.LOADING_OR_MENU),
        (classic / "01_queue_15s.png", PhoneMatchUiState.IN_MATCH_HUD),
        (classic / "04_near_end.png", PhoneMatchUiState.IN_MATCH_HUD),
        (
            classic / "05_after_recording.png",
            PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY,
        ),
        (
            classic / "06_result_check.png",
            PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY,
        ),
        (
            classic / "07_final_result.png",
            PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY,
        ),
        (classic / "08_after_wait.png", PhoneMatchUiState.RESULT_OR_OVERLAY),
        (
            IGNORED_M6F / "06_mode_selector_phone.png",
            PhoneMatchUiState.LOADING_OR_MENU,
        ),
    ]
    for path, expected_state in cases:
        frame = load_image_bgr(path)
        assert frame.shape == (PHONE_HEIGHT, PHONE_WIDTH, 3)
        observation = classifier.observe(frame, 0.0)
        assert observation.state is expected_state
        assert observation.confidence >= 0.60
    lobby = classifier.observe(
        load_image_bgr(IGNORED_M6F / "10_classic_lobby_phone.png"), 0.0
    )
    assert lobby.state is not PhoneMatchUiState.IN_MATCH_HUD
    portrait = classifier.observe(
        load_image_bgr(IGNORED_M6F / "00_after_reboot_lock.png"), 0.0
    )
    assert portrait.state is PhoneMatchUiState.UNKNOWN
    assert portrait.reason is PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY
    h264_path = classic / "classic_capture.h264"
    if h264_path.is_file():
        import av

        raw = np.zeros(
            (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8
        )
        raw[0:2] = 255
        raw[2:1222] = hud_frame()
        cropped = crop_phone_video_frame(raw)
        assert cropped.shape == (PHONE_HEIGHT, PHONE_WIDTH, 3)
        assert np.all(cropped == raw[2:1222])
        with av.open(str(h264_path)) as container:
            stream = container.streams.video[0]
            first_frame = next(container.decode(stream))
            arr = first_frame.to_ndarray(format="bgr24")
        assert arr.shape == (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3)
        assert crop_phone_video_frame(arr).shape == (
            PHONE_HEIGHT,
            PHONE_WIDTH,
            3,
        )
        first_observation = classifier.observe_video_frame(arr, 0.0)
        assert first_observation.state is PhoneMatchUiState.UNKNOWN
        assert first_observation.reason is PhoneMatchStateReason.NO_RULE_MATCHED
