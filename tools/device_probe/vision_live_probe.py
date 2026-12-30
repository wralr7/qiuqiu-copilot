"""M3L read-only real scrcpy video stream → M3K/M3J vision gate probe.

This tool never opens a control socket and never sends touch input. It starts a
video-only ScrcpySession against the current screen, reads real 12-byte video
packet headers + exact payload lengths, and records sanitized packet/delay/state
evidence to an ignored JSON path.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device.adb import AdbClient
from qiuqiu.device.contracts import DeviceError
from qiuqiu.device.scrcpy import ScrcpySession, read_scrcpy_version
from qiuqiu.device.vision_live_probe import (
    AlignedMonotonicClock,
    LatestFrameAdapter,
    LatestFrameClassifierGate,
    run_vision_probe,
    set_probe_runtime_metadata,
    summarize_numbers,
)
from qiuqiu.vision.live_state import LiveVisionConfig
from qiuqiu.vision.scrcpy_adapter import ScrcpyVisionAdapter
from qiuqiu.vision.screen_state import ConservativeScreenStateClassifier
from qiuqiu.vision.snapshot_adapter import VisionSnapshotAdapter


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _client(args: argparse.Namespace) -> AdbClient:
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    return adb


def _minimal_blocked_report(reason: str, detail: str) -> dict[str, Any]:
    return {
        "phase": "M3L",
        "status": "blocked",
        "blocked_reasons": [reason],
        "errors": [
            {
                "index": None,
                "at_elapsed_ms": 0.0,
                "code": reason,
                "detail": detail,
            }
        ],
        "packets": [],
    }


class _TimingClassifier:
    """Read-only timing wrapper; preserves the real classifier semantics."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.durations_ms: list[float] = []

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> Any:
        started = time.perf_counter()
        observation = self._inner.observe(frame_bgr, timestamp_ms)
        self.durations_ms.append((time.perf_counter() - started) * 1000.0)
        return observation


