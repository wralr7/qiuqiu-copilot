from __future__ import annotations

import pytest

from qiuqiu.device.calibration import (
    CalibrationPlanError,
    TouchStep,
    TrainingGateError,
    ViewportMapping,
    denormalize_point,
    execute_touch_plan,
    hold_move_plan,
    normalize_point,
    rotate_point_clockwise,
    scale_point,
    tap_plan,
    validate_touch_plan,
    verify_training_foreground,
)
from qiuqiu.device.contracts import ForegroundState, TouchAction


def game_foreground() -> ForegroundState:
    return ForegroundState(
        current_package="com.ztgame.bob",
        current_activity="com.unity3d.player.UnityPlayerActivity",
        focused_package="com.ztgame.bob",
        focused_activity="com.unity3d.player.UnityPlayerActivity",
    )


def test_normalize_scale_and_round_trip():
    assert normalize_point(0, 0, 1920, 1080) == (0.0, 0.0)
    assert normalize_point(1919, 1079, 1920, 1080) == (1.0, 1.0)
    assert denormalize_point(0.5, 0.5, 1920, 1080) == (960, 540)
    assert scale_point(612, 1356, 1224, 2712, 1220, 2712) == (610, 1356)
    with pytest.raises(ValueError):
        normalize_point(1920, 0, 1920, 1080)
    with pytest.raises(ValueError):
        denormalize_point(1.01, 0.0, 1920, 1080)
    with pytest.raises(ValueError):
        normalize_point(0, 0, 1, 1080)


def test_rotate_point_clockwise_corners_and_dimensions():
    assert rotate_point_clockwise(0, 0, 1080, 1920, 1) == ((1919, 0), (1920, 1080))
    assert rotate_point_clockwise(1079, 0, 1080, 1920, 1) == ((1919, 1079), (1920, 1080))
    assert rotate_point_clockwise(0, 1919, 1080, 1920, 1) == ((0, 0), (1920, 1080))
    assert rotate_point_clockwise(10, 20, 1080, 1920, 2) == ((1069, 1899), (1080, 1920))
    assert rotate_point_clockwise(10, 20, 1080, 1920, 3) == ((20, 1069), (1920, 1080))
    assert rotate_point_clockwise(10, 20, 1080, 1920, 5) == (
        (1919 - 20, 10),
        (1920, 1080),
    )
    with pytest.raises(ValueError):
        rotate_point_clockwise(0, 0, 0, 1920, 1)


def test_viewport_mapping_handles_landscape_and_aligned_frames():
    landscape = ViewportMapping(1920, 1080, 1920, 1080, 0)
    assert landscape.frame_to_screen(0, 0) == (0, 0)
    assert landscape.frame_to_screen(960, 540) == (960, 540)
    assert landscape.screen_to_frame(1919, 1079) == (1919, 1079)
    assert landscape.frame_to_screen(500, 400) == landscape.frame_to_screen(500, 400)

    aligned = ViewportMapping(1224, 2712, 1220, 2712, 0)
    assert aligned.frame_to_screen(612, 1356) == (610, 1356)
    assert aligned.screen_to_frame(610, 1356) == (612, 1356)

    portrait_to_landscape = ViewportMapping(1080, 1920, 1920, 1080, 1)
    assert portrait_to_landscape.frame_to_screen(0, 0) == (1919, 0)
    assert portrait_to_landscape.frame_to_screen(0, 1919) == (0, 0)
    assert portrait_to_landscape.frame_to_screen(1079, 1919) == (0, 1079)
    assert portrait_to_landscape.frame_to_screen(540, 960) == (959, 540)
    assert portrait_to_landscape.screen_to_frame(959, 540) == (540, 960)


def test_tap_and_hold_move_plans_validate_and_build_expected_steps():
    tap = tap_plan(0.5, 0.5, duration_ms=80)
    validate_touch_plan(tap)
    assert [(s.offset_ms, s.action) for s in tap.steps] == [
        (0, TouchAction.DOWN),
        (80, TouchAction.UP),
    ]

    hold = hold_move_plan(0.25, 0.75, 0.5, 0.6, lead_ms=80, hold_ms=400)
    validate_touch_plan(hold)
    assert [(s.offset_ms, s.action) for s in hold.steps] == [
        (0, TouchAction.DOWN),
        (80, TouchAction.MOVE),
        (480, TouchAction.UP),
    ]
    assert hold.duration_ms == 480


