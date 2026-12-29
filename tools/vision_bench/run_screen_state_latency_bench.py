"""M3N latency/consistency benchmark for ``ConservativeScreenStateClassifier``.

The benchmark reads ignored real 1920x1080 PNG frames (read-only, streamed one
at a time so no raw images are stored or committed), compares the frozen
pre-M3N float32 feature extraction against the optimized uint8/int16 chunked
extraction, and writes an anonymized aggregate JSON report.

No device, network, or subprocess access is performed by the benchmark itself.
If no ignored frames are available, deterministic synthetic frames are used as
an explicitly labelled fallback.

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\vision_bench\\run_screen_state_latency_bench.py
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import av
import numpy as np
from numpy.typing import NDArray

from qiuqiu.vision.screen_state import (
    DEFAULT_MIN_CONFIDENCE,
    ConservativeScreenStateClassifier,
    ScreenObservation,
)

TARGET_WIDTH = 1920
TARGET_HEIGHT = 1080
DEFAULT_ARTIFACT_DIRS = (
    Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m3f"),
    Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m3h"),
    Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m2d"),
)
DEFAULT_OUTPUT = REPO_ROOT / "tools" / "vision_bench" / "results" / "screen_state_latency.json"
LEGACY_TAB_BOXES: dict[str, tuple[float, float, float, float]] = {
    "left": (0.10, 0.21, 0.025, 0.105),
    "middle": (0.23, 0.33, 0.025, 0.105),
    "right": (0.35, 0.47, 0.025, 0.105),
}
LEGACY_CENTER_BOX = (0.20, 0.80, 0.22, 0.80)


def _legacy_region_fraction(mask: NDArray[np.bool_], box: tuple[float, float, float, float]) -> float:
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


def legacy_extract_features(image: NDArray[np.uint8]) -> dict[str, Any]:
    """Frozen pre-M3N float32 implementation, kept only for benchmark comparison."""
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

    tab_fractions = {
        name: round(_legacy_region_fraction(tab_pale, box), 4)
        for name, box in LEGACY_TAB_BOXES.items()
    }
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
        "tab_pill_fractions": tab_fractions,
    }


class LegacyClassifier(ConservativeScreenStateClassifier):
    """Pre-M3N baseline classifier using the frozen float32 feature extractor."""

    @staticmethod
    def _extract_features(image: NDArray[np.uint8]) -> dict[str, Any]:
        return legacy_extract_features(image)


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return float(ordered[lower] + (ordered[upper] - ordered[lower]) * weight)


def _latency_summary(values: list[float]) -> dict[str, float]:
    return {
        "count": len(values),
        "p50_ms": round(_percentile(values, 0.50), 3),
        "p95_ms": round(_percentile(values, 0.95), 3),
        "min_ms": round(min(values), 3),
        "max_ms": round(max(values), 3),
        "mean_ms": round(statistics.fmean(values), 3),
    }


def _iter_png_paths(dirs: list[Path], max_frames: int) -> list[Path]:
    paths: list[Path] = []
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.png")):
            paths.append(path)
            if max_frames > 0 and len(paths) >= max_frames:
                return paths
    return paths


def _decode_frame(path: Path) -> NDArray[np.uint8] | None:
    try:
        with av.open(str(path)) as container:
            for frame in container.decode(video=0):
                array = frame.to_ndarray(format="bgr24")
                if array.shape == (TARGET_HEIGHT, TARGET_WIDTH, 3):
                    return np.ascontiguousarray(array)
                return None
    except Exception:  # noqa: BLE001 - unreadable/non-image artifacts are skipped
        return None
    return None


def _synthetic_frame(index: int) -> NDArray[np.uint8]:
    rng = np.random.default_rng(1200 + index)
    image = rng.integers(0, 256, size=(TARGET_HEIGHT, TARGET_WIDTH, 3), dtype=np.uint8)
    # Add broad flat areas so classified pages also occur in the fallback set.
    if index % 3 == 0:
        image[:] = np.array([51, 102, 204], dtype=np.uint8)  # warm lobby-like BGR
    elif index % 3 == 1:
        image[:] = np.array([166, 209, 204], dtype=np.uint8)  # pale settings-like
    return image


def _profile_steps(image: NDArray[np.uint8], repeats: int = 5) -> dict[str, float]:
    """Rough per-step timing of the optimized chunked loop on one frame."""
    height, _width = image.shape[:2]
    red_image = image[..., 2]
    green_image = image[..., 1]
    blue_image = image[..., 0]
    chunk_rows = 48
    groups = (
        "max_min_spread",
        "diffs_int16",
        "bright_pale",
        "cream",
        "warm",
        "teal",
        "navy",
        "count_nonzero",
        "channel_sums",
    )
    totals = {name: 0.0 for name in groups}
    for _ in range(repeats):
        for top in range(0, height, chunk_rows):
            bottom = min(height, top + chunk_rows)
            red = red_image[top:bottom]
            green = green_image[top:bottom]
            blue = blue_image[top:bottom]
            started = time.perf_counter()
            max_channel = np.maximum(np.maximum(red, green), blue)
            min_channel = np.minimum(np.minimum(red, green), blue)
            spread = max_channel - min_channel
            totals["max_min_spread"] += time.perf_counter() - started
            started = time.perf_counter()
            red_blue = np.subtract(red, blue, dtype=np.int16)
            red_green = np.subtract(red, green, dtype=np.int16)
            totals["diffs_int16"] += time.perf_counter() - started
            started = time.perf_counter()
            bright = max_channel >= 184
            pale = bright & (spread <= 45)
            totals["bright_pale"] += time.perf_counter() - started
            started = time.perf_counter()
            cream = pale & (red_blue >= 11) & (green > (blue + 7))
            totals["cream"] += time.perf_counter() - started
            started = time.perf_counter()
            warm = (red_green >= 16) & (red_blue >= 39) & (red >= 77)
            totals["warm"] += time.perf_counter() - started
            started = time.perf_counter()
            teal = (red_green <= -21) & (red_blue <= -8) & (green >= 77)
            totals["teal"] += time.perf_counter() - started
            started = time.perf_counter()
            navy = (red_blue <= -21) & (max_channel <= 101) & (blue >= 39)
            totals["navy"] += time.perf_counter() - started
            started = time.perf_counter()
            for mask in (bright, pale, cream, warm, teal, navy):
                int(np.count_nonzero(mask))
            totals["count_nonzero"] += time.perf_counter() - started
            started = time.perf_counter()
            int(red.sum(dtype=np.uint32))
            int(green.sum(dtype=np.uint32))
            int(blue.sum(dtype=np.uint32))
            totals["channel_sums"] += time.perf_counter() - started
    return {
        name: round(totals[name] * 1000.0 / repeats, 3)
        for name in groups
    }


def _new_bucket() -> dict[str, int]:
    return {"lobby": 0, "modes": 0, "rules": 0, "settings": 0, "training_tab": 0, "unknown": 0}


def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    frame_paths = _iter_png_paths([Path(p) for p in args.artifacts], args.max_frames)
    legacy = LegacyClassifier(min_confidence=DEFAULT_MIN_CONFIDENCE)
    optimized = ConservativeScreenStateClassifier(min_confidence=DEFAULT_MIN_CONFIDENCE)

    # Warm both implementations on a small synthetic frame (not timed).
    warm = np.zeros((360, 640, 3), dtype=np.uint8)
    legacy.observe(warm, 0.0)
    optimized.observe(warm, 0.0)

    baseline_ms: list[float] = []
    optimized_ms: list[float] = []
    exact_observation_matches = 0
    feature_matches = 0
    page_matches = 0
    confidence_matches = 0
    reason_matches = 0
    mismatches: list[dict[str, Any]] = []
    baseline_pages = _new_bucket()
    optimized_pages = _new_bucket()
    max_confidence_delta = 0.0
    frames_compared = 0
    first_frame: NDArray[np.uint8] | None = None
    source_label = "ignored_png_artifacts"

    def process_frame(frame: NDArray[np.uint8]) -> None:
        nonlocal exact_observation_matches, feature_matches, page_matches
        nonlocal confidence_matches, reason_matches, max_confidence_delta
        nonlocal frames_compared, first_frame
        if first_frame is None:
            first_frame = frame
        timestamp = 0.0
        started = time.perf_counter()
        old_observation: ScreenObservation = legacy.observe(frame, timestamp)
        baseline_ms.append((time.perf_counter() - started) * 1000.0)
        optimized_samples: list[float] = []
        new_observation: ScreenObservation | None = None
        for _ in range(args.repeats):
            started = time.perf_counter()
            new_observation = optimized.observe(frame, timestamp)
            optimized_samples.append((time.perf_counter() - started) * 1000.0)
        assert new_observation is not None
        optimized_ms.append(statistics.median(optimized_samples))

        old_features = old_observation.evidence.get("features")
        new_features = new_observation.evidence.get("features")
        feature_equal = old_features == new_features
        page_equal = old_observation.page is new_observation.page
        confidence_delta = abs(old_observation.confidence - new_observation.confidence)
        confidence_equal = old_observation.confidence == new_observation.confidence
        reason_equal = old_observation.evidence.get("reason") == new_observation.evidence.get("reason")
        exact_equal = old_observation == new_observation
        if feature_equal:
            feature_matches += 1
        if page_equal:
            page_matches += 1
        if confidence_equal:
            confidence_matches += 1
        if reason_equal:
            reason_matches += 1
        if exact_equal:
            exact_observation_matches += 1
        max_confidence_delta = max(max_confidence_delta, float(confidence_delta))
        baseline_pages[old_observation.page.value] = baseline_pages.get(old_observation.page.value, 0) + 1
        optimized_pages[new_observation.page.value] = optimized_pages.get(new_observation.page.value, 0) + 1
        frames_compared += 1
        if not (exact_equal and feature_equal and page_equal and confidence_equal):
            mismatch: dict[str, Any] = {
                "frame_index": frames_compared - 1,
                "baseline_page": old_observation.page.value,
                "optimized_page": new_observation.page.value,
                "baseline_confidence": old_observation.confidence,
                "optimized_confidence": new_observation.confidence,
                "feature_equal": feature_equal,
                "page_equal": page_equal,
                "confidence_equal": confidence_equal,
            }
            if not feature_equal and isinstance(old_features, dict) and isinstance(new_features, dict):
                mismatch["different_feature_keys"] = sorted(
                    key for key in old_features if old_features.get(key) != new_features.get(key)
                )
            mismatches.append(mismatch)

    for path in frame_paths:
        frame = _decode_frame(path)
        if frame is not None:
            process_frame(frame)

    if frames_compared == 0:
        source_label = "synthetic_fallback_no_ignored_frames"
        for index in range(max(1, args.synthetic_frames)):
            process_frame(_synthetic_frame(index))

    assert first_frame is not None
    step_profile = _profile_steps(first_frame, repeats=args.profile_repeats)
    baseline_summary = _latency_summary(baseline_ms)
    optimized_summary = _latency_summary(optimized_ms)
    speedup = {
        "p50": round(baseline_summary["p50_ms"] / optimized_summary["p50_ms"], 2)
        if optimized_summary["p50_ms"] > 0
        else 0.0,
        "p95": round(baseline_summary["p95_ms"] / optimized_summary["p95_ms"], 2)
        if optimized_summary["p95_ms"] > 0
        else 0.0,
    }
    report: dict[str, Any] = {
        "benchmark": "M3N-screen-state-latency",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "host": {
            "platform": platform.system(),  # anonymized: OS family only
            "python": platform.python_version(),
            "numpy": np.__version__,
            "av": av.__version__,
        },
        "frame_source": {
            "kind": source_label,
            "groups": ["m3f", "m3h", "m2d"] if source_label == "ignored_png_artifacts" else [],
            "resolution": [TARGET_WIDTH, TARGET_HEIGHT],
            "frames_compared": frames_compared,
            "raw_images_committed": False,
        },
        "configuration": {
            "baseline_version": "m3c-color-layout-v1",
            "min_confidence": DEFAULT_MIN_CONFIDENCE,
            "max_age_ms_gate_untouched": 500,
            "optimized_repeats_per_frame": args.repeats,
            "optimized_chunk_rows": 48,
        },
        "baseline": {
            "implementation": "frozen pre-M3N float32 normalized full-frame masks",
            "latency_ms": baseline_summary,
        },
        "optimized": {
            "implementation": "uint8/int16 exact integer comparisons, chunked row counts",
            "latency_ms": optimized_summary,
        },
        "speedup": speedup,
        "consistency": {
            "frames_compared": frames_compared,
            "exact_observation_matches": exact_observation_matches,
            "feature_dict_matches": feature_matches,
            "page_matches": page_matches,
            "confidence_matches": confidence_matches,
            "evidence_reason_matches": reason_matches,
            "mismatch_count": len(mismatches),
            "max_confidence_abs_delta": max_confidence_delta,
            "baseline_page_counts": baseline_pages,
            "optimized_page_counts": optimized_pages,
            "mismatches": mismatches[:10],
        },
        "step_profile_optimized_ms": step_profile,
        "notes": (
            "Baseline is a frozen copy of the pre-M3N float32 feature extractor kept "
            "only for this benchmark. Optimized implementation is exact (no sampling, "
            "no threshold changes); features and observations must match exactly. "
            "Latency numbers are single-machine wall-clock and vary with CPU load."
        ),
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifacts",
        action="append",
        default=None,
        help="ignored screenshot directory (repeatable); defaults to m3f/m3h/m2d",
    )
    parser.add_argument("--max-frames", type=int, default=0, help="0 means all eligible PNGs")
    parser.add_argument("--repeats", type=int, default=3, help="optimized timing repeats per frame")
    parser.add_argument("--profile-repeats", type=int, default=5)
    parser.add_argument("--synthetic-frames", type=int, default=16)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args(argv)
    if args.artifacts is None:
        args.artifacts = [str(path) for path in DEFAULT_ARTIFACT_DIRS]
    if args.max_frames < 0 or args.repeats < 1 or args.profile_repeats < 1:
        parser.error("max-frames must be >=0 and repeats must be >=1")
    report = run_benchmark(args)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    baseline = report["baseline"]["latency_ms"]
    optimized = report["optimized"]["latency_ms"]
    print(
        f"frames={report['frame_source']['frames_compared']} "
        f"baseline p50={baseline['p50_ms']}ms p95={baseline['p95_ms']}ms "
        f"optimized p50={optimized['p50_ms']}ms p95={optimized['p95_ms']}ms "
        f"mismatches={report['consistency']['mismatch_count']}"
    )
    if report["consistency"]["mismatch_count"] != 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
