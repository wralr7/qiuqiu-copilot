"""Guarded M3A training-camp calibration helper.

Touch input is refused unless the caller passes --training-confirmed after
visually confirming the training scene, and the game package is foreground.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device import (
    GAME_PACKAGE,
    AdbClient,
    CleanupError,
    DeviceError,
    ScrcpySession,
    ScrcpyTouchController,
    TrainingSceneGuard,
    ViewportMapping,
    denormalize_point,
    hold_move_plan,
    read_scrcpy_version,
    tap_plan,
    validate_touch_plan,
)
from qiuqiu.device.calibration import CalibrationError
from qiuqiu.device.contracts import percentile


def _client(args: argparse.Namespace) -> AdbClient:
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    return adb


def _parse_norm(value: str) -> tuple[float, float]:
    parts = value.split(",")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("expected u,v in [0,1]")
    try:
        u, v = float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected numeric u,v") from exc
    if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
        raise argparse.ArgumentTypeError("u and v must be within [0,1]")
    return u, v


def _safe_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("_")
    return cleaned or "gesture"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def cmd_layout(args: argparse.Namespace) -> int:
    adb = _client(args)
    foreground = adb.foreground_state()
    if foreground.current_package != GAME_PACKAGE:
        raise CalibrationError(
            f"foreground is {foreground.current_package!r}, expected {GAME_PACKAGE}"
        )
    screen_width, screen_height = adb.screencap_png()
    version = read_scrcpy_version(args.scrcpy_dir)
    with ScrcpySession.start(
        adb,
        args.scrcpy_dir,
        version=version,
        video=True,
        control=False,
    ) as session:
        header = session.header
        if header is None:
            raise CalibrationError("scrcpy did not provide a video header")
        video_width, video_height = header.width, header.height
        codec = header.codec
    mapping = ViewportMapping(
        video_width,
        video_height,
        screen_width,
        screen_height,
        args.quarter_turns,
    )
    payload = {
        "screen": {
            "width": screen_width,
            "height": screen_height,
            "orientation": "landscape" if screen_width > screen_height else "portrait",
        },
        "video": {
            "width": video_width,
            "height": video_height,
            "codec": codec,
            "quarter_turns_clockwise_to_screen": args.quarter_turns,
        },
        "frame_center_to_screen": list(
            mapping.frame_to_screen(video_width // 2, video_height // 2)
        ),
        "screen_center_to_frame": list(
            mapping.screen_to_frame(screen_width // 2, screen_height // 2)
        ),
        "scrcpy_version": version,
        "foreground": foreground.to_dict(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_gesture(args: argparse.Namespace) -> int:
    adb = _client(args)
    guard = TrainingSceneGuard(
        adb,
        training_confirmed=bool(args.training_confirmed),
    )
    guard.verify()
    artifacts = Path(args.artifacts_dir)
    artifacts.mkdir(parents=True, exist_ok=True)
    label = _safe_label(args.label)
    version = read_scrcpy_version(args.scrcpy_dir)

    if args.kind == "hold_move":
        if args.end is None:
            raise CalibrationError("--end u,v is required for hold_move")
        plan = hold_move_plan(
            args.start[0],
            args.start[1],
            args.end[0],
            args.end[1],
            lead_ms=args.lead_ms,
            hold_ms=args.hold_ms,
            name=label,
        )
    else:
        plan = tap_plan(
            args.start[0],
            args.start[1],
            duration_ms=args.duration_ms,
            name=label,
        )
    validate_touch_plan(plan)

    before_path = artifacts / f"{label}_before.png"
    width, height = adb.screencap_png(before_path)
    shots: dict[str, str] = {"before": str(before_path)}
    cleanup_exc: CleanupError | None = None
    phase_elapsed: dict[str, float] = {}
    started = time.perf_counter()
    with ScrcpySession.start(
        adb,
        args.scrcpy_dir,
        version=version,
        video=False,
        control=True,
    ) as session:
        if session.control_socket is None:
            raise CalibrationError("scrcpy control socket was not established")
        controller = ScrcpyTouchController(session.control_socket, width, height)
        end_x: int | None = None
        end_y: int | None = None
        try:
            guard.verify()
            start_x, start_y = denormalize_point(
                args.start[0], args.start[1], width, height
            )
            if args.kind == "hold_move":
                assert args.end is not None
                end_x, end_y = denormalize_point(
                    args.end[0], args.end[1], width, height
                )
                t0 = time.perf_counter()
                controller.down(1, start_x, start_y)
                time.sleep(max(0.0, args.lead_ms / 1000.0))
                controller.move(1, end_x, end_y)
                phase_elapsed["down_to_move_ms"] = (time.perf_counter() - t0) * 1000.0
                time.sleep(max(0.0, args.hold_ms / 1000.0))
                during_path = artifacts / f"{label}_during.png"
                adb.screencap_png(during_path)
                shots["during"] = str(during_path)
                guard.verify()
                controller.up(1)
                phase_elapsed["hold_after_move_ms"] = (time.perf_counter() - t0) * 1000.0
                after_path = artifacts / f"{label}_after_release.png"
                adb.screencap_png(after_path)
                shots["after_release"] = str(after_path)
                guard.verify()
                time.sleep(max(0.0, args.settle_ms / 1000.0))
                settled_path = artifacts / f"{label}_settled.png"
                adb.screencap_png(settled_path)
                shots["settled"] = str(settled_path)
            else:
                t0 = time.perf_counter()
                controller.down(1, start_x, start_y)
                time.sleep(max(0.0, args.duration_ms / 1000.0))
                controller.up(1)
                phase_elapsed["tap_hold_ms"] = (time.perf_counter() - t0) * 1000.0
                guard.verify()
                after_path = artifacts / f"{label}_after.png"
                adb.screencap_png(after_path)
                shots["after"] = str(after_path)
                time.sleep(max(0.0, args.settle_ms / 1000.0))
                settled_path = artifacts / f"{label}_settled.png"
                adb.screencap_png(settled_path)
                shots["settled"] = str(settled_path)
            guard.verify()
        finally:
            try:
                controller.close()
            except CleanupError as exc:
                cleanup_exc = exc
        foreground_after = adb.foreground_state()
        active_after = controller.active_pointer_ids
        latencies = controller.send_latency_ms

    if cleanup_exc is not None:
        raise cleanup_exc
    payload = {
        "label": label,
        "kind": args.kind,
        "training_confirmed": bool(args.training_confirmed),
        "screen": {"width": width, "height": height},
        "normalized_start": list(args.start),
        "normalized_end": list(args.end) if args.end is not None else None,
        "pixel_start": [start_x, start_y],
        "pixel_end": [end_x, end_y] if end_x is not None and end_y is not None else [start_x, start_y],
        "plan": {
            "name": plan.name,
            "duration_ms": plan.duration_ms,
            "steps": [
                {
                    "offset_ms": step.offset_ms,
                    "action": step.action.name,
                    "pointer_id": step.pointer_id,
                    "u": step.u,
                    "v": step.v,
                }
                for step in plan.steps
            ],
        },
        "events_sent": len(latencies),
        "send_latency_median_ms": percentile(latencies, 50.0),
        "send_latency_p95_ms": percentile(latencies, 95.0),
        "send_latency_max_ms": max(latencies),
        "phase_elapsed": phase_elapsed,
        "total_elapsed_ms": (time.perf_counter() - started) * 1000.0,
        "active_pointers_after": list(active_after),
        "foreground_after": foreground_after.to_dict(),
        "screenshots": shots,
        "scrcpy_version": version,
    }
    _write_json(artifacts / f"{label}_summary.json", payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adb",
        default=os.environ.get("QIUQIU_ADB", "adb"),
        help="ADB executable path (default: QIUQIU_ADB or adb)",
    )
    parser.add_argument("--serial", default=None)
    subparsers = parser.add_subparsers(dest="command", required=True)

    layout = subparsers.add_parser(
        "layout",
        help="read-only screen/video viewport mapping in foreground game",
    )
    layout.add_argument("--scrcpy-dir", required=True)
    layout.add_argument("--quarter-turns", type=int, default=0)
    layout.set_defaults(func=cmd_layout)

    gesture = subparsers.add_parser(
        "gesture",
        help="guarded tap or hold-move gesture inside a visually confirmed training scene",
    )
    gesture.add_argument("--scrcpy-dir", required=True)
    gesture.add_argument(
        "--training-confirmed",
        action="store_true",
        help="required after visually confirming the training/practice scene",
    )
    gesture.add_argument("--kind", choices=["tap", "hold_move"], default="tap")
    gesture.add_argument("--start", type=_parse_norm, required=True, help="u,v in [0,1]")
    gesture.add_argument("--end", type=_parse_norm, default=None, help="u,v in [0,1]")
    gesture.add_argument("--duration-ms", type=int, default=80)
    gesture.add_argument("--lead-ms", type=int, default=80)
    gesture.add_argument("--hold-ms", type=int, default=500)
    gesture.add_argument("--settle-ms", type=int, default=400)
    gesture.add_argument("--label", default="gesture")
    gesture.add_argument("--artifacts-dir", default="artifacts/m3a")
    gesture.set_defaults(func=cmd_gesture)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (DeviceError, CalibrationError) as exc:
        print(f"CalibrationError: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
