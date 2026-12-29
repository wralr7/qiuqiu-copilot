import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

np = pytest.importorskip("numpy")

from qiuqiu.vision.screen_state import (
    BASELINE_VERSION,
    DEFAULT_MIN_CONFIDENCE,
    ConservativeScreenStateClassifier,
    ScreenPage,
)
from qiuqiu.world.models import GameUiState

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCH_JSON = REPO_ROOT / "tools" / "vision_bench" / "results" / "screen_state_latency.json"
IGNORED_DIRS = (
    Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m3f"),
    Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m3h"),
    Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m2d"),
)
LEGACY_TAB_BOXES = {
    "left": (0.10, 0.21, 0.025, 0.105),
    "middle": (0.23, 0.33, 0.025, 0.105),
    "right": (0.35, 0.47, 0.025, 0.105),
}
LEGACY_CENTER_BOX = (0.20, 0.80, 0.22, 0.80)
BOUNDARY_VALUES = [
    0,
    1,
    7,
    8,
    10,
    11,
    15,
    16,
    20,
    21,
    38,
    39,
    44,
    45,
    46,
    62,
    63,
    64,
    76,
    77,
    101,
    102,
    103,
    165,
    166,
    183,
    184,
    244,
    245,
    254,
    255,
]


def _legacy_region_fraction(mask: np.ndarray, box: tuple[float, float, float, float]) -> float:
    height, width = mask.shape
    x0, x1, y0, y1 = box
    left = max(0, min(width, round(x0 * width)))
    right = max(0, min(width, round(x1 * width)))
    top = max(0, min(height, round(y0 * height)))
    bottom = max(0, min(height, round(y1 * height)))
    region = mask[top:bottom, left:right]
    if region.size == 0:
        return 0.0
    return float(region.mean())


def _legacy_extract_features(image: np.ndarray) -> dict[str, Any]:
    """Frozen pre-M3N reference implementation copied verbatim for regression tests."""
    pixels = image.astype(np.float32) / 255.0
    blue = pixels[..., 0]
    green = pixels[..., 1]
    red = pixels[..., 2]
    max_channel = np.maximum(np.maximum(red, green), blue)
    min_channel = np.minimum(np.minimum(red, green), blue)
    spread = max_channel - min_channel
    bright = max_channel > 0.72
    low_sat = spread < 0.18
    pale = bright & low_sat
    cream = pale & (red > blue + 0.04) & (green > blue + 0.03)
    warm = (red > green + 0.06) & (red > blue + 0.15) & (red > 0.30)
    teal = (green > red + 0.08) & (blue > red + 0.03) & (green > 0.30)
    navy = (blue > red + 0.08) & (max_channel < 0.40) & (blue > 0.15)
    tab_pale = (max_channel > 0.65) & (spread < 0.25)
    return {
        "mean_rgb": {
            "r": round(float(red.mean()), 4),
            "g": round(float(green.mean()), 4),
            "b": round(float(blue.mean()), 4),
        },
        "bright_fraction": round(float(bright.mean()), 4),
        "pale_fraction": round(float(pale.mean()), 4),
        "cream_fraction": round(float(cream.mean()), 4),
        "center_pale_fraction": round(
            _legacy_region_fraction(pale, LEGACY_CENTER_BOX), 4
        ),
        "center_cream_fraction": round(
            _legacy_region_fraction(cream, LEGACY_CENTER_BOX), 4
        ),
        "warm_fraction": round(float(warm.mean()), 4),
        "teal_fraction": round(float(teal.mean()), 4),
        "navy_fraction": round(float(navy.mean()), 4),
        "tab_pill_fractions": {
            name: round(_legacy_region_fraction(tab_pale, box), 4)
            for name, box in LEGACY_TAB_BOXES.items()
        },
    }


class LegacyClassifier(ConservativeScreenStateClassifier):
    @staticmethod
    def _extract_features(image: np.ndarray) -> dict[str, Any]:
        return _legacy_extract_features(image)


def solid_rgb(red: int, green: int, blue: int, *, height: int = 360, width: int = 640) -> np.ndarray:
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[..., 0] = blue
    frame[..., 1] = green
    frame[..., 2] = red
    return frame


def _feature(observation, dotted: str):
    value: Any = observation.evidence["features"]
    for part in dotted.split("."):
        value = value[part]
    return value


@pytest.fixture(scope="module")
def optimized() -> ConservativeScreenStateClassifier:
    return ConservativeScreenStateClassifier()


@pytest.fixture(scope="module")
def legacy() -> LegacyClassifier:
    return LegacyClassifier()


