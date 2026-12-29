import copy
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import FrozenInstanceError, dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from qiuqiu.device.calibration import TrainingGateError
from qiuqiu.device.contracts import ScrcpyProtocolError
from qiuqiu.device.training_backend import ScrcpyTrainingBackend
from qiuqiu.skills.cooperative_camp import (
    DEFAULT_TRAINING_PROFILE,
    EXPECTED_RUNTIME_VERSION,
    FOUR_WAY_TUTORIAL_ID,
    LINE_TUTORIAL_ID,
    CooperativeCampMacro,
    CooperativeRecipeError,
    CooperativeRoundResult,
    CooperativeStep,
    FourWayFourPartMacro,
    FourWayFourPartRecipe,
    LineFourPartMacro,
    LineFourPartRecipe,
    build_four_way_round_plan,
    build_line_round_plan,
    build_round_plan,
    load_cooperative_recipes,
)
from qiuqiu.skills.safety import AbortReason
from qiuqiu.skills.training_camp import TutorialState

LINE_PLAN: tuple[tuple[int, str, int, int | None, int | None], ...] = (
    (0, "down", 1, 500, 800),
    (80, "move", 1, 620, 800),
    (330, "down", 2, 1827, 973),
    (410, "up", 2, None, None),
    (530, "up", 1, None, None),
    (880, "down", 1, 500, 800),
    (960, "move", 1, 620, 800),
    (1210, "down", 2, 1827, 973),
    (1290, "up", 2, None, None),
    (1410, "up", 1, None, None),
    (1760, "down", 1, 320, 880),
    (1820, "up", 1, None, None),
    (2170, "down", 2, 1827, 973),
    (2250, "up", 2, None, None),
    (2420, "down", 2, 1827, 973),
    (2500, "up", 2, None, None),
    (2670, "down", 2, 1827, 973),
    (2750, "up", 2, None, None),
    (2920, "down", 2, 1827, 973),
    (3000, "up", 2, None, None),
    (3170, "down", 2, 1827, 973),
    (3250, "up", 2, None, None),
    (3420, "down", 2, 1827, 973),
    (3500, "up", 2, None, None),
    (3670, "down", 2, 1827, 973),
    (3750, "up", 2, None, None),
    (3920, "down", 2, 1827, 973),
    (4000, "up", 2, None, None),
)

FOUR_PLAN: tuple[tuple[int, str, int, int | None, int | None], ...] = (
    (0, "down", 1, 500, 800),
    (80, "move", 1, 620, 800),
    (730, "down", 2, 1827, 973),
    (810, "up", 2, None, None),
    (2010, "move", 1, 610, 840),
    (2060, "move", 1, 580, 880),
    (2110, "move", 1, 540, 905),
    (2160, "move", 1, 500, 920),
    (2410, "down", 2, 1827, 973),
    (2490, "up", 2, None, None),
    (3140, "up", 1, None, None),
    (3140, "down", 1, 320, 880),
    (3200, "up", 1, None, None),
    (3600, "down", 2, 1827, 973),
    (3680, "up", 2, None, None),
    (3850, "down", 2, 1827, 973),
    (3930, "up", 2, None, None),
    (4100, "down", 2, 1827, 973),
    (4180, "up", 2, None, None),
    (4350, "down", 2, 1827, 973),
    (4430, "up", 2, None, None),
    (4600, "down", 2, 1827, 973),
    (4680, "up", 2, None, None),
    (4850, "down", 2, 1827, 973),
    (4930, "up", 2, None, None),
    (5100, "down", 2, 1827, 973),
    (5180, "up", 2, None, None),
    (5350, "down", 2, 1827, 973),
    (5430, "up", 2, None, None),
)

LINE_WAITS = (
    80,
    250,
    80,
    120,
    350,
    80,
    250,
    80,
    120,
    350,
    60,
    350,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
)

FOUR_WAITS = (
    80,
    650,
    80,
    1200,
    50,
    50,
    50,
    250,
    80,
    650,
    60,
    400,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
    170,
    80,
)

LINE_ROUND_MS = 4000
FOUR_ROUND_MS = 5430


class FakeClock:
    def __init__(self, now_ms: int = 0) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


class WaitRecorder:
    def __init__(self, clock: FakeClock, on_wait=None) -> None:
        self.clock = clock
        self.calls: list[int] = []
        self.on_wait = on_wait
        self.fail_at_wait_index: int | None = None
        self.advance_factor: float = 1.0

    def __call__(self, delay_ms: int) -> None:
        index = len(self.calls)
        self.calls.append(delay_ms)
        if self.fail_at_wait_index is not None and index == self.fail_at_wait_index:
            raise RuntimeError("fixture wait failure")
        delta = round(delay_ms * self.advance_factor)
        if delta != 0:
            self.clock.advance(delta)
        if self.on_wait is not None:
            self.on_wait(index, self.clock, delay_ms)


class FakeMultiTouchBackend:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.calls: list[tuple[int, str, int, int | None, int | None]] = []
        self.active: dict[int, tuple[int, int]] = {}
        self.stop_all_calls = 0
        self.stop_snapshots: list[tuple[int, ...]] = []
        self.stop_raises = False
        self.fail_at_call_index: int | None = None

    def _maybe_fail(self) -> None:
        if self.fail_at_call_index is not None and len(self.calls) == self.fail_at_call_index:
            raise RuntimeError("fixture backend failure")

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self._maybe_fail()
        if pointer_id in self.active:
            raise RuntimeError("fixture pointer already active")
        self.active[pointer_id] = (x, y)
        self.calls.append((self.clock.now_ms, "down", pointer_id, x, y))

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self._maybe_fail()
        if pointer_id not in self.active:
            raise RuntimeError("fixture move on inactive pointer")
        self.active[pointer_id] = (x, y)
        self.calls.append((self.clock.now_ms, "move", pointer_id, x, y))

    def up(self, pointer_id: int) -> None:
        self._maybe_fail()
        if pointer_id not in self.active:
            raise RuntimeError("fixture up on inactive pointer")
        del self.active[pointer_id]
        self.calls.append((self.clock.now_ms, "up", pointer_id, None, None))

    def stop_all(self) -> None:
        self.stop_all_calls += 1
        self.stop_snapshots.append(tuple(self.active))
        self.active.clear()
        if self.stop_raises:
            raise RuntimeError("fixture stop_all failure")


@dataclass
class Harness:
    macro: CooperativeCampMacro
    clock: FakeClock
    backend: FakeMultiTouchBackend
    waits: WaitRecorder
    verify_results: list[CooperativeRoundResult]


def make_harness(
    recipe: LineFourPartRecipe | FourWayFourPartRecipe,
    *,
    verify_fn=None,
    timeout_ms: int = 60_000,
    on_wait=None,
    macro_cls: type[CooperativeCampMacro] = CooperativeCampMacro,
) -> Harness:
    clock = FakeClock(0)
    backend = FakeMultiTouchBackend(clock)
    waits = WaitRecorder(clock, on_wait=on_wait)
    verify_results: list[CooperativeRoundResult] = []

    def _verify(result: CooperativeRoundResult) -> Any:
        verify_results.append(result)
        if verify_fn is None:
            return True
        return verify_fn(result, len(verify_results))

    macro = macro_cls(
        recipe=recipe,
        backend=backend,
        clock=clock,
        wait_ms=waits,
        verify_hook=_verify,
        timeout_ms=timeout_ms,
    )
    return Harness(
        macro=macro,
        clock=clock,
        backend=backend,
        waits=waits,
        verify_results=verify_results,
    )


@pytest.fixture(scope="module")
def line_recipe() -> LineFourPartRecipe:
    return LineFourPartRecipe.from_profile()


