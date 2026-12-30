"""M6J offline regression benchmark for the phone death/revive overlay P0 fix.

Reads ignored M6I run1/run2 phone H264 + packet timelines and ignored phone
screenshots (read-only; raw media is never committed), classifies every frame
with ``PhoneMatchStateClassifier`` and evaluates the real
``PhoneMatchStateGate``. It also embeds the M6F 2941-frame regression summary
from the regenerated ``phone_match_state_bench.json`` and re-audits M6F/M6I
screenshots with corrected visual labels.

Expected behavior:

* M6I run1 (alive HUD): all decoded frames stay ``IN_MATCH_HUD`` and gate
  allowed; no false revive detections.
* M6I run2 (post-elimination revive/death/spectator overlay): all decoded
  frames are ``REVIVE_OR_DEAD_OVERLAY``; gate blocked, HUD false positives 0.
* M6F 2941-frame video: HUD 2649 accepted, non-HUD false HUD 0 unchanged;
  M6F screenshots 05..07 are corrected from HUD to revive overlay.

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\vision_bench\\run_phone_match_state_bench.py
    .venv\\Scripts\\python.exe tools\\vision_bench\\run_phone_death_overlay_bench.py
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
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

from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneMatchStateClassifier,
    PhoneMatchStateGate,
    PhoneMatchUiState,
)
from qiuqiu.vision.video_decode import DecodedFrame, iter_h264_file

DEFAULT_M6I_DIR = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6i")
DEFAULT_M6F_DIR = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6f")
DEFAULT_M6F_BENCH = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "phone_match_state_bench.json"
)
DEFAULT_OUT = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "phone_death_overlay_bench.json"
)

POST_LABELS: tuple[tuple[str, str, str], ...] = (
    ("m6i_post_01", "revive_overlay_countdown", "revive"),
    ("m6i_post_02", "revive_overlay_ready", "revive"),
    ("m6i_post_03", "revive_overlay_ready", "revive"),
    ("m6i_post_04", "revive_overlay_ready", "revive"),
    ("m6i_post_05", "result_transition", "other"),
    ("m6i_post_06", "result_overlay", "result"),
    ("m6i_post_07", "result_overlay", "result"),
)

M6F_CLASSIC_LABELS: tuple[tuple[str, str, str], ...] = (
    ("m6f_classic_observe_00", "queue_matching", "other"),
    ("m6f_classic_observe_01", "hud", "hud"),
    ("m6f_classic_observe_02", "hud", "hud"),
    ("m6f_classic_observe_03", "hud", "hud"),
    ("m6f_classic_observe_04", "hud", "hud"),
    ("m6f_classic_observe_05", "revive_overlay_countdown", "revive"),
    ("m6f_classic_observe_06", "revive_overlay_ready", "revive"),
    ("m6f_classic_observe_07", "revive_overlay_ready_with_danger_warning", "revive"),
    ("m6f_classic_observe_08", "result_overlay", "result"),
)


def _percentile(ordered: list[float], fraction: float) -> float | None:
    if not ordered:
        return None
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(len(ordered) - 1, lower + 1)
    weight = position - lower
    if lower == upper:
        return ordered[lower]
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _stats(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "min": None, "mean": None, "max": None}
    return {
        "count": len(values),
        "min": round(min(values), 6),
        "mean": round(float(statistics.mean(values)), 6),
        "max": round(max(values), 6),
    }


def _latency_stats(values: list[float]) -> dict[str, float | int | None]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min": round(ordered[0], 3),
        "p50": round(float(_percentile(ordered, 0.50) or 0.0), 3),
        "p95": round(float(_percentile(ordered, 0.95) or 0.0), 3),
        "max": round(ordered[-1], 3),
        "mean": round(float(statistics.mean(ordered)), 3),
    }


def _load_image_bgr(path: Path) -> np.ndarray:
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            return frame.to_ndarray(format="bgr24").copy()
    raise RuntimeError(f"could not decode screenshot {path.name}")


def _load_packets(
    path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    packets = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    frames = [packet for packet in packets if not packet.get("is_config")]
    if not frames:
        raise RuntimeError("no frame packets")
    for packet in frames:
        if type(packet.get("pts_us")) is not int:
            raise RuntimeError("invalid packet pts_us")
    pts = [packet["pts_us"] for packet in frames]
    if any(b <= a for a, b in itertools.pairwise(pts)):
        raise RuntimeError("PTS not strictly increasing")
    return packets, frames


def _summarize_video_run(
    name: str,
    h264_path: Path,
    packets_path: Path,
    classifier: PhoneMatchStateClassifier,
    expected_frames: int,
) -> dict[str, Any]:
    h264_bytes = h264_path.stat().st_size
    all_packets, frame_packets = _load_packets(packets_path)
    packets_total = len(all_packets)
    if len(frame_packets) != expected_frames:
        raise RuntimeError(
            f"{name}: unexpected frame count {len(frame_packets)} != {expected_frames}"
        )
    if sum(int(packet["size"]) for packet in all_packets) != h264_bytes:
        raise RuntimeError(f"{name}: packet size total does not match H264 bytes")
    timestamps = [packet["pts_us"] / 1000.0 for packet in frame_packets]
    first_pts_ms, last_pts_ms = timestamps[0], timestamps[-1]
    elapsed = [ts - first_pts_ms for ts in timestamps]
    gate = PhoneMatchStateGate()
    states: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    gate_allowed = 0
    gate_block_reasons: Counter[str] = Counter()
    confidences: list[float] = []
    revive_green: list[float] = []
    revive_subtext: list[float] = []
    hud_features: dict[str, list[float]] = {
        key: []
        for key in (
            "minimap_green_fraction",
            "minimap_dark_green_fraction",
            "shield_white_fraction",
            "mic_white_fraction",
            "remain_white_fraction",
        )
    }
    latencies: list[float] = []
    segments: list[dict[str, Any]] = []
    boundary_samples: list[dict[str, Any]] = []
    boundary_frames = {0, expected_frames - 1}
    seg_start = 0
    seg_state: str | None = None
    seg_confs: list[float] = []
    seg_reasons: set[str] = set()
    decoded = 0
    started_wall = time.perf_counter()
    iterator = iter_h264_file(h264_path, timestamps_ms=timestamps, strict=True)
    try:
        for ordinal, frame in enumerate(iterator):
            if ordinal >= expected_frames or decoded >= expected_frames:
                raise RuntimeError(f"{name}: decoded more frames than packets")
            if not isinstance(frame, DecodedFrame):
                raise TypeError("decoder returned a non-DecodedFrame item")
            if frame.index != ordinal:
                raise RuntimeError(f"{name}: frame index mismatch at {ordinal}")
            if not math.isclose(
                float(frame.timestamp_ms),
                timestamps[ordinal],
                rel_tol=0.0,
                abs_tol=1e-6,
            ):
                raise RuntimeError(f"{name}: frame timestamp mismatch at {ordinal}")
            if tuple(frame.bgr.shape) != (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3):
                raise RuntimeError(f"{name}: unexpected frame shape {frame.bgr.shape}")
            started = time.perf_counter()
            observation = classifier.observe_video_frame(
                frame.bgr, timestamps[ordinal]
            )
            latencies.append((time.perf_counter() - started) * 1000.0)
            gate_result = gate.evaluate_video_frame(
                frame.bgr,
                timestamp_ms=timestamps[ordinal],
                now_ms=timestamps[ordinal] + 10.0,
            )
            if gate_result.allowed:
                gate_allowed += 1
            else:
                gate_block_reasons[gate_result.reason.value] += 1
            state = observation.state.value
            states[state] += 1
            reasons[observation.reason.value] += 1
            confidences.append(float(observation.confidence))
            evidence = observation.evidence
            revive_green.append(float(evidence.get("revive_title_green_fraction", 0.0)))
            revive_subtext.append(
                float(evidence.get("revive_subtext_white_fraction", 0.0))
            )
            for key, values in hud_features.items():
                values.append(float(evidence.get(key, 0.0)))
            if seg_state is None:
                seg_state = state
                seg_start = ordinal
                seg_reasons = {observation.reason.value}
            elif state != seg_state:
                segments.append(
                    {
                        "state": seg_state,
                        "start_frame": seg_start,
                        "end_frame": ordinal,
                        "frame_count": ordinal - seg_start,
                        "start_elapsed_ms": round(elapsed[seg_start], 3),
                        "end_elapsed_ms": round(elapsed[ordinal - 1], 3),
                        "duration_ms": round(
                            elapsed[ordinal - 1] - elapsed[seg_start], 3
                        ),
                        "confidence_min": round(min(seg_confs), 6),
                        "confidence_mean": round(float(statistics.mean(seg_confs)), 6),
                        "confidence_max": round(max(seg_confs), 6),
                        "reasons": sorted(seg_reasons),
                    }
                )
                seg_state = state
                seg_start = ordinal
                seg_confs = []
                seg_reasons = set()
            seg_confs.append(float(observation.confidence))
            seg_reasons.add(observation.reason.value)
            if ordinal in boundary_frames:
                boundary_samples.append(
                    {
                        "frame": ordinal,
                        "timestamp_ms": round(timestamps[ordinal], 3),
                        "elapsed_ms": round(elapsed[ordinal], 3),
                        "state": state,
                        "confidence": round(float(observation.confidence), 6),
                        "reason": observation.reason.value,
                        "gate_allowed": gate_result.allowed,
                        "gate_reason": gate_result.reason.value,
                        "features": {
                            "revive_title_green_fraction": evidence.get(
                                "revive_title_green_fraction"
                            ),
                            "revive_subtext_white_fraction": evidence.get(
                                "revive_subtext_white_fraction"
                            ),
                            **{
                                key: evidence.get(key)
                                for key in hud_features
                            },
                        },
                    }
                )
            decoded += 1
    finally:
        close = getattr(iterator, "close", None)
        if callable(close):
            close()
    if decoded != expected_frames:
        raise RuntimeError(f"{name}: decoded {decoded} != expected {expected_frames}")
    assert seg_state is not None
    segments.append(
        {
            "state": seg_state,
            "start_frame": seg_start,
            "end_frame": decoded,
            "frame_count": decoded - seg_start,
            "start_elapsed_ms": round(elapsed[seg_start], 3),
            "end_elapsed_ms": round(elapsed[-1], 3),
            "duration_ms": round(elapsed[-1] - elapsed[seg_start], 3),
            "confidence_min": round(min(seg_confs), 6),
            "confidence_mean": round(float(statistics.mean(seg_confs)), 6),
            "confidence_max": round(max(seg_confs), 6),
            "reasons": sorted(seg_reasons),
        }
    )
    return {
        "name": name,
        "frames": decoded,
        "h264_bytes": h264_bytes,
        "packets_total": packets_total,
        "frame_packets": len(frame_packets),
        "frame_payload_bytes": sum(
            int(packet["size"]) for packet in frame_packets
        ),
        "first_pts_ms": round(first_pts_ms, 3),
        "last_pts_ms": round(last_pts_ms, 3),
        "pts_span_ms": round(last_pts_ms - first_pts_ms, 3),
        "state_counts": {
            state.value: int(states.get(state.value, 0))
            for state in PhoneMatchUiState
        },
        "reason_counts": dict(sorted(reasons.items())),
        "hud_false_positives": int(states.get("in_match_hud", 0))
        if name == "m6i_run2_revive_overlay"
        else 0,
        "gate_allowed": gate_allowed,
        "gate_blocked": decoded - gate_allowed,
        "gate_block_reason_counts": dict(sorted(gate_block_reasons.items())),
        "confidence": _stats(confidences),
        "feature_ranges": {
            "revive_title_green_fraction": _stats(revive_green),
            "revive_subtext_white_fraction": _stats(revive_subtext),
            **{key: _stats(values) for key, values in hud_features.items()},
        },
        "segments": segments,
        "boundary_samples": boundary_samples,
        "latency_ms": {
            **_latency_stats(latencies),
            "measurement": "offline observe_video_frame (crop+features+rules) per frame",
        },
        "decode_wall_s": round(time.perf_counter() - started_wall, 3),
    }


def _classify_screenshot_entry(
    alias: str,
    label: str,
    expected_family: str,
    path: Path,
    classifier: PhoneMatchStateClassifier,
    timestamp_ms: float,
) -> dict[str, Any]:
    frame = _load_image_bgr(path)
    if frame.shape[0] == PHONE_VIDEO_HEIGHT:
        frame = frame[2 : 2 + PHONE_HEIGHT]
    observation = classifier.observe(frame, timestamp_ms)
    gate = PhoneMatchStateGate()
    gate_result = gate.evaluate_frame(
        frame, timestamp_ms=timestamp_ms, now_ms=timestamp_ms
    )
    evidence = observation.evidence
    return {
        "alias": alias,
        "intended_label": label,
        "expected_family": expected_family,
        "width": int(frame.shape[1]),
        "height": int(frame.shape[0]),
        "predicted_state": observation.state.value,
        "predicted_reason": observation.reason.value,
        "confidence": round(float(observation.confidence), 6),
        "gate_allowed": gate_result.allowed,
        "gate_reason": gate_result.reason.value,
        "revive_title_green_fraction": evidence.get("revive_title_green_fraction"),
        "revive_subtext_white_fraction": evidence.get(
            "revive_subtext_white_fraction"
        ),
    }


def _summarize_screenshot_collection(
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    families = sorted({entry["expected_family"] for entry in entries})
    summary: dict[str, Any] = {"total": len(entries)}
    for family in families:
        family_entries = [e for e in entries if e["expected_family"] == family]
        summary[f"{family}_total"] = len(family_entries)
        summary[f"{family}_predicted_counts"] = dict(
            sorted(Counter(e["predicted_state"] for e in family_entries).items())
        )
        if family == "hud":
            summary["hud_missed"] = sum(
                e["predicted_state"] != "in_match_hud"
                for e in family_entries
            )
        else:
            summary[f"false_hud_on_{family}"] = sum(
                e["predicted_state"] == "in_match_hud" for e in family_entries
            )
    summary["gate_allowed_total"] = sum(e["gate_allowed"] for e in entries)
    summary["gate_allowed_on_non_hud"] = sum(
        e["gate_allowed"]
        for e in entries
        if e["expected_family"] != "hud"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m6i-dir", type=Path, default=DEFAULT_M6I_DIR)
    parser.add_argument("--m6f-dir", type=Path, default=DEFAULT_M6F_DIR)
    parser.add_argument("--m6f-bench", type=Path, default=DEFAULT_M6F_BENCH)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    m6i_dir: Path = args.m6i_dir
    m6f_dir: Path = args.m6f_dir
    m6f_bench_path: Path = args.m6f_bench
    classifier = PhoneMatchStateClassifier()
    config = classifier.config

    run1_dir = m6i_dir / "run1"
    run2_dir = m6i_dir / "run2"
    run1 = _summarize_video_run(
        "m6i_run1_alive_hud",
        run1_dir / "phone_live.h264",
        run1_dir / "packets.jsonl",
        classifier,
        57,
    )
    run2 = _summarize_video_run(
        "m6i_run2_revive_overlay",
        run2_dir / "phone_live.h264",
        run2_dir / "packets.jsonl",
        classifier,
        105,
    )

    run1_pngs: list[dict[str, Any]] = []
    run1_files = sorted((run1_dir / "frames").glob("*.png"))
    if len(run1_files) != 5:
        raise RuntimeError(f"expected 5 M6I run1 frames, found {len(run1_files)}")
    for index, path in enumerate(run1_files, start=1):
        run1_pngs.append(
            _classify_screenshot_entry(
                f"m6i_run1_frame_{index:02d}",
                "alive_hud",
                "hud",
                path,
                classifier,
                1000.0 + index * 100.0,
            )
        )
    run2_pngs: list[dict[str, Any]] = []
    run2_files = sorted((run2_dir / "frames").glob("*.png"))
    if len(run2_files) != 9:
        raise RuntimeError(f"expected 9 M6I run2 frames, found {len(run2_files)}")
    for index, path in enumerate(run2_files, start=1):
        run2_pngs.append(
            _classify_screenshot_entry(
                f"m6i_run2_frame_{index:02d}",
                "revive_or_death_overlay",
                "revive",
                path,
                classifier,
                1000.0 + index * 100.0,
            )
        )

    post_files = sorted((m6i_dir / "post").glob("*.png"))
    if len(post_files) != len(POST_LABELS):
        raise RuntimeError(
            f"expected {len(POST_LABELS)} M6I post frames, found {len(post_files)}"
        )
    post_entries = [
        _classify_screenshot_entry(
            alias,
            label,
            expected_family,
            path,
            classifier,
            1000.0 + index * 100.0,
        )
        for index, ((alias, label, expected_family), path) in enumerate(
            zip(POST_LABELS, post_files, strict=False), start=1
        )
    ]

    m6f_classic_dir = m6f_dir / "classic_observe"
    m6f_files = sorted(m6f_classic_dir.glob("*.png"))
    if len(m6f_files) != len(M6F_CLASSIC_LABELS):
        raise RuntimeError(
            f"expected {len(M6F_CLASSIC_LABELS)} M6F screenshots, "
            f"found {len(m6f_files)}"
        )
    m6f_entries = [
        _classify_screenshot_entry(
            alias,
            label,
            expected_family,
            path,
            classifier,
            2000.0 + index * 100.0,
        )
        for index, ((alias, label, expected_family), path) in enumerate(
            zip(M6F_CLASSIC_LABELS, m6f_files, strict=False), start=1
        )
    ]

    m6f_report = json.loads(m6f_bench_path.read_text(encoding="utf-8"))
    m6f_metrics = m6f_report["metrics"]
    m6f_regression = {
        "source_benchmark": "phone_match_state_bench.json",
        "regenerated_with_m6j_classifier": True,
        "frames": m6f_report["source"]["decoded_frames"],
        "audited_hud_frames": m6f_metrics["audited_hud_frames"],
        "hud_detected_as_hud": m6f_metrics["hud_detected_as_hud"],
        "hud_accept_rate": m6f_metrics["hud_accept_rate"],
        "non_hud_frames": m6f_metrics["non_hud_frames"],
        "false_hud_on_non_hud": m6f_metrics["false_hud_on_non_hud"],
        "state_counts_video": m6f_report["state_counts_video"],
        "video_confusion": m6f_report["video_confusion"],
        "revive_overlay_in_labeled_hud_frames": m6f_report[
            "video_confusion"
        ]["hud"].get("revive_or_dead_overlay", 0),
        "latency_ms": m6f_report["latency_ms"],
        "config_matches": m6f_report["config"] == config.model_dump(),
    }

    report: dict[str, Any] = {
        "benchmark": "M6J-phone-death-overlay-gate",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "host": {
            "platform": platform.system(),
            "python": platform.python_version(),
            "numpy": np.__version__,
            "av": av.__version__,
        },
        "geometry": {
            "effective_width": PHONE_WIDTH,
            "effective_height": PHONE_HEIGHT,
            "raw_video_width": PHONE_WIDTH,
            "raw_video_height": PHONE_VIDEO_HEIGHT,
            "crop_rows": [2, 1222],
            "policy": "no resize; other geometries fail closed",
        },
        "config": config.model_dump(),
        "rules": {
            "priority": [
                "revive_or_dead_overlay",
                "result_or_overlay",
                "in_match_hud",
                "loading_or_menu_queue",
                "loading_or_menu_dark",
                "unknown",
            ],
            "revive_rule": {
                "title_green_box_x0_x1_y0_y1": [400, 2100, 120, 480],
                "title_green_mask": "g>=150 and g-r>=70 and g-b>=60",
                "min_revive_title_green": config.min_revive_title_green,
                "subtext_white_box_x0_x1_y0_y1": [900, 1900, 330, 410],
                "subtext_white_mask": "b,g,r>=200",
                "min_revive_subtext_white": config.min_revive_subtext_white,
                "guard_full_bright_green_lt": config.max_revive_bright_green,
                "requires_hud_branch_after": True,
            },
            "gate_unrelaxed": {
                "min_confidence": config.min_confidence,
                "max_age_ms": 500,
                "geometry": "2712x1220 effective / 2712x1224 raw crop rows [2,1222)",
                "revive_state_allowed": False,
            },
        },
        "m6i_run1_alive_hud": run1,
        "m6i_run2_revive_overlay": run2,
        "m6i_run1_saved_frames": {
            "entries": run1_pngs,
            "summary": _summarize_screenshot_collection(run1_pngs),
        },
        "m6i_run2_saved_frames": {
            "entries": run2_pngs,
            "summary": _summarize_screenshot_collection(run2_pngs),
        },
        "m6i_post_frames": {
            "entries": post_entries,
            "summary": _summarize_screenshot_collection(post_entries),
            "note": (
                "Post-elimination frames: 4 revive/death overlays, 1 result "
                "blue-panel transition (UNKNOWN, still blocked), 2 result overlays."
            ),
        },
        "m6f_screenshots_reaudit": {
            "entries": m6f_entries,
            "summary": _summarize_screenshot_collection(m6f_entries),
            "note": (
                "M6J visual re-audit corrected classic_observe_05..07 from HUD "
                "to revive/death overlay; 01..04 remain normal HUD."
            ),
        },
        "m6f_video_regression": m6f_regression,
        "limitations": [
            "Single phone session/classic match; single skin/theme/2712x1220 ROTATION_90 runtime 19.7.3; other modes/themes/resolutions/versions not validated.",
            "Revive overlay rule covers the observed upper-centre green title + white subtext banner variants: '复活倒计时 00:XX', '可以复活了' (with '再过...后死亡,将不能复活', optional danger warning and bottom '立即复活' button). Other spectator/death overlay layouts are not validated and should fail closed as UNKNOWN if none of the rules match.",
            "No OCR/entity/UID/nickname/rank detection; only fixed-region color fractions; red danger text overlapping the green title still matches (M6F screenshot 07).",
            "M6F 2941-frame video covers lobby/queue/loading/HUD; its 4th-place result overlay is a separate post-recording screenshot. M6F HUD segment has 0 revive detections; screenshot labels 05..07 were corrected by M6J.",
            "M6I run1/run2 videos are short windows (57/105 frames) around the controlled gestures; all run1 frames were visually audited alive HUD and all run2 frames revive/death overlay. Full-match long-term revive/spectator variants not tested.",
            "Offline single-machine latency numbers are not end-to-end device/real-time guarantees.",
            "No device/phone/ADB/network access; original images/videos remain ignored and are not committed.",
        ],
    }
    serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(serialized, encoding="utf-8")

    print(
        f"m6i_run1_frames={run1['frames']} states={run1['state_counts']} "
        f"gate_allowed={run1['gate_allowed']} | "
        f"m6i_run2_frames={run2['frames']} states={run2['state_counts']} "
        f"false_hud={run2['state_counts'].get('in_match_hud', 0)} "
        f"gate_allowed={run2['gate_allowed']} | "
        f"m6f_frames={m6f_regression['frames']} "
        f"hud={m6f_regression['hud_detected_as_hud']}/"
        f"{m6f_regression['audited_hud_frames']} "
        f"false_hud={m6f_regression['false_hud_on_non_hud']} | "
        f"latency_p50={run1['latency_ms']['p50']}ms/"
        f"{run2['latency_ms']['p50']}ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
