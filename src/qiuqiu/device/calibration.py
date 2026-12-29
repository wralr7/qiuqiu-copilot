"""Calibration geometry, touch-plan validation and training-scene safety gate."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .adb import AdbClient
from .contracts import GAME_PACKAGE, ForegroundState, TouchAction
from .scrcpy_protocol import ScrcpyTouchController


class CalibrationError(RuntimeError):
    """Base class for calibration helpers."""


class CalibrationPlanError(CalibrationError):
    """A touch plan violates ordering, bounds or cleanup invariants."""


class TrainingGateError(CalibrationError):
    """Touch input was not explicitly allowed in a confirmed training scene."""


def normalize_point(x: int, y: int, width: int, height: int) -> tuple[float, float]:
    """Map a pixel inside [0, width-1] x [0, height-1] to [0, 1]."""

    if width <= 1 or height <= 1:
        raise ValueError("width and height must both be greater than 1")
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"point ({x}, {y}) outside {width}x{height}")
    return x / (width - 1), y / (height - 1)


def denormalize_point(u: float, v: float, width: int, height: int) -> tuple[int, int]:
    """Map normalized coordinates back to rounded pixel coordinates."""

    if width <= 1 or height <= 1:
        raise ValueError("width and height must both be greater than 1")
    if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
        raise ValueError(f"normalized point ({u}, {v}) outside [0, 1]")
    return round(u * (width - 1)), round(v * (height - 1))


def scale_point(
    x: int,
    y: int,
    source_width: int,
    source_height: int,
    target_width: int,
    target_height: int,
) -> tuple[int, int]:
    """Scale a point between viewports using edge-aligned normalization."""

    u, v = normalize_point(x, y, source_width, source_height)
    return denormalize_point(u, v, target_width, target_height)


def rotate_point_clockwise(
    x: int,
    y: int,
    width: int,
    height: int,
    quarter_turns: int,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Rotate a pixel clockwise and return ((x2, y2), (width2, height2))."""

    turns = quarter_turns % 4
    if width <= 1 or height <= 1:
        raise ValueError("width and height must both be greater than 1")
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"point ({x}, {y}) outside {width}x{height}")
    if turns == 0:
        return (x, y), (width, height)
    if turns == 1:
        return (height - 1 - y, x), (height, width)
    if turns == 2:
        return (width - 1 - x, height - 1 - y), (width, height)
    return (y, width - 1 - x), (height, width)


@dataclass(frozen=True)
class ViewportMapping:
    """Map a scrcpy video-frame point to screenshot/raw-input screen pixels."""

    frame_width: int
    frame_height: int
    screen_width: int
    screen_height: int
    quarter_turns_clockwise: int = 0

    def __post_init__(self) -> None:
        for value in (
            self.frame_width,
            self.frame_height,
            self.screen_width,
            self.screen_height,
        ):
            if value <= 1:
                raise ValueError("viewport dimensions must both be greater than 1")

    @property
    def turns(self) -> int:
        return self.quarter_turns_clockwise % 4

    def frame_to_screen(self, x: int, y: int) -> tuple[int, int]:
        u, v = normalize_point(x, y, self.frame_width, self.frame_height)
        if self.turns == 1:
            u, v = 1.0 - v, u
        elif self.turns == 2:
            u, v = 1.0 - u, 1.0 - v
        elif self.turns == 3:
            u, v = v, 1.0 - u
        return denormalize_point(u, v, self.screen_width, self.screen_height)

    def screen_to_frame(self, x: int, y: int) -> tuple[int, int]:
        u, v = normalize_point(x, y, self.screen_width, self.screen_height)
        if self.turns == 1:
            u, v = v, 1.0 - u
        elif self.turns == 2:
            u, v = 1.0 - u, 1.0 - v
        elif self.turns == 3:
            u, v = 1.0 - v, u
        return denormalize_point(u, v, self.frame_width, self.frame_height)


@dataclass(frozen=True)
class TouchStep:
    offset_ms: int
    action: TouchAction
    pointer_id: int
    u: float | None = None
    v: float | None = None


@dataclass(frozen=True)
class TouchPlan:
    name: str
    steps: tuple[TouchStep, ...]

    @property
    def duration_ms(self) -> int:
        return self.steps[-1].offset_ms if self.steps else 0


def validate_touch_plan(
    plan: TouchPlan,
    *,
    max_duration_ms: int = 60_000,
    max_pointers: int = 10,
) -> None:
    """Validate ordering, bounds, pointer lifecycle and complete release."""

    if not plan.steps:
        raise CalibrationPlanError("touch plan is empty")
    if plan.duration_ms > max_duration_ms:
        raise CalibrationPlanError(
            f"touch plan duration {plan.duration_ms}ms exceeds {max_duration_ms}ms"
        )
    active: dict[int, tuple[float | None, float | None]] = {}
    previous_offset = -1
    for index, step in enumerate(plan.steps):
        if step.offset_ms < 0 or step.offset_ms < previous_offset:
            raise CalibrationPlanError(
                f"step {index} has non-monotonic offset {step.offset_ms}ms"
            )
        previous_offset = step.offset_ms
        if not 0 <= step.pointer_id < 1 << 63:
            raise CalibrationPlanError(f"step {index} has invalid pointer id")
        if step.action not in {
            TouchAction.DOWN,
            TouchAction.MOVE,
            TouchAction.UP,
        }:
            raise CalibrationPlanError(
                f"step {index} uses unsupported action {step.action!r}"
            )
        if step.action in {TouchAction.DOWN, TouchAction.MOVE}:
            if step.u is None or step.v is None:
                raise CalibrationPlanError(
                    f"step {index} {step.action.name} requires normalized coordinates"
                )
            if not (0.0 <= step.u <= 1.0 and 0.0 <= step.v <= 1.0):
                raise CalibrationPlanError(
                    f"step {index} coordinates ({step.u}, {step.v}) outside [0, 1]"
                )
        if step.action == TouchAction.DOWN:
            if step.pointer_id in active:
                raise CalibrationPlanError(
                    f"step {index} reuses active pointer {step.pointer_id}"
                )
            if len(active) >= max_pointers:
                raise CalibrationPlanError(
                    f"step {index} exceeds {max_pointers} simultaneous pointers"
                )
            active[step.pointer_id] = (step.u, step.v)
        else:
            if step.pointer_id not in active:
                raise CalibrationPlanError(
                    f"step {index} references inactive pointer {step.pointer_id}"
                )
            if step.action == TouchAction.MOVE:
                active[step.pointer_id] = (step.u, step.v)
            else:
                del active[step.pointer_id]
    if active:
        raise CalibrationPlanError(
            "touch plan ends with active pointers: "
            + ", ".join(str(pointer_id) for pointer_id in sorted(active))
        )


