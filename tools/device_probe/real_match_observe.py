"""M6A read-only real-match observer.

This tool has two strictly separated classes of operation:

* ``menu-tap`` / ``lock-inputs``: bounded ADB menu/entry taps, logged to
  ignored artifacts.  Once ``lock-inputs`` is called, ``menu-tap`` refuses to
  send any further input.
* ``record`` / ``screenshot`` / ``event``: strictly read-only video capture,
  screenshots and observation timestamps.  ``record`` always opens scrcpy with
  ``video=True, control=False`` and never touches the game.

No personal identifiers are written by this tool.  Raw media and logs belong
under the caller-selected ignored artifact directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device.adb import AdbClient
from qiuqiu.device.contracts import GAME_PACKAGE, DeviceError
from qiuqiu.device.scrcpy import (
    ScrcpySession,
    parse_video_packet_meta,
    read_exact,
    read_scrcpy_version,
)


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _client(args: argparse.Namespace) -> AdbClient:
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    return adb


def _artifacts(args: argparse.Namespace) -> Path:
    directory = Path(args.artifact_dir)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _input_lock_path(args: argparse.Namespace) -> Path:
    return _artifacts(args) / "input_lock.json"


def _foreground_snapshot(adb: AdbClient) -> dict[str, Any]:
    state = adb.foreground_state()
    return {
        "current_package": state.current_package,
        "current_activity": state.current_activity,
        "focused_package": state.focused_package,
        "focused_activity": state.focused_activity,
    }


def _cmd_menu_tap(args: argparse.Namespace) -> int:
    artifact_dir = _artifacts(args)
    lock_path = _input_lock_path(args)
    if lock_path.is_file():
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "reason": "inputs_locked",
                    "lock": str(lock_path),
                },
                ensure_ascii=False,
            )
        )
        return 2
    adb = _client(args)
    before = adb.foreground_state()
    if GAME_PACKAGE not in before.packages():
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "reason": "game_not_foreground",
                    "foreground": before.to_dict(),
                },
                ensure_ascii=False,
            )
        )
        return 3
    started = time.time()
    adb.run_raw(
        ["shell", "input", "tap", str(int(args.x)), str(int(args.y))],
        timeout=5.0,
    )
    after = adb.foreground_state()
    record = {
        "timestamp": _iso_now(),
        "epoch_s": started,
        "kind": "menu_tap",
        "purpose": args.purpose,
        "x": int(args.x),
        "y": int(args.y),
        "foreground_before": before.to_dict(),
        "foreground_after": after.to_dict(),
    }
    _append_jsonl(artifact_dir / "menu_inputs.jsonl", record)
    print(json.dumps({"status": "ok", "tap": record}, ensure_ascii=False))
    return 0


def _cmd_lock_inputs(args: argparse.Namespace) -> int:
    artifact_dir = _artifacts(args)
    lock_path = artifact_dir / "input_lock.json"
    if not lock_path.exists():
        adb = _client(args)
        foreground = _foreground_snapshot(adb)
        _write_json(
            lock_path,
            {
                "inputs_locked": True,
                "locked_at": _iso_now(),
                "epoch_s": time.time(),
                "reason": args.reason,
                "foreground": foreground,
                "note": (
                    "No menu-tap or in-game input may be sent after this lock. "
                    "Screenshots/events/video are read-only."
                ),
            },
        )
    payload = json.loads(lock_path.read_text(encoding="utf-8"))
    print(json.dumps({"status": "ok", "lock": payload}, ensure_ascii=False))
    return 0


def _cmd_screenshot(args: argparse.Namespace) -> int:
    artifact_dir = _artifacts(args)
    adb = _client(args)
    target = artifact_dir / args.name
    width, height = adb.screencap_png(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    foreground = _foreground_snapshot(adb)
    record = {
        "timestamp": _iso_now(),
        "epoch_s": time.time(),
        "name": target.name,
        "width": width,
        "height": height,
        "sha256": digest,
        "bytes": target.stat().st_size,
        "foreground": foreground,
    }
    _append_jsonl(artifact_dir / "screenshots.jsonl", record)
    print(json.dumps({"status": "ok", "screenshot": record}, ensure_ascii=False))
    return 0


def _cmd_event(args: argparse.Namespace) -> int:
    artifact_dir = _artifacts(args)
    adb = _client(args)
    record = {
        "timestamp": _iso_now(),
        "epoch_s": time.time(),
        "label": args.label,
        "note": args.note or "",
        "foreground": _foreground_snapshot(adb),
    }
    _append_jsonl(artifact_dir / "timeline.jsonl", record)
    print(json.dumps({"status": "ok", "event": record}, ensure_ascii=False))
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    artifact_dir = _artifacts(args)
    stem = args.stem
    h264_path = artifact_dir / f"{stem}.h264"
    packets_path = artifact_dir / f"{stem}_packets.jsonl"
    ready_path = artifact_dir / f"{stem}_ready.json"
    summary_path = artifact_dir / f"{stem}_summary.json"
    stop_file = Path(args.stop_file) if args.stop_file else None
    adb = _client(args)
    scrcpy_version = read_scrcpy_version(args.scrcpy_dir)
    foreground = _foreground_snapshot(adb)
    package_info = adb.package_info(GAME_PACKAGE)
    session: ScrcpySession | None = None
    session_cleanup_error: str | None = None
    status = "error"
    read_error: str | None = None
    stop_reason = "not_started"
    packet_count = 0
    frame_count = 0
    config_count = 0
    keyframe_count = 0
    bytes_written = 0
    last_pts_us: int | None = None
    duplicate_pts = 0
    regression_pts = 0
    started_monotonic = time.monotonic()
    video_header: dict[str, Any] | None = None
    control_socket_present = False
    try:
        session = ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=scrcpy_version,
            video=True,
            control=False,
            max_fps=args.max_fps,
            video_bit_rate=args.video_bit_rate,
        )
        control_socket_present = session.control_socket is not None
        if control_socket_present:
            raise RuntimeError("video-only recorder unexpectedly has a control socket")
        if session.video_socket is None or session.header is None:
            raise RuntimeError("video-only session has no socket/header")
        video_header = {
            "device_name": session.header.device_name,
            "codec": session.header.codec,
            "width": session.header.width,
            "height": session.header.height,
        }
        _write_json(
            ready_path,
            {
                "ready": True,
                "ready_at": _iso_now(),
                "started_epoch_s": time.time(),
                "control_socket_present": control_socket_present,
                "touch_input_sent": 0,
                "video_header": video_header,
                "foreground": foreground,
                "observed_game_package": {
                    "version_name": package_info.version_name,
                    "version_code": package_info.version_code,
                },
                "scrcpy_version": scrcpy_version,
                "h264": str(h264_path),
                "packets": str(packets_path),
            },
        )
        deadline = started_monotonic + float(args.duration_s)
        with h264_path.open("wb") as video_handle:
            while True:
                now = time.monotonic()
                if now >= deadline:
                    stop_reason = "duration_reached"
                    break
                if stop_file is not None and stop_file.is_file():
                    stop_reason = "stop_file"
                    break
                if packet_count >= args.max_packets:
                    stop_reason = "max_packets"
                    break
                try:
                    header = read_exact(session.video_socket, 12)
                    header_s = time.monotonic()
                    meta = parse_video_packet_meta(header)
                    payload = read_exact(session.video_socket, meta.size)
                except Exception as exc:  # noqa: BLE001 - close and keep evidence
                    read_error = f"{type(exc).__name__}: {exc}"
                    stop_reason = "read_error"
                    break
                packet_s = time.monotonic()
                packet_count += 1
                video_handle.write(payload)
                bytes_written += len(payload)
                if meta.is_config:
                    config_count += 1
                else:
                    frame_count += 1
                    if last_pts_us is not None:
                        if meta.pts_us == last_pts_us:
                            duplicate_pts += 1
                        elif meta.pts_us < last_pts_us:
                            regression_pts += 1
                    last_pts_us = meta.pts_us
                if meta.is_key_frame:
                    keyframe_count += 1
                _append_jsonl(
                    packets_path,
                    {
                        "index": packet_count,
                        "pts_us": meta.pts_us,
                        "size": meta.size,
                        "is_config": meta.is_config,
                        "is_key_frame": meta.is_key_frame,
                        "header_elapsed_ms": round(
                            (header_s - started_monotonic) * 1000.0, 3
                        ),
                        "payload_done_elapsed_ms": round(
                            (packet_s - started_monotonic) * 1000.0, 3
                        ),
                    },
                )
            video_handle.flush()
        status = "ok" if read_error is None else "blocked"
    except BaseException as exc:  # noqa: BLE001 - always record cleanup evidence
        read_error = f"{type(exc).__name__}: {exc}"
        stop_reason = "exception"
        status = "blocked"
    finally:
        if session is not None:
            try:
                session.close()
            except BaseException as exc:  # noqa: BLE001
                session_cleanup_error = f"{type(exc).__name__}: {exc}"
                status = "blocked"
    elapsed_s = max(0.0, time.monotonic() - started_monotonic)
    digest = None
    if h264_path.exists():
        digest = hashlib.sha256(h264_path.read_bytes()).hexdigest()
    summary = {
        "status": status,
        "stop_reason": stop_reason,
        "elapsed_s": round(elapsed_s, 3),
        "packets_total": packet_count,
        "config_packets": config_count,
        "keyframe_packets": keyframe_count,
        "frame_packets": frame_count,
        "pts_duplicate_count": duplicate_pts,
        "pts_regression_count": regression_pts,
        "bytes_written": bytes_written,
        "h264_sha256": digest,
        "video_header": video_header,
        "control_socket_present": control_socket_present,
        "touch_input_sent": 0,
        "read_only_video": True,
        "read_error": read_error,
        "session_cleanup": {
            "closed": session_cleanup_error is None and session is not None,
            "error": session_cleanup_error,
        },
        "foreground_at_start": foreground,
        "observed_game_package": {
            "version_name": package_info.version_name,
            "version_code": package_info.version_code,
        },
        "scrcpy_version": scrcpy_version,
        "artifacts": {
            "h264": str(h264_path),
            "packets": str(packets_path),
            "ready": str(ready_path),
        },
        "recorded_at": _iso_now(),
    }
    _write_json(summary_path, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if status == "ok" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adb",
        default="adb",
        help="ADB executable path (default: adb)",
    )
    parser.add_argument("--serial", default=None)
    parser.add_argument("--artifact-dir", default="artifacts/m6a")
    subparsers = parser.add_subparsers(dest="command", required=True)

    tap = subparsers.add_parser("menu-tap", help="Send one logged menu/entry tap")
    tap.add_argument("--x", type=int, required=True)
    tap.add_argument("--y", type=int, required=True)
    tap.add_argument("--purpose", required=True)
    tap.set_defaults(func=_cmd_menu_tap)

    lock = subparsers.add_parser(
        "lock-inputs", help="Permanently refuse further menu taps for this run"
    )
    lock.add_argument("--reason", default="match_entry_complete")
    lock.set_defaults(func=_cmd_lock_inputs)

    shot = subparsers.add_parser("screenshot", help="Read-only ADB screenshot")
    shot.add_argument("--name", required=True)
    shot.set_defaults(func=_cmd_screenshot)

    event = subparsers.add_parser("event", help="Append a read-only timeline event")
    event.add_argument("--label", required=True)
    event.add_argument("--note", default="")
    event.set_defaults(func=_cmd_event)

    record = subparsers.add_parser(
        "record", help="Video-only scrcpy H.264 recorder"
    )
    record.add_argument("--scrcpy-dir", required=True)
    record.add_argument("--duration-s", type=float, default=300.0)
    record.add_argument("--max-packets", type=int, default=20000)
    record.add_argument("--max-fps", type=int, default=30)
    record.add_argument("--video-bit-rate", type=int, default=4_000_000)
    record.add_argument("--stem", default="match_capture")
    record.add_argument("--stop-file", default="")
    record.set_defaults(func=_cmd_record)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except DeviceError as exc:
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "error": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