@pytest.fixture(scope="module")
def four_recipe() -> FourWayFourPartRecipe:
    return FourWayFourPartRecipe.from_profile()


def _case(key: str, line: LineFourPartRecipe, four: FourWayFourPartRecipe):
    if key == "line":
        return line, LINE_PLAN, LINE_ROUND_MS, LINE_WAITS, 28
    return four, FOUR_PLAN, FOUR_ROUND_MS, FOUR_WAITS, 29


def _plan_tuples(plan: tuple[CooperativeStep, ...]):
    return tuple((s.offset_ms, s.action, s.pointer_id, s.x, s.y) for s in plan)


def _round_calls(plan, round_start: int):
    return [
        (round_start + offset, action, pointer_id, x, y)
        for offset, action, pointer_id, x, y in plan
    ]


def _three_round_calls(plan, round_ms: int):
    return (
        _round_calls(plan, 0)
        + _round_calls(plan, round_ms)
        + _round_calls(plan, 2 * round_ms)
    )


# ---------------------------------------------------------------------------
# Recipe loading and exact event plans
# ---------------------------------------------------------------------------


def test_line_recipe_loads_exact_verified_m3h_values(line_recipe: LineFourPartRecipe) -> None:
    assert line_recipe.tutorial_id == LINE_TUTORIAL_ID == "line_four_part"
    assert line_recipe.card_name == "直线四分中合"
    assert line_recipe.runtime_version == EXPECTED_RUNTIME_VERSION == "19.7.3(83001217)"
    assert line_recipe.screen_width == 1920
    assert line_recipe.screen_height == 1080
    assert line_recipe.joystick_start == (500, 800)
    assert line_recipe.joystick_right == (620, 800)
    assert line_recipe.split_point == (1827, 973)
    assert line_recipe.stop_point == (320, 880)
    assert line_recipe.starts == 2
    assert line_recipe.move_lead_ms == 80
    assert line_recipe.hold_ms == 250
    assert line_recipe.split_down_ms == 80
    assert line_recipe.hold_after_split_ms == 120
    assert line_recipe.start_gap_ms == 350
    assert line_recipe.stop_down_ms == 60
    assert line_recipe.post_stop_wait_ms == 350
    assert line_recipe.split_click_count == 8
    assert line_recipe.split_gap_ms == 170
    assert line_recipe.rounds == 3
    assert line_recipe.round_duration_ms == 4000


def test_four_way_recipe_loads_exact_verified_m3h_values(four_recipe: FourWayFourPartRecipe) -> None:
    assert four_recipe.tutorial_id == FOUR_WAY_TUTORIAL_ID == "four_way_four_part"
    assert four_recipe.card_name == "四方四分中合"
    assert four_recipe.runtime_version == EXPECTED_RUNTIME_VERSION
    assert four_recipe.screen_width == 1920
    assert four_recipe.screen_height == 1080
    assert four_recipe.joystick_start == (500, 800)
    assert four_recipe.joystick_right == (620, 800)
    assert four_recipe.arc_points == ((610, 840), (580, 880), (540, 905), (500, 920))
    assert four_recipe.split_point == (1827, 973)
    assert four_recipe.stop_point == (320, 880)
    assert four_recipe.move_lead_ms == 80
    assert four_recipe.offset_settle_ms == 650
    assert 350 <= four_recipe.offset_settle_ms <= 650
    assert four_recipe.split_down_ms == 80
    assert four_recipe.hold_before_rotate_ms == 1200
    assert four_recipe.arc_step_ms == 50
    assert four_recipe.pre_second_split_wait_ms == 250
    assert four_recipe.post_second_split_wait_ms == 650
    assert four_recipe.stop_down_ms == 60
    assert four_recipe.post_stop_wait_ms == 400
    assert four_recipe.split_click_count == 8
    assert four_recipe.split_gap_ms == 170
    assert four_recipe.rounds == 3
    assert four_recipe.round_duration_ms == 5430


def test_load_cooperative_recipes_returns_both(
    line_recipe: LineFourPartRecipe, four_recipe: FourWayFourPartRecipe
) -> None:
    line, four = load_cooperative_recipes()
    assert line == line_recipe
    assert four == four_recipe
    assert LineFourPartRecipe.from_profile() == line_recipe
    assert FourWayFourPartRecipe.from_profile() == four_recipe


def test_recipes_are_frozen(line_recipe: LineFourPartRecipe) -> None:
    with pytest.raises(FrozenInstanceError):
        line_recipe.rounds = 2  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        line_recipe.split_point = (0, 0)  # type: ignore[misc]


def test_line_round_plan_exact_timeline(line_recipe: LineFourPartRecipe) -> None:
    plan = build_line_round_plan(line_recipe)
    assert _plan_tuples(plan) == LINE_PLAN
    assert len(plan) == 28
    assert plan[-1].offset_ms == 4000 == line_recipe.round_duration_ms
    assert plan[0].label == "setup_start1_aim_down"
    assert plan[2].label == "setup_start1_split_down"
    assert plan[4].label == "setup_start1_aim_up"
    assert plan[5].label == "setup_start2_aim_down"
    assert plan[10].label == "stop_down"
    assert plan[12].label == "stream_1_split_down"
    assert plan[-1].label == "stream_8_split_up"


def test_four_way_round_plan_exact_timeline(four_recipe: FourWayFourPartRecipe) -> None:
    plan = build_four_way_round_plan(four_recipe)
    assert _plan_tuples(plan) == FOUR_PLAN
    assert len(plan) == 29
    assert plan[-1].offset_ms == 5430 == four_recipe.round_duration_ms
    assert plan[0].label == "offset_down"
    assert plan[1].label == "offset_move"
    assert plan[2].label == "setup_split1_down"
    assert plan[4].label == "arc_move_1"
    assert plan[7].label == "arc_move_4"
    assert plan[8].label == "setup_split2_down"
    assert plan[10].label == "aim_release"
    assert plan[11].label == "stop_down"
    assert plan[13].label == "stream_1_split_down"
    assert plan[-1].label == "stream_8_split_up"


def test_build_round_plan_dispatches_and_supports_pointer_override(
    line_recipe: LineFourPartRecipe, four_recipe: FourWayFourPartRecipe
) -> None:
    assert build_round_plan(line_recipe) == build_line_round_plan(line_recipe)
    assert build_round_plan(four_recipe) == build_four_way_round_plan(four_recipe)
    custom_line = build_line_round_plan(
        line_recipe, joystick_pointer_id=7, split_pointer_id=9
    )
    custom_four = build_four_way_round_plan(
        four_recipe, joystick_pointer_id=7, split_pointer_id=9
    )
    assert custom_line[0].pointer_id == 7
    assert custom_line[2].pointer_id == 9
    assert custom_four[0].pointer_id == 7
    assert custom_four[2].pointer_id == 9
    assert all(step.pointer_id in {7, 9} for step in custom_line + custom_four)
    assert {step.pointer_id for step in custom_line} == {7, 9}
    assert {step.pointer_id for step in custom_four} == {7, 9}


@pytest.mark.parametrize(
    ("joystick_id", "split_id"),
    [(-1, 2), (1, -1), (True, 2), (1, False), (1, 1), (1 << 63, 2), (1.0, 2)],
)
def test_plan_builders_reject_invalid_pointer_ids(
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
    joystick_id: Any,
    split_id: Any,
) -> None:
    with pytest.raises(CooperativeRecipeError):
        build_line_round_plan(
            line_recipe, joystick_pointer_id=joystick_id, split_pointer_id=split_id
        )
    with pytest.raises(CooperativeRecipeError):
        build_four_way_round_plan(
            four_recipe, joystick_pointer_id=joystick_id, split_pointer_id=split_id
        )
    with pytest.raises(CooperativeRecipeError):
        build_round_plan(
            line_recipe, joystick_pointer_id=joystick_id, split_pointer_id=split_id
        )


