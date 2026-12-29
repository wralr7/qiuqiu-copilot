import socket
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

from qiuqiu.device.calibration import TrainingGateError, ViewportMapping
from qiuqiu.device.contracts import ScrcpyProtocolError
from qiuqiu.device.training_backend import (
    EXPECTED_TRAINING_HEIGHT,
    EXPECTED_TRAINING_WIDTH,
    ScrcpyTrainingBackend,
    TouchController,
    TrainingBackendCleanupError,
    TrainingBackendError,
)
from qiuqiu.skills.safety import AbortReason
from qiuqiu.skills.training_camp import (
    SporeSplitTutorialMacro,
    SporeSplitTutorialRecipe,
    TrainingInputBackend,
    TutorialState,
    build_round_plan,
)

ROUND_MS = 2440
ROUND_EVENT_COUNT = 11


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

    def __call__(self, delay_ms: int) -> None:
        index = len(self.calls)
        self.calls.append(delay_ms)
        self.clock.advance(delay_ms)
        if self.on_wait is not None:
            self.on_wait(index, self.clock, delay_ms)


class FakeTouchController:
    """Protocol-shaped controller; records every attempted call."""

    def __init__(
        self,
        *,
        screen_width: int = EXPECTED_TRAINING_WIDTH,
        screen_height: int = EXPECTED_TRAINING_HEIGHT,
    ) -> None:
        self.screen_width = screen_width
        self.screen_height = screen_height
        self.calls: list[tuple[str, int, int | None, int | None]] = []
        self.active: set[int] = set()
        self.fail_hook: Callable[[str, int, int | None, int | None], BaseException | None] | None = None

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
        self.active.add(pointer_id)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self._record("move", pointer_id, x, y)
        if pointer_id not in self.active:
            raise RuntimeError("fake controller: move on inactive pointer")

    def up(self, pointer_id: int) -> None:
        self._record("up", pointer_id, None, None)
        if pointer_id not in self.active:
            raise RuntimeError("fake controller: up on inactive pointer")
        self.active.remove(pointer_id)


