from __future__ import annotations

import importlib.util
import struct
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = REPO_ROOT / "tools" / "device_probe" / "ld9_joystick_calibrate.py"


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ld9_joystick_calibrate_test", TOOL_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load ld9_joystick_calibrate tool")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _put_word(buffer: bytearray, index: int, value: float) -> None:
    buffer[index * 4 : index * 4 + 4] = struct.pack("<f", value)


def _synthetic_capture(module: ModuleType) -> dict:
    anchor_lo = module.ANCHOR_WINDOW_LO
    anchor_size = module.ANCHOR_WINDOW_HI - module.ANCHOR_WINDOW_LO
    self_size = module.SELF_WINDOW_HI - module.SELF_WINDOW_LO
    # anchor+0x60 changes during hold and returns to 0 after release.
    transient_index = (0x60 - anchor_lo) // 4
    # anchor+0x64 changes during hold and stays changed after release.
    persistent_index = (0x64 - anchor_lo) // 4
    self_radius_index = (0x8 - module.SELF_WINDOW_LO) // 4
    samples = []
    for t_ms in range(0, 201, 10):
        anchor = bytearray(anchor_size)
        self_buffer = bytearray(self_size)
        _put_word(self_buffer, self_radius_index, 750.0)
        if 80 <= t_ms < 150:
            _put_word(anchor, transient_index, 0.5)
            _put_word(anchor, persistent_index, 2.0)
        elif t_ms >= 150:
            _put_word(anchor, persistent_index, 2.0)
        samples.append(
            {
                "t_ms": float(t_ms),
                "anchor_hex": anchor.hex(),
                "self_hex": self_buffer.hex(),
            }
        )
    return {
        "anchor_addr": 0x100000,
        "self_base_addr": 0x200000,
        "samples": samples,
        "timeline": {
            "down_ms": 50.0,
            "move_ms": 80.0,
            "up_ms": 150.0,
            "end_ms": 200.0,
        },
    }


def test_phase_boundaries() -> None:
    module = _load_tool()
    timeline = {"down_ms": 50.0, "move_ms": 80.0, "up_ms": 150.0, "end_ms": 200.0}
    assert module.phase_for_time(49.9, timeline) == "baseline"
    assert module.phase_for_time(50.0, timeline) == "down"
    assert module.phase_for_time(80.0, timeline) == "hold"
    assert module.phase_for_time(150.0, timeline) == "post"


def test_analysis_detects_transient_and_persistent_words() -> None:
    module = _load_tool()
    capture = _synthetic_capture(module)
    analysis = module.analyze_samples(capture)
    anchor_window = analysis["windows"]["anchor"]
    by_offset = {item["offset"]: item for item in anchor_window["top_changed"]}
    assert 0x60 in by_offset
    transient = by_offset[0x60]
    assert transient["changed_in_hold"] is True
    assert transient["returned_after_release"] is True
    assert transient["transient"] is True
    assert abs(transient["hold"]["float"] - 0.5) < 1e-6
    assert transient["baseline"]["float"] == 0.0
    assert transient["post"]["float"] == 0.0
    assert 0x64 in by_offset
    persistent = by_offset[0x64]
    assert persistent["changed_in_hold"] is True
    assert persistent["returned_after_release"] is False
    assert persistent["transient"] is False
    assert anchor_window["transient_count"] >= 1
    assert analysis["known"]["anchor+0x38"]["hold"]["float"] == 0.0
    assert analysis["known"]["anchor+0x3C"]["hold"]["float"] == 0.0
    assert analysis["known"]["self_radius"]["hold"]["float"] == 750.0


def test_analysis_keeps_known_fields_even_when_unchanged() -> None:
    module = _load_tool()
    capture = _synthetic_capture(module)
    analysis = module.analyze_samples(capture)
    known = analysis["known"]
    assert set(known) == {
        "anchor+0x38",
        "anchor+0x3C",
        "self_x",
        "self_y",
        "self_radius",
    }
    assert known["anchor+0x38"]["offset"] == 0x38
    assert known["anchor+0x3C"]["offset"] == 0x3C
    assert known["self_radius"]["offset"] == 0x8