def test_plan_builders_reject_wrong_recipe_types(
    line_recipe: LineFourPartRecipe, four_recipe: FourWayFourPartRecipe
) -> None:
    with pytest.raises(TypeError):
        build_line_round_plan(four_recipe)
    with pytest.raises(TypeError):
        build_four_way_round_plan(line_recipe)
    with pytest.raises(TypeError):
        build_round_plan(object())


def test_step_validation_rejects_bad_values() -> None:
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(-1, "down", 1, 0, 0)
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(0, "tap", 1, 0, 0)
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(0, "down", 1, None, 0)
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(0, "move", 1, 1920, 0)
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(0, "up", 1, 10, 10)
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(True, "up", 1)
    with pytest.raises(CooperativeRecipeError):
        CooperativeStep(0, "up", True)


# ---------------------------------------------------------------------------
# Multi-pointer lifecycle
# ---------------------------------------------------------------------------


def _simulate_lifecycle(plan) -> list[dict[int, tuple[int, int] | None]]:
    active: dict[int, tuple[int, int] | None] = {}
    snapshots = []
    for _offset, action, pointer_id, x, y in plan:
        if action == "down":
            assert pointer_id not in active
            active[pointer_id] = (x, y)
        elif action == "move":
            assert pointer_id in active
            active[pointer_id] = (x, y)
        else:
            assert pointer_id in active
            del active[pointer_id]
        snapshots.append(dict(active))
    return snapshots


def test_line_multi_pointer_lifecycle() -> None:
    snapshots = _simulate_lifecycle(LINE_PLAN)
    assert snapshots[0] == {1: (500, 800)}
    assert snapshots[1] == {1: (620, 800)}
    assert snapshots[2] == {1: (620, 800), 2: (1827, 973)}
    assert snapshots[3] == {1: (620, 800)}
    assert snapshots[4] == {}
    assert snapshots[5] == {1: (500, 800)}
    assert snapshots[9] == {}
    assert snapshots[10] == {1: (320, 880)}
    assert snapshots[11] == {}
    assert snapshots[12] == {2: (1827, 973)}
    assert snapshots[-1] == {}
    assert all(1 not in snapshot for snapshot in snapshots[12:])


def test_four_way_multi_pointer_lifecycle() -> None:
    snapshots = _simulate_lifecycle(FOUR_PLAN)
    assert snapshots[0] == {1: (500, 800)}
    assert snapshots[1] == {1: (620, 800)}
    assert snapshots[2] == {1: (620, 800), 2: (1827, 973)}
    assert snapshots[3] == {1: (620, 800)}
    for index, point in enumerate(
        ((610, 840), (580, 880), (540, 905), (500, 920)), start=4
    ):
        assert snapshots[index] == {1: point}
    assert snapshots[8] == {1: (500, 920), 2: (1827, 973)}
    assert snapshots[9] == {1: (500, 920)}
    assert snapshots[10] == {}
    assert snapshots[11] == {1: (320, 880)}
    assert snapshots[12] == {}
    assert snapshots[13] == {2: (1827, 973)}
    assert snapshots[-1] == {}
    assert all(1 not in snapshot for snapshot in snapshots[13:])
    # Pointer 1 is pressed only for the long offset/arc hold and the stop tap.
    assert [entry for entry in FOUR_PLAN if entry[1] == "down" and entry[2] == 1] == [
        (0, "down", 1, 500, 800),
        (3140, "down", 1, 320, 880),
    ]
    assert len([entry for entry in FOUR_PLAN if entry[1] == "down" and entry[2] == 2]) == 10
    assert len([entry for entry in LINE_PLAN if entry[1] == "down" and entry[2] == 2]) == 10


# ---------------------------------------------------------------------------
# Full three-round runs
# ---------------------------------------------------------------------------


