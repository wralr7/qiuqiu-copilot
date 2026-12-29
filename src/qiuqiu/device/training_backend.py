"""Offline scrcpy touch-controller adapter for the M4A training-camp macro.

``ScrcpyTrainingBackend`` adapts the coordinate-level
``qiuqiu.skills.training_camp.TrainingInputBackend`` contract to an injected
``ScrcpyTouchController``-like object (``down``/``move``/``up``). It never
imports or starts ADB/scrcpy sessions, opens sockets, or touches a device; the
controller and the per-touch safety guard are injected by the caller.

Safety invariants:

* Only the fixed verified training mapping is accepted: 1920x1080 frame and
  screen, 0 quarter turns, identity mapping (checked against
  ``calibration.ViewportMapping``). Any other geometry fails closed.
* Every touch (down/move/up) runs the optional guard first; if the guard raises,
  the rejected touch is not sent, any already-active pointers are released via
  ``stop_all()``, and the original guard exception is re-raised.
* Active pointers are tracked here. Duplicate ``down`` and unknown
  ``move``/``up`` are rejected without sending anything.
* A controller exception during a touch triggers ``stop_all()`` cleanup for all
  known pointers and re-raises the original controller exception. Cleanup
  failures are attached to the original exception (note + ``cleanup_error``
  attribute) and exposed as ``last_cleanup_error``.
* ``stop_all()`` releases all known pointers in reverse press order, keeps
  attempting the remaining pointers if one release fails, raises
  ``TrainingBackendCleanupError`` listing failures, and is idempotent when no
  pointer is active or after a successful release.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from typing import Any, Protocol, runtime_checkable

from qiuqiu.device.calibration import ViewportMapping

__all__ = [
    "EXPECTED_TRAINING_HEIGHT",
    "EXPECTED_TRAINING_WIDTH",
    "ScrcpyTrainingBackend",
    "TouchController",
    "TrainingBackendCleanupError",
    "TrainingBackendError",
]

EXPECTED_TRAINING_WIDTH = 1920
EXPECTED_TRAINING_HEIGHT = 1080
EXPECTED_QUARTER_TURNS = 0
_MAX_POINTER_ID = (1 << 63) - 1


class TrainingBackendError(RuntimeError):
    """Raised when the training adapter geometry, pointer or call is invalid."""


class TrainingBackendCleanupError(TrainingBackendError):
    """One or more active pointers could not be released."""

    def __init__(self, failures: list[tuple[int, BaseException]]) -> None:
        self.failed_pointers = tuple(failures)
        self.failed_pointer_ids = tuple(pointer_id for pointer_id, _ in failures)
        ids = ", ".join(str(pointer_id) for pointer_id in self.failed_pointer_ids)
        super().__init__(f"failed to release active training pointers: {ids}")


@runtime_checkable
class TouchController(Protocol):
    """Minimal controller surface required by the training adapter."""

    def down(self, pointer_id: int, x: int, y: int) -> None: ...

    def move(self, pointer_id: int, x: int, y: int) -> None: ...

    def up(self, pointer_id: int) -> None: ...


class ScrcpyTrainingBackend:
    """Coordinate-level, fail-closed training backend over an injected controller."""

    def __init__(
        self,
        controller: TouchController,
        *,
        guard: Callable[[], None] | None = None,
        frame_width: int = EXPECTED_TRAINING_WIDTH,
        frame_height: int = EXPECTED_TRAINING_HEIGHT,
        screen_width: int = EXPECTED_TRAINING_WIDTH,
        screen_height: int = EXPECTED_TRAINING_HEIGHT,
        quarter_turns_clockwise: int = EXPECTED_QUARTER_TURNS,
    ) -> None:
        for method_name in ("down", "move", "up"):
            if not callable(getattr(controller, method_name, None)):
                raise TypeError(
                    f"controller must implement {method_name}(), got {type(controller).__name__}"
                )
        if guard is not None and not callable(guard):
            raise TypeError("guard must be callable or None")
        if (
            frame_width != EXPECTED_TRAINING_WIDTH
            or frame_height != EXPECTED_TRAINING_HEIGHT
            or screen_width != EXPECTED_TRAINING_WIDTH
            or screen_height != EXPECTED_TRAINING_HEIGHT
            or isinstance(quarter_turns_clockwise, bool)
            or quarter_turns_clockwise != EXPECTED_QUARTER_TURNS
        ):
            raise TrainingBackendError(
                "training backend requires 1920x1080 frame/screen and 0 quarter turns "
                "(verified QiuQiuCleanE0 training mapping)"
            )

        controller_width = getattr(controller, "screen_width", None)
        controller_height = getattr(controller, "screen_height", None)
        if controller_width is not None and controller_width != screen_width:
            raise TrainingBackendError(
                f"controller screen_width {controller_width} does not match {screen_width}"
            )
        if controller_height is not None and controller_height != screen_height:
            raise TrainingBackendError(
                f"controller screen_height {controller_height} does not match {screen_height}"
            )

        mapping = ViewportMapping(
            frame_width=frame_width,
            frame_height=frame_height,
            screen_width=screen_width,
            screen_height=screen_height,
            quarter_turns_clockwise=quarter_turns_clockwise,
        )
        try:
            identity_ok = (
                mapping.frame_to_screen(0, 0) == (0, 0)
                and mapping.frame_to_screen(960, 540) == (960, 540)
                and mapping.frame_to_screen(
                    EXPECTED_TRAINING_WIDTH - 1, EXPECTED_TRAINING_HEIGHT - 1
                )
                == (EXPECTED_TRAINING_WIDTH - 1, EXPECTED_TRAINING_HEIGHT - 1)
            )
        except Exception as exc:
            raise TrainingBackendError(f"invalid training viewport mapping: {exc}") from exc
        if not identity_ok:
            raise TrainingBackendError(
                "training backend requires an identity 1920x1080/0-rotation mapping"
            )

        self._controller = controller
        self._guard = guard
        self._mapping = mapping
        self._frame_width = EXPECTED_TRAINING_WIDTH
        self._frame_height = EXPECTED_TRAINING_HEIGHT
        self._screen_width = EXPECTED_TRAINING_WIDTH
        self._screen_height = EXPECTED_TRAINING_HEIGHT
        self._active: dict[int, tuple[int, int]] = {}
        self._last_cleanup_error: TrainingBackendCleanupError | None = None

    @property
    def viewport_mapping(self) -> ViewportMapping:
        return self._mapping

    @property
    def active_pointer_ids(self) -> tuple[int, ...]:
        return tuple(self._active)

    @property
    def active_positions(self) -> dict[int, tuple[int, int]]:
        return dict(self._active)

    @property
    def last_cleanup_error(self) -> TrainingBackendCleanupError | None:
        return self._last_cleanup_error

    def _validate_pointer_id(self, pointer_id: Any) -> int:
        if isinstance(pointer_id, bool) or not isinstance(pointer_id, int):
            raise TrainingBackendError("pointer_id must be a non-negative integer")
        if pointer_id < 0 or pointer_id > _MAX_POINTER_ID:
            raise TrainingBackendError(
                f"pointer_id must be within [0, {_MAX_POINTER_ID}]"
            )
        return pointer_id

    def _map_point(self, x: Any, y: Any) -> tuple[int, int]:
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, int)
            or not isinstance(y, int)
        ):
            raise TrainingBackendError("coordinates must be integers")
        if not (0 <= x < self._frame_width and 0 <= y < self._frame_height):
            raise TrainingBackendError(
                f"point ({x}, {y}) outside {self._frame_width}x{self._frame_height}"
            )
        try:
            mapped = self._mapping.frame_to_screen(x, y)
        except Exception as exc:
            raise TrainingBackendError(f"invalid training coordinate: {exc}") from exc
        mapped_x, mapped_y = int(mapped[0]), int(mapped[1])
        if not (
            0 <= mapped_x < self._screen_width and 0 <= mapped_y < self._screen_height
        ):
            raise TrainingBackendError(
                f"mapped point ({mapped_x}, {mapped_y}) outside screen"
            )
        return mapped_x, mapped_y

    def _attach_cleanup_failure(
        self,
        original: BaseException,
        cleanup_error: TrainingBackendCleanupError,
    ) -> None:
        self._last_cleanup_error = cleanup_error
        add_note = getattr(original, "add_note", None)
        if callable(add_note):
            add_note(f"training backend cleanup also failed: {cleanup_error}")
        with suppress(Exception):
            original.cleanup_error = cleanup_error  # type: ignore[attr-defined]

    def _cleanup_after_failure(self, original: BaseException) -> None:
        try:
            self.stop_all()
        except TrainingBackendCleanupError as cleanup_error:
            self._attach_cleanup_failure(original, cleanup_error)

    def _check_guard(self) -> None:
        if self._guard is None:
            return
        try:
            self._guard()
        except BaseException as exc:
            self._cleanup_after_failure(exc)
            raise

    def _call_controller(self, method_name: str, *args: Any) -> Any:
        try:
            return getattr(self._controller, method_name)(*args)
        except BaseException as exc:
            self._cleanup_after_failure(exc)
            raise

    def down(self, pointer_id: int, x: int, y: int) -> None:
        pid = self._validate_pointer_id(pointer_id)
        if pid in self._active:
            raise TrainingBackendError(f"pointer {pid} is already down")
        mapped_x, mapped_y = self._map_point(x, y)
        self._check_guard()
        self._call_controller("down", pid, mapped_x, mapped_y)
        self._active[pid] = (mapped_x, mapped_y)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        pid = self._validate_pointer_id(pointer_id)
        if pid not in self._active:
            raise TrainingBackendError(f"pointer {pid} is not down")
        mapped_x, mapped_y = self._map_point(x, y)
        self._check_guard()
        self._call_controller("move", pid, mapped_x, mapped_y)
        self._active[pid] = (mapped_x, mapped_y)

    def up(self, pointer_id: int) -> None:
        pid = self._validate_pointer_id(pointer_id)
        if pid not in self._active:
            raise TrainingBackendError(f"pointer {pid} is not down")
        self._check_guard()
        self._call_controller("up", pid)
        self._active.pop(pid, None)

    def stop_all(self) -> None:
        """Release all known pointers in reverse press order; idempotent."""
        if not self._active:
            self._last_cleanup_error = None
            return
        failures: list[tuple[int, BaseException]] = []
        for pointer_id in reversed(list(self._active)):
            try:
                self._controller.up(pointer_id)
            except BaseException as exc:  # noqa: BLE001 - try every known pointer
                failures.append((pointer_id, exc))
                continue
            self._active.pop(pointer_id, None)
        if failures:
            cleanup_error = TrainingBackendCleanupError(failures)
            self._last_cleanup_error = cleanup_error
            raise cleanup_error
        self._last_cleanup_error = None