class MinimalController:
    """Controller exposing only the protocol methods (no screen attributes)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int | None, int | None]] = []

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("down", pointer_id, x, y))

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("move", pointer_id, x, y))

    def up(self, pointer_id: int) -> None:
        self.calls.append(("up", pointer_id, None, None))


class GuardRecorder:
    def __init__(self, *, allow: int | None = None, error: BaseException | None = None) -> None:
        self.calls = 0
        self.allow = allow
        self.error = error

    def __call__(self) -> None:
        self.calls += 1
        if self.allow is not None:
            if self.calls > self.allow:
                raise self.error or TrainingGateError("scene guard refused")
        elif self.error is not None:
            raise self.error


@pytest.fixture(scope="module")
def recipe() -> SporeSplitTutorialRecipe:
    return SporeSplitTutorialRecipe.from_profile()


def _make_backend(
    controller: FakeTouchController | MinimalController | Any,
    guard: GuardRecorder | None = None,
) -> ScrcpyTrainingBackend:
    return ScrcpyTrainingBackend(controller, guard=guard)


def _fail_once(
    method: str,
    pointer_id: int | None,
    error: BaseException,
) -> tuple[Callable[[str, int, int | None, int | None], BaseException | None], dict[str, bool]]:
    state = {"armed": True}

    def hook(
        call_method: str,
        call_pointer_id: int,
        _x: int | None,
        _y: int | None,
    ) -> BaseException | None:
        if not state["armed"]:
            return None
        if call_method != method:
            return None
        if pointer_id is not None and call_pointer_id != pointer_id:
            return None
        state["armed"] = False
        return error

    return hook, state


def test_backend_satisfies_training_input_protocol_and_exposes_mapping() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)

    assert isinstance(backend, TrainingInputBackend)
    assert isinstance(controller, TouchController)
    assert backend.viewport_mapping == ViewportMapping(
        frame_width=1920,
        frame_height=1080,
        screen_width=1920,
        screen_height=1080,
        quarter_turns_clockwise=0,
    )
    assert backend.active_pointer_ids == ()
    assert backend.active_positions == {}
    assert backend.last_cleanup_error is None
    # Construction must not touch the controller or run the guard.
    assert controller.calls == []
    assert guard.calls == 0


def test_viewport_mapping_is_identity_for_training_coordinates() -> None:
    backend = _make_backend(FakeTouchController())
    mapping = backend.viewport_mapping
    for point in (
        (0, 0),
        (960, 540),
        (1919, 1079),
        (960, 777),
        (1382, 777),
        (1700, 970),
        (1827, 973),
    ):
        assert mapping.frame_to_screen(*point) == point


def test_minimal_controller_without_screen_attributes_is_accepted() -> None:
    controller = MinimalController()
    backend = _make_backend(controller)
    assert isinstance(controller, TouchController)
    backend.down(1, 960, 777)
    backend.move(1, 1382, 777)
    backend.up(1)
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("move", 1, 1382, 777),
        ("up", 1, None, None),
    ]


def test_down_move_up_delegate_exact_arguments_and_track_active_pointer() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)

    backend.down(1, 960, 777)
    assert controller.calls == [("down", 1, 960, 777)]
    assert controller.active == {1}
    assert backend.active_pointer_ids == (1,)
    assert backend.active_positions == {1: (960, 777)}
    assert guard.calls == 1

    backend.move(1, 1382, 777)
    assert controller.calls[-1] == ("move", 1, 1382, 777)
    assert backend.active_positions == {1: (1382, 777)}
    assert guard.calls == 2

    backend.up(1)
    assert controller.calls[-1] == ("up", 1, None, None)
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.active_positions == {}
    assert guard.calls == 3


def test_multiple_pointers_are_tracked_independently() -> None:
    controller = FakeTouchController()
    backend = _make_backend(controller)

    backend.down(1, 960, 777)
    backend.down(2, 1700, 970)
    backend.move(2, 1710, 975)
    assert backend.active_pointer_ids == (1, 2)
    assert backend.active_positions == {1: (960, 777), 2: (1710, 975)}

    backend.up(1)
    assert backend.active_pointer_ids == (2,)
    assert controller.active == {2}

    backend.stop_all()
    assert controller.calls[-1] == ("up", 2, None, None)
    assert backend.active_pointer_ids == ()
    assert controller.active == set()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"frame_width": 1280},
        {"frame_height": 720},
        {"screen_width": 1280},
        {"screen_height": 720},
        {"frame_width": 1920, "frame_height": 1081},
        {"screen_width": 1919, "screen_height": 1080},
        {"quarter_turns_clockwise": 1},
        {"quarter_turns_clockwise": 3},
        {"quarter_turns_clockwise": -1},
        {"quarter_turns_clockwise": True},
    ],
)
def test_constructor_rejects_non_verified_geometry(kwargs: dict[str, Any]) -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    with pytest.raises(TrainingBackendError):
        ScrcpyTrainingBackend(controller, guard=guard, **kwargs)
    assert controller.calls == []
    assert guard.calls == 0


@pytest.mark.parametrize(
    ("width", "height"),
    [(1280, 1080), (1920, 720), (1921, 1080), (1920, 1081)],
)
def test_constructor_rejects_mismatched_controller_screen(width: int, height: int) -> None:
    controller = FakeTouchController(screen_width=width, screen_height=height)
    with pytest.raises(TrainingBackendError):
        ScrcpyTrainingBackend(controller)
    assert controller.calls == []


def test_constructor_rejects_invalid_controller_and_guard() -> None:
    with pytest.raises(TypeError, match="down"):
        ScrcpyTrainingBackend(object())  # type: ignore[arg-type]

    class MissingUp:
        def down(self, pointer_id: int, x: int, y: int) -> None:
            pass

        def move(self, pointer_id: int, x: int, y: int) -> None:
            pass

    with pytest.raises(TypeError, match="up"):
        ScrcpyTrainingBackend(MissingUp())  # type: ignore[arg-type]

    controller = FakeTouchController()
    with pytest.raises(TypeError, match="guard"):
        ScrcpyTrainingBackend(controller, guard=42)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="guard"):
        ScrcpyTrainingBackend(controller, guard="guard")  # type: ignore[arg-type]
    assert controller.calls == []


@pytest.mark.parametrize(
    ("x", "y"),
    [
        (-1, 0),
        (0, -1),
        (1920, 0),
        (0, 1080),
        (1920, 1080),
        (True, 0),
        (0, False),
        (960.0, 777),
        (960, 777.0),
        ("960", 777),
        (None, 777),
    ],
)
def test_down_rejects_invalid_coordinates_without_guard_or_controller(x: Any, y: Any) -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    with pytest.raises(TrainingBackendError):
        backend.down(1, x, y)
    assert controller.calls == []
    assert guard.calls == 0
    assert backend.active_pointer_ids == ()


@pytest.mark.parametrize("pointer_id", [-1, True, False, 1.0, "1", None, 1 << 63])
def test_invalid_pointer_ids_are_rejected_everywhere(pointer_id: Any) -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    with pytest.raises(TrainingBackendError):
        backend.down(pointer_id, 960, 777)
    with pytest.raises(TrainingBackendError):
        backend.move(pointer_id, 960, 777)
    with pytest.raises(TrainingBackendError):
        backend.up(pointer_id)
    assert controller.calls == []
    assert guard.calls == 0
    assert backend.active_pointer_ids == ()


def test_duplicate_down_and_unknown_move_or_up_are_rejected_without_sending() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)

    backend.down(1, 960, 777)
    calls_after_down = list(controller.calls)
    guard_after_down = guard.calls

    with pytest.raises(TrainingBackendError, match="already down"):
        backend.down(1, 1382, 777)
    assert controller.calls == calls_after_down
    assert guard.calls == guard_after_down
    assert backend.active_positions == {1: (960, 777)}

    with pytest.raises(TrainingBackendError, match="not down"):
        backend.move(2, 1382, 777)
    with pytest.raises(TrainingBackendError, match="not down"):
        backend.up(2)
    assert controller.calls == calls_after_down
    assert guard.calls == guard_after_down
    assert backend.active_positions == {1: (960, 777)}
    assert controller.active == {1}


def test_move_rejects_invalid_coordinates_and_keeps_previous_position() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    backend.down(1, 960, 777)
    calls_after_down = list(controller.calls)
    guard_after_down = guard.calls

    for bad_x, bad_y in ((-1, 777), (1382, 1080), (1920, 777), (True, 777), (1382.0, 777)):
        with pytest.raises(TrainingBackendError):
            backend.move(1, bad_x, bad_y)
        assert controller.calls == calls_after_down
        assert guard.calls == guard_after_down
        assert backend.active_positions == {1: (960, 777)}


def test_guard_refusal_without_active_pointer_sends_nothing_and_reraises_original() -> None:
    controller = FakeTouchController()
    error = TrainingGateError("scene is not confirmed training")
    guard = GuardRecorder(error=error)
    backend = _make_backend(controller, guard)

    with pytest.raises(TrainingGateError) as exc_info:
        backend.down(1, 960, 777)

    assert exc_info.value is error
    assert controller.calls == []
    assert guard.calls == 1
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None


def test_guard_refusal_with_active_pointer_stops_all_and_reraises() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    backend.down(1, 960, 777)

    guard.error = TrainingGateError("foreground left training scene")
    with pytest.raises(TrainingGateError, match="foreground left training scene") as exc_info:
        backend.move(1, 1382, 777)

    assert exc_info.value is guard.error
    # The refused move was never sent; the active aim pointer was released.
    assert controller.calls == [("down", 1, 960, 777), ("up", 1, None, None)]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None
    assert guard.calls == 2  # one for down, one for the refused move; stop_all has no guard


def test_guard_refusal_during_up_releases_pointer_via_cleanup_and_reraises() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    backend.down(1, 960, 777)

    guard.error = TrainingGateError("guard refused up")
    with pytest.raises(TrainingGateError, match="guard refused up"):
        backend.up(1)

    assert controller.calls == [("down", 1, 960, 777), ("up", 1, None, None)]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert guard.calls == 2


def test_guard_refusal_cleanup_failure_is_attached_to_original_exception() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    backend.down(1, 960, 777)

    controller.fail_hook = lambda method, pid, x, y: (
        RuntimeError("up transport down") if method == "up" and pid == 1 else None
    )
    guard.error = TrainingGateError("scene guard refused")
    with pytest.raises(TrainingGateError, match="scene guard refused") as exc_info:
        backend.move(1, 1382, 777)

    original = exc_info.value
    cleanup_error = original.cleanup_error  # type: ignore[attr-defined]
    assert isinstance(cleanup_error, TrainingBackendCleanupError)
    assert cleanup_error.failed_pointer_ids == (1,)
    assert backend.last_cleanup_error is cleanup_error
    assert any("cleanup also failed" in note for note in getattr(original, "__notes__", []))
    assert backend.active_pointer_ids == (1,)
    assert controller.active == {1}

    controller.fail_hook = None
    backend.stop_all()
    assert backend.active_pointer_ids == ()
    assert controller.active == set()
    assert backend.last_cleanup_error is None


def test_controller_down_failure_cleans_up_other_pointer_and_reraises() -> None:
    controller = FakeTouchController()
    backend = _make_backend(controller)
    backend.down(1, 960, 777)

    error = ScrcpyProtocolError("wire write failed")
    controller.fail_hook, _state = _fail_once("down", 2, error)
    with pytest.raises(ScrcpyProtocolError) as exc_info:
        backend.down(2, 1700, 970)

    assert exc_info.value is error
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("down", 2, 1700, 970),
        ("up", 1, None, None),
    ]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None


def test_controller_move_failure_releases_all_pointers_in_reverse_order() -> None:
    controller = FakeTouchController()
    backend = _make_backend(controller)
    backend.down(1, 960, 777)
    backend.down(2, 1700, 970)

    error = ScrcpyProtocolError("move write failed")
    controller.fail_hook, _state = _fail_once("move", 2, error)
    with pytest.raises(ScrcpyProtocolError) as exc_info:
        backend.move(2, 1710, 975)

    assert exc_info.value is error
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("down", 2, 1700, 970),
        ("move", 2, 1710, 975),
        ("up", 2, None, None),
        ("up", 1, None, None),
    ]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None


def test_controller_up_transient_failure_is_cleaned_and_reraised() -> None:
    controller = FakeTouchController()
    backend = _make_backend(controller)
    backend.down(1, 960, 777)

    error = ScrcpyProtocolError("up write failed once")
    controller.fail_hook, state = _fail_once("up", 1, error)
    with pytest.raises(ScrcpyProtocolError) as exc_info:
        backend.up(1)

    assert exc_info.value is error
    assert state["armed"] is False
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("up", 1, None, None),
        ("up", 1, None, None),
    ]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None


def test_controller_up_persistent_failure_reports_cleanup_error_and_keeps_pointer() -> None:
    controller = FakeTouchController()
    backend = _make_backend(controller)
    backend.down(1, 960, 777)

    error = ScrcpyProtocolError("up write failed")
    controller.fail_hook = lambda method, pid, x, y: (
        error if method == "up" and pid == 1 else None
    )
    with pytest.raises(ScrcpyProtocolError) as exc_info:
        backend.up(1)

    original = exc_info.value
    assert original is error
    cleanup_error = original.cleanup_error  # type: ignore[attr-defined]
    assert isinstance(cleanup_error, TrainingBackendCleanupError)
    assert cleanup_error.failed_pointer_ids == (1,)
    assert cleanup_error.failed_pointers[0][0] == 1
    assert cleanup_error.failed_pointers[0][1] is error
    assert backend.last_cleanup_error is cleanup_error
    assert backend.active_pointer_ids == (1,)
    assert controller.active == {1}

    controller.fail_hook = None
    backend.stop_all()
    assert backend.active_pointer_ids == ()
    assert controller.active == set()
    assert backend.last_cleanup_error is None


def test_stop_all_releases_in_reverse_press_order_and_continues_after_failure() -> None:
    controller = FakeTouchController()
    backend = _make_backend(controller)
    backend.down(1, 960, 777)
    backend.down(2, 1700, 970)
    backend.down(3, 1827, 973)

    error = ScrcpyProtocolError("up for pointer 2 failed")
    controller.fail_hook = lambda method, pid, x, y: (
        error if method == "up" and pid == 2 else None
    )
    with pytest.raises(TrainingBackendCleanupError) as exc_info:
        backend.stop_all()

    cleanup_error = exc_info.value
    assert cleanup_error.failed_pointer_ids == (2,)
    assert cleanup_error.failed_pointers == ((2, error),)
    assert backend.last_cleanup_error is cleanup_error
    assert backend.active_pointer_ids == (2,)
    assert controller.active == {2}
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("down", 2, 1700, 970),
        ("down", 3, 1827, 973),
        ("up", 3, None, None),
        ("up", 2, None, None),
        ("up", 1, None, None),
    ]

    controller.fail_hook = None
    calls_before_retry = len(controller.calls)
    backend.stop_all()
    assert controller.calls[calls_before_retry:] == [("up", 2, None, None)]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None

    # Successful stop_all with no active pointers is a no-op.
    calls_after_success = len(controller.calls)
    backend.stop_all()
    backend.stop_all()
    assert len(controller.calls) == calls_after_success
    assert backend.last_cleanup_error is None


def test_stop_all_on_fresh_backend_is_idempotent_and_sends_nothing() -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    backend = _make_backend(controller, guard)
    assert backend.stop_all() is None
    assert backend.stop_all() is None
    assert controller.calls == []
    assert guard.calls == 0
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None


def _build_macro(
    recipe: SporeSplitTutorialRecipe,
    controller: FakeTouchController,
    guard: GuardRecorder | None = None,
    *,
    timeout_ms: int = 20_000,
    on_wait=None,
) -> tuple[SporeSplitTutorialMacro, FakeClock, ScrcpyTrainingBackend, WaitRecorder, list[Any]]:
    clock = FakeClock(0)
    backend = ScrcpyTrainingBackend(controller, guard=guard)
    waits = WaitRecorder(clock, on_wait=on_wait)
    verify_results: list[Any] = []

    def _verify(result: Any) -> bool:
        verify_results.append(result)
        return True

    macro = SporeSplitTutorialMacro(
        recipe=recipe,
        backend=backend,
        clock=clock,
        wait_ms=waits,
        verify_hook=_verify,
        timeout_ms=timeout_ms,
    )
    return macro, clock, backend, waits, verify_results


def _expected_three_round_calls(recipe: SporeSplitTutorialRecipe) -> list[tuple[str, int, Any, Any]]:
    plan = build_round_plan(recipe)
    expected: list[tuple[str, int, Any, Any]] = []
    for _round in range(recipe.rounds):
        for step in plan:
            expected.append((step.action, step.pointer_id, step.x, step.y))
    return expected


def test_adapter_drives_full_three_round_m4a_plan(recipe: SporeSplitTutorialRecipe) -> None:
    controller = FakeTouchController()
    guard = GuardRecorder()
    macro, clock, backend, _waits, verify_results = _build_macro(recipe, controller, guard)

    state = macro.run()

    assert state is TutorialState.TUTORIAL_DONE
    assert macro.state is TutorialState.TUTORIAL_DONE

    expected = _expected_three_round_calls(recipe)
    assert len(expected) == 33
    assert controller.calls == expected
    assert len(controller.calls) == 3 * ROUND_EVENT_COUNT
    assert guard.calls == 33

    # Every round must start with a fresh horizontal rightward aim.
    for round_index in range(3):
        start = round_index * ROUND_EVENT_COUNT
        assert controller.calls[start] == ("down", 1, 960, 777)
        assert controller.calls[start + 1] == ("move", 1, 1382, 777)
        assert controller.calls[start + 2] == ("up", 1, None, None)

    # Spit clicks and split click are sent at the exact verified coordinates.
    for round_index in range(3):
        start = round_index * ROUND_EVENT_COUNT
        assert controller.calls[start + 3] == ("down", 1, 1700, 970)
        assert controller.calls[start + 4] == ("up", 1, None, None)
        assert controller.calls[start + 5] == ("down", 1, 1700, 970)
        assert controller.calls[start + 6] == ("up", 1, None, None)
        assert controller.calls[start + 7] == ("down", 1, 1700, 970)
        assert controller.calls[start + 8] == ("up", 1, None, None)
        assert controller.calls[start + 9] == ("down", 1, 1827, 973)
        assert controller.calls[start + 10] == ("up", 1, None, None)

    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert backend.last_cleanup_error is None
    assert clock.now_ms == 3 * ROUND_MS == 7320
    assert [result.round_number for result in verify_results] == [1, 2, 3]
    assert macro.verify_calls == 3
    assert macro.rounds_verified == 3
    assert macro.trace[-1].kind == "TUTORIAL_DONE"
    assert macro.trace[-1].timestamp_ms == 7320
    assert [event.kind for event in macro.trace].count("TUTORIAL_DONE") == 1

    # Extra stop_all after completion must not send duplicate releases.
    calls_after_done = list(controller.calls)
    assert backend.stop_all() is None
    assert controller.calls == calls_after_done


def test_macro_stop_mid_round_releases_active_pointer_through_adapter(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    controller = FakeTouchController()
    holder: dict[str, SporeSplitTutorialMacro] = {}

    def on_wait(_index: int, clock: FakeClock, _delay_ms: int) -> None:
        if clock.now_ms == 80:
            holder["macro"].stop()

    macro, clock, backend, _waits, _verify_results = _build_macro(
        recipe, controller, on_wait=on_wait
    )
    holder["macro"] = macro

    assert macro.run() is TutorialState.ABORTED
    assert macro.state is TutorialState.ABORTED
    assert macro.abort_reason is AbortReason.CANCELLED
    assert macro.stop_calls == 1
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("up", 1, None, None),
    ]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert macro.verify_calls == 0
    assert [event.kind for event in macro.trace].count("TUTORIAL_DONE") == 0
    assert clock.now_ms == 80

    calls_after_abort = list(controller.calls)
    assert macro.run() is TutorialState.ABORTED
    assert controller.calls == calls_after_abort


def test_macro_guard_refusal_mid_round_cleans_up_and_aborts(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    controller = FakeTouchController()
    error = TrainingGateError("training scene guard refused")
    guard = GuardRecorder(allow=2, error=error)
    macro, _clock, backend, _waits, verify_results = _build_macro(recipe, controller, guard)

    with pytest.raises(TrainingGateError) as exc_info:
        macro.run()

    assert exc_info.value is error
    assert macro.state is TutorialState.ABORTED
    assert macro.abort_reason is AbortReason.EXCEPTION
    assert "training scene guard refused" in macro.abort_detail
    assert guard.calls == 3
    # Third touch (up of the aim gesture) was refused; cleanup released pointer 1.
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("move", 1, 1382, 777),
        ("up", 1, None, None),
    ]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert verify_results == []
    assert [event.kind for event in macro.trace].count("TUTORIAL_DONE") == 0


def test_macro_controller_failure_mid_round_aborts_without_more_touches(
    recipe: SporeSplitTutorialRecipe,
) -> None:
    controller = FakeTouchController()
    error = ScrcpyProtocolError("scrcpy wire write failed")
    state = {"armed": True}

    def fail_spit_down(
        method: str,
        _pointer_id: int,
        _x: int | None,
        y: int | None,
    ) -> BaseException | None:
        if state["armed"] and method == "down" and y == 970:
            state["armed"] = False
            return error
        return None

    controller.fail_hook = fail_spit_down
    macro, _clock, backend, _waits, verify_results = _build_macro(recipe, controller)

    with pytest.raises(ScrcpyProtocolError) as exc_info:
        macro.run()

    assert exc_info.value is error
    assert macro.state is TutorialState.ABORTED
    assert macro.abort_reason is AbortReason.EXCEPTION
    assert "scrcpy wire write failed" in macro.abort_detail
    assert controller.calls == [
        ("down", 1, 960, 777),
        ("move", 1, 1382, 777),
        ("up", 1, None, None),
        ("down", 1, 1700, 970),
    ]
    assert controller.active == set()
    assert backend.active_pointer_ids == ()
    assert verify_results == []
    assert macro.verify_calls == 0
    assert [event.kind for event in macro.trace].count("TUTORIAL_DONE") == 0


def test_adapter_operation_does_not_start_adb_scrcpy_process_or_socket(
    recipe: SporeSplitTutorialRecipe, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qiuqiu.device.adb import AdbClient
    from qiuqiu.device.scrcpy import ScrcpySession
    from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("real device / process / socket access is forbidden in M4C tests")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(AdbClient, "__init__", forbidden)
    monkeypatch.setattr(ScrcpySession, "__init__", forbidden)
    monkeypatch.setattr(ScrcpyTouchController, "__init__", forbidden)

    controller = FakeTouchController()
    guard = GuardRecorder()
    macro, _clock, backend, _waits, _verify_results = _build_macro(recipe, controller, guard)

    assert macro.run() is TutorialState.TUTORIAL_DONE
    assert len(controller.calls) == 33
    assert backend.active_pointer_ids == ()
