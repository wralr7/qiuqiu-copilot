"""M6G offline benchmark for the phone 2712x1220 HUD classifier and gate.

Reads the ignored M6F phone classic H.264 + packet timeline and ignored phone
screenshots (read-only; raw media is never committed), decodes all 2941 frames
through the strict H.264 decoder with externals packet PTS, crops raw
2712x1224 scrcpy frames to the effective 2712x1220 area, classifies every
frame with ``PhoneMatchStateClassifier.observe_video_frame`` and writes an
anonymized aggregate JSON with confusion, segments, confidence and latency.

Audited video phases (visual + M6F timeline audit):

* frames 0..65: classic lobby/menu
* frames 66..73: light intro/transition
* frames 74..280: green matching/queue screen
* frames 281..291: dark loading screen
* frames 292..2940: real match HUD

The 4th-place result overlay is not inside this recording (the video ends at
~100.6 s while the result was captured later by the ignored ADB screenshot
``08_after_wait.png``); the screenshot suite includes that single real result
positive, 7 real HUD screenshots and 12 real non-HUD/other screenshots.

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\vision_bench\\run_phone_match_state_bench.py
"""

from __future__ import annotations

import argparse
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

from qiuqiu.review.match_capture import load_capture_packets, validate_capture_packets
from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_PAD_BOTTOM_ROWS,
    PHONE_PAD_TOP_ROWS,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneMatchStateClassifier,
    PhoneMatchUiState,
)
from qiuqiu.vision.video_decode import DecodedFrame, iter_h264_file

DEFAULT_M6F_DIR = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6f")
DEFAULT_OUT = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "phone_match_state_bench.json"
)

AUDITED_PHASES: tuple[dict[str, Any], ...] = (
    {
        "phase": "lobby_menu",
        "start_frame": 0,
        "end_frame": 66,
        "expected_family": "other",
    },
    {
        "phase": "intro_transition",
        "start_frame": 66,
        "end_frame": 74,
        "expected_family": "other",
    },
    {
        "phase": "queue_matching",
        "start_frame": 74,
        "end_frame": 281,
        "expected_family": "other",
        "expected_state": "loading_or_menu",
    },
    {
        "phase": "loading_dark",
        "start_frame": 281,
        "end_frame": 292,
        "expected_family": "other",
        "expected_state": "loading_or_menu",
    },
    {
        "phase": "hud",
        "start_frame": 292,
        "end_frame": 2941,
        "expected_family": "hud",
        "expected_state": "in_match_hud",
    },
)

CLASSIC_SCREENSHOTS: tuple[tuple[str, str, str, str], ...] = (
    ("classic_observe_00", "00_after_start.png", "queue_matching", "other"),
    ("classic_observe_01", "01_queue_15s.png", "hud", "hud"),
    ("classic_observe_02", "02_hud_12s_later.png", "hud", "hud"),
    ("classic_observe_03", "03_after_15s.png", "hud", "hud"),
    ("classic_observe_04", "04_near_end.png", "hud", "hud"),
    (
        "classic_observe_05",
        "05_after_recording.png",
        "revive_overlay_countdown",
        "revive",
    ),
    (
        "classic_observe_06",
        "06_result_check.png",
        "revive_overlay_ready",
        "revive",
    ),
    (
        "classic_observe_07",
        "07_final_result.png",
        "revive_overlay_ready_with_danger_warning",
        "revive",
    ),
    (
        "classic_observe_08",
        "08_after_wait.png",
        "result_overlay_4th_place",
        "result",
    ),
)
ROOT_SCREENSHOTS: tuple[tuple[str, str, str, str], ...] = (
    ("root_00", "00_after_reboot_lock.png", "portrait_lock_screen", "other"),
    ("root_01", "01_after_dismiss_keyguard.png", "portrait_keyguard", "other"),
    ("root_02", "02_game_launch.png", "lobby", "other"),
    ("root_03", "03_menu_open.png", "menu_overlay", "other"),
    ("root_04", "04_account_settings.png", "settings_menu", "other"),
    ("root_05", "05_back_to_lobby.png", "lobby", "other"),
    ("root_06", "06_mode_selector_phone.png", "mode_selector_menu", "other"),
    ("root_07", "07_all_modes_phone.png", "all_modes_menu", "other"),
    ("root_08", "08_bairen_lobby_phone.png", "bairen_lobby", "other"),
    ("root_09", "09_bairen_status_phone.png", "bairen_status", "other"),
    ("root_10", "10_classic_lobby_phone.png", "classic_lobby", "other"),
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
        "min": round(min(values), 3),
        "mean": round(float(statistics.mean(values)), 3),
        "max": round(max(values), 3),
    }