def test_threshold_boundary_features_are_explicit_and_unchanged(
    optimized: ConservativeScreenStateClassifier,
) -> None:
    cases = [
        # (rgb, dotted feature, expected)
        ((183, 183, 183), "bright_fraction", 0.0),
        ((184, 184, 184), "bright_fraction", 1.0),
        ((184, 184, 184), "pale_fraction", 1.0),
        ((200, 155, 200), "pale_fraction", 1.0),  # spread 45
        ((200, 154, 200), "pale_fraction", 0.0),  # spread 46
        ((200, 197, 189), "cream_fraction", 1.0),  # r-b=11, g-b=8
        ((200, 196, 189), "cream_fraction", 0.0),  # g-b=7
        ((199, 197, 189), "cream_fraction", 0.0),  # r-b=10
        ((120, 104, 81), "warm_fraction", 1.0),  # r-g=16, r-b=39, r>=77
        ((120, 105, 81), "warm_fraction", 0.0),  # r-g=15
        ((120, 104, 82), "warm_fraction", 0.0),  # r-b=38
        ((76, 60, 37), "warm_fraction", 0.0),  # r=76 < 77
        ((77, 61, 38), "warm_fraction", 1.0),  # r=77 boundary
        ((60, 81, 68), "teal_fraction", 1.0),  # g-r=21, b-r=8, g>=77
        ((60, 80, 68), "teal_fraction", 0.0),  # g-r=20
        ((60, 81, 67), "teal_fraction", 0.0),  # b-r=7
        ((55, 76, 63), "teal_fraction", 0.0),  # g=76 < 77
        ((56, 77, 64), "teal_fraction", 1.0),  # g=77 boundary
        ((80, 80, 101), "navy_fraction", 1.0),  # max=101
        ((81, 81, 102), "navy_fraction", 0.0),  # max=102 (float32 0.4 not < 0.4)
        ((50, 50, 71), "navy_fraction", 1.0),
        ((17, 17, 38), "navy_fraction", 0.0),  # blue=38 < 39
        ((18, 18, 39), "navy_fraction", 1.0),  # blue=39 boundary
        ((166, 166, 166), "tab_pill_fractions.left", 1.0),  # max=166
        ((165, 165, 165), "tab_pill_fractions.left", 0.0),  # max=165
        ((220, 157, 220), "tab_pill_fractions.left", 1.0),  # spread=63
        ((220, 156, 220), "tab_pill_fractions.left", 0.0),  # spread=64
    ]
    for rgb, dotted, expected in cases:
        observation = optimized.observe(solid_rgb(*rgb), 0.0)
        assert _feature(observation, dotted) == expected, (rgb, dotted, observation.evidence["features"])


def test_non_chunk_aligned_heights_and_palette_frames_match_legacy(
    optimized: ConservativeScreenStateClassifier, legacy: LegacyClassifier
) -> None:
    rng = np.random.default_rng(20261230)
    palette = np.array(BOUNDARY_VALUES, dtype=np.uint8)
    for height, width in ((360, 640), (720, 1280), (1080, 1920)):
        frame = palette[rng.integers(0, len(palette), size=(height, width, 3))]
        old_obs = legacy.observe(frame, 123.5)
        new_obs = optimized.observe(frame, 123.5)
        assert new_obs == old_obs
        assert new_obs.evidence["features"] == _legacy_extract_features(frame)

    for value in BOUNDARY_VALUES:
        frame = solid_rgb(value, value, value)
        assert optimized.observe(frame, 0.0) == legacy.observe(frame, 0.0)


def test_read_only_frame_and_invalid_inputs_unchanged(
    optimized: ConservativeScreenStateClassifier,
) -> None:
    frame = solid_rgb(204, 102, 51)  # lobby-like warm color
    frame.setflags(write=False)
    before = frame.copy()
    observation = optimized.observe(frame, 10.0)
    assert np.array_equal(frame, before)
    assert observation.page is ScreenPage.LOBBY
    assert observation.ui_state is GameUiState.LOBBY
    assert observation.confidence >= 0.60

    for bad_frame in (
        None,
        "not-an-image",
        np.zeros((10, 10), dtype=np.uint8),
        np.zeros((360, 640, 4), dtype=np.uint8),
        np.zeros((360, 640, 3), dtype=np.float32),
    ):
        bad = optimized.observe(bad_frame, 0.0)
        assert bad.page is ScreenPage.UNKNOWN
        assert bad.ui_state is GameUiState.UNKNOWN
        assert bad.confidence == 0.0
        assert bad.evidence["reason"] == "invalid_frame"


