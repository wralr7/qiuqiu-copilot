"""Reproducible M2A device probes.

Safety boundary: every probe requires the foreground package to be explicitly
allowlisted (default: Android Settings) and refuses the game package even if a
caller mistakenly passes it. No probe starts matching or opens the game.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device import (  # noqa: E402
    DEFAULT_PROBE_PACKAGES,
    GAME_PACKAGE,
    SCRCPY_VERSION,
    AdbClient,
    CleanupError,
    DeviceError,
    ScrcpySession,
    ScrcpyTouchController,
    TouchProbeSummary,
    capture_frames,
    read_scrcpy_version,
)
from qiuqiu.device.contracts import FrameStats, percentile  # noqa: E402


def _client(args: argparse.Namespace) -> AdbClient:
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    return adb


def _guard(adb: AdbClient, allowed: list[str]) -> None:
    if GAME_PACKAGE in allowed:
        raise DeviceError(f"{GAME_PACKAGE} must never be allowlisted for probes")
    adb.foreground_state().ensure_safe_for_probe(allowed)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _restore_setting(adb: AdbClient, namespace: str, key: str, original: str) -> None:
    if original in {"", "null"}:
        adb.delete_setting(namespace, key)
    else:
        adb.set_setting(namespace, key, original)


@contextlib.contextmanager
def _pointer_overlays(adb: AdbClient):
    """Temporarily enable Android's built-in pointer-location test overlay."""

    originals = {
        "pointer_location": adb.get_setting("system", "pointer_location"),
        "show_touches": adb.get_setting("system", "show_touches"),
    }
    try:
        adb.set_setting("system", "pointer_location", "1")
        adb.set_setting("system", "show_touches", "1")
        time.sleep(0.4)
        yield originals
    finally:
        restore_errors: list[str] = []
        for key, original in originals.items():
            try:
                _restore_setting(adb, "system", key, original)
            except DeviceError as exc:
                restore_errors.append(f"{key}: {exc}")
        if restore_errors:
            print(
                "WARNING: failed to restore probe settings: "
                + "; ".join(restore_errors),
                file=sys.stderr,
            )