def _latency_stats(values: list[float]) -> dict[str, float | int | None]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min": round(ordered[0], 3),
        "p50": round(float(_percentile(ordered, 0.50) or 0.0), 3),
        "p95": round(float(_percentile(ordered, 0.95) or 0.0), 3),
        "p99": round(float(_percentile(ordered, 0.99) or 0.0), 3),
        "max": round(ordered[-1], 3),
        "mean": round(float(statistics.mean(ordered)), 3),
    }


def _load_png_bgr(path: Path) -> np.ndarray:
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            return frame.to_ndarray(format="bgr24").copy()
    raise RuntimeError(f"could not decode screenshot {path.name}")


def _phase_for_frame(index: int) -> dict[str, Any]:
    for phase in AUDITED_PHASES:
        if phase["start_frame"] <= index < phase["end_frame"]:
            return phase
    raise ValueError(f"frame index out of audited range: {index}")


def _build_screenshot_report(
    m6f_dir: Path,
    classifier: PhoneMatchStateClassifier,
) -> dict[str, Any]:
    classic_dir = m6f_dir / "classic_observe"
    entries: list[dict[str, Any]] = []
    for collection, directory in (
        ("classic_observe", classic_dir),
        ("root", m6f_dir),
    ):
        specs = CLASSIC_SCREENSHOTS if collection == "classic_observe" else ROOT_SCREENSHOTS
        for alias, filename, label, expected_family in specs:
            path = directory / filename
            if not path.is_file():
                entries.append(
                    {
                        "alias": alias,
                        "collection": collection,
                        "intended_label": label,
                        "expected_family": expected_family,
                        "available": False,
                    }
                )
                continue
            frame = _load_png_bgr(path)
            height, width = int(frame.shape[0]), int(frame.shape[1])
            observation = classifier.observe(frame, 0.0)
            supported_geometry = (
                frame.dtype == np.uint8
                and frame.ndim == 3
                and frame.shape[2] == 3
                and height == PHONE_HEIGHT
                and width == PHONE_WIDTH
            )
            entries.append(
                {
                    "alias": alias,
                    "collection": collection,
                    "intended_label": label,
                    "expected_family": expected_family,
                    "available": True,
                    "width": width,
                    "height": height,
                    "supported_geometry": supported_geometry,
                    "predicted_state": observation.state.value,
                    "predicted_reason": observation.reason.value,
                    "confidence": round(float(observation.confidence), 6),
                }
            )
    available = [entry for entry in entries if entry.get("available")]
    hud_entries = [e for e in available if e["expected_family"] == "hud"]
    result_entries = [e for e in available if e["expected_family"] == "result"]
    revive_entries = [e for e in available if e["expected_family"] == "revive"]
    other_entries = [e for e in available if e["expected_family"] == "other"]
    return {
        "entries": entries,
        "summary": {
            "total_defined": len(entries),
            "available": len(available),
            "hud_screenshots": len(hud_entries),
            "hud_detected_as_hud": sum(
                e["predicted_state"] == "in_match_hud" for e in hud_entries
            ),
            "hud_missed": sum(
                e["expected_family"] == "hud"
                and e["predicted_state"] != "in_match_hud"
                for e in available
            ),
            "result_screenshots": len(result_entries),
            "result_detected_as_result": sum(
                e["predicted_state"] == "result_or_overlay"
                for e in result_entries
            ),
            "false_hud_on_result_screenshots": sum(
                e["predicted_state"] == "in_match_hud" for e in result_entries
            ),
            "false_result_on_hud_screenshots": sum(
                e["predicted_state"] == "result_or_overlay" for e in hud_entries
            ),
            "revive_screenshots": len(revive_entries),
            "revive_detected_as_revive": sum(
                e["predicted_state"] == "revive_or_dead_overlay"
                for e in revive_entries
            ),
            "false_hud_on_revive_screenshots": sum(
                e["predicted_state"] == "in_match_hud" for e in revive_entries
            ),
            "false_result_on_revive_screenshots": sum(
                e["predicted_state"] == "result_or_overlay"
                for e in revive_entries
            ),
            "other_screenshots": len(other_entries),
            "false_hud_on_other_screenshots": sum(
                e["predicted_state"] == "in_match_hud" for e in other_entries
            ),
            "other_screenshots_unsupported_geometry": sum(
                not e["supported_geometry"] for e in other_entries
            ),
            "false_result_on_other_screenshots": sum(
                e["predicted_state"] == "result_or_overlay"
                for e in other_entries
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--m6f-dir",
        type=Path,
        default=DEFAULT_M6F_DIR,
        help="Ignored M6F artifacts directory (read-only; defaults to ignored path).",
    )
    parser.add_argument(
        "--h264",
        type=Path,
        default=None,
        help="Optional explicit classic_capture.h264 path.",
    )
    parser.add_argument(
        "--packets",
        type=Path,
        default=None,
        help="Optional explicit classic_capture_packets.jsonl path.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help="Sanitized aggregate JSON output path.",
    )
    args = parser.parse_args(argv)
    m6f_dir = args.m6f_dir
    classic_dir = m6f_dir / "classic_observe"
    h264_path = args.h264 or (classic_dir / "classic_capture.h264")
    packets_path = args.packets or (classic_dir / "classic_capture_packets.jsonl")
    if not h264_path.is_file() or not packets_path.is_file():
        raise FileNotFoundError("ignored M6F classic capture files are missing")

    h264_bytes = h264_path.stat().st_size
    packets = load_capture_packets(packets_path)
    all_packets, frame_packets = validate_capture_packets(packets, h264_bytes)
    if len(frame_packets) != 2941:
        raise RuntimeError(
            f"unexpected M6F frame count {len(frame_packets)} (expected 2941)"
        )
    timestamps = [packet.pts_us / 1000.0 for packet in frame_packets]
    first_pts_ms, last_pts_ms = timestamps[0], timestamps[-1]
    elapsed_ms = [value - first_pts_ms for value in timestamps]

    classifier = PhoneMatchStateClassifier()
    state_counts: Counter[str] = Counter()
    reason_counts: Counter[str] = Counter()
    phase_confusion: dict[str, Counter[str]] = {
        phase["phase"]: Counter() for phase in AUDITED_PHASES
    }
    conf_by_state: dict[str, list[float]] = {}
    conf_by_phase_state: dict[tuple[str, str], list[float]] = {}
    latencies_ms: list[float] = []
    segments: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    boundary_samples: list[dict[str, Any]] = []
    boundary_frames = {0, 65, 66, 73, 74, 280, 281, 291, 292, 2940}

    current_state: str | None = None
    seg_start = 0
    seg_start_elapsed = 0.0
    seg_last_elapsed = 0.0
    seg_confs: list[float] = []
    seg_reasons: set[str] = set()
    previous_elapsed = 0.0
    previous_state: str | None = None
    decoded_count = 0
    decode_started = time.perf_counter()

    iterator = iter_h264_file(
        h264_path,
        timestamps_ms=timestamps,
        strict=True,
    )
    try:
        for ordinal, frame in enumerate(iterator):
            if decoded_count >= len(frame_packets):
                raise RuntimeError("decoded more frames than timeline packets")
            if not isinstance(frame, DecodedFrame):
                raise TypeError("decoder returned a non-DecodedFrame item")
            if frame.index != ordinal:
                raise RuntimeError(f"decoded frame index mismatch at {ordinal}")
            if not math.isclose(
                float(frame.timestamp_ms),
                timestamps[ordinal],
                rel_tol=0.0,
                abs_tol=1e-6,
            ):
                raise RuntimeError(f"decoded frame timestamp mismatch at {ordinal}")
            if tuple(frame.bgr.shape) != (
                PHONE_VIDEO_HEIGHT,
                PHONE_WIDTH,
                3,
            ):
                raise RuntimeError(
                    f"unexpected raw decoded shape at {ordinal}: {frame.bgr.shape}"
                )
            expected_ts = timestamps[ordinal]
            started = time.perf_counter()
            observation = classifier.observe_video_frame(frame.bgr, expected_ts)
            latency_ms = (time.perf_counter() - started) * 1000.0
            latencies_ms.append(latency_ms)
            if not math.isclose(
                float(observation.timestamp_ms),
                expected_ts,
                rel_tol=0.0,
                abs_tol=1e-6,
            ):
                raise RuntimeError(f"observation timestamp mismatch at {ordinal}")
            state = observation.state.value
            phase = _phase_for_frame(ordinal)["phase"]
            state_counts[state] += 1
            reason_counts[observation.reason.value] += 1
            phase_confusion[phase][state] += 1
            conf_by_state.setdefault(state, []).append(float(observation.confidence))
            conf_by_phase_state.setdefault((phase, state), []).append(
                float(observation.confidence)
            )
            current_elapsed = elapsed_ms[ordinal]
            if current_state is None:
                current_state = state
                seg_start = ordinal
                seg_start_elapsed = current_elapsed
                seg_reasons = {observation.reason.value}
            elif state != current_state:
                segments.append(
                    {
                        "state": current_state,
                        "start_frame": seg_start,
                        "end_frame": ordinal,
                        "frame_count": ordinal - seg_start,
                        "start_elapsed_ms": round(seg_start_elapsed, 3),
                        "end_elapsed_ms": round(seg_last_elapsed, 3),
                        "duration_ms": round(
                            seg_last_elapsed - seg_start_elapsed, 3
                        ),
                        "confidence_min": round(min(seg_confs), 6),
                        "confidence_mean": round(
                            float(statistics.mean(seg_confs)), 6
                        ),
                        "confidence_max": round(max(seg_confs), 6),
                        "reasons": sorted(seg_reasons),
                    }
                )
                transitions.append(
                    {
                        "from_state": previous_state,
                        "to_state": state,
                        "from_frame": ordinal - 1,
                        "to_frame": ordinal,
                        "from_elapsed_ms": round(previous_elapsed, 3),
                        "to_elapsed_ms": round(current_elapsed, 3),
                        "gap_ms": round(current_elapsed - previous_elapsed, 3),
                    }
                )
                current_state = state
                seg_start = ordinal
                seg_start_elapsed = current_elapsed
                seg_confs = []
                seg_reasons = set()
            seg_confs.append(float(observation.confidence))
            seg_reasons.add(observation.reason.value)
            seg_last_elapsed = current_elapsed
            previous_elapsed = current_elapsed
            previous_state = state
            if ordinal in boundary_frames:
                boundary_samples.append(
                    {
                        "frame": ordinal,
                        "elapsed_ms": round(current_elapsed, 3),
                        "audited_phase": phase,
                        "predicted_state": state,
                        "predicted_reason": observation.reason.value,
                        "confidence": round(float(observation.confidence), 6),
                        "evidence": observation.evidence,
                    }
                )
            decoded_count += 1
    finally:
        close = getattr(iterator, "close", None)
        if callable(close):
            close()
    decode_elapsed_s = time.perf_counter() - decode_started
    if decoded_count != len(frame_packets):
        raise RuntimeError(
            f"decoded frame count {decoded_count} != timeline {len(frame_packets)}"
        )
    assert current_state is not None
    segments.append(
        {
            "state": current_state,
            "start_frame": seg_start,
            "end_frame": decoded_count,
            "frame_count": decoded_count - seg_start,
            "start_elapsed_ms": round(seg_start_elapsed, 3),
            "end_elapsed_ms": round(seg_last_elapsed, 3),
            "duration_ms": round(seg_last_elapsed - seg_start_elapsed, 3),
            "confidence_min": round(min(seg_confs), 6),
            "confidence_mean": round(float(statistics.mean(seg_confs)), 6),
            "confidence_max": round(max(seg_confs), 6),
            "reasons": sorted(seg_reasons),
        }
    )

    audited_hud_frames = sum(
        phase["end_frame"] - phase["start_frame"]
        for phase in AUDITED_PHASES
        if phase["expected_family"] == "hud"
    )
    non_hud_frames = decoded_count - audited_hud_frames
    hud_detected = state_counts.get(PhoneMatchUiState.IN_MATCH_HUD.value, 0)
    phase_other = {}
    for phase in AUDITED_PHASES:
        name = phase["phase"]
        counts = phase_confusion[name]
        if phase["expected_family"] == "other":
            phase_other[name] = {
                "frames": phase["end_frame"] - phase["start_frame"],
                "false_hud_frames": counts.get("in_match_hud", 0),
                "predicted": dict(sorted(counts.items())),
            }

    screenshot_report = _build_screenshot_report(m6f_dir, classifier)
    screenshot_summary = screenshot_report["summary"]
    queue_phase = phase_confusion["queue_matching"]
    loading_phase = phase_confusion["loading_dark"]
    false_hud_on_non_hud = sum(
        phase_confusion[phase["phase"]].get("in_match_hud", 0)
        for phase in AUDITED_PHASES
        if phase["expected_family"] != "hud"
    )

    labeling = {
        "source": "visual audit + ignored M6F video_timeline stats and packet PTS",
        "audited_phases": [
            {
                "phase": phase["phase"],
                "start_frame": phase["start_frame"],
                "end_frame": phase["end_frame"],
                "frame_count": phase["end_frame"] - phase["start_frame"],
                "start_elapsed_ms": round(elapsed_ms[phase["start_frame"]], 3),
                "end_elapsed_ms": round(
                    elapsed_ms[phase["end_frame"] - 1], 3
                ),
                "expected_family": phase["expected_family"],
            }
            for phase in AUDITED_PHASES
        ],
        "video_boundary_notes": (
            "Audited boundaries: lobby -> intro at frame 66, intro -> green "
            "queue at 74, queue -> dark loading at 281, loading -> HUD at 292. "
            "The 4th-place result overlay is not present in the video; it was "
            "captured later by an ignored 2712x1220 ADB screenshot."
        ),
        "screenshot_alias_notes": (
            "Screenshot aliases anonymize local filenames; labels were visually "
            "audited; M6J P0 correction: classic_observe_05..07 show the "
            "revive/death overlay (previously mislabeled HUD in M6G)."
        ),
    }

    report: dict[str, Any] = {
        "benchmark": "M6G-phone-hud-gate",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "host": {
            "platform": platform.system(),
            "python": platform.python_version(),
            "numpy": np.__version__,
            "av": av.__version__,
        },
        "source": {
            "kind": "ignored_m6f_phone_classic_observe",
            "h264_bytes": h264_bytes,
            "packets_total": len(all_packets),
            "config_packets": sum(1 for p in all_packets if p.is_config),
            "keyframe_packets": sum(
                1 for p in frame_packets if p.is_key_frame
            ),
            "frame_packets": len(frame_packets),
            "decoded_frames": decoded_count,
            "raw_video_width": PHONE_WIDTH,
            "raw_video_height": PHONE_VIDEO_HEIGHT,
            "effective_width": PHONE_WIDTH,
            "effective_height": PHONE_HEIGHT,
            "padding_top_rows": PHONE_PAD_TOP_ROWS,
            "padding_bottom_rows": PHONE_PAD_BOTTOM_ROWS,
            "first_pts_ms": round(first_pts_ms, 3),
            "last_pts_ms": round(last_pts_ms, 3),
            "pts_span_ms": round(last_pts_ms - first_pts_ms, 3),
            "raw_media_committed": False,
            "control_socket_present": False,
            "touch_input_sent": 0,
        },
        "geometry_policy": (
            "Raw scrcpy 2712x1224 frames are cropped rows [2,1222) to "
            "2712x1220; observe() accepts effective 2712x1220 only and other "
            "geometries fail closed unsupported_frame_geometry (no resize)."
        ),
        "config": classifier.config.model_dump(),
        "labeling": labeling,
        "metrics": {
            "video_frames": decoded_count,
            "audited_hud_frames": audited_hud_frames,
            "hud_detected_as_hud": hud_detected,
            "hud_accept_rate": round(hud_detected / audited_hud_frames, 6),
            "non_hud_frames": non_hud_frames,
            "false_hud_on_non_hud": false_hud_on_non_hud,
            "phase_other_metrics": phase_other,
            "queue_matching_frames": 207,
            "queue_matching_detected_loading_or_menu": queue_phase.get(
                "loading_or_menu", 0
            ),
            "loading_dark_frames": 11,
            "loading_dark_detected_loading_or_menu": loading_phase.get(
                "loading_or_menu", 0
            ),
            "video_unknown_frames": state_counts.get("unknown", 0),
            "video_result_or_overlay_frames": state_counts.get(
                "result_or_overlay", 0
            ),
            "result_frames_in_video": 0,
            "screenshots": screenshot_summary,
        },
        "state_counts_video": {
            state.value: int(state_counts.get(state.value, 0))
            for state in PhoneMatchUiState
        },
        "reason_counts_video": dict(sorted(reason_counts.items())),
        "video_confusion": {
            phase: dict(sorted(counts.items()))
            for phase, counts in phase_confusion.items()
        },
        "segments": segments,
        "transitions": transitions,
        "confidence": {
            "by_predicted_state": {
                state: _stats(values)
                for state, values in sorted(conf_by_state.items())
            },
            "by_phase_and_state": {
                f"{phase}:{state}": _stats(values)
                for (phase, state), values in sorted(
                    conf_by_phase_state.items()
                )
            },
        },
        "latency_ms": {
            **_latency_stats(latencies_ms),
            "measurement": "offline observe_video_frame (crop+features+rules) per frame",
        },
        "decode_wall_s": round(decode_elapsed_s, 3),
        "boundary_samples": boundary_samples,
        "screenshots": screenshot_report,
        "limitations": [
            "One real phone session/classic match (2712x1220 / ROTATION_90, runtime 19.7.3); other modes, skins, themes, resolutions, rotations and versions are not validated.",
            "Video covers 2941 frames (100.6 s capture / 99.4 s PTS span): lobby/menu, intro transition, green queue, dark loading and HUD; the single 4th-place result overlay is a separate ignored 2712x1220 ADB screenshot taken after the recording ended.",
            "Only page-level HUD/result/loading/other state; no entity, UID, nickname, coordinate, mode, weight/score, rank or skill-rating detection.",
            "Conservative rules intentionally leave lobby/menu and intro frames UNKNOWN (fail-closed); UNKNOWN does not mean no game content.",
            "Latency is offline single-machine observe_video_frame timing, not end-to-end device or real-time guarantee.",
            "Raw scrcpy frames are 2712x1224 with 2-row top/bottom padding; only explicit crop rows [2,1222) is supported; other geometries are rejected without scaling.",
        ],
    }
    serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(serialized, encoding="utf-8")

    metrics = report["metrics"]
    latency = report["latency_ms"]
    print(
        f"frames={decoded_count} hud={metrics['hud_detected_as_hud']}/"
        f"{metrics['audited_hud_frames']} "
        f"false_hud_non_hud={metrics['false_hud_on_non_hud']} "
        f"queue={metrics['queue_matching_detected_loading_or_menu']}/"
        f"{metrics['queue_matching_frames']} "
        f"loading={metrics['loading_dark_detected_loading_or_menu']}/"
        f"{metrics['loading_dark_frames']} "
        f"result_shots={screenshot_summary['result_detected_as_result']}/"
        f"{screenshot_summary['result_screenshots']} "
        f"other_shots_false_hud={screenshot_summary['false_hud_on_other_screenshots']} "
        f"latency_p50={latency['p50']}ms latency_p95={latency['p95']}ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
