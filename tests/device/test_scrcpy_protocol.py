from __future__ import annotations

import struct

import pytest

from qiuqiu.device import CleanupError, ScrcpyProtocolError, TouchAction
from qiuqiu.device.scrcpy_protocol import (
    CONTROL_TYPE_INJECT_TOUCH_EVENT,
    ScrcpyTouchController,
    encode_touch_event,
)


class RecordingSocket:
    def __init__(self):
        self.sent: list[bytes] = []
        self.fail_after: int | None = None

    def sendall(self, data: bytes) -> None:
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise BrokenPipeError("simulated control channel failure")
        self.sent.append(data)


def decode_touch(payload: bytes) -> dict:
    assert len(payload) == 32
    (
        message_type,
        action,
        pointer_id,
        x,
        y,
        width,
        height,
        pressure,
        action_button,
        buttons,
    ) = struct.unpack(">BBqiiHHHii", payload)
    assert message_type == CONTROL_TYPE_INJECT_TOUCH_EVENT
    return {
        "action": action,
        "pointer_id": pointer_id,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "pressure": pressure,
        "action_button": action_button,
        "buttons": buttons,
    }


def test_touch_wire_layout_matches_scrcpy_3_3_4():
    payload = encode_touch_event(TouchAction.DOWN, 7, 123, 456, 1220, 2712)
    assert payload[:2] == bytes([2, 0])
    assert len(payload) == 32
    assert decode_touch(payload) == {
        "action": 0,
        "pointer_id": 7,
        "x": 123,
        "y": 456,
        "width": 1220,
        "height": 2712,
        "pressure": 0xFFFF,
        "action_button": 0,
        "buttons": 0,
    }


@pytest.mark.parametrize(
    "kwargs",
    [
        {"x": -1, "y": 10},
        {"x": 1220, "y": 10},
        {"x": 10, "y": 2712},
        {"pressure": 1.1},
        {"pressure": -0.1},
        {"screen_width": 0},
        {"screen_height": 70000},
        {"pointer_id": -1},
    ],
)
def test_touch_message_rejects_out_of_bounds_or_bad_values(kwargs):
    values = {
        "action": TouchAction.MOVE,
        "pointer_id": 1,
        "x": 10,
        "y": 20,
        "screen_width": 1220,
        "screen_height": 2712,
    }
    values.update(kwargs)
    action = values.pop("action")
    with pytest.raises(ScrcpyProtocolError):
        encode_touch_event(action, **values)


def test_multi_touch_down_move_up_and_release_all():
    sock = RecordingSocket()
    controller = ScrcpyTouchController(sock, 1220, 2712)
    controller.down(11, 300, 1900)
    controller.down(22, 800, 950)
    controller.move(11, 380, 840)
    controller.up(22)
    assert controller.active_pointer_ids == (11,)
    assert controller.release_all() == [11]
    assert controller.active_pointer_ids == ()

    events = [decode_touch(payload) for payload in sock.sent]
    assert [(e["pointer_id"], e["action"]) for e in events] == [
        (11, 0),
        (22, 0),
        (11, 2),
        (22, 1),
        (11, 1),
    ]
    assert events[-1]["x"] == 380
    assert events[-1]["y"] == 840
    assert events[-1]["pressure"] == 0


def test_context_manager_releases_all_pointers_after_exception():
    sock = RecordingSocket()
    controller = ScrcpyTouchController(sock, 1220, 2712)
    with pytest.raises(RuntimeError, match="boom"):
        with controller:
            controller.down(11, 300, 1900)
            controller.down(22, 800, 950)
            raise RuntimeError("boom")
    events = [decode_touch(payload) for payload in sock.sent]
    assert [(e["pointer_id"], e["action"]) for e in events[-2:]] == [
        (22, 1),
        (11, 1),
    ]
    assert controller.active_pointer_ids == ()


def test_send_failure_keeps_pointer_active_and_cleanup_is_loud():
    sock = RecordingSocket()
    sock.fail_after = 1
    controller = ScrcpyTouchController(sock, 1220, 2712)
    controller.down(11, 300, 1900)
    with pytest.raises(ScrcpyProtocolError):
        controller.down(22, 800, 950)
    assert controller.active_pointer_ids == (11,)
    with pytest.raises(CleanupError, match="11"):
        controller.release_all()
    assert controller.active_pointer_ids == (11,)


def test_pointer_limit_and_state_validation():
    controller = ScrcpyTouchController(RecordingSocket(), 1220, 2712)
    for pointer_id in range(1, 11):
        controller.down(pointer_id, pointer_id, pointer_id)
    with pytest.raises(ScrcpyProtocolError, match="at most 10"):
        controller.down(11, 10, 10)
    controller.release_all()
    with pytest.raises(ScrcpyProtocolError, match="not down"):
        controller.move(99, 1, 1)
    with pytest.raises(ScrcpyProtocolError, match="not down"):
        controller.up(99)
    controller.close()
    with pytest.raises(ScrcpyProtocolError, match="closed"):
        controller.down(1, 1, 1)