def test_low_confidence_and_unknown_fail_closed_unchanged(
    optimized: ConservativeScreenStateClassifier,
) -> None:
    unknown = optimized.observe(solid_rgb(128, 128, 128), 0.0)
    assert unknown.page is ScreenPage.UNKNOWN
    assert unknown.confidence == 0.0
    assert unknown.evidence["reason"] == "no_rule_matched"

    borderline = np.full((360, 640, 3), 128, dtype=np.uint8)
    borderline[: round(360 * 0.6), : round(640 * 0.6)] = (51, 102, 204)  # BGR warm
    low = optimized.observe(borderline, 0.0)
    assert low.page is ScreenPage.UNKNOWN
    assert low.ui_state is GameUiState.UNKNOWN
    assert 0.0 < low.confidence < 0.60
    assert low.evidence["reason"] == "below_confidence_threshold"
    assert low.evidence["best_candidate"] == "lobby"

    strict = ConservativeScreenStateClassifier(min_confidence=0.99)
    strict_result = strict.observe(solid_rgb(204, 102, 51), 0.0)
    assert strict_result.page is ScreenPage.UNKNOWN
    assert strict_result.evidence["reason"] == "below_confidence_threshold"
    assert DEFAULT_MIN_CONFIDENCE == 0.60
    assert BASELINE_VERSION == "m3c-color-layout-v1"


def test_real_ignored_frames_match_legacy_exactly_if_present(
    optimized: ConservativeScreenStateClassifier, legacy: LegacyClassifier
) -> None:
    av = pytest.importorskip("av")

    def decode_first(path: Path) -> np.ndarray | None:
        try:
            with av.open(str(path)) as container:
                for frame in container.decode(video=0):
                    return frame.to_ndarray(format="bgr24")
        except (OSError, ValueError, av.error.FFmpegError):
            return None
        return None

    selected: list[np.ndarray] = []
    for directory in IGNORED_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.png")):
            array = decode_first(path)
            if array is not None and array.shape == (1080, 1920, 3):
                selected.append(array)
            if len(selected) >= 6:
                break
        if len(selected) >= 6:
            break
    if not selected:
        pytest.skip("no ignored 1920x1080 frames available for regression comparison")
    for frame in selected:
        old_obs = legacy.observe(frame, 0.0)
        new_obs = optimized.observe(frame, 0.0)
        assert new_obs == old_obs
        assert new_obs.evidence["features"] == _legacy_extract_features(frame)


def test_classifier_does_not_touch_network_device_subprocess_or_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qiuqiu.device.adb import AdbClient
    from qiuqiu.device.scrcpy import ScrcpySession
    from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController

    def forbidden(*_args, **_kwargs):
        raise AssertionError("real device / network / process / sleep access is forbidden")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(time, "sleep", forbidden)
    monkeypatch.setattr(AdbClient, "__init__", forbidden)
    monkeypatch.setattr(ScrcpySession, "__init__", forbidden)
    monkeypatch.setattr(ScrcpyTouchController, "__init__", forbidden)

    classifier = ConservativeScreenStateClassifier()
    observation = classifier.observe(solid_rgb(204, 102, 51), 0.0)
    assert observation.page is ScreenPage.LOBBY
    assert observation.ui_state is GameUiState.LOBBY


def test_committed_latency_benchmark_json_is_consistent_and_anonymized() -> None:
    assert BENCH_JSON.is_file(), f"missing benchmark result: {BENCH_JSON}"
    text = BENCH_JSON.read_text(encoding="utf-8")
    report = json.loads(text)
    assert report["benchmark"] == "M3N-screen-state-latency"
    assert report["frame_source"]["kind"] == "ignored_png_artifacts"
    assert report["frame_source"]["resolution"] == [1920, 1080]
    assert report["frame_source"]["frames_compared"] == 237
    assert report["frame_source"]["raw_images_committed"] is False
    assert report["configuration"]["min_confidence"] == 0.60
    assert report["configuration"]["max_age_ms_gate_untouched"] == 500

    consistency = report["consistency"]
    assert consistency["mismatch_count"] == 0
    assert consistency["exact_observation_matches"] == 237
    assert consistency["feature_dict_matches"] == 237
    assert consistency["page_matches"] == 237
    assert consistency["confidence_matches"] == 237
    assert consistency["max_confidence_abs_delta"] == 0.0
    assert consistency["baseline_page_counts"] == consistency["optimized_page_counts"]

    old = report["baseline"]["latency_ms"]
    new = report["optimized"]["latency_ms"]
    assert old["p50_ms"] > 200.0
    assert new["p50_ms"] < 100.0
    assert new["p95_ms"] < old["p95_ms"] / 2.0
    assert report["speedup"]["p50"] > 2.0
    assert report["speedup"]["p95"] > 2.0

    # Anonymized: no absolute paths, user directories, or raw image payloads.
    assert "D:\\" not in text
    assert "Users" not in text
    assert "base64" not in text
    assert set(report["step_profile_optimized_ms"]) >= {
        "max_min_spread",
        "diffs_int16",
        "channel_sums",
        "warm",
        "teal",
        "navy",
    }