def test_line_full_run_three_rounds_reaches_done(line_recipe: LineFourPartRecipe) -> None:
    h = make_harness(line_recipe, macro_cls=LineFourPartMacro)
    state = h.macro.run()
    assert state is TutorialState.TUTORIAL_DONE
    assert h.macro.state is TutorialState.TUTORIAL_DONE
    assert h.clock.now_ms == 12000
    assert h.waits.calls == list(LINE_WAITS) * 3
    assert sum(LINE_WAITS) == LINE_ROUND_MS == 4000
    assert h.backend.calls == _three_round_calls(LINE_PLAN, LINE_ROUND_MS)
    assert len(h.backend.calls) == 84
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [()]
    assert h.macro.verify_calls == 3
    assert h.macro.rounds_verified == 3
    assert [r.round_number for r in h.verify_results] == [1, 2, 3]
    assert [r.tutorial_id for r in h.verify_results] == [LINE_TUTORIAL_ID] * 3
    assert [r.card_name for r in h.verify_results] == ["直线四分中合"] * 3

    first = h.verify_results[0]
    assert first.total_rounds == 3
    assert first.round_start_ms == 0
    assert first.round_end_ms == 4000
    assert first.action_count == 28
    assert first.setup_split_down_ms == (330, 1210)
    assert first.stop_tap_down_ms == 1760
    assert first.stop_tap_up_ms == 1820
    assert first.stream_first_down_ms == 2170
    assert first.stream_last_up_ms == 4000
    assert first.round_duration_ms == 4000
    assert first.stream_duration_ms == 1830

    second = h.verify_results[1]
    assert (second.round_start_ms, second.round_end_ms) == (4000, 8000)
    assert second.setup_split_down_ms == (4330, 5210)
    assert second.stop_tap_down_ms == 5760
    assert second.stop_tap_up_ms == 5820
    assert second.stream_first_down_ms == 6170
    assert second.stream_last_up_ms == 8000
    third = h.verify_results[2]
    assert (third.round_start_ms, third.round_end_ms) == (8000, 12000)
    assert third.setup_split_down_ms == (8330, 9210)
    assert third.stop_tap_down_ms == 9760
    assert third.stop_tap_up_ms == 9820
    assert third.stream_first_down_ms == 10170
    assert third.stream_last_up_ms == 12000

    # Every round restarts with a fresh joystick down at the aim start.
    for start in (0, 4000, 8000):
        index = (start // LINE_ROUND_MS) * 28
        assert h.backend.calls[index] == (start, "down", 1, 500, 800)
        assert h.backend.calls[index + 1] == (start + 80, "move", 1, 620, 800)

    done_events = [event for event in h.macro.trace if event.kind == "TUTORIAL_DONE"]
    assert len(done_events) == 1
    assert done_events[0].timestamp_ms == 12000
    assert done_events[0].round_number == 3
    assert done_events[0].detail == "3/3 rounds verified"
    assert h.macro.deadline_at_ms == 60000
    assert h.macro.stop_error is None

    calls_after_done = list(h.backend.calls)
    assert h.macro.run() is TutorialState.TUTORIAL_DONE
    assert h.backend.calls == calls_after_done
    assert h.macro.verify_calls == 3


def test_four_way_full_run_three_rounds_reaches_done(
    four_recipe: FourWayFourPartRecipe,
) -> None:
    h = make_harness(four_recipe, macro_cls=FourWayFourPartMacro)
    state = h.macro.run()
    assert state is TutorialState.TUTORIAL_DONE
    assert h.clock.now_ms == 16290
    assert h.waits.calls == list(FOUR_WAITS) * 3
    assert 0 not in h.waits.calls
    assert sum(FOUR_WAITS) == FOUR_ROUND_MS == 5430
    assert h.backend.calls == _three_round_calls(FOUR_PLAN, FOUR_ROUND_MS)
    assert len(h.backend.calls) == 87
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [()]
    assert h.macro.verify_calls == 3
    assert h.macro.rounds_verified == 3
    assert [r.round_number for r in h.verify_results] == [1, 2, 3]
    assert [r.tutorial_id for r in h.verify_results] == [FOUR_WAY_TUTORIAL_ID] * 3
    assert [r.card_name for r in h.verify_results] == ["四方四分中合"] * 3

    first = h.verify_results[0]
    assert first.total_rounds == 3
    assert first.round_start_ms == 0
    assert first.round_end_ms == 5430
    assert first.action_count == 29
    assert first.setup_split_down_ms == (730, 2410)
    assert first.stop_tap_down_ms == 3140
    assert first.stop_tap_up_ms == 3200
    assert first.stream_first_down_ms == 3600
    assert first.stream_last_up_ms == 5430
    assert first.round_duration_ms == 5430
    assert first.stream_duration_ms == 1830

    second = h.verify_results[1]
    assert (second.round_start_ms, second.round_end_ms) == (5430, 10860)
    assert second.setup_split_down_ms == (6160, 7840)
    assert second.stop_tap_down_ms == 8570
    assert second.stop_tap_up_ms == 8630
    assert second.stream_first_down_ms == 9030
    assert second.stream_last_up_ms == 10860
    third = h.verify_results[2]
    assert (third.round_start_ms, third.round_end_ms) == (10860, 16290)
    assert third.setup_split_down_ms == (11590, 13270)
    assert third.stop_tap_down_ms == 14000
    assert third.stop_tap_up_ms == 14060
    assert third.stream_first_down_ms == 14460
    assert third.stream_last_up_ms == 16290

    for start in (0, 5430, 10860):
        index = int((start // FOUR_ROUND_MS) * 29)
        assert h.backend.calls[index] == (start, "down", 1, 500, 800)
        assert h.backend.calls[index + 1] == (start + 80, "move", 1, 620, 800)

    done_events = [event for event in h.macro.trace if event.kind == "TUTORIAL_DONE"]
    assert len(done_events) == 1
    assert done_events[0].timestamp_ms == 16290
    assert done_events[0].detail == "3/3 rounds verified"
    assert h.macro.run() is TutorialState.TUTORIAL_DONE
    assert len(h.backend.calls) == 87


# ---------------------------------------------------------------------------
# Verification gates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["line", "four"])
def test_verify_false_on_round1_aborts_without_continuing(
    key: str,
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
) -> None:
    recipe, plan, round_ms, _waits, _count = _case(key, line_recipe, four_recipe)
    h = make_harness(recipe, verify_fn=lambda _result, _call: False)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.VERIFICATION_FAILED
    assert h.macro.abort_detail == "round 1 was not verified"
    assert h.macro.verify_calls == 1
    assert h.macro.rounds_verified == 0
    assert h.backend.calls == _round_calls(plan, 0)
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert h.macro.stop_error is None
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    assert "verify_failed" in {event.kind for event in h.macro.trace}
    assert h.macro.trace[-1].kind == "abort"
    assert h.clock.now_ms == round_ms
    calls_after_abort = list(h.backend.calls)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.backend.calls == calls_after_abort


@pytest.mark.parametrize("key", ["line", "four"])
@pytest.mark.parametrize("fail_round", [2, 3])
def test_verify_false_in_later_round_aborts_without_next_round(
    key: str,
    fail_round: int,
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
) -> None:
    recipe, plan, round_ms, _waits, _count = _case(key, line_recipe, four_recipe)
    h = make_harness(
        recipe,
        verify_fn=lambda _result, call_number: call_number != fail_round,
    )
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.VERIFICATION_FAILED
    assert h.macro.abort_detail == f"round {fail_round} was not verified"
    assert h.macro.verify_calls == fail_round
    assert h.macro.rounds_verified == fail_round - 1
    assert h.backend.calls == _round_calls(plan, 0) + _round_calls(
        plan, round_ms
    ) + (_round_calls(plan, 2 * round_ms) if fail_round == 3 else [])
    assert len(h.backend.calls) == fail_round * len(plan)
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    if fail_round == 3:
        assert h.clock.now_ms == 3 * round_ms
    else:
        assert h.clock.now_ms == 2 * round_ms


@pytest.mark.parametrize("key", ["line", "four"])
@pytest.mark.parametrize("bad_value", [1, 0, "true", None])
def test_verify_non_bool_raises_type_error_and_cleans_up(
    key: str,
    bad_value: Any,
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
) -> None:
    recipe, plan, _round_ms, _waits, _count = _case(key, line_recipe, four_recipe)
    h = make_harness(recipe, verify_fn=lambda _result, _call: bad_value)
    with pytest.raises(TypeError, match="bool"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert "TypeError" in h.macro.abort_detail
    assert h.macro.verify_calls == 1
    assert h.macro.rounds_verified == 0
    assert h.backend.calls == _round_calls(plan, 0)
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_verify_exception_cleans_up_and_aborts_before_round3(
    line_recipe: LineFourPartRecipe,
) -> None:
    def verify(_result: CooperativeRoundResult, call_number: int) -> bool:
        if call_number == 2:
            raise RuntimeError("fixture verify failure")
        return True

    h = make_harness(line_recipe, verify_fn=verify)
    with pytest.raises(RuntimeError, match="fixture verify failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert "fixture verify failure" in h.macro.abort_detail
    assert h.macro.verify_calls == 2
    assert h.macro.rounds_verified == 1
    assert len(h.backend.calls) == 56
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_verify_hook_calling_stop_aborts_without_counting(
    four_recipe: FourWayFourPartRecipe,
) -> None:
    holder: dict[str, CooperativeCampMacro] = {}

    def verify(_result: CooperativeRoundResult, _call_number: int) -> bool:
        holder["macro"].stop()
        return True

    h = make_harness(four_recipe, verify_fn=verify)
    holder["macro"] = h.macro
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.macro.verify_calls == 1
    assert h.macro.rounds_verified == 0
    assert len(h.backend.calls) == 29
    assert h.backend.active == {}
    assert h.backend.stop_all_calls == 1
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_verify_hook_advancing_clock_past_timeout_aborts(
    line_recipe: LineFourPartRecipe,
) -> None:
    clock_holder: dict[str, FakeClock] = {}

    def verify(_result: CooperativeRoundResult, _call_number: int) -> bool:
        clock_holder["clock"].advance(4000)
        return True

    h = make_harness(line_recipe, timeout_ms=5000, verify_fn=verify)
    clock_holder["clock"] = h.clock
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.TIMEOUT
    assert h.macro.verify_calls == 1
    assert h.macro.rounds_verified == 0
    assert len(h.backend.calls) == 28
    assert h.backend.active == {}
    assert h.clock.now_ms == 8000
    assert h.macro.abort_detail == "elapsed_ms=8000"
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


# ---------------------------------------------------------------------------
# Cancellation and cleanup
# ---------------------------------------------------------------------------


def test_stop_before_start_is_idempotent_and_blocks_all_input(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe)
    assert h.macro.stop() is True
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_all_calls == 1
    assert h.backend.calls == []
    assert h.macro.stop() is False
    assert h.macro.stop(AbortReason.TIMEOUT) is False
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_all_calls == 1
    assert h.macro.run() is TutorialState.ABORTED
    assert h.backend.calls == []
    assert h.macro.verify_calls == 0


def test_stop_preempts_mid_round_with_two_active_pointers(
    line_recipe: LineFourPartRecipe,
) -> None:
    holder: dict[str, CooperativeCampMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 410:
            holder["macro"].stop()

    h = make_harness(line_recipe, on_wait=on_wait)
    holder["macro"] = h.macro
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.macro.stop_calls == 1
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [(1, 2)]
    assert h.backend.active == {}
    assert h.backend.calls == [
        (0, "down", 1, 500, 800),
        (80, "move", 1, 620, 800),
        (330, "down", 2, 1827, 973),
    ]
    assert h.macro.verify_calls == 0
    assert h.clock.now_ms == 410
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    calls_after_stop = list(h.backend.calls)
    assert h.macro.stop() is False
    assert h.backend.stop_all_calls == 1
    assert h.macro.run() is TutorialState.ABORTED
    assert h.backend.calls == calls_after_stop


def test_stop_preempts_during_initial_pointer_hold(
    line_recipe: LineFourPartRecipe,
) -> None:
    holder: dict[str, CooperativeCampMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 80:
            holder["macro"].stop()

    h = make_harness(line_recipe, on_wait=on_wait)
    holder["macro"] = h.macro
    assert h.macro.run() is TutorialState.ABORTED
    assert h.backend.stop_snapshots == [(1,)]
    assert h.backend.calls == [(0, "down", 1, 500, 800)]
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0


def test_stop_preempts_during_four_way_hold_after_first_split(
    four_recipe: FourWayFourPartRecipe,
) -> None:
    holder: dict[str, CooperativeCampMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 2010:
            holder["macro"].stop()

    h = make_harness(four_recipe, on_wait=on_wait)
    holder["macro"] = h.macro
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_snapshots == [(1,)]
    assert h.backend.calls == [
        (0, "down", 1, 500, 800),
        (80, "move", 1, 620, 800),
        (730, "down", 2, 1827, 973),
        (810, "up", 2, None, None),
    ]
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0
    assert h.clock.now_ms == 2010


def test_stop_all_failure_is_recorded_and_retried(line_recipe: LineFourPartRecipe) -> None:
    h = make_harness(line_recipe)
    h.backend.stop_raises = True
    assert h.macro.stop() is True
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.stop_error is not None
    assert h.backend.stop_all_calls == 1
    h.backend.stop_raises = False
    assert h.macro.stop() is False
    assert h.backend.stop_all_calls == 2
    assert h.macro.stop_error is None
    assert h.macro.stop() is False
    assert h.backend.stop_all_calls == 2


def test_completion_stop_failure_aborts_without_done(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe)
    h.backend.stop_raises = True
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert "stop_all failed at completion" in h.macro.abort_detail
    assert h.macro.verify_calls == 3
    assert h.macro.rounds_verified == 3
    assert h.macro.stop_error is not None
    assert h.backend.stop_all_calls == 2
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    assert len(h.backend.calls) == 84


def test_backend_exception_cleans_up_and_does_not_continue(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe)
    h.backend.fail_at_call_index = 2  # first split-button down, pointer 1 still held
    with pytest.raises(RuntimeError, match="fixture backend failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert "fixture backend failure" in h.macro.abort_detail
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [(1,)]
    assert len(h.backend.calls) == 2
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0
    assert h.macro.trace[-1].kind == "abort"
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_backend_exception_during_arc_move_cleans_up(
    four_recipe: FourWayFourPartRecipe,
) -> None:
    h = make_harness(four_recipe)
    h.backend.fail_at_call_index = 4  # first arc move, pointer 1 held at (620,800)
    with pytest.raises(RuntimeError, match="fixture backend failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [(1,)]
    assert len(h.backend.calls) == 4
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0


def test_wait_exception_releases_and_does_not_continue(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe)
    h.waits.fail_at_wait_index = 3  # 120ms wait after split-button up, pointer 1 held
    with pytest.raises(RuntimeError, match="fixture wait failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [(1,)]
    assert len(h.backend.calls) == 4
    assert h.backend.calls[-1] == (410, "up", 2, None, None)
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0
    assert h.clock.now_ms == 410


def test_wait_returning_early_raises_and_cleans_up(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe)
    h.waits.advance_factor = 0.0
    with pytest.raises(RuntimeError, match="returned early"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert h.backend.stop_snapshots == [(1,)]
    assert h.backend.calls == [(0, "down", 1, 500, 800)]
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0
    assert h.clock.now_ms == 0


def test_clock_moving_backwards_raises_and_cleans_up(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe)
    h.waits.advance_factor = -1.0
    with pytest.raises(ValueError, match="backwards"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert h.backend.stop_snapshots == [(1,)]
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0


def test_timeout_in_round1_aborts_and_releases_held_pointer(
    line_recipe: LineFourPartRecipe,
) -> None:
    h = make_harness(line_recipe, timeout_ms=1000)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.TIMEOUT
    assert h.macro.abort_detail == "elapsed_ms=1210"
    assert h.backend.stop_all_calls == 1
    assert h.backend.stop_snapshots == [(1,)]
    assert h.backend.calls == _round_calls(LINE_PLAN, 0)[:7]
    assert h.backend.active == {}
    assert h.macro.verify_calls == 0
    assert h.clock.now_ms == 1210
    assert h.macro.trace[-1].kind == "abort"
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


@pytest.mark.parametrize("key", ["line", "four"])
def test_timeout_between_rounds_does_not_continue(
    key: str,
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
) -> None:
    recipe, plan, round_ms, _waits, _count = _case(key, line_recipe, four_recipe)
    h = make_harness(recipe, timeout_ms=round_ms)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.TIMEOUT
    assert h.macro.verify_calls == 1
    assert h.macro.rounds_verified == 1
    assert h.backend.calls == _round_calls(plan, 0) + [(round_ms, "down", 1, 500, 800)]
    assert h.backend.stop_snapshots == [(1,)]
    assert h.backend.active == {}
    assert h.clock.now_ms == round_ms + 80
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_context_exit_stops_unfinished_macro(line_recipe: LineFourPartRecipe) -> None:
    h = make_harness(line_recipe)
    with h.macro:
        pass
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.macro.abort_detail == "context exit"
    assert h.backend.stop_all_calls == 1
    assert h.backend.calls == []


def test_context_exit_after_done_is_noop(line_recipe: LineFourPartRecipe) -> None:
    h = make_harness(line_recipe)
    with h.macro:
        assert h.macro.run() is TutorialState.TUTORIAL_DONE
    assert h.macro.state is TutorialState.TUTORIAL_DONE
    assert h.backend.stop_all_calls == 1


# ---------------------------------------------------------------------------
# Constructor validation
# ---------------------------------------------------------------------------


def test_constructor_rejects_invalid_configuration(
    line_recipe: LineFourPartRecipe, four_recipe: FourWayFourPartRecipe
) -> None:
    clock = FakeClock(0)
    backend = FakeMultiTouchBackend(clock)

    def build(**overrides: Any) -> CooperativeCampMacro:
        params: dict[str, Any] = {
            "recipe": line_recipe,
            "backend": backend,
            "clock": clock,
            "wait_ms": lambda _ms: None,
            "verify_hook": lambda _result: True,
            "timeout_ms": 1000,
        }
        params.update(overrides)
        return CooperativeCampMacro(**params)

    with pytest.raises(CooperativeRecipeError, match="verify_hook"):
        build(verify_hook=None)
    with pytest.raises(CooperativeRecipeError, match="verify_hook"):
        build(verify_hook=42)
    for bad_timeout in (0, -1, True, "1000", 1.5):
        with pytest.raises(CooperativeRecipeError, match="timeout_ms"):
            build(timeout_ms=bad_timeout)
    with pytest.raises(CooperativeRecipeError, match="joystick_pointer_id"):
        build(joystick_pointer_id=-1)
    with pytest.raises(CooperativeRecipeError, match="split_pointer_id"):
        build(split_pointer_id=True)
    with pytest.raises(CooperativeRecipeError, match="differ"):
        build(joystick_pointer_id=1, split_pointer_id=1)
    with pytest.raises(TypeError, match="on_event"):
        build(on_event=42)
    with pytest.raises(TypeError):
        build(clock=42)
    with pytest.raises(TypeError):
        build(wait_ms=None)
    with pytest.raises(TypeError, match="backend"):
        build(backend=object())
    with pytest.raises(TypeError):
        build(recipe=object())
    with pytest.raises(TypeError):
        LineFourPartMacro(
            recipe=four_recipe,
            backend=backend,
            clock=clock,
            wait_ms=lambda _ms: None,
            verify_hook=lambda _result: True,
            timeout_ms=1000,
        )
    with pytest.raises(TypeError):
        FourWayFourPartMacro(
            recipe=line_recipe,
            backend=backend,
            clock=clock,
            wait_ms=lambda _ms: None,
            verify_hook=lambda _result: True,
            timeout_ms=1000,
        )
    assert backend.calls == []
    assert backend.stop_all_calls == 0


def test_macro_exposes_plan_and_custom_pointer_ids(
    line_recipe: LineFourPartRecipe,
) -> None:
    clock = FakeClock(0)
    backend = FakeMultiTouchBackend(clock)
    macro = LineFourPartMacro(
        recipe=line_recipe,
        backend=backend,
        clock=clock,
        wait_ms=WaitRecorder(clock),
        verify_hook=lambda _result: True,
        timeout_ms=60_000,
        joystick_pointer_id=4,
        split_pointer_id=6,
    )
    assert macro.steps[0].pointer_id == 4
    assert macro.steps[2].pointer_id == 6
    assert macro.state is TutorialState.IDLE
    assert macro.run() is TutorialState.TUTORIAL_DONE
    assert all(call[2] in {4, 6} for call in backend.calls)
    assert backend.active == {}


# ---------------------------------------------------------------------------
# Direct recipe validation (fail-closed)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"tutorial_id": "line_four_part_v2"},
        {"card_name": "四方四分中合"},
        {"runtime_version": "19.7.3(83001218)"},
        {"screen_width": 1280},
        {"screen_height": 720},
        {"joystick_start": (501, 800)},
        {"joystick_right": (620, 801)},
        {"split_point": (1827, 972)},
        {"stop_point": (321, 880)},
        {"joystick_start": [500, 800]},
        {"split_point": (True, 973)},
        {"starts": 1},
        {"starts": 3},
        {"move_lead_ms": 70},
        {"hold_ms": 200},
        {"split_down_ms": 70},
        {"hold_after_split_ms": 100},
        {"start_gap_ms": 300},
        {"stop_down_ms": 50},
        {"post_stop_wait_ms": 300},
        {"split_click_count": 7},
        {"split_gap_ms": 150},
        {"rounds": 2},
        {"rounds": 4},
    ],
)
def test_line_recipe_rejects_invalid_values(
    line_recipe: LineFourPartRecipe, changes: dict[str, Any]
) -> None:
    with pytest.raises(CooperativeRecipeError):
        replace(line_recipe, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"tutorial_id": "four_way_four_part_v2"},
        {"card_name": "直线四分中合"},
        {"runtime_version": "19.7.3(83001218)"},
        {"screen_width": 1280},
        {"joystick_start": (501, 800)},
        {"joystick_right": (620, 801)},
        {"split_point": (1827, 972)},
        {"stop_point": (321, 880)},
        {"arc_points": ((610, 840), (580, 880), (541, 905), (500, 920))},
        {"arc_points": ((610, 840), (580, 880), (500, 920))},
        {"arc_points": "not-points"},
        {"move_lead_ms": 70},
        {"offset_settle_ms": 349},
        {"offset_settle_ms": 651},
        {"offset_settle_ms": True},
        {"split_down_ms": 70},
        {"hold_before_rotate_ms": 300},
        {"hold_before_rotate_ms": 1100},
        {"arc_step_ms": 60},
        {"pre_second_split_wait_ms": 200},
        {"post_second_split_wait_ms": 300},
        {"stop_down_ms": 50},
        {"post_stop_wait_ms": 300},
        {"split_click_count": 7},
        {"split_gap_ms": 150},
        {"rounds": 2},
    ],
)
def test_four_way_recipe_rejects_invalid_values(
    four_recipe: FourWayFourPartRecipe, changes: dict[str, Any]
) -> None:
    with pytest.raises(CooperativeRecipeError):
        replace(four_recipe, **changes)


def test_four_way_offset_settle_accepts_recorded_range(
    four_recipe: FourWayFourPartRecipe,
) -> None:
    low = replace(four_recipe, offset_settle_ms=350)
    high = replace(four_recipe, offset_settle_ms=650)
    assert low.offset_settle_ms == 350
    assert high.offset_settle_ms == 650
    assert low.round_duration_ms == 5130
    assert high.round_duration_ms == 5430


def test_recipe_from_missing_or_invalid_profile_rejected(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"
    with pytest.raises(CooperativeRecipeError, match="not found"):
        LineFourPartRecipe.from_profile(missing)
    with pytest.raises(CooperativeRecipeError, match="not found"):
        FourWayFourPartRecipe.from_profile(missing)

    broken = tmp_path / "broken.yaml"
    broken.write_text("runtime_version: [unclosed\n", encoding="utf-8")
    with pytest.raises(CooperativeRecipeError, match="could not read"):
        load_cooperative_recipes(broken)

    non_mapping = tmp_path / "list.yaml"
    non_mapping.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(CooperativeRecipeError, match="mapping"):
        load_cooperative_recipes(non_mapping)


# ---------------------------------------------------------------------------
# Profile mutation validation
# ---------------------------------------------------------------------------


def _profile_doc() -> dict[str, Any]:
    return yaml.safe_load(DEFAULT_TRAINING_PROFILE.read_text(encoding="utf-8"))


def _write_doc(tmp_path: Path, doc: dict[str, Any]) -> Path:
    path = tmp_path / "mutated-profile.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _mutate_recipe(doc: dict[str, Any], key: str, old: str, new: str, *, count: int = 0) -> None:
    entry = doc["training_tutorials_m3h"][key]
    for index, line in enumerate(entry["recipe_verified"]):
        if old in line:
            if count == 0:
                entry["recipe_verified"][index] = line.replace(old, new)
            else:
                entry["recipe_verified"][index] = line.replace(old, new, count)
            return
    raise AssertionError(f"{old!r} not found in {key}.recipe_verified")


def _mutate_control(doc: dict[str, Any], key: str, old: str, new: str) -> None:
    entry = doc["training_tutorials_m3h"][key]
    for index, line in enumerate(entry["controls"]):
        if old in line:
            entry["controls"][index] = line.replace(old, new)
            return
    raise AssertionError(f"{old!r} not found in {key}.controls")


def _set_entry(doc: dict[str, Any], key: str, field: str, value: Any) -> None:
    doc["training_tutorials_m3h"][key][field] = value


def _pop_entry(doc: dict[str, Any], key: str, field: str) -> None:
    doc["training_tutorials_m3h"][key].pop(field)


MUTATIONS: list[Any] = [
    pytest.param(
        lambda d: d.__setitem__("runtime_version", "19.7.3(83001218)"),
        "runtime_version",
        id="runtime-version",
    ),
    pytest.param(
        lambda d: d.__setitem__("training_tutorials_m3h", None),
        "training_tutorials_m3h",
        id="missing-m3h-block",
    ),
    pytest.param(
        lambda d: d["environment"].__setitem__("screen_width", 1280),
        "screen size",
        id="environment-screen-width",
    ),
    pytest.param(
        lambda d: d["environment"].__setitem__("orientation", "portrait"),
        "orientation",
        id="environment-orientation",
    ),
    pytest.param(
        lambda d: d["environment"].__setitem__("verified_for_version", []),
        "environment.verified_for_version",
        id="environment-unverified",
    ),
    pytest.param(
        lambda d: d["video_to_input_mapping"].__setitem__(
            "quarter_turns_clockwise_to_screen", 1
        ),
        "quarter turns",
        id="mapping-rotation",
    ),
    pytest.param(
        lambda d: d["video_to_input_mapping"].__setitem__("verified_for_version", []),
        "video_to_input_mapping.verified_for_version",
        id="mapping-unverified",
    ),
    pytest.param(
        lambda d: d.__setitem__("scope", "匹配与真实对局"),
        "scope",
        id="profile-scope",
    ),
    pytest.param(
        lambda d: d["training_tutorials_m3h"].__setitem__(
            "scope", "训练营 → 技战室 → 合作技巧；运行态 19.7.3(83001217)"
        ),
        "training_tutorials_m3h.scope",
        id="m3h-scope-missing-exclusions",
    ),
    pytest.param(
        lambda d: _set_entry(d, "line_four_part", "status", "in_progress"),
        "line_four_part status",
        id="line-status-not-completed",
    ),
    pytest.param(
        lambda d: _pop_entry(d, "four_way_four_part", "status"),
        "four_way_four_part status",
        id="four-status-missing",
    ),
    pytest.param(
        lambda d: _set_entry(d, "line_four_part", "verified_for_version", []),
        "line_four_part.verified_for_version",
        id="line-unverified",
    ),
    pytest.param(
        lambda d: _set_entry(
            d, "four_way_four_part", "verified_for_version", ["19.7.3(other)"]
        ),
        "four_way_four_part.verified_for_version",
        id="four-unverified",
    ),
    pytest.param(
        lambda d: _set_entry(d, "line_four_part", "evidence_level", "community"),
        "evidence_level",
        id="line-evidence-level",
    ),
    pytest.param(
        lambda d: _set_entry(d, "line_four_part", "card_name", "直线四分"),
        "card_name",
        id="line-card-name",
    ),
    pytest.param(
        lambda d: _set_entry(d, "four_way_four_part", "card_name", "四方四分"),
        "card_name",
        id="four-card-name",
    ),
    pytest.param(
        lambda d: _set_entry(
            d, "line_four_part", "target_text_observed", "完成直线四分中合3次:0/3 → 3/3"
        ),
        "target_text_observed",
        id="line-target-progression",
    ),
    pytest.param(
        lambda d: _set_entry(d, "four_way_four_part", "completion_text_observed", "完成"),
        "completion_text_observed",
        id="four-completion-text",
    ),
    pytest.param(
        lambda d: _set_entry(d, "line_four_part", "completion_badge_observed", "错误徽章"),
        "completion_badge_observed",
        id="line-badge",
    ),
    pytest.param(
        lambda d: d["training_tutorials_m3h"]["four_way_four_part"][
            "tutorial_steps_observed"
        ].pop(),
        "tutorial_steps_observed",
        id="four-tutorial-steps",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "重复2次", "重复1次"),
        "line_four_part",
        id="line-starts-count",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "保持250ms", "保持200ms"),
        "line_four_part step1",
        id="line-hold-ms",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "DOWN80ms/UP", "DOWN70ms/UP", count=1),
        "line_four_part",
        id="line-split-down-ms",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "指针1保持约120ms", "指针1保持约100ms"),
        "line_four_part",
        id="line-hold-after-split",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "等待350ms", "等待300ms"),
        "line_four_part",
        id="line-start-gap",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "等待约0.35s", "等待约0.30s"),
        "line_four_part",
        id="line-post-stop-wait",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "连点分裂8次", "连点分裂7次"),
        "line_four_part",
        id="line-stream-count",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "间隔170ms", "间隔150ms"),
        "line_four_part",
        id="line-stream-gap",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "line_four_part", "两次独立起手", "一次起手"),
        "line_four_part",
        id="line-independent-starts-text",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "line_four_part", "(500,800)", "(501,800)"),
        "joystick",
        id="line-control-start-x",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "line_four_part", "(620,800)", "(620,801)"),
        "joystick",
        id="line-control-right-y",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "line_four_part", "(320,880)", "(321,880)"),
        "stop",
        id="line-control-stop-point",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "line_four_part", "(1827,973)", "(1827,972)"),
        "split",
        id="line-control-split-point",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "line_four_part", "DOWN 60ms", "DOWN 50ms"),
        "stop",
        id="line-control-stop-ms",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "line_four_part", "DOWN 80ms", "DOWN 70ms"),
        "split",
        id="line-control-split-ms",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "稳定等待≥0.35s", "稳定等待≥0.30s"),
        "four_way_four_part",
        id="four-settle-lower-bound",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "等待约0.65s", "等待约0.60s"),
        "four_way_four_part",
        id="four-settle-reset-0-65",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "等待约1.2s", "等待约0.3s"),
        "four_way_four_part",
        id="four-hold-before-rotate",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "(540,905)", "(541,905)"),
        "four_way_four_part",
        id="four-arc-point",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "每步50ms", "每步60ms"),
        "four_way_four_part",
        id="four-arc-step",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "等待0.25s", "等待0.20s"),
        "four_way_four_part",
        id="four-pre-second-wait",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "等待约0.4s", "等待约0.3s"),
        "four_way_four_part",
        id="four-post-stop-wait",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "顺时针旋转90°", "逆时针旋转90°"),
        "four_way_four_part",
        id="four-rotation-direction",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "第一段水平向右", "第一段水平向左"),
        "four_way_four_part",
        id="four-first-direction",
    ),
    pytest.param(
        lambda d: _mutate_control(d, "four_way_four_part", "滑到向下 (500,920)", "滑到向下 (500,921)"),
        "joystick",
        id="four-control-joystick-down",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "间隔170ms", "间隔160ms"),
        "four_way_four_part",
        id="four-stream-gap",
    ),
    pytest.param(
        lambda d: _mutate_recipe(d, "four_way_four_part", "连点分裂8次", "连点分裂6次"),
        "four_way_four_part",
        id="four-stream-count",
    ),
]


