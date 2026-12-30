"""M6C HUD-gated basic move/stop runner on a real scrcpy match session.

The tool opens scrcpy with video + touch-control sockets.  It uses the M3K/M3J
video decode path only to decode frames and preserve PTS/config/keyframe
semantics; page classification is intentionally a fast ``UNKNOWN`` stub and is
never used as a HUD signal.  The control permission comes exclusively from the
M6B ``MatchStateGate.evaluate_frame`` explicit-timestamp path on the newest
decoded frame.

Only one pointer's down/move/up and stop_all are reachable.  No action-button
coordinates exist in this tool; the configured movement is inside a safe
playfield region away from HUD and action buttons.
"""

from __future__ import annotations

import argparse
import json
import select
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device.adb import AdbClient
from qiuqiu.device.contracts import DeviceError
from qiuqiu.device.real_match_control import (
    BasicControlConfig,
    HudGateCheck,
    ScrcpyBasicTouchBackend,
    check_fresh_hud_result,
    run_basic_control,
)
from qiuqiu.device.scrcpy import ScrcpySession, read_scrcpy_version
from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController
from qiuqiu.device.vision_live_probe import (
    AlignedMonotonicClock,
    VisionProbeReadError,
    read_raw_video_packet,
)
from qiuqiu.vision.live_state import LiveVisionConfig
from qiuqiu.vision.match_state import (
    ConservativeMatchStateClassifier,
    MatchStateConfig,
    MatchStateGate,
)
from qiuqiu.vision.scrcpy_adapter import ScrcpyVisionAdapter
from qiuqiu.vision.screen_state import ScreenObservation, ScreenPage
from qiuqiu.world.models import GameUiState


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


class _UnusedPageClassifier:
    """Fast M3J page classifier stub; never a HUD permission source."""

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> ScreenObservation:
        return ScreenObservation(
            timestamp_ms=float(timestamp_ms),
            ui_state=GameUiState.UNKNOWN,
            page=ScreenPage.UNKNOWN,
            confidence=0.0,
            evidence={
                "reason": "m6c_page_gate_not_used",
                "note": "M6B explicit-timestamp MatchStateGate is authoritative",
            },
        )