def tap_plan(
    u: float,
    v: float,
    *,
    duration_ms: int = 80,
    pointer_id: int = 1,
    name: str = "tap",
) -> TouchPlan:
    """Build a bounded single-pointer tap/pulse plan."""

    if duration_ms <= 0:
        raise ValueError("duration_ms must be positive")
    return TouchPlan(
        name=name,
        steps=(
            TouchStep(0, TouchAction.DOWN, pointer_id, u, v),
            TouchStep(duration_ms, TouchAction.UP, pointer_id),
        ),
    )


def hold_move_plan(
    start_u: float,
    start_v: float,
    end_u: float,
    end_v: float,
    *,
    lead_ms: int = 80,
    hold_ms: int = 400,
    pointer_id: int = 1,
    name: str = "hold_move",
) -> TouchPlan:
    """Press at start, drag to end and hold before releasing."""

    if lead_ms < 0 or hold_ms <= 0:
        raise ValueError("lead_ms must be non-negative and hold_ms positive")
    move_at = lead_ms
    up_at = move_at + hold_ms
    return TouchPlan(
        name=name,
        steps=(
            TouchStep(0, TouchAction.DOWN, pointer_id, start_u, start_v),
            TouchStep(move_at, TouchAction.MOVE, pointer_id, end_u, end_v),
            TouchStep(up_at, TouchAction.UP, pointer_id),
        ),
    )


class PlanController(Protocol):
    def down(self, pointer_id: int, x: int, y: int) -> None: ...

    def move(self, pointer_id: int, x: int, y: int) -> None: ...

    def up(self, pointer_id: int) -> None: ...


def execute_touch_plan(
    controller: PlanController,
    plan: TouchPlan,
    screen_width: int,
    screen_height: int,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.perf_counter,
    on_step: Callable[[TouchStep], None] | None = None,
) -> None:
    """Execute a validated normalized plan with absolute offsets."""

    validate_touch_plan(plan)
    started = clock()
    for step in plan.steps:
        remaining = step.offset_ms / 1000.0 - (clock() - started)
        if remaining > 0:
            sleep(remaining)
        if step.action == TouchAction.DOWN:
            assert step.u is not None and step.v is not None
            x, y = denormalize_point(step.u, step.v, screen_width, screen_height)
            controller.down(step.pointer_id, x, y)
        elif step.action == TouchAction.MOVE:
            assert step.u is not None and step.v is not None
            x, y = denormalize_point(step.u, step.v, screen_width, screen_height)
            controller.move(step.pointer_id, x, y)
        else:
            controller.up(step.pointer_id)
        if on_step is not None:
            on_step(step)


def verify_training_foreground(
    foreground: ForegroundState,
    *,
    training_confirmed: bool,
    expected_package: str = GAME_PACKAGE,
) -> None:
    """Require explicit visual confirmation plus the exact game package."""

    if not training_confirmed:
        raise TrainingGateError(
            "training scene was not explicitly confirmed; refusing touch input"
        )
    if foreground.current_package != expected_package:
        raise TrainingGateError(
            f"current foreground {foreground.current_package!r} is not {expected_package}"
        )
    if foreground.focused_package not in {None, expected_package}:
        raise TrainingGateError(
            f"focused package {foreground.focused_package!r} is not {expected_package}"
        )
    if any(pkg != expected_package for pkg in foreground.packages()):
        raise TrainingGateError("non-game package observed in foreground focus")


class TrainingSceneGuard:
    """Caller-asserted training gate checked before every guarded phase."""

    def __init__(
        self,
        adb: AdbClient,
        *,
        training_confirmed: bool,
        expected_package: str = GAME_PACKAGE,
    ) -> None:
        self.adb = adb
        self.training_confirmed = training_confirmed
        self.expected_package = expected_package

    def verify(self, foreground: ForegroundState | None = None) -> ForegroundState:
        state = foreground or self.adb.foreground_state()
        verify_training_foreground(
            state,
            training_confirmed=self.training_confirmed,
            expected_package=self.expected_package,
        )
        return state


__all__ = [
    "CalibrationError",
    "CalibrationPlanError",
    "PlanController",
    "ScrcpyTouchController",
    "TouchPlan",
    "TouchStep",
    "TrainingGateError",
    "TrainingSceneGuard",
    "ViewportMapping",
    "denormalize_point",
    "execute_touch_plan",
    "hold_move_plan",
    "normalize_point",
    "rotate_point_clockwise",
    "scale_point",
    "tap_plan",
    "validate_touch_plan",
    "verify_training_foreground",
]
