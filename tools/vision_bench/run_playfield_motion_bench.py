"""M6D offline benchmark for the conservative playfield motion estimator.

Reads the ignored M6A run3 H.264 video and packet timeline (read-only; raw
media is never committed), decodes all 1774 frames sequentially, estimates
background translation for every adjacent pair with
``estimate_playfield_motion`` and writes an anonymized aggregate JSON.

Pair categories use the M6B boundary audit: frames 0..345 are pre-HUD
other/loading/menu/queue, frames 346..952 are HUD (607 frames), frame 953..1773
are result/overlay (821 frames). Adjacent pairs are therefore:
other-other (345), HUD-HUD (606), result-result (820), plus two cross-boundary
pairs (345->346 loading->HUD, 952->953 HUD->result overlay).

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\vision_bench\\run_playfield_motion_bench.py
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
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

from qiuqiu.vision.playfield_motion import (
    DISPLACEMENT_CONVENTION,
    EXPECTED_HEIGHT,
    EXPECTED_WIDTH,
    MotionEstimate,
    PlayfieldMotionConfig,
    estimate_playfield_motion,
)

DEFAULT_RUN_DIR = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3")
DEFAULT_OUTPUT = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "playfield_motion_bench.json"
)
_EVENT_TOLERANCE_MS = 1.0
_EXPECTED_FRAMES = 1774
# Known visual transitions in run3 used to count rejected switch frames.
_SWITCH_PAIRS: tuple[tuple[int, int, str], ...] = (
    (188, 189, "menu_to_light_transition"),
    (196, 197, "light_transition_to_queue"),
    (326, 327, "queue_to_loading"),
    (345, 346, "loading_to_first_hud"),
    (952, 953, "hud_to_result_overlay"),
    (960, 961, "result_overlay_to_stable_result"),
)


def _first_index_at_or_after(
    elapsed_ms: list[float],
    target_ms: float,
    *,
    tolerance_ms: float = _EVENT_TOLERANCE_MS,
) -> int:
    for index, value in enumerate(elapsed_ms):
        if value >= target_ms - tolerance_ms:
            return index
    raise ValueError(f"no frame at or after {target_ms} ms")


def _percentile(ordered: list[float], fraction: float) -> float:
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(len(ordered) - 1, lower + 1)
    if lower == upper:
        return round(ordered[lower], 3)
    weight = position - lower
    return round(
        ordered[lower] * (1.0 - weight) + ordered[upper] * weight, 3
    )


def _stats(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min": round(ordered[0], 3),
        "p50": _percentile(ordered, 0.50),
        "p95": _percentile(ordered, 0.95),
        "max": round(ordered[-1], 3),
        "mean": round(statistics.mean(ordered), 3),
    }


def _segment_summary(estimates: list[MotionEstimate]) -> dict[str, Any]:
    valid = [item for item in estimates if item.valid]
    invalid = [item for item in estimates if not item.valid]
    zero_motion = [
        item for item in valid if item.magnitude_px is not None and item.magnitude_px == 0.0
    ]
    nonzero_motion = [
        item for item in valid if item.magnitude_px is not None and item.magnitude_px > 0.0
    ]
    direction_counts = Counter(
        item.direction_label for item in valid if item.direction_label is not None
    )
    return {
        "pairs": len(estimates),
        "valid": len(valid),
        "valid_rate": round(len(valid) / len(estimates), 6) if estimates else 0.0,
        "reason_counts": dict(sorted(Counter(item.reason.value for item in estimates).items())),
        "dx_px": _stats(
            [float(item.dx_px) for item in valid if item.dx_px is not None]
        ),
        "dy_px": _stats(
            [float(item.dy_px) for item in valid if item.dy_px is not None]
        ),
        "magnitude_px": _stats(
            [float(item.magnitude_px) for item in valid if item.magnitude_px is not None]
        ),
        "confidence": _stats(
            [float(item.confidence) for item in valid if item.valid]
        ),
        "elapsed_ms": _stats([float(item.elapsed_ms) for item in estimates]),
        "valid_zero_motion_pairs": len(zero_motion),
        "valid_nonzero_motion_pairs": len(nonzero_motion),
        "valid_direction_counts": dict(sorted(direction_counts.items())),
        "invalid": len(invalid),
    }


def run_benchmark(run_dir: Path) -> dict[str, Any]:
    video_path = run_dir / "match3_capture.h264"
    packets_path = run_dir / "match3_capture_packets.jsonl"
    timeline_path = run_dir / "video_timeline.json"
    for required in (video_path, packets_path, timeline_path):
        if not required.is_file():
            raise FileNotFoundError(
                f"required ignored M6A artifact missing: {required.name}"
            )

    packets = [
        json.loads(line)
        for line in packets_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    frame_meta = [packet for packet in packets if not packet.get("is_config")]
    elapsed_ms = [float(packet["header_elapsed_ms"]) for packet in frame_meta]
    if len(frame_meta) != _EXPECTED_FRAMES:
        raise ValueError(
            f"expected {_EXPECTED_FRAMES} M6A run3 frames, found {len(frame_meta)}"
        )

    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    events = {
        event["event"]: float(event["elapsed_ms"]) for event in timeline["events"]
    }
    hud_first_index = _first_index_at_or_after(
        elapsed_ms, events["match_hud_first_visible"]
    )
    result_first_index = _first_index_at_or_after(
        elapsed_ms, events["result_overlay_onset"]
    )

    config = PlayfieldMotionConfig()
    estimates: list[tuple[int, int, MotionEstimate]] = []
    container = av.open(str(video_path))
    try:
        stream = container.streams.video[0]
        previous: np.ndarray | None = None
        decoded = 0
        for frame in container.decode(stream):
            if decoded >= len(frame_meta):
                raise ValueError("video has more frames than packet metadata")
            current = frame.to_ndarray(format="bgr24")
            if current.shape != (EXPECTED_HEIGHT, EXPECTED_WIDTH, 3):
                raise ValueError(f"unexpected frame shape {current.shape}")
            if previous is not None:
                timestamp_ms = round(elapsed_ms[decoded])
                estimate = estimate_playfield_motion(
                    previous, current, timestamp_ms, config
                )
                estimates.append((decoded - 1, decoded, estimate))
            previous = current
            decoded += 1
    finally:
        container.close()
    if decoded != len(frame_meta):
        raise ValueError(f"decoded {decoded} frames, expected {len(frame_meta)}")
    if len(estimates) != decoded - 1:
        raise ValueError("unexpected adjacent-pair count")

    def category(prev_index: int, curr_index: int) -> str:
        if curr_index < hud_first_index:
            return "other_other"
        if prev_index >= result_first_index:
            return "result_result"
        if prev_index >= hud_first_index and curr_index < result_first_index:
            return "hud_hud"
        return "transition"

    grouped: dict[str, list[MotionEstimate]] = {
        "other_other": [],
        "hud_hud": [],
        "result_result": [],
        "transition": [],
    }
    for prev_index, curr_index, estimate in estimates:
        grouped[category(prev_index, curr_index)].append(estimate)

    by_pair = {(prev_index, curr_index): estimate for prev_index, curr_index, estimate in estimates}
    switch_results: list[dict[str, Any]] = []
    for prev_index, curr_index, name in _SWITCH_PAIRS:
        estimate = by_pair.get((prev_index, curr_index))
        if estimate is None:
            raise ValueError(f"switch pair {prev_index}->{curr_index} missing")
        switch_results.append(
            {
                "name": name,
                "prev_frame": prev_index,
                "curr_frame": curr_index,
                "valid": estimate.valid,
                "reason": estimate.reason.value,
                "confidence": estimate.confidence,
                "aligned_similarity": estimate.evidence.get("aligned_similarity"),
                "aligned_mean_abs_diff": estimate.evidence.get(
                    "aligned_mean_abs_diff"
                ),
            }
        )

    all_estimates = [estimate for _, _, estimate in estimates]
    valid_all = [item for item in all_estimates if item.valid]
    zero_all = [
        item
        for item in valid_all
        if item.magnitude_px is not None and item.magnitude_px == 0.0
    ]
    nonzero_all = [
        item
        for item in valid_all
        if item.magnitude_px is not None and item.magnitude_px > 0.0
    ]
    latency = [float(item.elapsed_ms) for item in all_estimates]
    hud_nonzero = [
        (prev_index, curr_index, item)
        for prev_index, curr_index, item in estimates
        if prev_index >= hud_first_index
        and curr_index < result_first_index
        and item.valid
        and item.magnitude_px is not None
        and item.magnitude_px > 0.0
    ]
    result_nonzero = [
        item
        for prev_index, _curr_index, item in estimates
        if prev_index >= result_first_index
        and item.valid
        and item.magnitude_px is not None
        and item.magnitude_px > 0.0
    ]

    return {
        "benchmark": "M6D-playfield-motion",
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
            "adjacent_pairs": len(estimates),
            "raw_media_committed": False,
        },
        "config": config.model_dump(),
        "interpretation": {
            "claim_scope": "background_translation_only",
            "convention": DISPLACEMENT_CONVENTION,
            "character_displacement_claimed": False,
            "camera_behavior_validated": False,
        },
        "labeling": {
            "source": "M6B audited boundaries derived from M6A video_timeline.json (+/-1 ms)",
            "hud_first_frame": hud_first_index,
            "result_first_frame": result_first_index,
            "frame_counts": {
                "other": hud_first_index,
                "hud": result_first_index - hud_first_index,
                "result": decoded - result_first_index,
                "total": decoded,
            },
            "pair_counts": {
                "other_other": len(grouped["other_other"]),
                "hud_hud": len(grouped["hud_hud"]),
                "result_result": len(grouped["result_result"]),
                "transition": len(grouped["transition"]),
                "total": len(estimates),
            },
            "event_ms": {
                "match_hud_first_visible": round(
                    events["match_hud_first_visible"], 2
                ),
                "result_overlay_onset": round(events["result_overlay_onset"], 2),
                "result_screen_stable": round(events["result_screen_stable"], 2),
            },
        },
        "overall": {
            "pairs": len(estimates),
            "valid": len(valid_all),
            "valid_rate": round(len(valid_all) / len(estimates), 6),
            "invalid": len(estimates) - len(valid_all),
            "reason_counts": dict(
                sorted(Counter(item.reason.value for item in all_estimates).items())
            ),
            "valid_zero_motion_pairs": len(zero_all),
            "valid_nonzero_motion_pairs": len(nonzero_all),
            "latency_ms": _stats(latency),
            "valid_confidence": _stats([float(item.confidence) for item in valid_all]),
        },
        "segments": {
            name: _segment_summary(items) for name, items in grouped.items()
        },
        "hud_usable_for_motion": {
            "hud_frames": result_first_index - hud_first_index,
            "hud_adjacent_pairs": len(grouped["hud_hud"]),
            "valid_pairs": sum(1 for item in grouped["hud_hud"] if item.valid),
            "valid_rate": round(
                sum(1 for item in grouped["hud_hud"] if item.valid)
                / len(grouped["hud_hud"]),
                6,
            ),
        },
        "switch_pairs": {
            "definition": "visually audited M6A transitions (menu/light->queue->loading->HUD->result overlay->stable result)",
            "total": len(switch_results),
            "rejected": sum(1 for item in switch_results if not item["valid"]),
            "results": switch_results,
        },
        "observations": {
            "hud_valid_nonzero_pairs": len(hud_nonzero),
            "hud_valid_nonzero_frame_range": (
                [
                    min(item[0] for item in hud_nonzero),
                    max(item[1] for item in hud_nonzero),
                ]
                if hud_nonzero
                else None
            ),
            "hud_valid_nonzero_direction_counts": dict(
                sorted(
                    Counter(
                        item[2].direction_label
                        for item in hud_nonzero
                        if item[2].direction_label is not None
                    ).items()
                )
            ),
            "hud_valid_nonzero_max_magnitude_px": (
                max(item[2].magnitude_px or 0.0 for item in hud_nonzero)
                if hud_nonzero
                else 0.0
            ),
            "result_valid_nonzero_pairs": len(result_nonzero),
            "result_valid_nonzero_max_magnitude_px": (
                max(item.magnitude_px or 0.0 for item in result_nonzero)
                if result_nonzero
                else 0.0
            ),
            "note": (
                "No in-match input was sent during M6A; the "
                f"{len(hud_nonzero)} valid nonzero HUD pairs are concentrated "
                "in the opponent-visible / ball-activity window. They are small "
                "apparent shifts and must not be treated as character or camera "
                "displacement; foreground/ball/background animation can bias "
                "global phase correlation. MotionGate still requires both "
                "endpoints high-confidence HUD and treats the estimate only as "
                "background-translation evidence."
            ),
        },
        "limits": [
            "Only one short real match (single-player 极限大逃杀 迷雾危机, 20.6 s HUD, one skin/theme); short match had no character movement and mostly static camera.",
            "Background translation is not character displacement: camera-follow motion may be opposite to character motion; no ball/character detection or absolute position claim.",
            "Fixed 1920x1080 / 0 rotation clean-E0 observations; other resolutions, skins, themes, modes, versions and long matches are not validated.",
            "Conservative fail-closed thresholds reject HUD frame pairs affected by opponent/ball animation (see invalid reason counts); invalid does not imply no motion.",
            "Benchmark latency is offline single-machine observe() time; not end-to-end or real-time device latency.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="M6D playfield motion estimator benchmark"
    )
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
    overall = report["overall"]
    segments = report["segments"]
    print(
        f"pairs={overall['pairs']} valid={overall['valid']} "
        f"valid_rate={overall['valid_rate']} "
        f"hud_valid={segments['hud_hud']['valid']}/{segments['hud_hud']['pairs']} "
        f"switch_rejected={report['switch_pairs']['rejected']}/{report['switch_pairs']['total']} "
        f"latency_p50={overall['latency_ms']['p50']}ms "
        f"latency_p95={overall['latency_ms']['p95']}ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
