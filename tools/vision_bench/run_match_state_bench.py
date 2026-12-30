"""M6B offline benchmark for the conservative match-state classifier.

Reads the ignored M6A run3 H.264 video and its packet/timeline JSON (read-only;
raw media never committed), decodes every frame sequentially, runs
``ConservativeMatchStateClassifier`` and writes an anonymized aggregate JSON.

The benchmark labels come from M6A's ``video_timeline.json`` with a 1 ms
tolerance to account for its documented +/-1 frame boundary rounding, plus a
visual boundary audit:

* frame 346 (header elapsed 13193.386 ms) is the first HUD frame;
* frame 953 (header elapsed 33780.167 ms) is the result-overlay onset;
* frames 0..345 are pre-HUD other/loading/menu/queue pages;
* frames 346..952 are HUD (607 visual frames; frames 347..952 are the 606
  "core" frames matching the M6A document count);
* frames 953..1773 are result/overlay frames.

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\vision_bench\\run_match_state_bench.py
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import av
import numpy as np

from qiuqiu.vision.match_state import (
    EXPECTED_HEIGHT,
    EXPECTED_WIDTH,
    ConservativeMatchStateClassifier,
    MatchStateConfig,
)

DEFAULT_RUN_DIR = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3")
DEFAULT_OUTPUT = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "match_state_bench.json"
)
_EVENT_TOLERANCE_MS = 1.0
_M6A_DOCUMENTED_HUD_FRAMES = 606


def _first_index_at_or_after(
    elapsed_ms: list[float], target_ms: float, *, tolerance_ms: float = _EVENT_TOLERANCE_MS
) -> int:
    for index, value in enumerate(elapsed_ms):
        if value >= target_ms - tolerance_ms:
            return index
    raise ValueError(f"no frame at or after {target_ms} ms")


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    position = fraction * (len(sorted_values) - 1)
    lower = int(position)
    upper = min(len(sorted_values) - 1, lower + 1)
    if lower == upper:
        return round(sorted_values[lower], 2)
    weight = position - lower
    return round(
        sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight, 2
    )


def _latency_summary(values_ms: list[float]) -> dict[str, Any]:
    ordered = sorted(values_ms)
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 2) if ordered else 0.0,
        "p50_ms": _percentile(ordered, 0.50),
        "p95_ms": _percentile(ordered, 0.95),
        "max_ms": round(ordered[-1], 2) if ordered else 0.0,
        "mean_ms": round(statistics.mean(ordered), 2) if ordered else 0.0,
    }


def _state_counts(states: list[str]) -> dict[str, int]:
    return dict(sorted(Counter(states).items()))


def _confidence_summary(confidences: list[float]) -> dict[str, float] | None:
    if not confidences:
        return None
    return {
        "min": round(min(confidences), 4),
        "mean": round(statistics.mean(confidences), 4),
        "max": round(max(confidences), 4),
    }


def run_benchmark(run_dir: Path) -> dict[str, Any]:
    video_path = run_dir / "match3_capture.h264"
    packets_path = run_dir / "match3_capture_packets.jsonl"
    timeline_path = run_dir / "video_timeline.json"
    for required in (video_path, packets_path, timeline_path):
        if not required.is_file():
            raise FileNotFoundError(f"required ignored M6A artifact missing: {required.name}")

    packets = [
        json.loads(line)
        for line in packets_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    frame_meta = [packet for packet in packets if not packet.get("is_config")]
    elapsed_ms = [float(packet["header_elapsed_ms"]) for packet in frame_meta]
    if len(frame_meta) != 1774:
        raise ValueError(f"expected 1774 M6A run3 frames, found {len(frame_meta)}")

    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    events = {event["event"]: float(event["elapsed_ms"]) for event in timeline["events"]}
    queue_ms = events["queue_screen_visible"]
    queue_to_loading_ms = events["queue_to_loading_transition"]
    hud_first_ms = events["match_hud_first_visible"]
    result_overlay_ms = events["result_overlay_onset"]
    result_stable_ms = events["result_screen_stable"]

    hud_first_index = _first_index_at_or_after(elapsed_ms, hud_first_ms)
    result_first_index = _first_index_at_or_after(elapsed_ms, result_overlay_ms)
    stable_first_index = _first_index_at_or_after(elapsed_ms, result_stable_ms)
    queue_first_index = _first_index_at_or_after(elapsed_ms, queue_ms)
    loading_first_index = _first_index_at_or_after(elapsed_ms, queue_to_loading_ms)

    config = MatchStateConfig()
    classifier = ConservativeMatchStateClassifier(config)
    states: list[str] = []
    reasons: list[str] = []
    confidences: list[float] = []
    latencies_ms: list[float] = []

    container = av.open(str(video_path))
    try:
        stream = container.streams.video[0]
        decoded = 0
        for frame in container.decode(stream):
            if decoded >= len(frame_meta):
                raise ValueError("video has more frames than packet metadata")
            frame_bgr = frame.to_ndarray(format="bgr24")
            if frame_bgr.shape != (EXPECTED_HEIGHT, EXPECTED_WIDTH, 3):
                raise ValueError(f"unexpected frame shape {frame_bgr.shape}")
            start = time.perf_counter()
            observation = classifier.observe(frame_bgr, elapsed_ms[decoded])
            latencies_ms.append((time.perf_counter() - start) * 1000.0)
            states.append(observation.state.value)
            reasons.append(observation.reason.value)
            confidences.append(float(observation.confidence))
            decoded += 1
    finally:
        container.close()
    if decoded != len(frame_meta) or decoded != len(elapsed_ms):
        raise ValueError(f"decoded {decoded} frames, expected {len(frame_meta)}")

    def label_for(index: int) -> str:
        if index < hud_first_index:
            return "other"
        if index < result_first_index:
            return "hud"
        return "result"

    labels = [label_for(index) for index in range(decoded)]
    confusion: dict[str, dict[str, int]] = {}
    for label in ("other", "hud", "result"):
        confusion[label] = _state_counts(
            [states[i] for i in range(decoded) if labels[i] == label]
        )

    hud_indices = [i for i in range(decoded) if labels[i] == "hud"]
    core_hud_indices = [i for i in range(decoded) if hud_first_index < i < result_first_index]
    result_indices = [i for i in range(decoded) if labels[i] == "result"]
    other_indices = [i for i in range(decoded) if labels[i] == "other"]

    def segment(indices: list[int]) -> dict[str, Any]:
        return {
            "frames": len(indices),
            "states": _state_counts([states[i] for i in indices]),
            "reasons": dict(sorted(Counter(reasons[i] for i in indices).items())),
        }

    other_before_queue = [i for i in other_indices if i < queue_first_index]
    other_queue = [
        i for i in other_indices if queue_first_index <= i < loading_first_index
    ]
    other_loading = [i for i in other_indices if i >= loading_first_index]
    result_overlay = [i for i in result_indices if i < stable_first_index]
    result_stable = [i for i in result_indices if i >= stable_first_index]

    hud_accepted = sum(1 for i in hud_indices if states[i] == "in_match_hud")
    core_hud_accepted = sum(
        1 for i in core_hud_indices if states[i] == "in_match_hud"
    )
    result_false_hud = sum(1 for i in result_indices if states[i] == "in_match_hud")
    other_false_hud = sum(1 for i in other_indices if states[i] == "in_match_hud")
    result_detected = sum(
        1 for i in result_indices if states[i] == "result_or_overlay"
    )

    hud_confidences = [
        confidences[i] for i in hud_indices if states[i] == "in_match_hud"
    ]
    result_confidences = [
        confidences[i] for i in result_indices if states[i] == "result_or_overlay"
    ]

    return {
        "benchmark": "M6B-match-state-classifier",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "host": {
            "platform": platform.system(),
            "python": platform.python_version(),
            "numpy": np.__version__,
            "av": av.__version__,
        },
        "source": {
            "kind": "ignored_m6a_run3_h264",
            "width": EXPECTED_WIDTH,
            "height": EXPECTED_HEIGHT,
            "decoded_frames": decoded,
            "raw_media_committed": False,
        },
        "config": config.model_dump(),
        "labeling": {
            "source": "M6A video_timeline.json events with +/-1 frame boundary audit",
            "event_ms": {
                "queue_screen_visible": round(queue_ms, 2),
                "queue_to_loading_transition": round(queue_to_loading_ms, 2),
                "match_hud_first_visible": round(hud_first_ms, 2),
                "result_overlay_onset": round(result_overlay_ms, 2),
                "result_screen_stable": round(result_stable_ms, 2),
            },
            "boundary_indices": {
                "first_hud_frame": hud_first_index,
                "first_hud_elapsed_ms": round(elapsed_ms[hud_first_index], 3),
                "first_result_frame": result_first_index,
                "first_result_elapsed_ms": round(elapsed_ms[result_first_index], 3),
                "first_stable_result_frame": stable_first_index,
                "first_queue_frame": queue_first_index,
                "first_loading_frame": loading_first_index,
            },
            "audited_label_counts": {
                "other": len(other_indices),
                "hud": len(hud_indices),
                "result": len(result_indices),
                "total": decoded,
            },
            "m6a_documented_hud_frames": _M6A_DOCUMENTED_HUD_FRAMES,
            "hud_core_606_frames": len(core_hud_indices),
            "boundary_note": (
                "The rounded M6A timeline yields 606 core HUD frames (347..952) "
                "and is documented as 606; visual boundary audit includes the "
                "first HUD frame 346 (header elapsed 13193.386 ms) which is "
                "0.114 ms before the rounded event time, giving 607 visual HUD "
                "frames. Frame 953 is the result-overlay onset and is counted "
                "as result, not HUD. Both core-606 and visual-607 results are reported."
            ),
        },
        "overall": {
            "frames": decoded,
            "state_counts": _state_counts(states),
            "reason_counts": dict(sorted(Counter(reasons).items())),
            "confusion": confusion,
        },
        "metrics": {
            "hud_visual_frames": len(hud_indices),
            "hud_accepted": hud_accepted,
            "hud_accept_rate": round(hud_accepted / len(hud_indices), 6),
            "hud_core_606_frames": len(core_hud_indices),
            "hud_core_606_accepted": core_hud_accepted,
            "hud_core_606_accept_rate": round(
                core_hud_accepted / len(core_hud_indices), 6
            ),
            "result_frames": len(result_indices),
            "result_detected_as_result": result_detected,
            "result_detected_as_result_rate": round(
                result_detected / len(result_indices), 6
            ),
            "false_hud_on_result": result_false_hud,
            "other_frames": len(other_indices),
            "false_hud_on_other": other_false_hud,
            "hud_confidence": _confidence_summary(hud_confidences),
            "result_confidence": _confidence_summary(result_confidences),
        },
        "segments": {
            "other_before_queue": segment(other_before_queue),
            "other_queue": segment(other_queue),
            "other_loading": segment(other_loading),
            "hud": segment(hud_indices),
            "hud_core_606": segment(core_hud_indices),
            "result_overlay": segment(result_overlay),
            "result_stable": segment(result_stable),
        },
        "latency_ms": _latency_summary(latencies_ms),
        "limits": [
            "Only one short real match (single-player 极限大逃杀 迷雾危机, 20.6 s HUD, one skin/theme).",
            "Fixed 1920x1080 / 0 rotation / clean E0 runtime observations; other resolutions, skins, themes, modes or versions are not validated.",
            "Rules are conservative; unknown for frames without a matched signature is intentional fail-closed behavior.",
            "Classifier only reports HUD/result/other state; it does not detect entities, players, UID, coordinates, mode or actions.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M6B match-state classifier benchmark")
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    try:
        report = run_benchmark(args.run_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"benchmark_error: {exc}", file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    metrics = report["metrics"]
    print(
        f"frames={report['overall']['frames']} "
        f"hud={metrics['hud_accepted']}/{metrics['hud_visual_frames']} "
        f"hud_core={metrics['hud_core_606_accepted']}/{metrics['hud_core_606_frames']} "
        f"result_false_hud={metrics['false_hud_on_result']} "
        f"other_false_hud={metrics['false_hud_on_other']} "
        f"latency_p50={report['latency_ms']['p50_ms']}ms "
        f"latency_p95={report['latency_ms']['p95_ms']}ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