def _make_ready_check(sock: Any) -> Any:
    def _ready() -> bool:
        try:
            return bool(select.select([sock], [], [], 0.0)[0])
        except (OSError, ValueError, TypeError):
            return False

    return _ready


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adb",
        default=os.environ.get("QIUQIU_ADB", "adb"),
        help="ADB executable path (default: QIUQIU_ADB or adb)",
    )
    parser.add_argument("--serial", default=None)
    parser.add_argument("--scrcpy-dir", required=True)
    parser.add_argument("--duration-s", type=float, default=10.0)
    parser.add_argument("--hard-timeout-s", type=float, default=20.0)
    parser.add_argument("--min-packets", type=int, default=150)
    parser.add_argument("--min-frames", type=int, default=30)
    parser.add_argument("--max-packets", type=int, default=2000)
    parser.add_argument("--idle-timeout-s", type=float, default=2.0)
    parser.add_argument("--poll-s", type=float, default=0.25)
    parser.add_argument(
        "--latest-only",
        action="store_true",
        help=(
            "decode all frames for H.264 reference state, but only call the real "
            "classifier for the newest frame when no newer socket data is queued"
        ),
    )
    parser.add_argument("--output", default="artifacts/m3l/vision_live_probe.json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    adb = _client(args)
    output_path = Path(args.output)
    foreground_package = None
    foreground_activity = None
    package_version = None
    try:
        foreground = adb.foreground_state()
        foreground_package = foreground.current_package
        foreground_activity = foreground.current_activity
        package_info = adb.package_info("com.ztgame.bob")
        package_version = {
            "version_name": package_info.version_name,
            "version_code": package_info.version_code,
        }
    except DeviceError as exc:
        foreground_error = f"{type(exc).__name__}: {exc}"
    else:
        foreground_error = None

    scrcpy_version = read_scrcpy_version(args.scrcpy_dir)
    session: ScrcpySession | None = None
    report: dict[str, Any] | None = None
    session_error: str | None = None
    cleanup_error: str | None = None
    control_socket_present = False
    timed_classifier: _TimingClassifier | None = None
    classifier_gate: LatestFrameClassifierGate | None = None
    config = LiveVisionConfig(
        expected_width=1920,
        expected_height=1080,
        rotation_quarter_turns=0,
        max_frame_age_ms=500.0,
        min_confidence=0.60,
    )
    try:
        session = ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=scrcpy_version,
            video=True,
            control=False,
        )
        control_socket_present = session.control_socket is not None
        if control_socket_present:
            raise RuntimeError("video-only probe unexpectedly has a control socket")
        if session.video_socket is None or session.header is None:
            raise RuntimeError("video-only session has no video socket/header")
        header = session.header
        video_header = {
            "width": header.width,
            "height": header.height,
            "codec": header.codec,
        }
        if header.codec != "h264":
            report = _minimal_blocked_report(
                "unsupported_codec",
                f"expected h264 video header, got {header.codec}",
            )
            report["video_header"] = video_header
        else:
            clock = time.monotonic
            aligned_clock = AlignedMonotonicClock(clock=clock)
            timed_classifier = _TimingClassifier(
                ConservativeScreenStateClassifier(min_confidence=config.min_confidence)
            )
            classifier_gate = LatestFrameClassifierGate(timed_classifier)
            adapter = ScrcpyVisionAdapter(
                now_ms=aligned_clock,
                config=config,
                classifier=classifier_gate,
                include_frame_bgr=False,
            )
            probe_adapter: Any = adapter
            if args.latest_only:
                probe_adapter = LatestFrameAdapter(
                    adapter,
                    classifier_gate=classifier_gate,
                    ready_check=_make_ready_check(session.video_socket),
                )
            snapshot_adapter = VisionSnapshotAdapter(
                max_age_ms=500,
                min_confidence=config.min_confidence,
            )
            report = run_vision_probe(
                session.video_socket,
                adapter=probe_adapter,
                aligned_clock=aligned_clock,
                snapshot_adapter=snapshot_adapter,
                duration_s=args.duration_s,
                hard_timeout_s=args.hard_timeout_s,
                min_packets=args.min_packets,
                min_frames=args.min_frames,
                max_packets=args.max_packets,
                idle_timeout_s=args.idle_timeout_s,
                poll_s=args.poll_s,
                clock=clock,
                config=config,
                video_header=video_header,
            )
            report["milestone"] = "M3Q"
            report["latest_only_requested"] = bool(args.latest_only)
            report["classifier_calls"] = len(timed_classifier.durations_ms)
            report["classifier_gate"] = classifier_gate.stats()
            report["classifier_timing_ms"] = summarize_numbers(
                timed_classifier.durations_ms
            )
    except BaseException as exc:  # noqa: BLE001 - always record cleanup/error
        session_error = f"{type(exc).__name__}: {exc}"
    finally:
        if session is not None:
            try:
                session.close()
            except BaseException as exc:  # noqa: BLE001 - record cleanup failure
                cleanup_error = f"{type(exc).__name__}: {exc}"

    if report is None:
        report = _minimal_blocked_report(
            "probe_exception",
            session_error or "probe did not produce a report",
        )
    if session_error is not None:
        report["status"] = "blocked"
        reasons = list(report.get("blocked_reasons", []))
        if "probe_exception" not in reasons:
            reasons.append("probe_exception")
        report["blocked_reasons"] = reasons
        report.setdefault("errors", []).append(
            {
                "index": None,
                "at_elapsed_ms": 0.0,
                "code": "probe_exception",
                "detail": session_error,
            }
        )
    set_probe_runtime_metadata(
        report,
        adb_serial=adb.serial,
        scrcpy_version=scrcpy_version,
        foreground_package=foreground_package,
        foreground_activity=foreground_activity,
        session_cleanup_error=cleanup_error,
        control_socket_present=control_socket_present,
        touch_input_sent=0,
    )
    report["environment"]["foreground_error"] = foreground_error
    report["environment"]["observed_game_package"] = package_version
    report["environment"]["expected_profile"] = "ldplayer-clean-19.7.3"
    report["environment"]["expected_runtime_version"] = "19.7.3(83001217)"
    report["recorded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["milestone"] = "M3Q"
    _write_json(output_path, report)

    summary = {
        "phase": report.get("phase"),
        "status": report.get("status"),
        "blocked_reasons": report.get("blocked_reasons"),
        "video_header": report.get("video_header"),
        "counts": report.get("counts"),
        "reason_counts": report.get("reason_counts"),
        "page_distribution": report.get("page_distribution"),
        "latency_ms": report.get("latency_ms"),
        "scheduler": report.get("scheduler"),
        "classifier_calls": report.get("classifier_calls"),
        "classifier_gate": report.get("classifier_gate"),
        "classifier_timing_ms": report.get("classifier_timing_ms"),
        "snapshot": report.get("snapshot"),
        "clock_alignment": report.get("clock_alignment"),
        "observation": report.get("observation"),
        "final_classifier": report.get("final_classifier"),
        "environment": report.get("environment"),
        "session_cleanup": report.get("session_cleanup"),
        "output": str(output_path),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    status = report.get("status")
    return 0 if status in {"ok", "page_unknown"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
