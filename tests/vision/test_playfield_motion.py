import ast
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from qiuqiu.vision.match_state import (
    MatchStateObservation,
    MatchStateReason,
    MatchUiState,
)
from qiuqiu.vision.playfield_motion import (
    DISPLACEMENT_CONVENTION,
    EXPECTED_HEIGHT,
    EXPECTED_WIDTH,
    MotionEstimate,
    MotionGate,
    MotionGateReason,
    MotionGateResult,
    MotionReason,
    PlayfieldMotionConfig,
    PlayfieldMotionEstimator,
    estimate_playfield_motion,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MOTION_MODULE = REPO_ROOT / "src" / "qiuqiu" / "vision" / "playfield_motion.py"
BENCH_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "playfield_motion_bench.json"
)
IGNORED_E7 = Path(
    r"D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3\e7_frames"
)


def make_texture_frame(seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    height, width = EXPECTED_HEIGHT, EXPECTED_WIDTH
    fy = np.fft.fftfreq(height)[:, None]
    fx = np.fft.rfftfreq(width)[None, :]
    radius = np.sqrt(fy**2 + fx**2)
    amplitude = np.exp(-(((radius - 0.02) / 0.025) ** 2)) + 0.2 * np.exp(
        -(((radius - 0.07) / 0.02) ** 2)
    )
    noise = rng.normal(0.0, 1.0, (height, width // 2 + 1)) + 1j * rng.normal(
        0.0, 1.0, (height, width // 2 + 1)
    )
    field = np.fft.irfft2(noise * amplitude, s=(height, width)).astype(np.float32)
    field = (field - field.mean()) / field.std() * 35.0 + 128.0
    gray = np.clip(field, 0, 255).astype(np.uint8)
    return np.stack([gray, gray, gray], axis=2)


@pytest.fixture(scope="module")
def texture() -> np.ndarray:
    return make_texture_frame()


def roll_frame(frame: np.ndarray, dx: int, dy: int) -> np.ndarray:
    return np.roll(frame, shift=(dy, dx), axis=(0, 1))


def fourier_shift_frame(frame: np.ndarray, dx: float, dy: float) -> np.ndarray:
    height, width = frame.shape[:2]
    gray = frame[..., 0].astype(np.float32)
    spectrum = np.fft.rfft2(gray)
    ky = np.fft.fftfreq(height)[:, None]
    kx = np.fft.rfftfreq(width)[None, :]
    phase = np.exp(-2j * np.pi * (kx * dx + ky * dy))
    shifted = np.fft.irfft2(spectrum * phase, s=(height, width))
    gray_shifted = np.clip(shifted, 0, 255).astype(np.uint8)
    return np.stack([gray_shifted, gray_shifted, gray_shifted], axis=2)


def hud_observation(
    confidence: float = 0.90,
    *,
    state: MatchUiState = MatchUiState.IN_MATCH_HUD,
    timestamp_ms: float = 0.0,
) -> MatchStateObservation:
    return MatchStateObservation(
        timestamp_ms=timestamp_ms,
        state=state,
        confidence=confidence,
        reason=MatchStateReason.HUD_LAYOUT_MATCHED,
        evidence={},
    )


def angular_difference_deg(first: float, second: float) -> float:
    difference = abs(first - second) % 360.0
    return min(difference, 360.0 - difference)


def test_config_defaults_bounds_and_invalid_values() -> None:
    config = PlayfieldMotionConfig()
    assert config.safe_crop == (0.20, 0.78, 0.10, 0.88)
    assert config.downsample_factor == 4
    assert config.min_texture_std == 8.0
    assert config.min_contrast_range == 15.0
    assert config.min_confidence == 0.60
    assert config.min_peak_correlation == 0.10
    assert config.min_aligned_similarity == 0.90
    assert config.max_aligned_mean_abs_diff == 12.0
    assert config.max_displacement_px == 64.0
    assert config.zero_motion_epsilon_px == 0.10

    custom = PlayfieldMotionConfig(
        safe_crop=(0.15, 0.85, 0.12, 0.92),
        downsample_factor=2,
        min_texture_std=4.0,
        min_contrast_range=10.0,
        min_confidence=0.5,
        min_peak_correlation=0.05,
        min_aligned_similarity=0.80,
        max_aligned_mean_abs_diff=20.0,
        max_displacement_px=32.0,
        zero_motion_epsilon_px=0.05,
    )
    assert custom.downsample_factor == 2
    assert custom.safe_crop == (0.15, 0.85, 0.12, 0.92)

    invalid_payloads: list[dict[str, Any]] = [
        {"safe_crop": (0.2, 0.8, 0.1)},
        {"safe_crop": (0.5, 0.5, 0.1, 0.9)},
        {"safe_crop": (0.8, 0.2, 0.1, 0.9)},
        {"safe_crop": (-0.1, 0.8, 0.1, 0.9)},
        {"safe_crop": (0.2, 0.8, 0.7, 0.5)},
        {"safe_crop": (0.2, 0.8, 0.1, "0.9")},
        {"safe_crop": (0.2, True, 0.1, 0.9)},
        {"safe_crop": (0.49, 0.51, 0.49, 0.51)},
        {"downsample_factor": 0},
        {"downsample_factor": 9},
        {"downsample_factor": True},
        {"downsample_factor": 1.5},
        {"min_texture_std": 0.0},
        {"min_texture_std": -1.0},
        {"min_texture_std": float("nan")},
        {"min_texture_std": 300.0},
        {"min_contrast_range": 0.0},
        {"min_contrast_range": 300.0},
        {"min_confidence": -0.01},
        {"min_confidence": 1.01},
        {"min_confidence": True},
        {"min_peak_correlation": -0.1},
        {"min_peak_correlation": 1.1},
        {"min_aligned_similarity": -0.1},
        {"min_aligned_similarity": 1.1},
        {"max_aligned_mean_abs_diff": 0.0},
        {"max_aligned_mean_abs_diff": -1.0},
        {"max_displacement_px": 0.0},
        {"max_displacement_px": -1.0},
        {"max_displacement_px": 500.0},
        {"zero_motion_epsilon_px": -0.1},
        {"zero_motion_epsilon_px": 100.0},
        {"extra_field": 1},
    ]
    for payload in invalid_payloads:
        with pytest.raises(ValidationError):
            PlayfieldMotionConfig.model_validate(payload)


def test_invalid_frames_and_timestamps_fail_closed(texture: np.ndarray) -> None:
    good = texture
    invalid_cases: list[tuple[Any, MotionReason]] = [
        (None, MotionReason.INVALID_FRAME),
        ({"not": "array"}, MotionReason.INVALID_FRAME),
        (np.zeros((1080, 1920), dtype=np.uint8), MotionReason.INVALID_FRAME),
        (np.zeros((1080, 1920, 4), dtype=np.uint8), MotionReason.INVALID_FRAME),
        (np.zeros((1080, 1920, 3), dtype=np.float32), MotionReason.INVALID_FRAME),
        (
            np.zeros((720, 1280, 3), dtype=np.uint8),
            MotionReason.UNSUPPORTED_FRAME_GEOMETRY,
        ),
        (
            np.zeros((1080, 1280, 3), dtype=np.uint8),
            MotionReason.UNSUPPORTED_FRAME_GEOMETRY,
        ),
    ]
    for bad_frame, expected_reason in invalid_cases:
        for prev, curr in ((bad_frame, good), (good, bad_frame)):
            result = estimate_playfield_motion(prev, curr, 123, None)
            assert result.valid is False
            assert result.reason is expected_reason
            assert result.dx_px is None
            assert result.dy_px is None
            assert result.magnitude_px is None
            assert result.direction_deg is None
            assert result.direction_label is None
            assert result.confidence == 0.0
            assert result.timestamp_ms == 123
            assert result.elapsed_ms >= 0.0

    invalid_timestamps: list[Any] = [-1, True, 1.5, "0", float("nan"), float("inf")]
    for bad_timestamp in invalid_timestamps:
        result = estimate_playfield_motion(good, good, bad_timestamp, None)
        assert result.valid is False
        assert result.reason is MotionReason.INVALID_TIMESTAMP
        assert result.timestamp_ms is None
        assert result.dx_px is None
        assert result.confidence == 0.0

    result_zero = estimate_playfield_motion(good, good, 0, None)
    assert result_zero.valid is True
    assert result_zero.timestamp_ms == 0
    result_none = estimate_playfield_motion(good, good, None, None)
    assert result_none.valid is True
    assert result_none.timestamp_ms is None

    with pytest.raises(TypeError):
        estimate_playfield_motion(good, good, None, "bad-config")  # type: ignore[arg-type]


def test_zero_displacement_textured_frame_is_valid(
    texture: np.ndarray,
) -> None:
    original_prev = texture.copy()
    original_curr = texture.copy()
    result = estimate_playfield_motion(texture, texture, 42, None)
    assert result.valid is True
    assert result.reason is MotionReason.OK
    assert result.claim_scope == "background_translation_only"
    assert result.timestamp_ms == 42
    assert result.dx_px == 0.0
    assert result.dy_px == 0.0
    assert result.magnitude_px == 0.0
    assert result.direction_deg is None
    assert result.direction_label == "静止"
    assert result.confidence >= 0.6
    assert result.elapsed_ms >= 0.0
    assert result.evidence["confidence_measured"] >= 0.6
    assert result.evidence["aligned_similarity"] > 0.99
    assert np.array_equal(texture, original_prev)
    assert np.array_equal(texture, original_curr)
    assert "background" in DISPLACEMENT_CONVENTION
    assert "opposite" in DISPLACEMENT_CONVENTION

    dumped = result.model_dump(mode="json")
    assert set(dumped) == {
        "claim_scope",
        "valid",
        "reason",
        "timestamp_ms",
        "dx_px",
        "dy_px",
        "magnitude_px",
        "direction_deg",
        "direction_label",
        "confidence",
        "elapsed_ms",
        "evidence",
    }
    serialized = result.model_dump_json()
    for forbidden in ("frame_bgr", "image", "uid", "nickname", "D:\\\\"):
        assert forbidden not in serialized


@pytest.mark.parametrize(
    ("dx", "dy", "expected_label", "expected_angle"),
    [
        (8, 0, "右", 0.0),
        (8, 8, "右下", 45.0),
        (0, 8, "下", 90.0),
        (-8, 8, "左下", 135.0),
        (-10, 0, "左", 180.0),
        (-8, -8, "左上", 225.0),
        (0, -8, "上", 270.0),
        (8, -8, "右上", 315.0),
    ],
)
def test_integer_shifts_all_eight_directions_and_sign_convention(
    texture: np.ndarray,
    dx: int,
    dy: int,
    expected_label: str,
    expected_angle: float,
) -> None:
    current = roll_frame(texture, dx, dy)
    result = estimate_playfield_motion(texture, current, 7, None)
    assert result.valid is True
    assert result.reason is MotionReason.OK
    assert result.dx_px is not None
    assert result.dy_px is not None
    assert result.magnitude_px is not None
    assert result.direction_deg is not None
    assert abs(result.dx_px - dx) <= 1.2
    assert abs(result.dy_px - dy) <= 1.2
    expected_magnitude = float(np.hypot(dx, dy))
    assert abs(result.magnitude_px - expected_magnitude) <= 1.6
    assert result.direction_label == expected_label
    assert angular_difference_deg(result.direction_deg, expected_angle) <= 12.0
    if dx > 0:
        assert result.dx_px > 0.0
    if dx < 0:
        assert result.dx_px < 0.0
    if dy > 0:
        assert result.dy_px > 0.0
    if dy < 0:
        assert result.dy_px < 0.0
    assert result.confidence >= 0.6


@pytest.mark.parametrize(
    ("dx", "dy", "expected_label"),
    [
        (3.5, 2.25, "右下"),
        (-6.25, 1.5, "左"),
    ],
)
def test_subpixel_fourier_shift_estimation(
    texture: np.ndarray,
    dx: float,
    dy: float,
    expected_label: str,
) -> None:
    current = fourier_shift_frame(texture, dx, dy)
    result = estimate_playfield_motion(texture, current, None, None)
    assert result.valid is True
    assert result.dx_px is not None
    assert result.dy_px is not None
    assert abs(result.dx_px - dx) <= 1.0
    assert abs(result.dy_px - dy) <= 1.0
    assert result.direction_label == expected_label
    assert result.confidence >= 0.6


def test_low_texture_and_low_contrast_fail_closed(texture: np.ndarray) -> None:
    for level in (0, 128, 255):
        flat = np.full((EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), level, dtype=np.uint8)
        for prev, curr in ((flat, flat), (flat, texture), (texture, flat)):
            result = estimate_playfield_motion(prev, curr, None, None)
            assert result.valid is False
            assert result.reason is MotionReason.LOW_TEXTURE
            assert result.dx_px is None
            assert result.dy_px is None
            assert result.confidence == 0.0

    low_contrast = np.clip(
        (texture.astype(np.float32) - 128.0) * 0.2 + 128.0, 0, 255
    ).astype(np.uint8)
    contrast_config = PlayfieldMotionConfig(
        min_texture_std=1.0, min_contrast_range=60.0
    )
    low_result = estimate_playfield_motion(
        texture, low_contrast, None, contrast_config
    )
    assert low_result.valid is False
    assert low_result.reason is MotionReason.LOW_CONTRAST

    texture_config = PlayfieldMotionConfig(min_texture_std=200.0)
    high_texture = estimate_playfield_motion(
        texture, texture, None, texture_config
    )
    assert high_texture.reason is MotionReason.LOW_TEXTURE


def test_low_confidence_low_peak_and_true_threshold_boundaries(
    texture: np.ndarray,
) -> None:
    shifted = roll_frame(texture, 8, 0)
    low_confidence = PlayfieldMotionConfig(min_confidence=0.9999)
    result = estimate_playfield_motion(texture, shifted, None, low_confidence)
    assert result.valid is False
    assert result.reason is MotionReason.LOW_CORRELATION
    assert result.dx_px is None

    low_peak = PlayfieldMotionConfig(min_peak_correlation=0.9999)
    result_peak = estimate_playfield_motion(texture, shifted, None, low_peak)
    assert result_peak.valid is False
    assert result_peak.reason is MotionReason.LOW_PEAK_CORRELATION

    stricter_sim = PlayfieldMotionConfig(min_aligned_similarity=0.999999)
    changed = texture.copy()
    changed[400:450, 700:750] = 255
    result_sim = estimate_playfield_motion(texture, changed, None, stricter_sim)
    assert result_sim.valid is False
    assert result_sim.reason is MotionReason.SCENE_CHANGE

    strict_mad = PlayfieldMotionConfig(max_aligned_mean_abs_diff=0.01)
    subpixel = fourier_shift_frame(texture, 3.5, 2.25)
    result_mad = estimate_playfield_motion(texture, subpixel, None, strict_mad)
    assert result_mad.valid is False
    assert result_mad.reason is MotionReason.SCENE_CHANGE


def test_large_switch_white_flash_and_out_of_range_fail_closed(
    texture: np.ndarray,
) -> None:
    unrelated = make_texture_frame(seed=99)
    switched = estimate_playfield_motion(texture, unrelated, None, None)
    assert switched.valid is False
    assert switched.reason is MotionReason.LOW_CORRELATION
    assert switched.dx_px is None

    white = np.full((EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), 255, dtype=np.uint8)
    flash = estimate_playfield_motion(texture, white, None, None)
    assert flash.valid is False
    assert flash.reason is MotionReason.LOW_TEXTURE

    overlay = texture.copy()
    overlay[200:800, 500:1300] = 255
    overlay_result = estimate_playfield_motion(texture, overlay, None, None)
    assert overlay_result.valid is False
    assert overlay_result.dx_px is None

    too_far = estimate_playfield_motion(
        texture, roll_frame(texture, 80, 0), None, None
    )
    assert too_far.valid is False
    assert too_far.reason is MotionReason.DISPLACEMENT_OUT_OF_RANGE
    assert too_far.dx_px is None

    small_range = PlayfieldMotionConfig(max_displacement_px=4.0)
    out_of_small_range = estimate_playfield_motion(
        texture, roll_frame(texture, 8, 0), None, small_range
    )
    assert out_of_small_range.valid is False
    assert out_of_small_range.reason is MotionReason.DISPLACEMENT_OUT_OF_RANGE


def test_crop_excludes_hud_regions_and_respects_configurable_crop(
    texture: np.ndarray,
) -> None:
    shifted = roll_frame(texture, 8, 0)
    prev_out = texture.copy()
    curr_out = shifted.copy()
    outside_boxes = (
        (slice(0, 500), slice(1500, 1920)),  # top-right minimap/status
        (slice(0, 100), slice(0, 350)),  # top-left shield/mic/status
        (slice(1000, 1080), slice(0, 1920)),  # bottom edge
        (slice(500, 1000), slice(1600, 1920)),  # bottom-right buttons
    )
    for rows, cols in outside_boxes:
        prev_out[rows, cols] = (240, 240, 240)
        curr_out[rows, cols] = (10, 10, 10)

    clean_result = estimate_playfield_motion(texture, shifted, None, None)
    outside_result = estimate_playfield_motion(prev_out, curr_out, None, None)
    assert clean_result.valid is True
    assert outside_result.valid is True
    assert clean_result.evidence["crop_px"] == [384, 1496, 108, 948]
    assert outside_result.evidence["crop_px"] == clean_result.evidence["crop_px"]
    assert outside_result.dx_px == clean_result.dx_px
    assert outside_result.dy_px == clean_result.dy_px
    assert outside_result.direction_label == clean_result.direction_label
    assert outside_result.confidence == clean_result.confidence

    custom_crop = PlayfieldMotionConfig(safe_crop=(0.25, 0.75, 0.15, 0.85))
    custom_result = estimate_playfield_motion(
        texture, shifted, None, custom_crop
    )
    assert custom_result.valid is True
    assert custom_result.evidence["crop_px"] == [480, 1440, 162, 918]


def test_estimator_enforces_strictly_increasing_optional_timestamps(
    texture: np.ndarray,
) -> None:
    shifted = roll_frame(texture, 8, 0)
    estimator = PlayfieldMotionEstimator()
    assert estimator.config == PlayfieldMotionConfig()
    assert estimator.last_timestamp_ms is None
    first = estimator.estimate(texture, shifted, 1000)
    assert first.valid is True
    assert estimator.last_timestamp_ms == 1000
    second = estimator.estimate(texture, shifted, 1100)
    assert second.valid is True
    assert estimator.last_timestamp_ms == 1100

    same = estimator.estimate(texture, shifted, 1100)
    assert same.valid is False
    assert same.reason is MotionReason.TIMESTAMP_NON_MONOTONIC
    assert same.timestamp_ms == 1100
    assert same.dx_px is None
    assert estimator.last_timestamp_ms == 1100

    backwards = estimator.estimate(texture, shifted, 900)
    assert backwards.valid is False
    assert backwards.reason is MotionReason.TIMESTAMP_NON_MONOTONIC
    assert estimator.last_timestamp_ms == 1100

    invalid = estimator.estimate(texture, shifted, -1)
    assert invalid.reason is MotionReason.INVALID_TIMESTAMP
    assert estimator.last_timestamp_ms == 1100

    without_timestamp = estimator.estimate(texture, shifted, None)
    assert without_timestamp.valid is True
    assert estimator.last_timestamp_ms == 1100
    later = estimator.estimate(texture, shifted, 1200)
    assert later.valid is True
    assert estimator.last_timestamp_ms == 1200

    # Pure function is stateless; repeated timestamps are accepted.
    assert estimate_playfield_motion(texture, shifted, 1000, None).valid is True
    assert estimate_playfield_motion(texture, shifted, 1000, None).valid is True
    with pytest.raises(TypeError):
        PlayfieldMotionEstimator("bad")  # type: ignore[arg-type]


def test_motion_gate_requires_high_confidence_hud_and_valid_motion(
    texture: np.ndarray,
) -> None:
    shifted = roll_frame(texture, 8, 0)
    gate = MotionGate()
    result = gate.evaluate(
        texture,
        shifted,
        prev_hud=hud_observation(0.90),
        curr_hud=hud_observation(0.91),
        timestamp_ms=10,
    )
    assert result.usable is True
    assert result.reason is MotionGateReason.OK
    assert result.prev_hud_ok is True
    assert result.curr_hud_ok is True
    assert result.estimate is not None
    assert result.estimate.valid is True
    assert result.estimate.timestamp_ms == 10
    dumped = result.model_dump(mode="json")
    assert set(dumped) == {
        "usable",
        "reason",
        "prev_hud_ok",
        "curr_hud_ok",
        "estimate",
    }
    for forbidden_key in ("action", "command", "dispatch", "touch"):
        assert forbidden_key not in dumped

    prev_result = gate.evaluate(
        texture,
        shifted,
        prev_hud=hud_observation(0.90, state=MatchUiState.RESULT_OR_OVERLAY),
        curr_hud=hud_observation(0.90),
    )
    assert prev_result.usable is False
    assert prev_result.reason is MotionGateReason.PREV_NOT_HUD
    assert prev_result.estimate is None

    curr_menu = gate.evaluate(
        texture,
        shifted,
        prev_hud=hud_observation(0.90),
        curr_hud=hud_observation(0.90, state=MatchUiState.LOADING_OR_MENU),
    )
    assert curr_menu.usable is False
    assert curr_menu.reason is MotionGateReason.CURR_NOT_HUD
    assert curr_menu.estimate is None

    prev_low = gate.evaluate(
        texture,
        shifted,
        prev_hud=hud_observation(0.59),
        curr_hud=hud_observation(0.90),
    )
    assert prev_low.usable is False
    assert prev_low.reason is MotionGateReason.HUD_LOW_CONFIDENCE
    assert prev_low.prev_hud_ok is False

    curr_low = gate.evaluate(
        texture,
        shifted,
        prev_hud=hud_observation(0.90),
        curr_hud=hud_observation(0.59),
    )
    assert curr_low.usable is False
    assert curr_low.reason is MotionGateReason.HUD_LOW_CONFIDENCE
    assert curr_low.curr_hud_ok is False

    white = np.full((EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), 255, dtype=np.uint8)
    invalid_motion = gate.evaluate(
        texture,
        white,
        prev_hud=hud_observation(0.90),
        curr_hud=hud_observation(0.90),
    )
    assert invalid_motion.usable is False
    assert invalid_motion.reason is MotionGateReason.MOTION_INVALID
    assert invalid_motion.estimate is not None
    assert invalid_motion.estimate.valid is False

    with pytest.raises(TypeError):
        MotionGate(motion_config="bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        MotionGate(match_config="bad")  # type: ignore[arg-type]


def test_estimate_models_are_frozen_and_reject_extra_fields(
    texture: np.ndarray,
) -> None:
    result = estimate_playfield_motion(texture, texture, None, None)
    with pytest.raises(ValidationError):
        result.valid = False  # type: ignore[misc]
    data = result.model_dump(mode="json")
    data["extra_field"] = 1
    with pytest.raises(ValidationError):
        MotionEstimate.model_validate(data)

    gate_result = MotionGateResult(
        usable=False,
        reason=MotionGateReason.MOTION_INVALID,
        prev_hud_ok=True,
        curr_hud_ok=True,
    )
    with pytest.raises(ValidationError):
        gate_result.usable = True  # type: ignore[misc]
    gate_data = gate_result.model_dump(mode="json")
    gate_data["extra"] = 1
    with pytest.raises(ValidationError):
        MotionGateResult.model_validate(gate_data)


def test_real_m6a_keyframes_consistency_smoke() -> None:
    if not IGNORED_E7.is_dir():
        pytest.skip("ignored M6A real frames are not available")
    av = pytest.importorskip("av")

    def decode_first(name: str) -> np.ndarray:
        with av.open(str(IGNORED_E7 / name)) as container:
            for frame in container.decode(video=0):
                return frame.to_ndarray(format="bgr24")
        raise AssertionError("no decoded frame")

    hud_a = decode_first("01_match_hud_15s.png")
    hud_b = decode_first("02_match_hud_20s.png")
    overlay = decode_first("06_result_overlay_34s.png")
    stable_result = decode_first("07_result_screen_36s.png")
    queue = decode_first("00_queue_100_of_100.png")

    static_hud = estimate_playfield_motion(hud_a, hud_b, None, None)
    assert static_hud.valid is True
    assert static_hud.dx_px == 0.0
    assert static_hud.dy_px == 0.0
    assert static_hud.direction_label == "静止"

    for other in (overlay, stable_result, queue):
        rejected = estimate_playfield_motion(hud_a, other, None, None)
        assert rejected.valid is False
        assert rejected.dx_px is None

    overlay_to_stable = estimate_playfield_motion(
        overlay, stable_result, None, None
    )
    assert overlay_to_stable.valid is False
    assert overlay_to_stable.dx_px is None


def test_benchmark_json_has_honest_real_metrics_and_no_paths() -> None:
    assert BENCH_JSON.is_file()
    text = BENCH_JSON.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["benchmark"] == "M6D-playfield-motion"
    assert data["source"]["kind"] == "ignored_m6a_run3_h264"
    assert data["source"]["decoded_frames"] == 1774
    assert data["source"]["adjacent_pairs"] == 1773
    assert data["source"]["raw_media_committed"] is False
    assert data["interpretation"]["claim_scope"] == "background_translation_only"
    assert data["interpretation"]["character_displacement_claimed"] is False
    assert data["interpretation"]["camera_behavior_validated"] is False
    assert data["config"]["downsample_factor"] == 4
    assert data["config"]["safe_crop"] == [0.2, 0.78, 0.1, 0.88]
    assert data["config"]["min_confidence"] == 0.6
    assert data["config"]["min_aligned_similarity"] == 0.9
    assert data["config"]["max_displacement_px"] == 64.0

    labeling = data["labeling"]
    assert labeling["hud_first_frame"] == 346
    assert labeling["result_first_frame"] == 953
    assert labeling["frame_counts"] == {
        "other": 346,
        "hud": 607,
        "result": 821,
        "total": 1774,
    }
    assert labeling["pair_counts"] == {
        "other_other": 345,
        "hud_hud": 606,
        "result_result": 820,
        "transition": 2,
        "total": 1773,
    }

    overall = data["overall"]
    assert overall["pairs"] == 1773
    assert overall["valid"] == 1726
    assert overall["invalid"] == 47
    assert overall["valid_rate"] == 0.973491
    assert overall["reason_counts"] == {
        "low_correlation": 27,
        "ok": 1726,
        "scene_change_or_low_similarity": 20,
    }
    assert overall["valid_zero_motion_pairs"] == 1364
    assert overall["valid_nonzero_motion_pairs"] == 362
    assert overall["latency_ms"]["count"] == 1773
    assert overall["latency_ms"]["p50"] > 0.0
    assert overall["latency_ms"]["p95"] >= overall["latency_ms"]["p50"]

    segments = data["segments"]
    assert segments["hud_hud"]["pairs"] == 606
    assert segments["hud_hud"]["valid"] == 583
    assert segments["hud_hud"]["valid_zero_motion_pairs"] == 569
    assert segments["hud_hud"]["valid_nonzero_motion_pairs"] == 14
    assert segments["hud_hud"]["dx_px"]["p50"] == 0.0
    assert segments["result_result"]["pairs"] == 820
    assert segments["result_result"]["valid"] == 812
    assert segments["other_other"]["pairs"] == 345
    assert segments["other_other"]["valid"] == 331
    assert segments["transition"]["pairs"] == 2
    assert segments["transition"]["valid"] == 0
    assert segments["transition"]["invalid"] == 2

    assert data["hud_usable_for_motion"]["valid_pairs"] == 583
    assert data["hud_usable_for_motion"]["valid_rate"] == 0.962046
    switch_pairs = data["switch_pairs"]
    assert switch_pairs["total"] == 6
    assert switch_pairs["rejected"] == 6
    assert all(not item["valid"] for item in switch_pairs["results"])
    assert any(item["name"] == "hud_to_result_overlay" for item in switch_pairs["results"])
    assert all(
        item["reason"] in {"low_correlation", "scene_change_or_low_similarity"}
        for item in switch_pairs["results"]
    )

    observations = data["observations"]
    assert observations["hud_valid_nonzero_pairs"] == 14
    assert observations["hud_valid_nonzero_frame_range"] == [901, 947]
    assert observations["hud_valid_nonzero_direction_counts"] == {"右": 14}
    assert observations["hud_valid_nonzero_max_magnitude_px"] == 13.03
    assert "character" in observations["note"]

    for forbidden in ("D:\\\\", "Users", "artifacts", "match3_capture"):
        assert forbidden not in text
    assert len(data["limits"]) >= 4


def test_motion_module_imports_no_device_network_or_action_packages() -> None:
    forbidden_prefixes = (
        "socket",
        "subprocess",
        "urllib",
        "http",
        "requests",
        "httpx",
        "openai",
        "anthropic",
        "transformers",
        "torch",
        "llm",
        "av",
        "qiuqiu.device",
        "qiuqiu.speech",
        "qiuqiu.runtime",
        "qiuqiu.skills",
        "winsound",
        "sounddevice",
        "pyttsx3",
        "adb",
        "scrcpy",
    )
    tree = ast.parse(MOTION_MODULE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for module_name in imported:
        assert not module_name.startswith(forbidden_prefixes), (
            f"playfield_motion.py imports forbidden module {module_name}"
        )