@pytest.mark.parametrize(("mutator", "needle"), MUTATIONS)
def test_profile_mutations_fail_closed(
    mutator: Callable[[dict[str, Any]], Any],
    needle: str,
    tmp_path: Path,
) -> None:
    doc = copy.deepcopy(_profile_doc())
    mutator(doc)
    path = _write_doc(tmp_path, doc)
    with pytest.raises(CooperativeRecipeError) as exc_info:
        load_cooperative_recipes(path)
    assert needle in str(exc_info.value)
    # Loading either individual tutorial validates the whole M3H block.
    with pytest.raises(CooperativeRecipeError):
        LineFourPartRecipe.from_profile(path)
    with pytest.raises(CooperativeRecipeError):
        FourWayFourPartRecipe.from_profile(path)


def test_original_profile_passes_validation() -> None:
    line, four = load_cooperative_recipes()
    assert line.round_duration_ms == 4000
    assert four.round_duration_ms == 5430


# ---------------------------------------------------------------------------
# M4C ScrcpyTrainingBackend integration with a fake controller
# ---------------------------------------------------------------------------


class FakeTouchController:
    def __init__(
        self,
        *,
        screen_width: int = 1920,
        screen_height: int = 1080,
    ) -> None:
        self.screen_width = screen_width
        self.screen_height = screen_height
        self.calls: list[tuple[str, int, int | None, int | None]] = []
        self.active: dict[int, tuple[int, int]] = {}
        self.fail_hook: (
            Callable[[str, int, int | None, int | None], BaseException | None] | None
        ) = None

    def _record(
        self,
        method: str,
        pointer_id: int,
        x: int | None,
        y: int | None,
    ) -> None:
        self.calls.append((method, pointer_id, x, y))
        if self.fail_hook is not None:
            error = self.fail_hook(method, pointer_id, x, y)
            if error is not None:
                raise error

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self._record("down", pointer_id, x, y)
        if pointer_id in self.active:
            raise RuntimeError("fake controller: pointer already active")
        self.active[pointer_id] = (x, y)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self._record("move", pointer_id, x, y)
        if pointer_id not in self.active:
            raise RuntimeError("fake controller: move on inactive pointer")
        self.active[pointer_id] = (x, y)

    def up(self, pointer_id: int) -> None:
        self._record("up", pointer_id, None, None)
        if pointer_id not in self.active:
            raise RuntimeError("fake controller: up on inactive pointer")
        del self.active[pointer_id]