@pytest.mark.parametrize(
    "steps,match",
    [
        ((), "empty"),
        ((TouchStep(0, TouchAction.DOWN, 1, 0.5, 0.5),), "ends with active"),
        ((TouchStep(0, TouchAction.MOVE, 1, 0.5, 0.5),), "inactive pointer"),
        (
            (
                TouchStep(0, TouchAction.DOWN, 1, 0.5, 0.5),
                TouchStep(10, TouchAction.DOWN, 1, 0.3, 0.3),
                TouchStep(20, TouchAction.UP, 1),
                TouchStep(30, TouchAction.UP, 1),
            ),
            "reuses active pointer",
        ),
        (
            (
                TouchStep(0, TouchAction.DOWN, 1, 0.5, 0.5),
                TouchStep(50, TouchAction.MOVE, 1, 0.6, 0.6),
                TouchStep(40, TouchAction.UP, 1),
            ),
            "non-monotonic",
        ),
        (
            (
                TouchStep(0, TouchAction.DOWN, 1, 1.1, 0.5),
                TouchStep(10, TouchAction.UP, 1),
            ),
            "outside",
        ),
        (
            (TouchStep(0, TouchAction.DOWN, 1), TouchStep(10, TouchAction.UP, 1)),
            "requires normalized",
        ),
        (
            (
                TouchStep(0, TouchAction.DOWN, 1, 0.5, 0.5),
                TouchStep(1, TouchAction.UP, 1),
            ),
            "exceeds",
        ),
    ],
)
def test_validate_touch_plan_rejects_bad_plans(steps, match):
    plan = hold_move_plan(0.2, 0.2, 0.4, 0.4)
    bad = type(plan)(name="bad", steps=steps)
    with pytest.raises(CalibrationPlanError, match=match):
        validate_touch_plan(bad, max_duration_ms=0 if "exceeds" in match else 60_000)


def test_validate_touch_plan_limits_simultaneous_pointers():
    steps = tuple(
        TouchStep(index, TouchAction.DOWN, index + 1, 0.5, 0.5) for index in range(11)
    )
    plan = tap_plan(0.5, 0.5)
    with pytest.raises(CalibrationPlanError, match="exceeds 10"):
        validate_touch_plan(type(plan)(name="too_many", steps=steps), max_pointers=10)


class FakeTime:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds: float):
        self.now += seconds


class FakeController:
    def __init__(self):
        self.events = []

    def down(self, pointer_id, x, y):
        self.events.append(("down", pointer_id, x, y))

    def move(self, pointer_id, x, y):
        self.events.append(("move", pointer_id, x, y))

    def up(self, pointer_id):
        self.events.append(("up", pointer_id))


def test_execute_touch_plan_converts_normalized_points_and_honors_offsets():
    fake_time = FakeTime()
    controller = FakeController()
    plan = hold_move_plan(0.25, 0.75, 0.5, 0.5, lead_ms=100, hold_ms=200)
    seen = []
    execute_touch_plan(
        controller,
        plan,
        1920,
        1080,
        sleep=fake_time.sleep,
        clock=fake_time.clock,
        on_step=seen.append,
    )
    assert controller.events == [
        ("down", 1, 480, 809),
        ("move", 1, 960, 540),
        ("up", 1),
    ]
    assert [step.action for step in seen] == [
        TouchAction.DOWN,
        TouchAction.MOVE,
        TouchAction.UP,
    ]
    assert fake_time.now == pytest.approx(0.3)


def test_execute_touch_plan_validates_before_sending_any_event():
    controller = FakeController()
    plan = hold_move_plan(0.2, 0.2, 0.4, 0.4)
    invalid = type(plan)(name="invalid", steps=(TouchStep(0, TouchAction.UP, 1),))
    with pytest.raises(CalibrationPlanError):
        execute_touch_plan(controller, invalid, 1920, 1080)
    assert controller.events == []


def test_training_gate_requires_explicit_confirmation_and_exact_game_foreground():
    state = game_foreground()
    verify_training_foreground(state, training_confirmed=True)
    with pytest.raises(TrainingGateError, match="not explicitly confirmed"):
        verify_training_foreground(state, training_confirmed=False)

    settings = ForegroundState(
        "com.android.settings",
        "com.android.settings.MiuiSettings",
        "com.android.settings",
        ".MiuiSettings",
    )
    with pytest.raises(TrainingGateError, match="current foreground"):
        verify_training_foreground(settings, training_confirmed=True)

    mixed = ForegroundState(
        "com.ztgame.bob",
        "com.unity3d.player.UnityPlayerActivity",
        "com.android.settings",
        ".Settings",
    )
    with pytest.raises(TrainingGateError, match="focused package"):
        verify_training_foreground(mixed, training_confirmed=True)
