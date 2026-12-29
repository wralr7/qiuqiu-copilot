"""M4H controlled real-scrcpy regression for the spore-split tutorial.

Commands:

* ``preflight`` captures and classifies a frame without sending touch input.
* ``audit`` re-checks the known M3F success/failure frame ranges offline.
* ``live`` runs the M4A macro through M4C + real scrcpy after explicit visual
  confirmation of the training scene and current foreground package.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import numpy as np

from qiuqiu.device.adb import AdbClient
from qiuqiu.device.cached_guard import CachedTrainingSceneGuard
from qiuqiu.device.calibration import TrainingGateError, TrainingSceneGuard
from qiuqiu.device.contracts import GAME_PACKAGE, DeviceError
from qiuqiu.device.scrcpy import ScrcpySession, read_scrcpy_version
from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController
from qiuqiu.device.training_backend import ScrcpyTrainingBackend
from qiuqiu.device.training_verification import TrainingRoundVerifier
from qiuqiu.device.training_visual import (
    TrainingVisualOutcome,
    classify_training_frame,
    parse_screencap_raw,
)
from qiuqiu.skills.training_camp import (
    SporeSplitTutorialMacro,
    SporeSplitTutorialRecipe,
    TutorialEvent,
    TutorialState,
    build_round_plan,
)

WIDTH = 1920
HEIGHT = 1080


def _client(args: argparse.Namespace) -> AdbClient:
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    return adb


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_ppm(path: Path, frame: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = f"P6\n{frame.shape[1]} {frame.shape[0]}\n255\n".encode("ascii")
    path.write_bytes(header + np.ascontiguousarray(frame).tobytes())


def _capture_rgb(adb: AdbClient) -> np.ndarray:
    result = adb.run_raw(["exec-out", "screencap"], timeout=10.0)
    return parse_screencap_raw(result.stdout)


def _precise_wait_ms(duration_ms: int) -> None:
    if duration_ms <= 0:
        return
    deadline = time.perf_counter() + duration_ms / 1000.0
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        time.sleep(remaining)
    # Guard against int rounding in the millisecond clock used by the macro.
    while time.perf_counter() < deadline + 0.0005:
        time.sleep(0.0005)


class _TimingController:
    """Delegate to the real ScrcpyTouchController while recording send timing."""

    def __init__(
        self,
        inner: ScrcpyTouchController,
        clock_ms: Any,
    ) -> None:
        self.screen_width = inner.screen_width
        self.screen_height = inner.screen_height
        self._inner = inner
        self._clock_ms = clock_ms
        self.calls: list[dict[str, Any]] = []

    def _record(
        self,
        method: str,
        pointer_id: int,
        x: int | None = None,
        y: int | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.calls.append(
            {
                "method": method,
                "pointer_id": pointer_id,
                "x": x,
                "y": y,
                "error": f"{type(error).__name__}: {error}" if error else None,
            }
        )

    def down(self, pointer_id: int, x: int, y: int) -> None:
        started = self._clock_ms()
        error: BaseException | None = None
        try:
            self._inner.down(pointer_id, x, y)
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._record("down", pointer_id, x, y, error)
            self.calls[-1]["started_ms"] = started
            self.calls[-1]["finished_ms"] = self._clock_ms()

    def move(self, pointer_id: int, x: int, y: int) -> None:
        started = self._clock_ms()
        error: BaseException | None = None
        try:
            self._inner.move(pointer_id, x, y)
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._record("move", pointer_id, x, y, error)
            self.calls[-1]["started_ms"] = started
            self.calls[-1]["finished_ms"] = self._clock_ms()

    def up(self, pointer_id: int) -> None:
        started = self._clock_ms()
        error: BaseException | None = None
        try:
            self._inner.up(pointer_id)
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._record("up", pointer_id, None, None, error)
            self.calls[-1]["started_ms"] = started
            self.calls[-1]["finished_ms"] = self._clock_ms()


def _analyze_timing(
    trace: list[dict[str, Any]],
    calls: list[dict[str, Any]],
    plan: tuple[Any, ...],
) -> dict[str, Any]:
    touch_events = [event for event in trace if event["kind"] in {"down", "move", "up"}]
    per_round: dict[int, list[dict[str, Any]]] = {}
    unpaired: list[dict[str, Any]] = []
    for index, call in enumerate(calls):
        if index >= len(touch_events):
            unpaired.append(call)
            continue
        event = touch_events[index]
        round_number = index // len(plan) + 1
        step_index = index % len(plan)
        planned = plan[step_index]
        per_round.setdefault(round_number, []).append(
            {
                **call,
                "planned_action": planned.action,
                "planned_offset_ms": planned.offset_ms,
                "trace_timestamp_ms": event["timestamp_ms"],
                "send_lag_ms": call["started_ms"] - event["timestamp_ms"],
            }
        )

    summaries: list[dict[str, Any]] = []
    for round_number in sorted(per_round):
        rows = per_round[round_number]
        first_started = rows[0]["started_ms"]
        deltas: list[float] = []
        for row in rows:
            actual_offset = row["started_ms"] - first_started
            row["actual_offset_ms"] = actual_offset
            row["delta_vs_plan_ms"] = actual_offset - row["planned_offset_ms"]
            deltas.append(float(row["delta_vs_plan_ms"]))
        send_lags = [float(row["send_lag_ms"]) for row in rows]
        send_durations = [
            float(row["finished_ms"] - row["started_ms"]) for row in rows
        ]
        summaries.append(
            {
                "round": round_number,
                "touch_count": len(rows),
                "first_started_wall_ms": first_started,
                "last_finished_wall_ms": rows[-1]["finished_ms"],
                "max_abs_delta_vs_plan_ms": round(max(abs(value) for value in deltas), 2),
                "min_delta_vs_plan_ms": round(min(deltas), 2),
                "max_delta_vs_plan_ms": round(max(deltas), 2),
                "mean_abs_delta_vs_plan_ms": round(
                    sum(abs(value) for value in deltas) / len(deltas),
                    2,
                ),
                "max_send_lag_after_trace_ms": round(max(send_lags), 2),
                "max_send_duration_ms": round(max(send_durations), 2),
                "touches": rows,
            }
        )
    return {
        "expected_touches_per_round": len(plan),
        "paired_touch_count": sum(len(rows) for rows in per_round.values()),
        "unpaired_calls": unpaired,
        "rounds": summaries,
    }


def cmd_preflight(args: argparse.Namespace) -> int:
    adb = _client(args)
    artifact_dir = Path(args.artifacts_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    foreground = adb.foreground_state()
    width, height = adb.wm_size()
    frame = _capture_rgb(adb)
    verdict = classify_training_frame(frame)
    ppm_path = artifact_dir / "preflight.ppm"
    _write_ppm(ppm_path, frame)
    png_path = artifact_dir / "preflight.png"
    adb.screencap_png(png_path)
    payload = {
        "adb_serial": adb.serial,
        "wm_size": [width, height],
        "foreground": foreground.to_dict(),
        "foreground_ok": foreground.current_package == GAME_PACKAGE,
        "verdict": {
            "outcome": verdict.outcome.value,
            "confidence": verdict.confidence,
            "reasons": list(verdict.reasons),
            "metrics": verdict.metrics,
        },
        "raw_frame": str(ppm_path),
        "png_frame": str(png_path),
    }
    _write_json(artifact_dir / "preflight.json", payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["foreground_ok"] else 2


def cmd_audit(args: argparse.Namespace) -> int:
    """Offline range audit of the ignored M3F frame evidence."""

    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - offline helper only
        raise RuntimeError("Pillow is required for the offline PNG artifact audit") from exc

    root = Path(args.artifacts_root)
    expected: dict[str, tuple[set[int], set[int]]] = {
        "r1_frames": (set(range(104, 151)), set()),
        "r2b_frames": (set(range(109, 156)), set()),
        "r3_frames": (
            set(range(110, 155)),
            set(range(168, 172)) | set(range(176, 212)),
        ),
        "r2c_frames": (set(), set()),
        "obs1_frames": (set(), set()),
        "obs2_frames": (set(), set()),
        "stop1_frames": (set(), set()),
    }
    summary: dict[str, Any] = {"root": str(root), "directories": {}}
    errors: list[str] = []
    total_frames = 0
    for directory, (expected_success, expected_completion) in expected.items():
        rows = []
        for path in sorted(
            (root / directory).glob("f_*.png"),
            key=lambda item: int(re.search(r"(\d+)", item.stem).group(1)),
        ):
            index = int(re.search(r"(\d+)", path.stem).group(1))
            frame = np.asarray(Image.open(path).convert("RGB"))
            verdict = classify_training_frame(frame)
            rows.append((index, verdict))
        total_frames += len(rows)
        success_ids = [
            index
            for index, verdict in rows
            if verdict.outcome is TrainingVisualOutcome.SUCCESS_TOAST
        ]
        completion_ids = [
            index
            for index, verdict in rows
            if verdict.outcome is TrainingVisualOutcome.COMPLETION
        ]
        false_success = sorted(set(success_ids) - expected_success)
        missed_success = sorted(expected_success - set(success_ids))
        false_completion = sorted(set(completion_ids) - expected_completion)
        missed_completion = sorted(expected_completion - set(completion_ids))
        if false_success or missed_success or false_completion or missed_completion:
            errors.append(
                f"{directory}: false_success={false_success}, "
                f"missed_success={missed_success}, "
                f"false_completion={false_completion}, "
                f"missed_completion={missed_completion}"
            )
        summary["directories"][directory] = {
            "frames": len(rows),
            "success_ranges": [
                min(success_ids),
                max(success_ids),
            ]
            if success_ids
            else [],
            "completion_ranges": [
                min(completion_ids),
                max(completion_ids),
            ]
            if completion_ids
            else [],
            "false_success": false_success,
            "missed_success": missed_success,
            "false_completion": false_completion,
            "missed_completion": missed_completion,
        }
    special = root / "20_fresh_round.png"
    if special.is_file():
        verdict = classify_training_frame(np.asarray(Image.open(special).convert("RGB")))
        summary["special_negative_20_fresh_round"] = verdict.outcome.value
        if verdict.outcome in {
            TrainingVisualOutcome.SUCCESS_TOAST,
            TrainingVisualOutcome.COMPLETION,
        }:
            errors.append("20_fresh_round.png was falsely accepted")
    summary["total_frames"] = total_frames
    summary["errors"] = errors
    summary["ok"] = not errors
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


def cmd_live(args: argparse.Namespace) -> int:
    if not args.training_confirmed:
        print(
            "Refusing live regression: pass --training-confirmed only after "
            "visually confirming the 吐孢子分身 tutorial (0/3) is on screen.",
            file=sys.stderr,
        )
        return 2
    adb = _client(args)
    artifact_dir = Path(args.artifacts_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    report_path = artifact_dir / "run_report.json"
    report: dict[str, Any] = {
        "phase": "M4H",
        "runtime_version": "19.7.3(83001217)",
        "base_apk": "19.6.0(1960)",
        "scope": "training camp spore-split tutorial only",
        "adb_serial": adb.serial,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": {
            "guard_max_age_s": args.guard_max_age_s,
            "guard_refresh_interval_s": args.guard_refresh_interval_s,
            "verify_timeout_s": args.verify_timeout_s,
            "poll_interval_s": args.poll_interval_s,
            "ready_persist_s": args.ready_persist_s,
            "macro_timeout_ms": args.macro_timeout_ms,
        },
    }

    foreground = adb.foreground_state()
    size = adb.wm_size()
    preflight_frame = _capture_rgb(adb)
    preflight_verdict = classify_training_frame(preflight_frame)
    preflight_ppm = artifact_dir / "live_preflight.ppm"
    _write_ppm(preflight_ppm, preflight_frame)
    adb.screencap_png(artifact_dir / "live_preflight.png")
    report["preflight"] = {
        "wm_size": list(size),
        "foreground": foreground.to_dict(),
        "outcome": preflight_verdict.outcome.value,
        "confidence": preflight_verdict.confidence,
        "reasons": list(preflight_verdict.reasons),
        "metrics": preflight_verdict.metrics,
        "frame": str(preflight_ppm),
    }
    if set(size) != {WIDTH, HEIGHT}:
        report["error"] = f"unexpected screen size {size}"
        _write_json(report_path, report)
        return 3
    if foreground.current_package != GAME_PACKAGE:
        report["error"] = f"foreground {foreground.current_package!r} is not game"
        _write_json(report_path, report)
        return 3
    if preflight_verdict.outcome is not TrainingVisualOutcome.TRAINING_READY:
        report["error"] = (
            "preflight frame is not the active tutorial instructional UI: "
            f"{preflight_verdict.outcome.value}"
        )
        _write_json(report_path, report)
        return 3

    recipe = SporeSplitTutorialRecipe.from_profile()
    plan = build_round_plan(recipe)
    version = read_scrcpy_version(args.scrcpy_dir)
    report["scrcpy_version"] = version
    report["recipe"] = {
        "profile_id": recipe.profile_id,
        "runtime_version": recipe.runtime_version,
        "aim_start": list(recipe.aim_start),
        "aim_end": list(recipe.aim_end),
        "spit_point": list(recipe.spit_point),
        "split_point": list(recipe.split_point),
        "rounds": recipe.rounds,
        "spit_count": recipe.spit_count,
        "post_move_wait_ms": recipe.post_move_wait_ms,
        "post_spit_wait_ms": recipe.post_spit_wait_ms,
        "planned_offsets_ms": [step.offset_ms for step in plan],
    }

    epoch = time.perf_counter()

    def clock_ms() -> int:
        return round((time.perf_counter() - epoch) * 1000.0)

    trace: list[dict[str, Any]] = []
    round_records: list[dict[str, Any]] = []
    current_round: dict[str, Any] = {"record": None, "last_outcome": None}

    def on_event(event: TutorialEvent) -> None:
        trace.append(asdict(event))

    def capture_frame() -> np.ndarray:
        return _capture_rgb(adb)

    def on_frame(
        index: int,
        elapsed_s: float,
        verdict: Any,
        frame: np.ndarray,
    ) -> None:
        record = current_round["record"]
        if record is None:
            return
        record["frames"].append(
            {
                "index": index,
                "elapsed_s": round(elapsed_s, 3),
                "outcome": verdict.outcome.value,
                "confidence": verdict.confidence,
                "reasons": list(verdict.reasons),
                "metrics": verdict.metrics,
            }
        )
        if index == 1 or verdict.outcome.value != current_round["last_outcome"]:
            name = (
                f"round{record['round']}_poll{index:02d}_"
                f"{verdict.outcome.value}.ppm"
            )
            path = artifact_dir / name
            _write_ppm(path, frame)
            record["screenshots"].append(
                {
                    "file": name,
                    "elapsed_s": round(elapsed_s, 3),
                    "outcome": verdict.outcome.value,
                }
            )
            current_round["last_outcome"] = verdict.outcome.value

    verifier = TrainingRoundVerifier(
        capture_frame,
        poll_interval_s=args.poll_interval_s,
        timeout_s=args.verify_timeout_s,
        ready_persist_s=args.ready_persist_s,
        on_frame=on_frame,
    )

    session: ScrcpySession | None = None
    cached_guard: CachedTrainingSceneGuard | None = None
    backend: ScrcpyTrainingBackend | None = None
    timing_controller: _TimingController | None = None
    controller: ScrcpyTouchController | None = None
    macro: SporeSplitTutorialMacro | None = None
    macro_state: TutorialState | None = None
    run_exception: BaseException | None = None
    final_verdict: Any = None
    cleanup_errors: list[str] = []

    try:
        session = ScrcpySession.start(
            adb,
            args.scrcpy_dir,
            version=version,
            video=False,
            control=True,
        )
        if session.control_socket is None:
            raise RuntimeError("scrcpy control socket was not established")
        controller = ScrcpyTouchController(
            session.control_socket,
            WIDTH,
            HEIGHT,
        )
        try:
            timing_controller = _TimingController(controller, clock_ms)
            inner_guard = TrainingSceneGuard(
                adb,
                training_confirmed=True,
            )
            cached_guard = CachedTrainingSceneGuard(
                inner_guard,
                max_age_s=args.guard_max_age_s,
                refresh_interval_s=args.guard_refresh_interval_s,
            )
            backend = ScrcpyTrainingBackend(
                timing_controller,
                guard=cached_guard.verify,
            )

            def verify_hook(round_result: Any) -> bool:
                round_number = round_result.round_number
                current_round["record"] = {
                    "round": round_number,
                    "frames": [],
                    "screenshots": [],
                }
                current_round["last_outcome"] = None
                verification = verifier.verify_round(round_number)
                record = current_round["record"]
                record.update(
                    {
                        "confirmed": verification.confirmed,
                        "reason": verification.reason,
                        "frames_observed": verification.frames,
                        "elapsed_s": round(verification.elapsed_s, 3),
                        "accepted_outcome": (
                            verification.accepted_outcome.value
                            if verification.accepted_outcome
                            else None
                        ),
                        "success_seen_at_s": verification.success_seen_at_s,
                        "completion_seen_at_s": verification.completion_seen_at_s,
                        "ready_seen_since_s": verification.ready_seen_since_s,
                        "last_metrics": (
                            verification.last_result.metrics
                            if verification.last_result
                            else {}
                        ),
                    }
                )
                round_records.append(record)
                if verification.confirmed:
                    assert cached_guard is not None
                    cached_guard.verify()
                    return True
                return False

            macro = SporeSplitTutorialMacro(
                recipe=recipe,
                backend=backend,
                clock=clock_ms,
                wait_ms=_precise_wait_ms,
                verify_hook=verify_hook,
                timeout_ms=args.macro_timeout_ms,
                on_event=on_event,
            )
            cached_guard.start()
            try:
                macro_state = macro.run()
            except BaseException as exc:  # noqa: BLE001 - reported after cleanup
                run_exception = exc
            finally:
                assert backend is not None
                try:
                    backend.stop_all()
                except BaseException as exc:  # noqa: BLE001 - record cleanup
                    cleanup_errors.append(f"backend.stop_all: {type(exc).__name__}: {exc}")
                try:
                    cached_guard.stop()
                except BaseException as exc:  # noqa: BLE001 - record cleanup
                    cleanup_errors.append(f"guard.stop: {type(exc).__name__}: {exc}")
        finally:
            try:
                controller.close()
            except BaseException as exc:  # noqa: BLE001 - record cleanup
                cleanup_errors.append(f"controller.close: {type(exc).__name__}: {exc}")
        report["controller_active_after_close"] = list(controller.active_pointer_ids)

        final_frame = _capture_rgb(adb)
        final_verdict = classify_training_frame(final_frame)
        final_ppm = artifact_dir / "final.ppm"
        _write_ppm(final_ppm, final_frame)
        adb.screencap_png(artifact_dir / "final.png")
        report["final_frame"] = {
            "outcome": final_verdict.outcome.value,
            "confidence": final_verdict.confidence,
            "reasons": list(final_verdict.reasons),
            "metrics": final_verdict.metrics,
            "raw_frame": str(final_ppm),
            "png_frame": str(artifact_dir / "final.png"),
        }
    except BaseException as exc:  # noqa: BLE001 - report then exit nonzero
        run_exception = exc
    finally:
        if session is not None:
            try:
                session.close()
            except BaseException as exc:  # noqa: BLE001 - record cleanup
                cleanup_errors.append(f"session.close: {type(exc).__name__}: {exc}")

    report["macro"] = {
        "state": macro_state.value if macro_state is not None else None,
        "abort_reason": (
            macro.abort_reason.value
            if macro is not None and macro.abort_reason is not None
            else None
        ),
        "abort_detail": macro.abort_detail if macro is not None else "",
        "verify_calls": macro.verify_calls if macro is not None else 0,
        "rounds_verified": macro.rounds_verified if macro is not None else 0,
        "stop_calls": macro.stop_calls if macro is not None else 0,
        "stop_error": (
            f"{type(macro.stop_error).__name__}: {macro.stop_error}"
            if macro is not None and macro.stop_error is not None
            else None
        ),
        "run_exception": (
            f"{type(run_exception).__name__}: {run_exception}"
            if run_exception is not None
            else None
        ),
    }
    report["rounds"] = round_records
    report["trace"] = trace
    report["touches"] = timing_controller.calls if timing_controller is not None else []
    report["timing"] = _analyze_timing(
        trace,
        timing_controller.calls if timing_controller is not None else [],
        plan,
    )
    report["guard_stats"] = cached_guard.stats() if cached_guard is not None else None
    report["backend_active_after_cleanup"] = (
        list(backend.active_pointer_ids) if backend is not None else []
    )
    report["controller_active_after_close"] = (
        list(controller.active_pointer_ids) if controller is not None else []
    )
    report["cleanup_errors"] = cleanup_errors
    report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["tutorial_done"] = (
        macro_state is TutorialState.TUTORIAL_DONE
        and final_verdict is not None
        and final_verdict.outcome is TrainingVisualOutcome.COMPLETION
        and not cleanup_errors
    )
    _write_json(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["tutorial_done"]:
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adb",
        default=os.environ.get("QIUQIU_ADB", "adb"),
        help="ADB executable path (default: QIUQIU_ADB or adb)",
    )
    parser.add_argument("--serial", default=None)
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser(
        "preflight",
        help="read-only screenshot classification before any touch",
    )
    preflight.add_argument("--artifacts-dir", default="artifacts/m4h")
    preflight.set_defaults(func=cmd_preflight)

    audit = subparsers.add_parser(
        "audit",
        help="offline M3F success/failure frame range audit (requires Pillow)",
    )
    audit.add_argument("--artifacts-root", default="artifacts/m3f")
    audit.set_defaults(func=cmd_audit)

    live = subparsers.add_parser(
        "live",
        help="controlled M4A+M4C+real scrcpy three-round regression",
    )
    live.add_argument("--scrcpy-dir", required=True)
    live.add_argument(
        "--training-confirmed",
        action="store_true",
        help="required after visually confirming 吐孢子分身 tutorial at 0/3",
    )
    live.add_argument("--artifacts-dir", default="artifacts/m4h")
    live.add_argument("--guard-max-age-s", type=float, default=0.75)
    live.add_argument("--guard-refresh-interval-s", type=float, default=0.05)
    live.add_argument("--verify-timeout-s", type=float, default=7.0)
    live.add_argument("--poll-interval-s", type=float, default=0.12)
    live.add_argument("--ready-persist-s", type=float, default=0.6)
    live.add_argument("--macro-timeout-ms", type=int, default=60_000)
    live.set_defaults(func=cmd_live)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (DeviceError, TrainingGateError, RuntimeError, ValueError) as exc:
        print(f"M4H regression error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
