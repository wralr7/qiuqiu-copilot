import copy
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from qiuqiu.skills.safety import AbortReason
from qiuqiu.skills.training_camp import (
    DEFAULT_TRAINING_PROFILE,
    EXPECTED_RUNTIME_VERSION,
    SporeSplitTutorialMacro,
    SporeSplitTutorialRecipe,
    TrainingRecipeError,
    TutorialState,
    build_round_plan,
)

ROUND_PLAN = (
    (0, "down", 960, 777),
    (80, "move", 1382, 777),
    (480, "up", None, None),
    (1030, "down", 1700, 970),
    (1110, "up", None, None),
    (1190, "down", 1700, 970),
    (1270, "up", None, None),
    (1350, "down", 1700, 970),
    (1430, "up", None, None),
    (2360, "down", 1827, 973),
    (2440, "up", None, None),
)
ROUND_MS = 2440


class FakeClock:
    def __init__(self, now_ms: int = 0) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


class FakeTrainingBackend:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.calls: list[tuple[int, str, int, int | None, int | None]] = []
        self.active: set[int] = set()
        self.stop_all_calls = 0
        self.fail_at_call_index: int | None = None
        self.stop_raises = False

    def _maybe_fail(self) -> None:
        if self.fail_at_call_index is not None and len(self.calls) == self.fail_at_call_index:
            raise RuntimeError("fixture backend failure")

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self._maybe_fail()
        if pointer_id in self.active:
            raise RuntimeError("fixture pointer already active")
        self.active.add(pointer_id)
        self.calls.append((self.clock.now_ms, "down", pointer_id, x, y))

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self._maybe_fail()
        if pointer_id not in self.active:
            raise RuntimeError("fixture move on inactive pointer")
        self.calls.append((self.clock.now_ms, "move", pointer_id, x, y))

    def up(self, pointer_id: int) -> None:
        self._maybe_fail()
        if pointer_id not in self.active:
            raise RuntimeError("fixture up on inactive pointer")
        self.active.remove(pointer_id)
        self.calls.append((self.clock.now_ms, "up", pointer_id, None, None))

    def stop_all(self) -> None:
        self.stop_all_calls += 1
        self.active.clear()
        if self.stop_raises:
            raise RuntimeError("fixture stop_all failure")


class WaitRecorder:
    def __init__(self, clock: FakeClock, on_wait=None) -> None:
        self.clock = clock
        self.calls: list[int] = []
        self.on_wait = on_wait
        self.fail_at_wait_index: int | None = None

    def __call__(self, delay_ms: int) -> None:
        index = len(self.calls)
        self.calls.append(delay_ms)
        if self.fail_at_wait_index is not None and index == self.fail_at_wait_index:
            raise RuntimeError("fixture wait failure")
        self.clock.advance(delay_ms)
        if self.on_wait is not None:
            self.on_wait(index, self.clock, delay_ms)


@dataclass
class Harness:
    macro: SporeSplitTutorialMacro
    clock: FakeClock
    backend: FakeTrainingBackend
    waits: WaitRecorder
    verify_results: list[Any]


def make_harness(
    recipe: SporeSplitTutorialRecipe,
    *,
    verify_fn=None,
    timeout_ms: int = 20_000,
    on_wait=None,
) -> Harness:
    clock = FakeClock(0)
    backend = FakeTrainingBackend(clock)
    waits = WaitRecorder(clock, on_wait=on_wait)
    verify_results: list[Any] = []

    def _verify(result):
        verify_results.append(result)
        if verify_fn is None:
            return True
        return verify_fn(result, len(verify_results))

    macro = SporeSplitTutorialMacro(
        recipe=recipe,
        backend=backend,
        clock=clock,
        wait_ms=waits,
        verify_hook=_verify,
        timeout_ms=timeout_ms,
    )
    return Harness(macro=macro, clock=clock, backend=backend, waits=waits, verify_results=verify_results)


@pytest.fixture(scope="module")
def recipe() -> SporeSplitTutorialRecipe:
    return SporeSplitTutorialRecipe.from_profile()


