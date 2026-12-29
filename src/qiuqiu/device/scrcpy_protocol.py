"""scrcpy 3.3.x touch-control wire protocol and fail-closed pointer tracker."""

from __future__ import annotations

import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import Protocol

from .contracts import (
    CleanupError,
    ScrcpyProtocolError,
    TouchAction,
)

CONTROL_TYPE_INJECT_TOUCH_EVENT = 2
MAX_SCRCPY_POINTERS = 10
_TOUCH_STRUCT = struct.Struct(">BBqiiHHHii")


class SendSocket(Protocol):
    def sendall(self, data: bytes) -> None: ...


def pressure_to_u16(pressure: float) -> int:
    if not 0.0 <= pressure <= 1.0:
        raise ScrcpyProtocolError("pressure must be within [0, 1]")
    if pressure >= 1.0:
        return 0xFFFF
    return int(round(pressure * 0xFFFF))


def encode_touch_event(
    action: TouchAction | int,
    pointer_id: int,
    x: int,
    y: int,
    screen_width: int,
    screen_height: int,
    *,
    pressure: float = 1.0,
    action_button: int = 0,
    buttons: int = 0,
) -> bytes:
    """Encode ControlMessage.TYPE_INJECT_TOUCH_EVENT for scrcpy 3.3.4."""

    try:
        action_value = int(action)
    except (TypeError, ValueError) as exc:
        raise ScrcpyProtocolError(f"invalid touch action: {action!r}") from exc
    if action_value not in {
        int(TouchAction.DOWN),
        int(TouchAction.UP),
        int(TouchAction.MOVE),
        int(TouchAction.CANCEL),
    }:
        raise ScrcpyProtocolError(f"unsupported touch action: {action_value}")
    if not isinstance(pointer_id, int) or pointer_id < 0 or pointer_id >= 1 << 63:
        raise ScrcpyProtocolError("pointer_id must be a non-negative signed 64-bit int")
    if not 1 <= screen_width <= 0xFFFF or not 1 <= screen_height <= 0xFFFF:
        raise ScrcpyProtocolError("screen dimensions must fit in unsigned 16-bit")
    if not 0 <= x < screen_width or not 0 <= y < screen_height:
        raise ScrcpyProtocolError(
            f"point ({x}, {y}) is outside {screen_width}x{screen_height}"
        )
    if not -(1 << 31) <= action_button < (1 << 31):
        raise ScrcpyProtocolError("action_button out of int32 range")
    if not -(1 << 31) <= buttons < (1 << 31):
        raise ScrcpyProtocolError("buttons out of int32 range")
    return _TOUCH_STRUCT.pack(
        CONTROL_TYPE_INJECT_TOUCH_EVENT,
        action_value,
        pointer_id,
        int(x),
        int(y),
        int(screen_width),
        int(screen_height),
        pressure_to_u16(pressure),
        int(action_button),
        int(buttons),
    )


class ScrcpyTouchController:
    """Track active pointers and always attempt UP for every held pointer.

    scrcpy-server converts a secondary pointer's ACTION_DOWN/ACTION_UP into
    ACTION_POINTER_DOWN/ACTION_POINTER_UP automatically. The client only has to
    use stable pointer ids and send matching UP actions.
    """

    def __init__(
        self,
        sock: SendSocket,
        screen_width: int,
        screen_height: int,
        *,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._sock = sock
        self.screen_width = int(screen_width)
        self.screen_height = int(screen_height)
        self._clock = clock
        self._active: dict[int, tuple[int, int]] = {}
        self._lock = threading.RLock()
        self._closed = False
        self.send_latency_ms: list[float] = []

    @property
    def active_pointer_ids(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(self._active)

    def _send_action(
        self,
        action: TouchAction,
        pointer_id: int,
        x: int,
        y: int,
        *,
        pressure: float,
    ) -> None:
        payload = encode_touch_event(
            action,
            pointer_id,
            x,
            y,
            self.screen_width,
            self.screen_height,
            pressure=pressure,
        )
        started = self._clock()
        try:
            self._sock.sendall(payload)
        except (OSError, TimeoutError) as exc:
            raise ScrcpyProtocolError(
                f"control send failed for pointer {pointer_id} ({action.name})"
            ) from exc
        self.send_latency_ms.append((self._clock() - started) * 1000.0)

    def down(self, pointer_id: int, x: int, y: int) -> None:
        with self._lock:
            if self._closed:
                raise ScrcpyProtocolError("controller is closed")
            if pointer_id in self._active:
                raise ScrcpyProtocolError(f"pointer {pointer_id} is already down")
            if len(self._active) >= MAX_SCRCPY_POINTERS:
                raise ScrcpyProtocolError(
                    f"scrcpy supports at most {MAX_SCRCPY_POINTERS} pointers"
                )
            self._send_action(TouchAction.DOWN, pointer_id, x, y, pressure=1.0)
            self._active[pointer_id] = (x, y)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        with self._lock:
            if self._closed:
                raise ScrcpyProtocolError("controller is closed")
            if pointer_id not in self._active:
                raise ScrcpyProtocolError(f"pointer {pointer_id} is not down")
            self._send_action(TouchAction.MOVE, pointer_id, x, y, pressure=1.0)
            self._active[pointer_id] = (x, y)

    def up(self, pointer_id: int) -> None:
        with self._lock:
            if self._closed:
                raise ScrcpyProtocolError("controller is closed")
            if pointer_id not in self._active:
                raise ScrcpyProtocolError(f"pointer {pointer_id} is not down")
            x, y = self._active[pointer_id]
            self._send_action(TouchAction.UP, pointer_id, x, y, pressure=0.0)
            del self._active[pointer_id]

    def release_all(self) -> list[int]:
        """Release every active pointer in reverse press order.

        All releases are attempted even if one send fails. Failures leave the
        offending ids active and are reported together as CleanupError.
        """

        released: list[int] = []
        failed: list[int] = []
        with self._lock:
            for pointer_id in reversed(list(self._active)):
                x, y = self._active[pointer_id]
                try:
                    self._send_action(
                        TouchAction.UP,
                        pointer_id,
                        x,
                        y,
                        pressure=0.0,
                    )
                except ScrcpyProtocolError:
                    failed.append(pointer_id)
                    continue
                del self._active[pointer_id]
                released.append(pointer_id)
            if failed:
                raise CleanupError(
                    "failed to release active pointers: "
                    + ", ".join(str(pid) for pid in failed)
                )
        return released

    def close(self) -> None:
        """Release all pointers and prevent further sends."""

        with self._lock:
            if self._closed:
                return
            try:
                self.release_all()
            finally:
                self._closed = True

    def __enter__(self) -> ScrcpyTouchController:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.release_all()
        except CleanupError as cleanup_exc:
            if exc is None:
                raise
            if hasattr(exc, "add_note"):
                exc.add_note(f"cleanup also failed: {cleanup_exc}")
        finally:
            self._closed = True