def cmd_info(args: argparse.Namespace) -> int:
    adb = _client(args)
    width, height = adb.wm_size()
    foreground = adb.foreground_state()
    package_info = adb.package_info("com.ztgame.bob")
    payload = {
        "android_release": adb.getprop("ro.build.version.release"),
        "sdk": adb.getprop("ro.build.version.sdk"),
        "model": adb.getprop("ro.product.model"),
        "wm_size": [width, height],
        "game_package": {
            "name": package_info.package,
            "version_name": package_info.version_name,
            "version_code": package_info.version_code,
        },
        "foreground": foreground.to_dict(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_frames(args: argparse.Namespace) -> int:
    if args.seconds < 1.0:
        raise DeviceError("--seconds must be at least 1")
    adb = _client(args)
    allowed = args.allow_package or list(DEFAULT_PROBE_PACKAGES)
    _guard(adb, allowed)
    cli_version = read_scrcpy_version(args.scrcpy_dir)
    if args.version and cli_version != args.version:
        raise DeviceError(
            f"scrcpy CLI is {cli_version}, expected --version {args.version}"
        )
    artifacts = Path(args.artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    capture_out = Path(args.capture_out) if args.capture_out else artifacts / "video.h264"
    settings_restored: dict[str, str] | None = None
    animation: dict[str, object] | None = None
    overlay_context = _pointer_overlays(adb) if args.animate else contextlib.nullcontext({})
    with overlay_context as originals:
        settings_restored = originals if args.animate else None
        if args.animate:
            _guard(adb, allowed)
        with ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=cli_version,
            video=True,
            control=args.animate,
            max_fps=args.max_fps,
            video_bit_rate=args.video_bit_rate,
        ) as session:
            if not args.animate:
                stats = capture_frames(
                    session,
                    duration_s=args.seconds,
                    min_fps=args.min_fps,
                    max_gap_s=args.max_gap_s,
                    output_path=capture_out,
                )
            else:
                if session.control_socket is None:
                    raise DeviceError("scrcpy control socket was not established")
                holder: dict[str, FrameStats | BaseException] = {}

                def _capture() -> None:
                    try:
                        holder["stats"] = capture_frames(
                            session,
                            duration_s=args.seconds,
                            min_fps=args.min_fps,
                            max_gap_s=args.max_gap_s,
                            output_path=capture_out,
                        )
                    except BaseException as exc:  # surfaced in the main thread
                        holder["error"] = exc

                capture_thread = threading.Thread(
                    target=_capture,
                    name="scrcpy-frame-capture",
                    daemon=True,
                )
                controller = ScrcpyTouchController(
                    session.control_socket,
                    session.width,
                    session.height,
                )
                capture_thread.start()
                try:
                    # Move a single pointer inside the non-interactive header band.
                    center_x = int(session.width * 0.50)
                    center_y = int(session.height * 0.085)
                    amp_x = int(session.width * 0.25)
                    amp_y = int(session.height * 0.012)
                    start_x = center_x - amp_x
                    controller.down(33, start_x, center_y)
                    animation_started = time.perf_counter()
                    animation_moves = 0
                    while capture_thread.is_alive():
                        elapsed = time.perf_counter() - animation_started
                        x = int(center_x + amp_x * math.sin(2.0 * math.pi * 0.45 * elapsed))
                        y = int(center_y + amp_y * math.sin(2.0 * math.pi * 0.90 * elapsed))
                        controller.move(33, x, y)
                        animation_moves += 1
                        time.sleep(0.02)
                finally:
                    try:
                        controller.close()
                    except CleanupError as exc:
                        if "error" not in holder:
                            holder["error"] = exc
                capture_thread.join(timeout=5.0)
                if capture_thread.is_alive():
                    raise DeviceError("frame capture thread did not exit")
                if "error" in holder:
                    raise holder["error"]
                stats = holder.get("stats")
                if not isinstance(stats, FrameStats):
                    raise DeviceError("frame capture returned no stats")
                latencies = controller.send_latency_ms
                animation = {
                    "animated": True,
                    "animation_moves": animation_moves,
                    "animation_seconds": args.seconds,
                    "send_latency_median_ms": percentile(latencies, 50.0),
                    "send_latency_p95_ms": percentile(latencies, 95.0),
                    "active_pointers_after": list(controller.active_pointer_ids),
                }
    payload = stats.to_dict()
    payload["scrcpy_version"] = cli_version
    payload["capture_out"] = str(capture_out)
    payload["animated"] = bool(args.animate)
    if settings_restored is not None:
        payload["settings_restored"] = settings_restored
    if animation is not None:
        payload.update(animation)
    stats_path = artifacts / "frame_stats.json"
    _write_json(stats_path, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if stats.passed else 2


def cmd_touch(args: argparse.Namespace) -> int:
    adb = _client(args)
    allowed = args.allow_package or list(DEFAULT_PROBE_PACKAGES)
    _guard(adb, allowed)
    cli_version = read_scrcpy_version(args.scrcpy_dir)
    if args.version and cli_version != args.version:
        raise DeviceError(
            f"scrcpy CLI is {cli_version}, expected --version {args.version}"
        )
    artifacts = Path(args.artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    width, height = adb.screencap_png(artifacts / "touch_before.png")
    if width > 0xFFFF or height > 0xFFFF:
        raise DeviceError("screen dimensions exceed scrcpy's 16-bit position field")

    cleanup_exc: CleanupError | None = None
    with _pointer_overlays(adb) as originals:
        _guard(adb, allowed)

        hold_down = (
            int(width * args.hold_x),
            int(height * args.hold_y),
        )
        hold_move = (
            int(width * args.hold_move_x),
            int(height * args.hold_move_y),
        )
        tap_point = (
            int(width * args.tap_x),
            int(height * args.tap_y),
        )
        hold_pid = 11
        tap_pid = 22
        screenshots: dict[str, str] = {"before": str(artifacts / "touch_before.png")}
        started = time.perf_counter()
        foreground_after_click = adb.foreground_state()
        with ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=cli_version,
            video=False,
            control=True,
        ) as session:
            if session.control_socket is None:
                raise DeviceError("scrcpy control socket was not established")
            controller = ScrcpyTouchController(
                session.control_socket,
                width,
                height,
            )
            try:
                controller.down(hold_pid, *hold_down)
                time.sleep(args.hold_ms / 1000.0)
                controller.move(hold_pid, *hold_move)
                time.sleep(args.hold_ms / 1000.0)
                controller.down(tap_pid, *tap_point)
                time.sleep(args.hold_ms / 1000.0)
                two_shot = artifacts / "touch_two_pointers.png"
                adb.screencap_png(two_shot)
                screenshots["two_pointers"] = str(two_shot)

                controller.move(
                    hold_pid,
                    int(width * (args.hold_move_x + 0.02)),
                    int(height * (args.hold_move_y - 0.01)),
                )
                time.sleep(args.hold_ms / 1000.0)
                moved_shot = artifacts / "touch_two_pointers_moved.png"
                adb.screencap_png(moved_shot)
                screenshots["two_pointers_moved"] = str(moved_shot)

                controller.up(tap_pid)
                time.sleep(0.45)
                _guard(adb, allowed)
                foreground_after_click = adb.foreground_state()

                controller.move(
                    hold_pid,
                    min(width - 1, hold_move[0] + int(width * 0.005)),
                    max(0, hold_move[1] - int(height * 0.005)),
                )
                time.sleep(args.hold_ms / 1000.0)
                one_shot = artifacts / "touch_one_pointer.png"
                adb.screencap_png(one_shot)
                screenshots["one_pointer"] = str(one_shot)

                controller.up(hold_pid)
                time.sleep(0.35)
                released_shot = artifacts / "touch_released.png"
                adb.screencap_png(released_shot)
                screenshots["released"] = str(released_shot)
            finally:
                try:
                    controller.close()
                except CleanupError as exc:
                    cleanup_exc = exc
            sequence_ms = (time.perf_counter() - started) * 1000.0
            latencies = controller.send_latency_ms
            active_after = controller.active_pointer_ids

        if cleanup_exc is not None:
            raise cleanup_exc
        summary = TouchProbeSummary(
            width=width,
            height=height,
            events_sent=len(latencies),
            send_latency_median_ms=percentile(latencies, 50.0),
            send_latency_p95_ms=percentile(latencies, 95.0),
            send_latency_max_ms=max(latencies),
            sequence_ms=sequence_ms,
            active_pointers_after=active_after,
            foreground_after=foreground_after_click,
            screenshots=screenshots,
        )
        payload = summary.to_dict()
        payload["scrcpy_version"] = cli_version
        payload["points"] = {
            "hold_down": list(hold_down),
            "hold_move": list(hold_move),
            "tap": list(tap_point),
            "hold_pointer_id": hold_pid,
            "tap_pointer_id": tap_pid,
        }
        payload["settings_restored"] = originals
        touch_path = artifacts / "touch_probe.json"
        _write_json(touch_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adb",
        default=os.environ.get("QIUQIU_ADB", "adb"),
        help="ADB executable path (default: QIUQIU_ADB or adb)",
    )
    parser.add_argument("--serial", default=None, help="ADB serial if multiple devices")
    subparsers = parser.add_subparsers(dest="command", required=True)

    info = subparsers.add_parser("info", help="read-only device/package/foreground info")
    info.set_defaults(func=cmd_info)

    frames = subparsers.add_parser(
        "frames",
        help="capture scrcpy video for a fixed window on a guarded non-game page",
    )
    frames.add_argument("--scrcpy-dir", required=True)
    frames.add_argument("--version", default=SCRCPY_VERSION)
    frames.add_argument("--seconds", type=float, default=10.0)
    frames.add_argument("--min-fps", type=float, default=15.0)
    frames.add_argument("--max-gap-s", type=float, default=1.0)
    frames.add_argument("--max-fps", type=int, default=30)
    frames.add_argument("--video-bit-rate", type=int, default=4_000_000)
    frames.add_argument("--capture-out", default=None)
    frames.add_argument(
        "--animate",
        action="store_true",
        help="toggle pointer-location overlay and swing one pointer in the header so frames are produced",
    )
    frames.add_argument("--artifacts", default="artifacts/probe")
    frames.add_argument(
        "--allow-package",
        action="append",
        default=None,
        help="foreground package allowed for capture; defaults to com.android.settings",
    )
    frames.set_defaults(func=cmd_frames)

    touch = subparsers.add_parser(
        "touch",
        help="inject held-stick + independent-tap multi-touch on a guarded page",
    )
    touch.add_argument("--scrcpy-dir", required=True)
    touch.add_argument("--version", default=SCRCPY_VERSION)
    touch.add_argument("--artifacts", default="artifacts/probe")
    touch.add_argument("--hold-ms", type=int, default=160)
    touch.add_argument("--hold-x", type=float, default=0.16)
    touch.add_argument("--hold-y", type=float, default=0.105)
    touch.add_argument("--hold-move-x", type=float, default=0.25)
    touch.add_argument("--hold-move-y", type=float, default=0.10)
    touch.add_argument("--tap-x", type=float, default=0.80)
    touch.add_argument("--tap-y", type=float, default=0.105)
    touch.add_argument(
        "--allow-package",
        action="append",
        default=None,
        help="foreground package allowed for touch; defaults to com.android.settings",
    )
    touch.set_defaults(func=cmd_touch)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except DeviceError as exc:
        print(f"ProbeError: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
