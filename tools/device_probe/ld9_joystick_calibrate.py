"""M7C training-only joystick differential calibration helpers.

This tool performs one diagnostic native touch (not a control path), samples
read-only host memory windows around the verified anchor and self structs at
high frequency, and computes per-word phase diffs. It never enters real
matches and never touches game settings.
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = Path(__file__).resolve().parent
for _path in (ROOT / "src", TOOLS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from ld9_internal_control import (
    Ld9InternalControl,
    MemoryAccessError,
    _build_windows_backend,
    find_process_pids,
)

from qiuqiu.device import (
    AdbClient,
    ScrcpySession,
    ScrcpyTouchController,
    read_scrcpy_version,
)

ANCHOR_WINDOW_LO = -0x100
ANCHOR_WINDOW_HI = 0x500
SELF_WINDOW_LO = -0x40
SELF_WINDOW_HI = 0x180
PHASES = ("baseline", "down", "hold", "post")
KNOWN_OFFSETS = {
    "anchor": {0x38: "anchor+0x38", 0x3C: "anchor+0x3C"},
    "self": {0x0: "self_x", 0x4: "self_y", 0x8: "self_radius"},
}


def decode_word(word_hex: str) -> dict[str, Any]:
    raw = bytes.fromhex(word_hex)
    if len(raw) != 4:
        raise ValueError("word must be 4 bytes")
    float_value = struct.unpack("<f", raw)[0]
    int_value = struct.unpack("<i", raw)[0]
    return {
        "hex": word_hex,
        "float": float_value if math.isfinite(float_value) else None,
        "int": int_value,
    }


def phase_for_time(t_ms: float, timeline: dict[str, float]) -> str:
    if t_ms < float(timeline["down_ms"]):
        return "baseline"
    if t_ms < float(timeline["move_ms"]):
        return "down"
    if t_ms < float(timeline["up_ms"]):
        return "hold"
    return "post"


def summarize_values(values: list[str]) -> dict[str, Any]:
    if not values:
        return {"samples": 0, "distinct": 0, "hex": None, "float": None, "int": None}
    counts = Counter(values)
    mode_hex, mode_count = counts.most_common(1)[0]
    decoded = decode_word(mode_hex)
    return {
        "samples": len(values),
        "distinct": len(counts),
        "mode_count": mode_count,
        **decoded,
    }


def _float_delta(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return b - a


def analyze_samples(capture: dict[str, Any]) -> dict[str, Any]:
    """Summarize per-word phase changes in anchor/self sample windows."""
    samples = capture.get("samples") or []
    timeline = capture["timeline"]
    windows = (
        (
            "anchor",
            "anchor_hex",
            int(capture.get("anchor_window_lo", ANCHOR_WINDOW_LO)),
            int(capture.get("anchor_window_hi", ANCHOR_WINDOW_HI)),
            int(capture["anchor_addr"]),
        ),
        (
            "self",
            "self_hex",
            int(capture.get("self_window_lo", SELF_WINDOW_LO)),
            int(capture.get("self_window_hi", SELF_WINDOW_HI)),
            int(capture["self_base_addr"]),
        ),
    )
    result: dict[str, Any] = {
        "sample_count": len(samples),
        "timeline": timeline,
        "known": {},
        "windows": {},
    }
    for window_name, key, lo, hi, base_addr in windows:
        if (hi - lo) % 4 != 0:
            raise ValueError("window size must be a multiple of 4")
        word_count = (hi - lo) // 4
        changed: list[dict[str, Any]] = []
        transient_count = 0
        for index in range(word_count):
            rel_offset = lo + index * 4
            byte_pos = index * 4
            phase_values: dict[str, list[str]] = {phase: [] for phase in PHASES}
            for sample in samples:
                data_hex = sample.get(key)
                if not isinstance(data_hex, str) or len(data_hex) < (byte_pos + 4) * 2:
                    raise ValueError("sample window is shorter than declared bounds")
                word_hex = data_hex[byte_pos * 2 : (byte_pos + 4) * 2]
                phase = phase_for_time(float(sample["t_ms"]), timeline)
                phase_values[phase].append(word_hex)
            stats = {
                phase: summarize_values(phase_values[phase]) for phase in PHASES
            }
            known_name = KNOWN_OFFSETS.get(window_name, {}).get(rel_offset)
            if known_name is not None:
                result["known"][known_name] = {
                    "window": window_name,
                    "offset": rel_offset,
                    "absolute_addr": f"0x{base_addr + rel_offset:x}",
                    **stats,
                }
            base_hex = stats["baseline"]["hex"]
            down_hex = stats["down"]["hex"]
            hold_hex = stats["hold"]["hex"]
            post_hex = stats["post"]["hex"]
            if base_hex is None or hold_hex is None:
                continue
            changed_in_down = down_hex != base_hex
            changed_in_hold = hold_hex != base_hex
            if not changed_in_down and not changed_in_hold:
                continue
            returned = post_hex == base_hex if post_hex is not None else False
            transient = changed_in_hold and returned
            if transient:
                transient_count += 1
            delta = _float_delta(
                stats["baseline"]["float"], stats["hold"]["float"]
            )
            changed.append(
                {
                    "window": window_name,
                    "offset": rel_offset,
                    "absolute_addr": f"0x{base_addr + rel_offset:x}",
                    "baseline": stats["baseline"],
                    "down": stats["down"],
                    "hold": stats["hold"],
                    "post": stats["post"],
                    "changed_in_down": changed_in_down,
                    "changed_in_hold": changed_in_hold,
                    "returned_after_release": returned,
                    "transient": transient,
                    "float_delta": delta,
                }
            )
        changed.sort(
            key=lambda item: (
                0 if item["transient"] else 1,
                -abs(item["float_delta"]) if item["float_delta"] is not None else 0.0,
                abs(int(item["offset"])),
            )
        )
        result["windows"][window_name] = {
            "lo": lo,
            "hi": hi,
            "word_count": word_count,
            "changed_count": len(changed),
            "transient_count": transient_count,
            "top_changed": changed[:80],
        }
    return result


class WindowSampler:
    """Background high-frequency reader for anchor/self windows."""

    def __init__(
        self,
        memory: Any,
        anchor_addr: int,
        self_base_addr: int,
        *,
        sample_ms: float,
    ) -> None:
        self.memory = memory
        self.anchor_addr = anchor_addr
        self.self_base_addr = self_base_addr
        self.sample_ms = float(sample_ms)
        self.samples: list[dict[str, Any]] = []
        self.error: BaseException | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0

    def start(self) -> None:
        self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0

    def _run(self) -> None:
        interval_s = self.sample_ms / 1000.0
        next_t = 0.0
        anchor_size = ANCHOR_WINDOW_HI - ANCHOR_WINDOW_LO
        self_size = SELF_WINDOW_HI - SELF_WINDOW_LO
        try:
            while not self._stop.is_set():
                now = time.perf_counter() - self._t0
                if now < next_t:
                    self._stop.wait(next_t - now)
                    if self._stop.is_set():
                        break
                    now = time.perf_counter() - self._t0
                anchor_bytes = self.memory.read(
                    self.anchor_addr + ANCHOR_WINDOW_LO, anchor_size
                )
                self_bytes = self.memory.read(
                    self.self_base_addr + SELF_WINDOW_LO, self_size
                )
                t_ms = (time.perf_counter() - self._t0) * 1000.0
                if len(anchor_bytes) != anchor_size or len(self_bytes) != self_size:
                    raise MemoryAccessError("short read in calibration sampler")
                self.samples.append(
                    {
                        "t_ms": round(t_ms, 3),
                        "anchor_hex": anchor_bytes.hex(),
                        "self_hex": self_bytes.hex(),
                    }
                )
                next_t += interval_s
                if next_t < now:
                    next_t = now + interval_s
        except BaseException as exc:  # noqa: BLE001 - sampler must record all failures
            self.error = exc

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                raise MemoryAccessError("calibration sampler thread did not stop")
        if self.error is not None:
            raise MemoryAccessError(f"calibration sampler failed: {self.error}") from self.error


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _safe_label(label: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)
    return cleaned[:64] or "capture"


def _resolve_pid(pid: int | None, process_name: str) -> int:
    if pid is not None:
        return int(pid)
    pids = find_process_pids(process_name)
    if len(pids) != 1:
        raise RuntimeError(f"{process_name}: expected unique PID, found {pids}")
    return pids[0]


def _capture_png_in_thread(
    adb_path: str,
    serial: str,
    output_path: Path,
    timeline: dict[str, float],
    sampler: WindowSampler,
    errors: list[str],
) -> threading.Thread:
    def _worker() -> None:
        try:
            adb = AdbClient(adb_path)
            adb.select_device(serial)
            timeline["during_capture_start_ms"] = sampler.elapsed_ms()
            adb.screencap_png(output_path)
            timeline["during_capture_end_ms"] = sampler.elapsed_ms()
        except BaseException as exc:  # noqa: BLE001 - report async screenshot failure
            errors.append(f"during screenshot failed: {type(exc).__name__}: {exc}")

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    return thread


def run_touch_diff(args: argparse.Namespace) -> int:
    if not args.training_confirmed:
        raise RuntimeError(
            "refusing native touch without --training-confirmed after visual scene check"
        )
    artifacts = Path(args.artifact_dir)
    artifacts.mkdir(parents=True, exist_ok=True)
    label = _safe_label(args.label)
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    foreground = adb.foreground_state()
    if foreground.current_package != "com.ztgame.bob":
        raise RuntimeError(
            f"game is not foreground: current_package={foreground.current_package}"
        )
    version = read_scrcpy_version(args.scrcpy_dir)
    before_path = artifacts / f"{label}_before.png"
    width, height = adb.screencap_png(before_path)
    if not (0 <= args.start_x < width and 0 <= args.start_y < height):
        raise RuntimeError("touch start outside captured screen")
    if not (0 <= args.end_x < width and 0 <= args.end_y < height):
        raise RuntimeError("touch end outside captured screen")
    pid = _resolve_pid(args.pid, args.process_name)
    memory = _build_windows_backend(pid, writable=False)
    sampler: WindowSampler | None = None
    screenshots = {"before": str(before_path)}
    timeline: dict[str, float] = {}
    shot_errors: list[str] = []
    cleanup_errors: list[str] = []
    active_after: list[int] = []
    started_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        control = Ld9InternalControl(memory)
        state = control.read_state(rescan=True)
        anchor_addr = state.anchor_addr
        self_base_addr = state.self_base_addr
        sampler = WindowSampler(
            memory,
            anchor_addr,
            self_base_addr,
            sample_ms=args.sample_ms,
        )
        sampler.start()
        time.sleep(args.baseline_ms / 1000.0)
        during_path = artifacts / f"{label}_during.png"
        after_path = artifacts / f"{label}_after_release.png"
        with ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=version,
            video=False,
            control=True,
        ) as session:
            if session.control_socket is None:
                raise RuntimeError("scrcpy control socket was not established")
            controller = ScrcpyTouchController(
                session.control_socket, width, height
            )
            shot_thread: threading.Thread | None = None
            try:
                guard = adb.foreground_state()
                if guard.current_package != "com.ztgame.bob":
                    raise RuntimeError(
                        "game left foreground before native touch: "
                        f"{guard.current_package}"
                    )
                timeline["down_ms"] = sampler.elapsed_ms()
                controller.down(1, args.start_x, args.start_y)
                time.sleep(args.lead_ms / 1000.0)
                timeline["move_ms"] = sampler.elapsed_ms()
                controller.move(1, args.end_x, args.end_y)
                shot_thread = _capture_png_in_thread(
                    args.adb,
                    args.serial,
                    during_path,
                    timeline,
                    sampler,
                    shot_errors,
                )
                time.sleep(args.hold_ms / 1000.0)
                timeline["up_ms"] = sampler.elapsed_ms()
                controller.up(1)
                time.sleep(args.post_ms / 1000.0)
                timeline["end_ms"] = sampler.elapsed_ms()
            finally:
                try:
                    controller.close()
                except BaseException as exc:  # noqa: BLE001 - collect cleanup failure
                    cleanup_errors.append(f"{type(exc).__name__}: {exc}")
                active_after = list(controller.active_pointer_ids)
                if shot_thread is not None:
                    shot_thread.join(timeout=5.0)
                    if shot_thread.is_alive():
                        shot_errors.append("during screenshot thread did not finish")
        if shot_errors:
            raise RuntimeError("; ".join(shot_errors))
        screenshots["during"] = str(during_path)
        after_w, after_h = adb.screencap_png(after_path)
        screenshots["after_release"] = str(after_path)
        timeline["after_capture_ms"] = sampler.elapsed_ms()
        foreground_after = adb.foreground_state()
        sampler.stop()
        if cleanup_errors:
            raise RuntimeError("; ".join(cleanup_errors))
        if not all(key in timeline for key in ("down_ms", "move_ms", "up_ms", "end_ms")):
            raise RuntimeError("incomplete touch timeline")
        capture = {
            "status": "ok",
            "label": label,
            "captured_at_local": started_wall,
            "pid": pid,
            "anchor_addr": anchor_addr,
            "self_base_addr": self_base_addr,
            "anchor_window_lo": ANCHOR_WINDOW_LO,
            "anchor_window_hi": ANCHOR_WINDOW_HI,
            "self_window_lo": SELF_WINDOW_LO,
            "self_window_hi": SELF_WINDOW_HI,
            "touch": {
                "start": [args.start_x, args.start_y],
                "end": [args.end_x, args.end_y],
                "lead_ms": args.lead_ms,
                "hold_ms": args.hold_ms,
                "pointer_id": 1,
            },
            "screen": {"width": width, "height": height, "after": [after_w, after_h]},
            "foreground_before": foreground.to_dict(),
            "foreground_after": foreground_after.to_dict(),
            "timeline": timeline,
            "screenshots": screenshots,
            "active_pointers_after": active_after,
            "cleanup_errors": cleanup_errors,
            "samples": sampler.samples,
        }
        analysis = analyze_samples(capture)
        capture_path = artifacts / f"{label}_capture.json"
        analysis_path = artifacts / f"{label}_analysis.json"
        _write_json(capture_path, capture)
        _write_json(analysis_path, analysis)
        summary = {
            "status": "ok",
            "label": label,
            "capture": str(capture_path),
            "analysis": str(analysis_path),
            "sample_count": len(sampler.samples),
            "sample_interval_ms_target": args.sample_ms,
            "timeline_ms": {k: round(v, 2) for k, v in timeline.items()},
            "touch": capture["touch"],
            "known": analysis["known"],
            "windows": {
                name: {
                    "changed_count": data["changed_count"],
                    "transient_count": data["transient_count"],
                    "top_changed": data["top_changed"][:20],
                }
                for name, data in analysis["windows"].items()
            },
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        if sampler is not None:
            try:
                sampler.stop()
            except BaseException as exc:  # noqa: BLE001 - best-effort final cleanup
                print(f"sampler cleanup failed: {exc}", file=sys.stderr)
        close = getattr(memory, "close", None)
        if callable(close):
            close()


def cmd_analyze(args: argparse.Namespace) -> int:
    capture = json.loads(Path(args.capture).read_text(encoding="utf-8"))
    analysis = analyze_samples(capture)
    if args.output:
        _write_json(Path(args.output), analysis)
    print(json.dumps(analysis, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, default=None)
    parser.add_argument("--process-name", default="Ld9BoxHeadless.exe")
    parser.add_argument("--artifact-dir", default="artifacts/m7c")
    sub = parser.add_subparsers(dest="command", required=True)
    touch = sub.add_parser("touch-diff", help="one native touch with high-frequency diff")
    touch.add_argument("--adb", default=r"D:\mygam\LDPlayer9\adb.exe")
    touch.add_argument("--serial", default="emulator-5556")
    touch.add_argument(
        "--scrcpy-dir",
        default=str(
            ROOT
            / "ops"
            / "local"
            / "tools"
            / "scrcpy-3.3.4"
            / "scrcpy-win64-v3.3.4"
        ),
    )
    touch.add_argument("--label", default="touch")
    touch.add_argument("--training-confirmed", action="store_true")
    touch.add_argument("--start-x", type=int, default=500)
    touch.add_argument("--start-y", type=int, default=800)
    touch.add_argument("--end-x", type=int, default=650)
    touch.add_argument("--end-y", type=int, default=800)
    touch.add_argument("--lead-ms", type=float, default=80.0)
    touch.add_argument("--hold-ms", type=float, default=700.0)
    touch.add_argument("--baseline-ms", type=float, default=500.0)
    touch.add_argument("--post-ms", type=float, default=600.0)
    touch.add_argument("--sample-ms", type=float, default=10.0)
    analyze = sub.add_parser("analyze", help="re-analyze a saved capture JSON")
    analyze.add_argument("--capture", required=True)
    analyze.add_argument("--output", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "touch-diff":
        return run_touch_diff(args)
    if args.command == "analyze":
        return cmd_analyze(args)
    raise RuntimeError(f"unknown command: {args.command}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BaseException as exc:
        if isinstance(exc, SystemExit):
            raise
        print(
            json.dumps(
                {"status": "blocked", "error": f"{type(exc).__name__}: {exc}"}
            )
        )
        raise SystemExit(1) from exc