@pytest.fixture(scope="module")
def profile_doc() -> dict:
    return yaml.safe_load(DEFAULT_TRAINING_PROFILE.read_text(encoding="utf-8"))


def _round_calls(round_number: int) -> list[tuple[int, str, int, int | None, int | None]]:
    start = (round_number - 1) * ROUND_MS
    return [
        (start + offset, action, 1, x, y)
        for offset, action, x, y in ROUND_PLAN
    ]


def test_recipe_loads_exact_verified_profile_values(recipe: SporeSplitTutorialRecipe) -> None:
    assert recipe.runtime_version == EXPECTED_RUNTIME_VERSION == "19.7.3(83001217)"
    assert recipe.screen_width == 1920
    assert recipe.screen_height == 1080
    assert recipe.aim_start == (960, 777)
    assert recipe.aim_end == (1382, 777)
    assert recipe.spit_point == (1700, 970)
    assert recipe.split_point == (1827, 973)
    assert recipe.move_lead_ms == 80
    assert recipe.move_hold_ms == 400
    assert 500 <= recipe.post_move_wait_ms <= 600
    assert recipe.post_move_wait_ms == 550
    assert recipe.spit_count == 3
    assert recipe.spit_down_ms == 80
    assert recipe.spit_gap_ms == 80
    assert recipe.post_spit_wait_ms == 850
    assert recipe.split_down_ms == 80
    assert recipe.rounds == 3


def test_round_plan_exact_timestamps_and_first_spit_to_split(recipe: SporeSplitTutorialRecipe) -> None:
    steps = build_round_plan(recipe)
    assert len(steps) == 11
    assert tuple((s.offset_ms, s.action, s.x, s.y) for s in steps) == ROUND_PLAN
    assert steps[0].offset_ms == 0
    assert steps[3].offset_ms == 1030
    assert steps[-1].offset_ms == ROUND_MS == 2440
    first_spit = next(step for step in steps if step.label == "spit_1_down")
    split_up = next(step for step in steps if step.label == "split_up")
    assert split_up.offset_ms - first_spit.offset_ms == 1410
    with pytest.raises(TrainingRecipeError):
        build_round_plan(recipe, pointer_id=-1)


def test_three_rounds_exact_events_and_tutorial_done(recipe: SporeSplitTutorialRecipe) -> None:
    h = make_harness(recipe)
    assert h.macro.run() is TutorialState.TUTORIAL_DONE
    assert h.macro.state is TutorialState.TUTORIAL_DONE
    assert h.macro.rounds_verified == 3
    assert h.macro.verify_calls == 3
    assert h.macro.abort_reason is None
    assert h.macro.stop_calls == 1
    assert h.backend.stop_all_calls == 1
    assert h.backend.active == set()

    expected_calls = [call for round_number in (1, 2, 3) for call in _round_calls(round_number)]
    assert h.backend.calls == expected_calls
    assert len(h.backend.calls) == 33
    assert h.clock.now_ms == 3 * ROUND_MS == 7320
    assert [result.round_number for result in h.verify_results] == [1, 2, 3]
    for index, result in enumerate(h.verify_results):
        start = index * ROUND_MS
        assert result.round_start_ms == start
        assert result.round_end_ms == start + ROUND_MS
        assert result.first_spit_down_ms == start + 1030
        assert result.split_up_ms == start + ROUND_MS
        assert result.first_spit_to_split_up_ms == 1410
        assert result.action_count == 11
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 1
    assert h.macro.trace[-1].kind == "TUTORIAL_DONE"
    assert h.macro.trace[-1].timestamp_ms == 7320
    assert h.macro.trace[-1].detail == "3/3 rounds verified"


