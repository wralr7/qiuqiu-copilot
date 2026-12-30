"""M6I phone classic-mode HUD-gated basic move/stop CLI.

The tool has two narrow device-side commands:

* ``touch-test`` sends one pointer-0 tap through ``ScrcpyTouchController`` to
  validate the phone landscape touch coordinate mapping before any in-match
  control.
* ``run`` opens scrcpy video+control, decodes the newest raw 2712x1224 H.264
  frame with its external PTS and a local monotonic aligned clock, and feeds
  ``PhoneMatchStateGateSource`` into M6H ``run_phone_basic_control``.

Only pointer 0 down/move/up and stop_all are reachable.  There are no button,
split, spit, feed, or attack coordinates in this tool.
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

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device.adb import AdbClient
from qiuqiu.device.contracts import DeviceError
from qiuqiu.device.phone_match_control import (
    PhoneBasicControlConfig,
    PhoneFrameSample,
    PhoneMatchStateGateSource,
    ScrcpyPhoneTouchBackend,
    run_phone_basic_control,
)
from qiuqiu.device.scrcpy import ScrcpySession, read_scrcpy_version
from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController
from qiuqiu.device.vision_live_probe import (
    AlignedMonotonicClock,
    VisionProbeReadError,
    read_raw_video_packet,
)
from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneMatchStateConfig,
    PhoneMatchStateGate,
)

GAME_PACKAGE = "com.ztgame.bob"


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


class PhoneVideoTouchController:
    """Map effective 2712x1220 coordinates into scrcpy's 2712x1224 video space.

    scrcpy-server 3.3.4 rejects positional events whose message screen size
    does not equal the video header size, and maps video pixels to the logical
    display size.  M6H passes effective-screen coordinates (2712x1220), so
    this adapter only rescales y into video pixels; it adds no actions.
    """

    def __init__(
        self,
        controller: ScrcpyTouchController,
        *,
        video_width: int,
        video_height: int,
        screen_width: int = PHONE_WIDTH,
        screen_height: int = PHONE_HEIGHT,
    ) -> None:
        if video_width != PHONE_WIDTH or video_height != PHONE_VIDEO_HEIGHT:
            raise RuntimeError(
                f"unexpected phone video geometry {video_width}x{video_height}"
            )
        if screen_width != PHONE_WIDTH or screen_height != PHONE_HEIGHT:
            raise RuntimeError(
                f"unexpected phone screen geometry {screen_width}x{screen_height}"
            )
        self._controller = controller
        self.video_width = int(video_width)
        self.video_height = int(video_height)
        self.screen_width = int(screen_width)
        self.screen_height = int(screen_height)

    def map_xy(self, x: int, y: int) -> tuple[int, int]:
        if not 0 <= x < self.screen_width or not 0 <= y < self.screen_height:
            raise ValueError(
                f"point ({x},{y}) outside effective phone screen "
                f"{self.screen_width}x{self.screen_height}"
            )
        video_x = min(
            self.video_width - 1,
            max(0, round(x * self.video_width / self.screen_width)),
        )
        video_y = min(
            self.video_height - 1,
            max(0, round(y * self.video_height / self.screen_height)),
        )
        return video_x, video_y

    @property
    def active_pointer_ids(self) -> tuple[int, ...]:
        return self._controller.active_pointer_ids

    @property
    def send_latency_ms(self) -> list[float]:
        return self._controller.send_latency_ms

    def down(self, pointer_id: int, x: int, y: int) -> None:
        vx, vy = self.map_xy(x, y)
        self._controller.down(pointer_id, vx, vy)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        vx, vy = self.map_xy(x, y)
        self._controller.move(pointer_id, vx, vy)

    def up(self, pointer_id: int) -> None:
        self._controller.up(pointer_id)

    def release_all(self) -> list[int]:
        return self._controller.release_all()

    def close(self) -> None:
        self._controller.close()


class PhoneLiveFrameProvider:
    """Read/decode newest phone scrcpy frames with explicit PTS and clock."""

    def __init__(
        self,
        video_socket: Any,
        *,
        clock_s: Any = time.monotonic,
        h264_path: Path,
        packets_log_path: Path,
    ) -> None:
        self._sock = video_socket
        self._clock_s = clock_s
        self._clock = AlignedMonotonicClock(clock=clock_s)
        self._packet_index = 0
        self._h264_handle = h264_path.open("wb")
        self._h264_path = h264_path
        self._packets_log_path = packets_log_path
        self._config_chunks: list[bytes] = []
        self._config_closed = True
        self._awaiting_keyframe = True
        self._decoder: av.CodecContext | None = None
        self._last_frame: np.ndarray | None = None
        self._last_pts_ms: float | None = None
        self.stats: dict[str, Any] = {
            "packets_total": 0,
            "config_packets": 0,
            "frame_packets": 0,
            "decoded_frames": 0,
            "skipped_pre_keyframe": 0,
            "decode_errors": 0,
            "read_errors": 0,
        }

    def _new_decoder(self) -> av.CodecContext:
        context = av.CodecContext.create("h264", "r")
        context.open()
        return context

    def _has_data(self) -> bool:
        try:
            return bool(select.select([self._sock], [], [], 0.0)[0])
        except (OSError, ValueError, TypeError):
            return False

    def _process_packet(
        self,
        raw: bytes,
        meta: Any,
        header_arrival_s: float,
    ) -> bool:
        self._packet_index += 1
        self.stats["packets_total"] += 1
        payload = raw[12:]
        self._h264_handle.write(payload)
        self._h264_handle.flush()
        _append_jsonl(
            self._packets_log_path,
            {
                "index": self._packet_index,
                "pts_us": int(meta.pts_us),
                "size": int(meta.size),
                "is_config": bool(meta.is_config),
                "is_key_frame": bool(meta.is_key_frame),
                "arrival_monotonic_ms": round(float(header_arrival_s) * 1000.0, 3),
            },
        )
        if meta.is_config:
            self.stats["config_packets"] += 1
            if self._config_closed:
                self._config_chunks = [payload]
                self._config_closed = False
            else:
                self._config_chunks.append(payload)
            self._awaiting_keyframe = True
            self._decoder = self._new_decoder()
            return False

        self.stats["frame_packets"] += 1
        self._config_closed = True
        if not payload:
            raise RuntimeError("empty frame payload")
        if not self._config_chunks:
            raise RuntimeError("no SPS/PPS config packet cached")

        pts_ms = float(meta.pts_us) / 1000.0
        self._clock.observe_arrival(
            pts_ms,
            arrival_s=float(header_arrival_s),
            packet_index=self._packet_index,
        )
        if self._awaiting_keyframe and not meta.is_key_frame:
            self.stats["skipped_pre_keyframe"] += 1
            return False
        data = (
            b"".join(self._config_chunks) + payload
            if meta.is_key_frame
            else payload
        )
        if self._decoder is None:
            self._decoder = self._new_decoder()
        try:
            frames = self._decoder.decode(av.Packet(data))
        except Exception as exc:
            self.stats["decode_errors"] += 1
            self.stats["decode_error_detail"] = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(f"h264 decode failed: {type(exc).__name__}: {exc}") from exc
        if len(frames) != 1:
            self.stats["decode_errors"] += 1
            self.stats["decode_frame_count"] = len(frames)
            raise RuntimeError(f"expected 1 decoded frame, got {len(frames)}")
        frame = frames[0]
        frame_bgr = np.ascontiguousarray(frame.to_ndarray(format="bgr24"))
        self._last_frame = frame_bgr
        self._last_pts_ms = pts_ms
        self._awaiting_keyframe = False
        self.stats["decoded_frames"] += 1
        return True

    def latest_frame(self, *, phase: str, timeout_s: float) -> PhoneFrameSample:
        deadline = float(self._clock_s()) + max(0.0, float(timeout_s))
        got_new = False
        while True:
            now = float(self._clock_s())
            remaining = deadline - now
            if remaining <= 0.0:
                break
            if not self._has_data():
                if got_new:
                    break
                try:
                    readable = select.select(
                        [self._sock], [], [], min(0.02, remaining)
                    )[0]
                except (OSError, ValueError, TypeError) as exc:
                    self.stats["read_errors"] += 1
                    raise RuntimeError(f"video select failed: {type(exc).__name__}") from exc
                if not readable:
                    continue
            try:
                raw, meta, _header, arrival_s = read_raw_video_packet(
                    self._sock,
                    overall_deadline_s=deadline,
                    idle_timeout_s=min(0.10, max(0.02, remaining)),
                    clock=self._clock_s,
                    poll_s=0.005,
                )
            except VisionProbeReadError as exc:
                self.stats["read_errors"] += 1
                if got_new and exc.code in {"idle_timeout", "deadline"}:
                    break
                if (
                    self._last_frame is not None
                    and self._last_pts_ms is not None
                    and exc.code in {"idle_timeout", "deadline"}
                ):
                    break
                raise RuntimeError(f"video read failed: {exc.code}: {exc}") from exc
            if self._process_packet(raw, meta, arrival_s):
                got_new = True
            if got_new and not self._has_data():
                break
            if self._clock_s() >= deadline:
                break
        if self._last_frame is None or self._last_pts_ms is None:
            raise RuntimeError("no decoded video frame available")
        now_ms = float(self._clock()) if self._clock.aligned else float(self._clock_s()) * 1000.0
        return PhoneFrameSample(
            frame_bgr=self._last_frame,
            timestamp_ms=float(self._last_pts_ms),
            now_ms=now_ms,
        )

    def close(self) -> None:
        try:
            self._h264_handle.close()
        finally:
            # PyAV's VideoCodecContext has no close(); dropping the reference
            # releases the decoder after the file handle is closed.
            self._decoder = None


def _adb_client(args: argparse.Namespace) -> AdbClient:
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    return adb


def _check_phone_screen(adb: AdbClient, out: Path, stem: str) -> tuple[int, int]:
    width, height = adb.screencap_png(out / f"{stem}_screen.png")
    if (width, height) != (PHONE_WIDTH, PHONE_HEIGHT):
        raise RuntimeError(
            f"phone screen geometry changed: got {width}x{height}, "
            f"expected {PHONE_WIDTH}x{PHONE_HEIGHT}"
        )
    return width, height


def _header_dict(session: ScrcpySession) -> dict[str, Any]:
    header = session.header
    if header is None:
        raise RuntimeError("scrcpy did not provide a video header")
    if header.width != PHONE_WIDTH or header.height != PHONE_VIDEO_HEIGHT:
        raise RuntimeError(
            f"phone video geometry changed: got {header.width}x{header.height}, "
            f"expected {PHONE_WIDTH}x{PHONE_VIDEO_HEIGHT}"
        )
    return {
        "device_name": header.device_name,
        "codec": header.codec,
        "width": int(header.width),
        "height": int(header.height),
    }


def cmd_touch_test(args: argparse.Namespace) -> int:
    out = Path(args.artifact_dir)
    out.mkdir(parents=True, exist_ok=True)
    adb = _adb_client(args)
    foreground = adb.foreground_state()
    if foreground.current_package != GAME_PACKAGE:
        raise RuntimeError(
            f"foreground is {foreground.current_package!r}, expected {GAME_PACKAGE}"
        )
    screen_w, screen_h = _check_phone_screen(adb, out, args.stem)
    version = read_scrcpy_version(args.scrcpy_dir)
    started = time.monotonic()
    report: dict[str, Any] = {
        "status": "error",
        "purpose": args.purpose,
        "started_at": _iso_now(),
        "screen": {"width": screen_w, "height": screen_h},
        "scrcpy_version": version,
        "tap": {"pointer_id": 0, "x": int(args.x), "y": int(args.y)},
        "allowed_actions": ["pointer0_down", "pointer0_up", "release_all"],
        "split_spit_feed_attack": 0,
        "button_click": 0,
        "commands": [],
        "active_pointer_ids_after": [],
        "session_cleanup": None,
        "error": None,
    }
    session: ScrcpySession | None = None
    controller: PhoneVideoTouchController | None = None
    cleanup_issues: list[str] = []
    try:
        session = ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=version,
            video=True,
            control=True,
            max_fps=30,
            video_bit_rate=4_000_000,
        )
        report["video_header"] = _header_dict(session)
        if session.video_socket is None or session.control_socket is None:
            raise RuntimeError("video/control socket was not established")
        raw_controller = ScrcpyTouchController(
            session.control_socket,
            report["video_header"]["width"],
            report["video_header"]["height"],
        )
        controller = PhoneVideoTouchController(
            raw_controller,
            video_width=report["video_header"]["width"],
            video_height=report["video_header"]["height"],
            screen_width=screen_w,
            screen_height=screen_h,
        )
        report["tap"]["video_x"], report["tap"]["video_y"] = controller.map_xy(
            int(args.x), int(args.y)
        )
        report["commands"].append(
            {"method": "down", "pointer_id": 0, "x": int(args.x), "y": int(args.y)}
        )
        controller.down(0, int(args.x), int(args.y))
        time.sleep(max(0.0, args.hold_ms / 1000.0))
        controller.up(0)
        report["commands"].append({"method": "up", "pointer_id": 0})
        # Let scrcpy-server read and inject the UP before session close;
        # closing immediately can leave Android's synthetic pointer stuck down.
        time.sleep(max(0.15, args.post_up_wait_ms / 1000.0))
        report["post_up_wait_ms"] = int(args.post_up_wait_ms)
        report["status"] = "ok"
    except Exception as exc:  # noqa: BLE001 - report and always clean up
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["status"] = "blocked"
    finally:
        if controller is not None:
            try:
                report["active_pointer_ids_after"] = list(controller.active_pointer_ids)
                controller.close()
            except Exception as exc:  # noqa: BLE001 - cleanup diagnostics
                cleanup_issues.append(f"controller: {type(exc).__name__}: {exc}")
            time.sleep(0.25)
        if session is not None:
            try:
                session.close()
            except Exception as exc:  # noqa: BLE001 - cleanup diagnostics
                cleanup_issues.append(f"session: {type(exc).__name__}: {exc}")
        report["session_cleanup"] = {
            "issues": cleanup_issues,
            "closed": not cleanup_issues and session is not None,
        }
        report["elapsed_s"] = round(time.monotonic() - started, 3)
        report["finished_at"] = _iso_now()
    if cleanup_issues:
        report["status"] = "blocked"
        report["error"] = report["error"] or "; ".join(cleanup_issues)
    _write_json(out / f"{args.stem}_touch.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "ok" else 1


def _effective_frame(frame: Any) -> np.ndarray | None:
    if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8:
        return None
    if frame.ndim != 3 or frame.shape[2] != 3:
        return None
    if tuple(frame.shape[:2]) == (PHONE_VIDEO_HEIGHT, PHONE_WIDTH):
        return frame[2 : 2 + PHONE_HEIGHT]
    if tuple(frame.shape[:2]) == (PHONE_HEIGHT, PHONE_WIDTH):
        return frame
    return None


def cmd_run(args: argparse.Namespace) -> int:
    out = Path(args.artifact_dir)
    out.mkdir(parents=True, exist_ok=True)
    adb = _adb_client(args)
    foreground = adb.foreground_state()
    if foreground.current_package != GAME_PACKAGE:
        raise RuntimeError(
            f"foreground is {foreground.current_package!r}, expected {GAME_PACKAGE}"
        )
    screen_w, screen_h = _check_phone_screen(adb, out, "before")
    package_info = adb.package_info(GAME_PACKAGE)
    version = read_scrcpy_version(args.scrcpy_dir)
    started = time.monotonic()
    h264_path = out / "phone_live.h264"
    packets_log_path = out / "packets.jsonl"
    gate_log_path = out / "gate_checks.jsonl"
    if packets_log_path.exists():
        packets_log_path.unlink()
    if gate_log_path.exists():
        gate_log_path.unlink()
    gate_log_path.touch()
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    saved_phases: set[str] = set()
    frame_index = 0
    gate_index = 0

    report: dict[str, Any] = {
        "status": "error",
        "started_at": _iso_now(),
        "screen": {"width": screen_w, "height": screen_h},
        "scrcpy_version": version,
        "base_apk_version": {
            "version_name": package_info.version_name,
            "version_code": package_info.version_code,
        },
        "allowed_actions": ["down", "move", "up", "stop_all"],
        "forbidden_actions": ["split", "spit", "feed", "attack", "button_click"],
        "split_spit_feed_attack": 0,
        "button_click": 0,
        "artifacts": {
            "h264": str(h264_path),
            "packets": str(packets_log_path),
            "gates": str(gate_log_path),
            "frames": str(frames_dir),
        },
    }
    session: ScrcpySession | None = None
    provider: PhoneLiveFrameProvider | None = None
    controller: PhoneVideoTouchController | None = None
    backend: ScrcpyPhoneTouchBackend | None = None
    backend_state: dict[str, Any] = {}
    session_cleanup: dict[str, Any] = {"issues": [], "closed": False}
    primary_error: str | None = None

    try:
        session = ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=version,
            video=True,
            control=True,
            max_fps=30,
            video_bit_rate=4_000_000,
        )
        header = _header_dict(session)
        report["video_header"] = header
        if session.video_socket is None or session.control_socket is None:
            raise RuntimeError("video/control socket was not established")
        raw_controller = ScrcpyTouchController(
            session.control_socket,
            header["width"],
            header["height"],
        )
        controller = PhoneVideoTouchController(
            raw_controller,
            video_width=header["width"],
            video_height=header["height"],
            screen_width=screen_w,
            screen_height=screen_h,
        )
        report["touch_mapping"] = {
            "effective_screen": [screen_w, screen_h],
            "video_header": [header["width"], header["height"]],
            "formula": (
                "video_x=round(effective_x*video_width/screen_width); "
                "video_y=round(effective_y*video_height/screen_height)"
            ),
            "reason": (
                "scrcpy-server PositionMapper requires event screen size equal "
                "to the video header size and maps video pixels to logical display"
            ),
        }
        backend = ScrcpyPhoneTouchBackend(controller)
        provider = PhoneLiveFrameProvider(
            session.video_socket,
            clock_s=time.monotonic,
            h264_path=h264_path,
            packets_log_path=packets_log_path,
        )
        gate_config = PhoneMatchStateConfig(min_confidence=float(args.min_confidence))
        gate = PhoneMatchStateGate(
            config=gate_config,
            max_age_ms=int(args.max_age_ms),
        )
        gate_source = PhoneMatchStateGateSource(gate, provider)
        config = PhoneBasicControlConfig(
            pointer_id=0,
            start_xy=(int(args.start_x), int(args.start_y)),
            end_xy=(int(args.end_x), int(args.end_y)),
            hold_ms=int(args.hold_ms),
            max_attempts=int(args.max_attempts),
            gate_poll_ms=int(args.gate_poll_ms),
            post_attempt_observe_ms=int(args.post_attempt_observe_ms),
            post_attempt_poll_ms=int(args.post_attempt_poll_ms),
            preflight_timeout_ms=int(args.preflight_timeout_ms),
            preflight_poll_ms=int(args.preflight_poll_ms),
            preflight_stable_samples=int(args.preflight_stable_samples),
            gate_timeout_s=float(args.gate_timeout_s),
            max_age_ms=int(args.max_age_ms),
            min_confidence=float(args.min_confidence),
            visible_change_threshold=float(args.visible_change_threshold),
        )
        _write_json(
            out / "control_ready.json",
            {
                "ready": True,
                "ready_at": _iso_now(),
                "screen": {"width": screen_w, "height": screen_h},
                "video_header": header,
                "scrcpy_version": version,
                "control_socket_present": True,
                "touch_control_enabled": True,
                "allowed_actions": report["allowed_actions"],
                "forbidden_actions": report["forbidden_actions"],
                "note": "Runner waits for consecutive fresh high-confidence M6G IN_MATCH_HUD samples before input.",
            },
        )

        def observer(phase: str, check: Any) -> None:
            nonlocal frame_index, gate_index
            gate_index += 1
            entry = check.to_dict()
            entry["gate_index"] = gate_index
            entry["phase"] = phase
            entry["wall_time"] = _iso_now()
            _append_jsonl(gate_log_path, entry)
            if not check.allowed:
                report["last_blocked_gate"] = entry
            if check.frame_bgr is None:
                return
            effective = _effective_frame(check.frame_bgr)
            if effective is None:
                return
            should_save = (
                phase not in saved_phases
                and (
                    phase == "preflight"
                    or phase.endswith(
                        ("_before_down", "_before_move", "_before_up")
                    )
                    or "_post_release" in phase
                    or not check.allowed
                )
            )
            if not should_save:
                return
            saved_phases.add(phase)
            frame_index += 1
            safe_phase = "".join(
                ch if ch.isalnum() or ch in "_-" else "_" for ch in phase
            )
            name = (
                f"{frame_index:03d}_{safe_phase}_"
                f"{'allowed' if check.allowed else 'blocked'}.png"
            )
            from PIL import Image

            Image.fromarray(effective[:, :, ::-1]).save(frames_dir / name)

        result = run_phone_basic_control(
            gate_source=gate_source,
            backend=backend,
            config=config,
            clock_s=time.monotonic,
            sleep_s=time.sleep,
            frame_observer=observer,
        )
        report.update(result)
        report["status"] = result.get("status", "unknown")
    except Exception as exc:  # noqa: BLE001 - report and always clean up
        primary_error = f"{type(exc).__name__}: {exc}"
        report["error"] = primary_error
        report["status"] = "aborted_exception"
        partial = getattr(exc, "phone_control_report", None)
        if isinstance(partial, dict):
            report.update(partial)
        if hasattr(exc, "report") and isinstance(exc.report, dict):
            report.update(exc.report)
    finally:
        if provider is not None:
            report["provider_stats"] = provider.stats
            try:
                provider.close()
            except Exception as exc:  # noqa: BLE001 - cleanup diagnostics
                session_cleanup["issues"].append(
                    f"provider_close: {type(exc).__name__}: {exc}"
                )
        if backend is not None:
            backend_state = {
                "commands": backend.commands,
                "stop_all_calls": backend.stop_all_calls,
                "released_pointer_ids": backend.released_pointer_ids,
                "cleanup_errors": backend.cleanup_errors,
                "active_pointer_ids": sorted(backend.active_pointer_ids),
            }
        if controller is not None:
            try:
                report["active_pointer_ids_after"] = list(
                    controller.active_pointer_ids
                )
                controller.close()
            except Exception as exc:  # noqa: BLE001 - cleanup diagnostics
                session_cleanup["issues"].append(
                    f"controller_close: {type(exc).__name__}: {exc}"
                )
        if session is not None:
            time.sleep(0.35)
            try:
                session.close()
                session_cleanup["closed"] = True
            except Exception as exc:  # noqa: BLE001 - cleanup diagnostics
                session_cleanup["issues"].append(
                    f"session_close: {type(exc).__name__}: {exc}"
                )
        report["backend"] = backend_state
        report["session_cleanup"] = session_cleanup
        report["elapsed_s"] = round(time.monotonic() - started, 3)
        report["finished_at"] = _iso_now()
        if backend_state:
            report["command_counts"] = dict(
                Counter(item["method"] for item in backend_state.get("commands", []))
            )
        if primary_error is not None:
            report["error"] = primary_error
    _write_json(out / "control_report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    good_statuses = {
        "completed_max_attempts",
        "stopped_no_visible_displacement",
        "aborted_gate_blocked",
        "aborted_preflight_timeout",
    }
    return 0 if report.get("status") in good_statuses and not report.get("error") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb", help="ADB executable path")
    parser.add_argument("--serial", default=None, help="device serial placeholder")
    parser.add_argument("--artifact-dir", default="artifacts/m6i")
    sub = parser.add_subparsers(dest="command", required=True)

    touch = sub.add_parser("touch-test", help="send one scrcpy pointer-0 tap")
    touch.add_argument("--scrcpy-dir", required=True)
    touch.add_argument("--x", type=int, required=True)
    touch.add_argument("--y", type=int, required=True)
    touch.add_argument("--hold-ms", type=int, default=80)
    touch.add_argument("--post-up-wait-ms", type=int, default=350)
    touch.add_argument("--stem", default="touch_test")
    touch.add_argument("--purpose", default="scrcpy touch coordinate calibration")
    touch.set_defaults(func=cmd_touch_test)

    run = sub.add_parser("run", help="HUD-gated phone basic move/stop runner")
    run.add_argument("--scrcpy-dir", required=True)
    run.add_argument("--max-attempts", type=int, default=3)
    run.add_argument("--hold-ms", type=int, default=300)
    run.add_argument("--start-x", type=int, default=1356)
    run.add_argument("--start-y", type=int, default=878)
    run.add_argument("--end-x", type=int, default=1844)
    run.add_argument("--end-y", type=int, default=878)
    run.add_argument("--gate-poll-ms", type=int, default=60)
    run.add_argument("--post-attempt-observe-ms", type=int, default=600)
    run.add_argument("--post-attempt-poll-ms", type=int, default=100)
    run.add_argument("--preflight-timeout-ms", type=int, default=5000)
    run.add_argument("--preflight-poll-ms", type=int, default=100)
    run.add_argument("--preflight-stable-samples", type=int, default=2)
    run.add_argument("--gate-timeout-s", type=float, default=0.4)
    run.add_argument("--max-age-ms", type=int, default=500)
    run.add_argument("--min-confidence", type=float, default=0.60)
    run.add_argument("--visible-change-threshold", type=float, default=0.20)
    run.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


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
