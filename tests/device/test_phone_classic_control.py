from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = REPO_ROOT / "tools" / "device_probe" / "phone_classic_control.py"


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("phone_classic_control_test", TOOL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load phone_classic_control tool")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTouchController:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.active_pointer_ids = (0, 2)
        self.send_latency_ms = [1.0, 2.0]
        self.closed = False

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("down", pointer_id, x, y))

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("move", pointer_id, x, y))

    def up(self, pointer_id: int) -> None:
        self.calls.append(("up", pointer_id))

    def release_all(self) -> list[int]:
        self.calls.append(("release_all",))
        return [0, 2]

    def close(self) -> None:
        self.calls.append(("close",))
        self.closed = True


def test_phone_video_touch_mapping_uses_video_geometry() -> None:
    module = _load_tool()
    fake = FakeTouchController()
    mapper = module.PhoneVideoTouchController(
        fake,
        video_width=2712,
        video_height=1224,
        screen_width=2712,
        screen_height=1220,
    )

    assert mapper.map_xy(0, 0) == (0, 0)
    assert mapper.map_xy(1356, 878) == (1356, 881)
    assert mapper.map_xy(2711, 1219) == (2711, 1223)
    assert mapper.active_pointer_ids == (0, 2)
    assert mapper.send_latency_ms == [1.0, 2.0]

    mapper.down(0, 900, 700)
    mapper.move(0, 1100, 700)
    mapper.up(0)
    assert mapper.release_all() == [0, 2]
    mapper.close()

    assert fake.calls == [
        ("down", 0, 900, 702),
        ("move", 0, 1100, 702),
        ("up", 0),
        ("release_all",),
        ("close",),
    ]
    assert fake.closed is True


def test_phone_video_touch_mapping_rejects_effective_out_of_bounds() -> None:
    module = _load_tool()
    mapper = module.PhoneVideoTouchController(
        FakeTouchController(),
        video_width=2712,
        video_height=1224,
        screen_width=2712,
        screen_height=1220,
    )

    for point in [(-1, 0), (2712, 0), (0, -1), (0, 1220)]:
        with pytest.raises(ValueError):
            mapper.map_xy(*point)


def test_phone_video_touch_mapping_rejects_wrong_geometry() -> None:
    module = _load_tool()
    with pytest.raises(RuntimeError):
        module.PhoneVideoTouchController(
            FakeTouchController(),
            video_width=2712,
            video_height=1220,
        )
    with pytest.raises(RuntimeError):
        module.PhoneVideoTouchController(
            FakeTouchController(),
            video_width=2712,
            video_height=1224,
            screen_width=2712,
            screen_height=1224,
        )