class GuardRecorder:
    def __init__(self, *, allow: int | None = None, error: BaseException | None = None) -> None:
        self.calls = 0
        self.allow = allow
        self.error = error

    def __call__(self) -> None:
        self.calls += 1
        if self.allow is not None:
            if self.calls > self.allow:
                raise self.error or TrainingGateError("cooperative scene guard refused")
        elif self.error is not None:
            raise self.error


def _adapter_harness(
    recipe: LineFourPartRecipe | FourWayFourPartRecipe,
    *,
    guard: GuardRecorder | None = None,
    on_wait=None,
    timeout_ms: int = 60_000,
):
    clock = FakeClock(0)
    controller = FakeTouchController()
    backend = ScrcpyTrainingBackend(controller, guard=guard)
    waits = WaitRecorder(clock, on_wait=on_wait)
    verify_results: list[CooperativeRoundResult] = []

    def verify(result: CooperativeRoundResult) -> bool:
        verify_results.append(result)
        return True

    macro = CooperativeCampMacro(
        recipe=recipe,
        backend=backend,
        clock=clock,
        wait_ms=waits,
        verify_hook=verify,
        timeout_ms=timeout_ms,
    )
    return macro, controller, backend, clock, waits, verify_results


@pytest.mark.parametrize("key", ["line", "four"])
def test_adapter_drives_full_three_rounds(
    key: str,
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
) -> None:
    recipe, plan, round_ms, _waits, _count = _case(key, line_recipe, four_recipe)
    guard = GuardRecorder()
    macro, controller, backend, clock, _waits, verify_results = _adapter_harness(
        recipe, guard=guard
    )
    assert macro.run() is TutorialState.TUTORIAL_DONE
    expected = [
        (action, pointer_id, x, y) for _offset, action, pointer_id, x, y in plan
    ] * 3
    assert controller.calls == expected
    assert len(controller.calls) == len(plan) * 3
    assert guard.calls == len(plan) * 3
    assert controller.active == {}
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None
    assert clock.now_ms == 3 * round_ms
    assert [result.round_number for result in verify_results] == [1, 2, 3]
    assert len([e for e in macro.trace if e.kind == "TUTORIAL_DONE"]) == 1