def test_each_round_reaims_right_before_spitting(recipe: SporeSplitTutorialRecipe) -> None:
    h = make_harness(recipe)
    assert h.macro.run() is TutorialState.TUTORIAL_DONE
    for round_number in (1, 2, 3):
        calls = h.backend.calls[(round_number - 1) * 11 : round_number * 11]
        assert calls[0][1:] == ("down", 1, 960, 777)
        assert calls[1][1:] == ("move", 1, 1382, 777)
        assert calls[2][1:] == ("up", 1, None, None)
        assert calls[1][0] - calls[0][0] == 80
        assert calls[2][0] - calls[1][0] == 400
        assert sum(1 for call in calls if call[1] == "move") == 1
        spit_downs = [call for call in calls if call[1] == "down" and call[3:5] == (1700, 970)]
        assert len(spit_downs) == 3
        assert [call[0] for call in spit_downs] == [
            (round_number - 1) * ROUND_MS + 1030,
            (round_number - 1) * ROUND_MS + 1190,
            (round_number - 1) * ROUND_MS + 1350,
        ]
        assert calls[-2][1:] == ("down", 1, 1827, 973)
        assert calls[-1][1:] == ("up", 1, None, None)
    # After each split-up, the very next touch is the next round's horizontal re-aim.
    for round_number in (1, 2):
        split_up = h.backend.calls[round_number * 11 - 1]
        next_down = h.backend.calls[round_number * 11]
        assert split_up[1] == "up" and next_down[1:] == ("down", 1, 960, 777)
        assert next_down[0] == split_up[0]


@pytest.mark.parametrize("fail_round", [1, 2, 3])
def test_verify_false_aborts_and_does_not_continue_next_round(
    recipe: SporeSplitTutorialRecipe, fail_round: int
) -> None:
    h = make_harness(
        recipe,
        verify_fn=lambda _result, call_number: call_number != fail_round,
    )
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.VERIFICATION_FAILED
    assert h.macro.rounds_verified == fail_round - 1
    assert h.macro.verify_calls == fail_round
    assert h.macro.stop_calls == 1
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 11 * fail_round
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    assert h.macro.trace[-1].kind == "abort"
    assert h.backend.active == set()