class LiveMatchHudGateSource:
    """Read newest scrcpy video frame and evaluate the M6B HUD gate."""

    def __init__(
        self,
        video_socket: Any,
        *,
        clock_s: Any = time.monotonic,
        max_age_ms: int = 500,
        min_confidence: float = 0.60,
        h264_path: Path | None = None,
        eval_log_path: Path | None = None,
        max_drain_packets: int = 12,
    ) -> None:
        self._sock = video_socket
        self._clock_s = clock_s
        self._max_age_ms = int(max_age_ms)
        self._min_confidence = float(min_confidence)
        self._aligned = AlignedMonotonicClock(clock=clock_s)
        self._match_config = MatchStateConfig(min_confidence=self._min_confidence)
        self._gate = MatchStateGate(
            config=self._match_config,
            max_age_ms=self._max_age_ms,
        )
        self._diagnostic = ConservativeMatchStateClassifier(self._match_config)
        self._adapter = ScrcpyVisionAdapter(
            now_ms=self._aligned,
            config=LiveVisionConfig(
                expected_width=1920,
                expected_height=1080,
                rotation_quarter_turns=0,
                max_frame_age_ms=float(self._max_age_ms),
                min_confidence=self._min_confidence,
            ),
            classifier=_UnusedPageClassifier(),
            include_frame_bgr=True,
        )
        self._h264_handle = None
        if h264_path is not None:
            h264_path.parent.mkdir(parents=True, exist_ok=True)
            self._h264_handle = h264_path.open("wb")
        self._eval_handle = None
        if eval_log_path is not None:
            eval_log_path.parent.mkdir(parents=True, exist_ok=True)
            self._eval_handle = eval_log_path.open("a", encoding="utf-8")
        self._max_drain_packets = int(max_drain_packets)
        self._packet_index = 0
        self._last_frame: Any | None = None
        self._last_pts_ms: float | None = None
        self._last_m3j_reason: str | None = None
        self._fatal_m3j_reason: str | None = None
        self._closed = False
        self._eval_index = 0
        self.stats: dict[str, Any] = {
            "packets_total": 0,
            "config_packets": 0,
            "frame_packets": 0,
            "decoded_frames_with_bgr": 0,
            "frames_without_bgr": 0,
            "read_errors": 0,
            "m3j_reason_counts": Counter(),
            "gate_state_counts": Counter(),
            "gate_reason_counts": Counter(),
        }

    def _has_data(self) -> bool:
        try:
            return bool(select.select([self._sock], [], [], 0.0)[0])
        except (OSError, ValueError, TypeError):
            return False

    def _record_eval(self, phase: str, check: HudGateCheck) -> None:
        self._eval_index += 1
        self.stats["gate_state_counts"][check.state] += 1
        self.stats["gate_reason_counts"][check.reason] += 1
        if self._eval_handle is not None:
            entry = check.to_dict()
            entry["eval_index"] = self._eval_index
            entry["phase_hint"] = phase
            entry["timestamp"] = _iso_now()
            self._eval_handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._eval_handle.flush()

    def _blocked(
        self,
        *,
        phase: str,
        reason: str,
        frame_bgr: Any | None = None,
        pts_ms: float | None = None,
        m3j_reason: str | None = None,
    ) -> HudGateCheck:
        check = HudGateCheck(
            allowed=False,
            state="unknown",
            confidence=0.0,
            reason=reason,
            timestamp_ms=pts_ms,
            m3j_reason=m3j_reason,
            frame_bgr=frame_bgr,
        )
        self._record_eval(phase, check)
        return check

    def _process_one(self, deadline_s: float) -> None:
        remaining = deadline_s - float(self._clock_s())
        if remaining <= 0.0:
            raise VisionProbeReadError("idle_timeout", "gate read deadline elapsed")
        raw, meta, _header, arrival_s = read_raw_video_packet(
            self._sock,
            overall_deadline_s=deadline_s,
            idle_timeout_s=max(0.03, min(0.10, remaining)),
            clock=self._clock_s,
            poll_s=0.01,
        )
        self._packet_index += 1
        self.stats["packets_total"] += 1
        if self._h264_handle is not None:
            self._h264_handle.write(raw[12:])
            self._h264_handle.flush()
        pts_ms = meta.pts_us / 1000.0
        if meta.is_config:
            self.stats["config_packets"] += 1
            self._adapter.process_raw_packet(raw)
            return
        self.stats["frame_packets"] += 1
        if not self._aligned.aligned:
            self._aligned.align(
                pts_ms,
                packet_index=self._packet_index,
                arrival_s=arrival_s,
            )
        self._aligned.observe_arrival(
            pts_ms,
            arrival_s=arrival_s,
            packet_index=self._packet_index,
        )
        outcome = self._adapter.process_raw_packet(raw)
        reason = str(getattr(outcome, "reason", "unknown"))
        self.stats["m3j_reason_counts"][reason] += 1
        live_result = getattr(outcome, "live_result", None)
        frame_bgr = getattr(live_result, "frame_bgr", None) if live_result is not None else None
        if frame_bgr is not None and isinstance(frame_bgr, np.ndarray):
            self._last_frame = frame_bgr
            self._last_pts_ms = float(pts_ms)
            self._last_m3j_reason = reason
            self._fatal_m3j_reason = None
            self.stats["decoded_frames_with_bgr"] += 1
            return
        self.stats["frames_without_bgr"] += 1
        # The page gate stub deliberately produces unknown_state with a decoded
        # BGR frame.  Any outcome without a BGR frame is not usable HUD input.
        if reason != "unknown_state":
            self._fatal_m3j_reason = f"m3j_error:{reason}"

    def latest(self, *, phase: str, timeout_s: float) -> HudGateCheck:
        if self._closed:
            return self._blocked(phase=phase, reason="source_closed")
        deadline = float(self._clock_s()) + max(0.0, float(timeout_s))
        drained = 0
        while drained < self._max_drain_packets:
            if self._last_frame is None or self._has_data():
                read_deadline = deadline
                if self._last_frame is not None:
                    read_deadline = min(
                        deadline, float(self._clock_s()) + 0.08
                    )
                try:
                    self._process_one(read_deadline)
                    drained += 1
                except VisionProbeReadError as exc:
                    if self._last_frame is not None and exc.code in {
                        "idle_timeout",
                        "deadline",
                    }:
                        break
                    if self._last_frame is None and exc.code in {
                        "idle_timeout",
                        "deadline",
                    }:
                        return self._blocked(
                            phase=phase,
                            reason="no_frame_yet",
                        )
                    self.stats["read_errors"] += 1
                    return self._blocked(
                        phase=phase,
                        reason=f"read_error:{exc.code}",
                    )
                if not self._has_data():
                    break
                if float(self._clock_s()) >= deadline:
                    break
            else:
                break
        if self._fatal_m3j_reason is not None:
            return self._blocked(
                phase=phase,
                reason=self._fatal_m3j_reason,
                pts_ms=self._last_pts_ms,
                m3j_reason=self._last_m3j_reason,
            )
        if self._last_frame is None or self._last_pts_ms is None:
            return self._blocked(phase=phase, reason="no_frame_yet")
        try:
            now_ms = float(self._aligned())
        except Exception as exc:  # noqa: BLE001 - fail closed
            return self._blocked(
                phase=phase,
                reason=f"gate_exception:{type(exc).__name__}",
                pts_ms=self._last_pts_ms,
                m3j_reason=self._last_m3j_reason,
            )
        result = self._gate.evaluate_frame(
            self._last_frame,
            timestamp_ms=self._last_pts_ms,
            now_ms=now_ms,
        )
        diagnostic_observation = None
        if not result.allowed:
            try:
                diagnostic_observation = self._diagnostic.observe(
                    self._last_frame, self._last_pts_ms
                )
            except Exception:  # noqa: BLE001 - diagnostics only
                diagnostic_observation = None
        check = check_fresh_hud_result(
            result,
            now_ms=now_ms,
            max_age_ms=self._max_age_ms,
            min_confidence=self._min_confidence,
            frame_bgr=self._last_frame,
            m3j_reason=self._last_m3j_reason,
            diagnostic_observation=diagnostic_observation,
        )
        self._record_eval(phase, check)
        return check

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for handle in (self._h264_handle, self._eval_handle):
            if handle is not None:
                try:
                    handle.flush()
                finally:
                    handle.close()
        try:
            self._adapter.close()
        except Exception as exc:  # noqa: BLE001 - record close failure
            self.stats["source_close_error"] = f"{type(exc).__name__}: {exc}"