def test_adapter_guard_refusal_mid_round_cleans_up_via_adapter(
    line_recipe: LineFourPartRecipe,
) -> None:
    error = TrainingGateError("cooperative scene guard refused")
    guard = GuardRecorder(allow=2, error=error)
    macro, controller, backend, _clock, _waits, verify_results = _adapter_harness(
        line_recipe, guard=guard
    )
    with pytest.raises(TrainingGateError) as exc_info:
        macro.run()
    assert exc_info.value is error
    assert macro.state is TutorialState.ABORTED
    assert macro.abort_reason is AbortReason.EXCEPTION
    assert "cooperative scene guard refused" in macro.abort_detail
    assert guard.calls == 3
    assert controller.calls == [
        ("down", 1, 500, 800),
        ("move", 1, 620, 800),
        ("up", 1, None, None),
    ]
    assert controller.active == {}
    assert backend.active_pointer_ids == ()
    assert verify_results == []
    assert [event.kind for event in macro.trace].count("TUTORIAL_DONE") == 0


def test_adapter_controller_failure_mid_round_cleans_up_and_reraises(
    line_recipe: LineFourPartRecipe,
) -> None:
    macro, controller, backend, _clock, _waits, verify_results = _adapter_harness(
        line_recipe
    )
    error = ScrcpyProtocolError("fixture scrcpy write failure")

    def fail_split_down(
        method: str,
        pointer_id: int,
        _x: int | None,
        _y: int | None,
    ) -> BaseException | None:
        if method == "down" and pointer_id == 2:
            return error
        return None

    controller.fail_hook = fail_split_down
    with pytest.raises(ScrcpyProtocolError) as exc_info:
        macro.run()
    assert exc_info.value is error
    assert macro.state is TutorialState.ABORTED
    assert macro.abort_reason is AbortReason.EXCEPTION
    assert "fixture scrcpy write failure" in macro.abort_detail
    assert controller.calls == [
        ("down", 1, 500, 800),
        ("move", 1, 620, 800),
        ("down", 2, 1827, 973),
        ("up", 1, None, None),
    ]
    assert controller.active == {}
    assert backend.active_pointer_ids == ()
    assert verify_results == []
    assert [event.kind for event in macro.trace].count("TUTORIAL_DONE") == 0