def test_verify_hook_must_return_bool(recipe: SporeSplitTutorialRecipe) -> None:
    h = make_harness(recipe, verify_fn=lambda _result, _call: None)
    with pytest.raises(TypeError, match="verify_hook must return a bool"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 11
    assert h.backend.active == set()


def test_verify_hook_exception_releases_and_stops_after_round2(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    def verify(result, call_number):
        if call_number == 2:
            raise RuntimeError("fixture verify failure")
        return True

    h = make_harness(recipe, verify_fn=verify)
    with pytest.raises(RuntimeError, match="fixture verify failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert "fixture verify failure" in h.macro.abort_detail
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 22
    assert h.macro.verify_calls == 2
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    assert h.backend.active == set()


def test_stop_before_start_is_idempotent_and_blocks_all_input(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    h = make_harness(recipe)
    assert h.macro.stop() is True
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_all_calls == 1
    assert h.macro.stop() is False
    assert h.macro.stop(AbortReason.TIMEOUT) is False
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_all_calls == 1
    assert h.macro.run() is TutorialState.ABORTED
    assert h.backend.calls == []
    assert h.backend.active == set()


def test_stop_preempts_mid_round_from_wait_and_releases(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    holder: dict[str, SporeSplitTutorialMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 1030:
            holder["macro"].stop()

    h = make_harness(recipe, on_wait=on_wait)
    holder["macro"] = h.macro
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 3
    assert h.backend.calls[-1][1] == "up"
    assert h.backend.active == set()
    assert h.macro.verify_calls == 0
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0
    assert h.macro.stop() is False
    assert h.backend.stop_all_calls == 1
    calls_after_stop = list(h.backend.calls)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.backend.calls == calls_after_stop


def test_backend_exception_releases_and_does_not_continue(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    h = make_harness(recipe)
    h.backend.fail_at_call_index = 3  # first spit down fails
    with pytest.raises(RuntimeError, match="fixture backend failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert "fixture backend failure" in h.macro.abort_detail
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 3
    assert h.backend.active == set()
    assert h.macro.verify_calls == 0
    assert h.macro.trace[-1].kind == "abort"
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_wait_exception_releases_and_does_not_continue(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    h = make_harness(recipe)
    h.waits.fail_at_wait_index = 1
    with pytest.raises(RuntimeError, match="fixture wait failure"):
        h.macro.run()
    assert h.macro.state is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.EXCEPTION
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 2
    # stop_all cleared any active pointer
    assert h.backend.active == set()
    assert h.macro.verify_calls == 0


def test_timeout_in_round1_aborts_before_spits(recipe: SporeSplitTutorialRecipe) -> None:
    h = make_harness(recipe, timeout_ms=1000)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.TIMEOUT
    assert h.backend.stop_all_calls == 1
    assert len(h.backend.calls) == 3
    assert [call[1] for call in h.backend.calls] == ["down", "move", "up"]
    assert h.backend.active == set()
    assert h.macro.verify_calls == 0
    assert h.macro.trace[-1].kind == "abort"
    assert [event.kind for event in h.macro.trace].count("TUTORIAL_DONE") == 0


def test_timeout_between_rounds_does_not_continue_to_round3(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    h = make_harness(recipe, timeout_ms=2450)
    assert h.macro.run() is TutorialState.ABORTED
    assert h.macro.abort_reason is AbortReason.TIMEOUT
    assert h.backend.stop_all_calls == 1
    assert h.macro.verify_calls == 1
    assert len(h.backend.calls) == 12  # full round 1 + round 2 aim down
    assert h.backend.calls[-1][1:] == ("down", 1, 960, 777)
    assert h.backend.active == set()
    assert h.macro.trace[-1].kind == "abort"


def test_stop_all_failure_is_recorded_and_retried(recipe: SporeSplitTutorialRecipe) -> None:
    h = make_harness(recipe)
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


def test_macro_requires_verify_hook_and_valid_timeout(recipe: SporeSplitTutorialRecipe) -> None:
    clock = FakeClock()
    backend = FakeTrainingBackend(clock)

    with pytest.raises(TrainingRecipeError, match="verify_hook"):
        SporeSplitTutorialMacro(
            recipe=recipe,
            backend=backend,
            clock=clock,
            wait_ms=lambda _ms: None,
            verify_hook=None,  # type: ignore[arg-type]
            timeout_ms=1000,
        )
    with pytest.raises(TrainingRecipeError, match="timeout_ms"):
        SporeSplitTutorialMacro(
            recipe=recipe,
            backend=backend,
            clock=clock,
            wait_ms=lambda _ms: None,
            verify_hook=lambda _result: True,
            timeout_ms=0,
        )
    with pytest.raises(TrainingRecipeError, match="pointer_id"):
        SporeSplitTutorialMacro(
            recipe=recipe,
            backend=backend,
            clock=clock,
            wait_ms=lambda _ms: None,
            verify_hook=lambda _result: True,
            timeout_ms=1000,
            pointer_id=-1,
        )


def test_no_real_sleep_is_called(
    recipe: SporeSplitTutorialRecipe, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden_sleep(_seconds: float) -> None:
        raise AssertionError("real time.sleep must not be used")

    monkeypatch.setattr(time, "sleep", forbidden_sleep)
    h = make_harness(recipe)
    assert h.macro.run() is TutorialState.TUTORIAL_DONE


def _patch_control(doc: dict, control_id: str, key: str, value: Any) -> None:
    for control in doc["controls"]:
        if control.get("id") == control_id:
            control[key] = value
            return
    raise AssertionError(f"control {control_id} not found")


def test_profile_validation_rejects_missing_or_mismatched_fields(
    profile_doc: dict, tmp_path: Path
) -> None:
    def assert_rejected(mutator, needle: str) -> None:
        doc = copy.deepcopy(profile_doc)
        mutator(doc)
        path = tmp_path / "mutated-profile.yaml"
        path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
        with pytest.raises(TrainingRecipeError) as exc_info:
            SporeSplitTutorialRecipe.from_profile(path)
        assert needle in str(exc_info.value)

    assert_rejected(
        lambda d: d.__setitem__("runtime_version", "19.6.0"),
        "runtime_version",
    )
    assert_rejected(
        lambda d: d["training_scene"].__setitem__("tutorial_completed", False),
        "tutorial_completed",
    )
    assert_rejected(
        lambda d: d["training_scene"].pop("tutorial_completed"),
        "tutorial_completed",
    )
    assert_rejected(
        lambda d: d.__setitem__("scope", "QiuQiuCleanE0 技战室·吐孢子分身教学；真实对局"),
        "scope",
    )
    assert_rejected(
        lambda d: d["environment"].__setitem__("orientation", "portrait"),
        "orientation",
    )
    assert_rejected(
        lambda d: d["environment"].__setitem__("screen_width", 1280),
        "screen size",
    )
    assert_rejected(
        lambda d: d["environment"].__setitem__("verified_for_version", []),
        "environment.verified_for_version",
    )
    assert_rejected(
        lambda d: d["video_to_input_mapping"].__setitem__(
            "quarter_turns_clockwise_to_screen", 1
        ),
        "quarter turns",
    )
    assert_rejected(
        lambda d: _patch_control(d, "spit_button", "pixel_xy", [1700, 971]),
        "spit_point",
    )
    assert_rejected(
        lambda d: _patch_control(d, "joystick_horizontal_aim", "end_pixel", [1381, 777]),
        "aim_end",
    )
    assert_rejected(
        lambda d: _patch_control(d, "joystick_horizontal_aim", "verified_for_version", []),
        "verified_for_version",
    )
    assert_rejected(
        lambda d: _patch_control(d, "split_button", "base_resolution", [1280, 720]),
        "base_resolution",
    )
    assert_rejected(
        lambda d: d["timings"].__setitem__("spit_tap_ms", 70),
        "spit_tap_ms",
    )
    assert_rejected(
        lambda d: d["timings"].__setitem__("split_trigger", "press"),
        "split_trigger",
    )
    assert_rejected(
        lambda d: d["timings"].__setitem__("split_verified", False),
        "split_verified",
    )
    assert_rejected(
        lambda d: d["timings"]["tutorial_completion_recipe"].__setitem__(
            "evidence_level", "community"
        ),
        "evidence_level",
    )
    assert_rejected(
        lambda d: d["timings"]["tutorial_completion_recipe"].__setitem__(
            "verified_for_version", []
        ),
        "tutorial_completion_recipe.verified_for_version",
    )
    assert_rejected(
        lambda d: d["timings"]["tutorial_completion_recipe"].__setitem__(
            "round_sequence",
            [
                line.replace("0.85s", "0.80s")
                for line in d["timings"]["tutorial_completion_recipe"]["round_sequence"]
            ],
        ),
        "post_spit_wait_ms",
    )
    assert_rejected(
        lambda d: d["timings"]["tutorial_completion_recipe"].__setitem__(
            "round_sequence",
            [
                line.replace("保持400ms", "保持300ms")
                for line in d["timings"]["tutorial_completion_recipe"]["round_sequence"]
            ],
        ),
        "move_hold_ms",
    )
    assert_rejected(
        lambda d: d["training_scene"].__setitem__(
            "target_text_observed", "完成吐孢子分身3次:0/3 → 1/3 → 2/3"
        ),
        "target_text_observed",
    )
    with pytest.raises(TrainingRecipeError, match="not found"):
        SporeSplitTutorialRecipe.from_profile(tmp_path / "missing-profile.yaml")


def test_direct_recipe_construction_rejects_unverified_values(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    for overrides in (
        {"runtime_version": "19.6.0"},
        {"aim_start": (900, 777)},
        {"aim_end": (900, 777)},
        {"spit_point": (1700, 971)},
        {"split_point": (1827, 972)},
        {"post_move_wait_ms": 450},
        {"post_move_wait_ms": 650},
        {"spit_count": 2},
        {"spit_down_ms": 70},
        {"spit_gap_ms": 70},
        {"post_spit_wait_ms": 800},
        {"split_down_ms": 70},
        {"rounds": 2},
        {"move_hold_ms": 300},
        {"move_lead_ms": 60},
    ):
        with pytest.raises(TrainingRecipeError):
            replace(recipe, **overrides)