def _save_frame(path: Path, frame_bgr: Any | None) -> bool:
    if not isinstance(frame_bgr, np.ndarray) or frame_bgr.shape != (1080, 1920, 3):
        return False
    rgb = np.ascontiguousarray(frame_bgr[:, :, ::-1])
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb).save(path)
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", default=None)
    parser.add_argument("--scrcpy-dir", required=True)
    parser.add_argument("--artifact-dir", default="artifacts/m6c/run1")
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--hold-ms", type=int, default=300)
    parser.add_argument("--preflight-timeout-ms", type=int, default=20000)
    parser.add_argument("--max-age-ms", type=int, default=500)
    parser.add_argument("--min-confidence", type=float, default=0.60)
    parser.add_argument("--visible-change-threshold", type=float, default=0.05)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    artifact_dir = Path(args.artifact_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = artifact_dir / "frames"
    config = BasicControlConfig(
        max_attempts=args.max_attempts,
        hold_ms=args.hold_ms,
        preflight_timeout_ms=args.preflight_timeout_ms,
        max_age_ms=args.max_age_ms,
        min_confidence=args.min_confidence,
        visible_change_threshold=args.visible_change_threshold,
    )
    adb = AdbClient(args.adb)
    session: ScrcpySession | None = None
    controller: ScrcpyTouchController | None = None
    backend: ScrcpyBasicTouchBackend | None = None
    gate_source: LiveMatchHudGateSource | None = None
    report: dict[str, Any] | None = None
    setup_error: str | None = None
    session_cleanup_error: str | None = None
    controller_cleanup_error: str | None = None
    saved_frames: set[str] = set()
    scrcpy_version: str | None = None
    video_header: dict[str, Any] | None = None
    package_version: dict[str, Any] | None = None

    def frame_observer(phase: str, check: HudGateCheck) -> None:
        frame = check.frame_bgr
        if frame is None:
            return
        target: str | None = None
        if check.allowed:
            if phase == "preflight":
                target = "initial_hud.png"
            elif (
                phase.endswith(("_before_down", "_before_up"))
                or "_post_release" in phase
            ):
                target = f"{phase}.png"
        elif check.state in {"result_or_overlay", "loading_or_menu"}:
            target = f"blocked_{phase}_{check.state}.png"
        if target is None or target in saved_frames:
            return
        path = frames_dir / target
        if _save_frame(path, frame):
            saved_frames.add(target)

    try:
        adb.select_device(args.serial)
        package_info = adb.package_info("com.ztgame.bob")
        package_version = {
            "version_name": package_info.version_name,
            "version_code": package_info.version_code,
        }
        scrcpy_version = read_scrcpy_version(args.scrcpy_dir)
        session = ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=scrcpy_version,
            video=True,
            control=True,
            max_fps=30,
            video_bit_rate=4_000_000,
        )
        if session.video_socket is None or session.control_socket is None:
            raise RuntimeError("M6C session requires both video and control sockets")
        if session.header is None:
            raise RuntimeError("M6C session has no video header")
        video_header = {
            "device_name": session.header.device_name,
            "codec": session.header.codec,
            "width": session.header.width,
            "height": session.header.height,
        }
        if (
            session.header.width != 1920
            or session.header.height != 1080
            or session.header.codec != "h264"
        ):
            raise RuntimeError(
                "unexpected video geometry/codec: "
                f"{session.header.width}x{session.header.height}/{session.header.codec}"
            )
        controller = ScrcpyTouchController(
            session.control_socket,
            1920,
            1080,
        )
        backend = ScrcpyBasicTouchBackend(controller)
        gate_source = LiveMatchHudGateSource(
            session.video_socket,
            clock_s=time.monotonic,
            max_age_ms=config.max_age_ms,
            min_confidence=config.min_confidence,
            h264_path=artifact_dir / "live.h264",
            eval_log_path=artifact_dir / "frame_gate_evals.jsonl",
        )
        _write_json(
            artifact_dir / "control_ready.json",
            {
                "ready": True,
                "ready_at": _iso_now(),
                "scrcpy_version": scrcpy_version,
                "video_header": video_header,
                "base_apk_version": package_version,
                "control_socket_present": True,
                "touch_control_enabled": True,
                "allowed_actions": ["down", "move", "up", "stop_all"],
                "forbidden_actions": ["split", "spit", "merge", "attack", "button_click"],
                "config": config.__dict__,
                "note": (
                    "Runner is read-only until two consecutive fresh "
                    "high-confidence M6B IN_MATCH_HUD samples; then it executes "
                    "at most the configured short moves."
                ),
            },
        )
        report = run_basic_control(
            gate_source=gate_source,
            backend=backend,
            config=config,
            clock_s=time.monotonic,
            sleep_s=time.sleep,
            frame_observer=frame_observer,
        )
    except BaseException as exc:  # noqa: BLE001 - record setup/cleanup evidence
        setup_error = f"{type(exc).__name__}: {exc}"
    finally:
        if controller is not None:
            try:
                controller.close()
            except BaseException as exc:  # noqa: BLE001
                controller_cleanup_error = f"{type(exc).__name__}: {exc}"
        if gate_source is not None:
            try:
                gate_source.close()
            except BaseException as exc:  # noqa: BLE001
                setup_error = setup_error or f"source close: {type(exc).__name__}: {exc}"
        if session is not None:
            try:
                session.close()
            except BaseException as exc:  # noqa: BLE001
                session_cleanup_error = f"{type(exc).__name__}: {exc}"

    after_screenshot_error: str | None = None
    try:
        if adb.serial is not None:
            adb.screencap_png(artifact_dir / "after_control.png")
    except BaseException as exc:  # noqa: BLE001
        after_screenshot_error = f"{type(exc).__name__}: {exc}"

    if report is None:
        report = {
            "status": "aborted_setup_error",
            "abort_code": "setup_error",
            "abort_reason": setup_error or "control runner did not produce a report",
            "completed_attempts": 0,
            "attempts": [],
            "commands": [],
            "gate_checks": [],
            "stop_all_calls": 0,
            "cleanup_error": None,
        }
    if setup_error is not None:
        report.setdefault("status", "aborted_setup_error")
        report["setup_error"] = setup_error
    if controller_cleanup_error is not None:
        report["controller_cleanup_error"] = controller_cleanup_error
    if session_cleanup_error is not None:
        report["session_cleanup_error"] = session_cleanup_error
    report["mode"] = "HUD-gated basic move/stop (M6C)"
    report["scrcpy_version"] = scrcpy_version
    report["video_header"] = video_header
    report["base_apk_version"] = package_version
    report["saved_frames"] = sorted(saved_frames)
    report["after_control_screenshot"] = (
        "after_control.png" if after_screenshot_error is None else None
    )
    report["after_control_screenshot_error"] = after_screenshot_error
    if backend is not None:
        report["backend_commands"] = list(backend.commands)
        report["backend_stop_all_calls"] = backend.stop_all_calls
        report["backend_released_pointer_ids"] = list(backend.released_pointer_ids)
        report["backend_cleanup_errors"] = list(backend.cleanup_errors)
        if controller is not None:
            report["active_pointer_ids_after"] = list(controller.active_pointer_ids)
    if gate_source is not None:
        stats = dict(gate_source.stats)
        stats["m3j_reason_counts"] = dict(stats["m3j_reason_counts"])
        stats["gate_state_counts"] = dict(stats["gate_state_counts"])
        stats["gate_reason_counts"] = dict(stats["gate_reason_counts"])
        stats["m3j_page_gate_used_as_hud"] = False
        stats["m6b_gate_path"] = "MatchStateGate.evaluate_frame explicit timestamp"
        report["live_source_stats"] = stats
    report["session_cleanup"] = {
        "controller_closed": controller is not None and controller_cleanup_error is None,
        "controller_error": controller_cleanup_error,
        "session_closed": session is not None and session_cleanup_error is None,
        "session_error": session_cleanup_error,
    }
    report["recorded_at"] = _iso_now()
    _write_json(artifact_dir / "control_report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    good_statuses = {
        "completed_max_attempts",
        "stopped_no_visible_displacement",
    }
    return 0 if report.get("status") in good_statuses else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DeviceError as exc:
        print(
            json.dumps(
                {"status": "blocked", "error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            )
        )
        raise SystemExit(1) from exc