def test_adapter_stop_mid_round_releases_both_pointers(
    line_recipe: LineFourPartRecipe,
) -> None:
    holder: dict[str, CooperativeCampMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 410:
            holder["macro"].stop()

    macro, controller, backend, clock, _waits, _verify_results = _adapter_harness(
        line_recipe, on_wait=on_wait
    )
    holder["macro"] = macro
    assert macro.run() is TutorialState.ABORTED
    assert macro.abort_reason is AbortReason.CANCELLED
    assert macro.stop_calls == 1
    assert controller.calls == [
        ("down", 1, 500, 800),
        ("move", 1, 620, 800),
        ("down", 2, 1827, 973),
        ("up", 2, None, None),
        ("up", 1, None, None),
    ]
    assert controller.active == {}
    assert backend.active_pointer_ids == ()
    assert clock.now_ms == 410
    assert macro.verify_calls == 0


def test_adapter_stop_during_four_way_two_pointer_hold(
    four_recipe: FourWayFourPartRecipe,
) -> None:
    holder: dict[str, CooperativeCampMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 810:
            holder["macro"].stop()

    macro, controller, backend, clock, _waits, _verify_results = _adapter_harness(
        four_recipe, on_wait=on_wait
    )
    holder["macro"] = macro
    assert macro.run() is TutorialState.ABORTED
    assert controller.calls == [
        ("down", 1, 500, 800),
        ("move", 1, 620, 800),
        ("down", 2, 1827, 973),
        ("up", 2, None, None),
        ("up", 1, None, None),
    ]
    assert controller.active == {}
    assert backend.active_pointer_ids == ()
    assert clock.now_ms == 810


def test_cooperative_macros_do_not_touch_real_device_network_or_sleep(
    line_recipe: LineFourPartRecipe,
    four_recipe: FourWayFourPartRecipe,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qiuqiu.device.adb import AdbClient
    from qiuqiu.device.scrcpy import ScrcpySession
    from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("real device / process / socket / sleep access is forbidden")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(AdbClient, "__init__", forbidden)
    monkeypatch.setattr(ScrcpySession, "__init__", forbidden)
    monkeypatch.setattr(ScrcpyTouchController, "__init__", forbidden)
    monkeypatch.setattr(time, "sleep", forbidden)

    for recipe in (line_recipe, four_recipe):
        macro, controller, backend, _clock, _waits, _verify_results = _adapter_harness(
            recipe, guard=GuardRecorder()
        )
        assert macro.run() is TutorialState.TUTORIAL_DONE
        assert controller.active == {}
        assert backend.active_pointer_ids == ()
