from __future__ import annotations

import importlib.util
import struct
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = REPO_ROOT / "tools" / "device_probe" / "ld9_internal_control.py"
BASE = 0x100000
SIZE = 0x10000


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ld9_internal_control_test", TOOL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load ld9_internal_control tool")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeMemory:
    def __init__(self, module: ModuleType) -> None:
        self.module = module
        self.data = bytearray(SIZE)
        self.base = BASE
        self.pid = 12345
        self.writable = True
        self.regions = [(BASE, SIZE, 0x04)]
        self.writes: list[tuple[int, bytes]] = []
        self.write_calls = 0
        self.read_failures_remaining = 0
        self.clear_joystick_after_reads: int | None = None
        self._joystick_reads_after_write = 0
        self.fail_write_numbers: set[int] = set()
        self.zero_fail_after_pulse = False
        self.pulse_seen = False
        self.anchor_addr = BASE + 0x1000
        self.self_base = BASE + 0x2000
        self.self_feature_hit = self.self_base + 8
        self.view_base = BASE + 0x3000
        self.view_hit = self.view_base + 8
        self.view_invalid_base = BASE + 0x3100
        self.write_responder = False
        self._put_state()

    def _put_state(self) -> None:
        self._write_raw(self.anchor_addr, self.module.ANCHOR_PATTERN)
        self._write_raw(self.self_base, struct.pack("<fff", -50.0, -50.0, 750.0))
        self._write_raw(self.self_feature_hit, self.module.SELF_FEATURE)
        self._write_raw(self.view_base, struct.pack("<f", 17.664848))
        self._write_raw(self.view_hit, self.module.VIEW_FEATURE)
        # Second candidate is invalid (negative) and must be skipped.
        self._write_raw(self.view_invalid_base, struct.pack("<f", -1.0))
        self._write_raw(self.view_invalid_base + 8, self.module.VIEW_FEATURE)
        self._write_raw(self.anchor_addr + self.module.JOYSTICK_OFFSET, struct.pack("<ff", 0.0, 0.0))

    def _write_raw(self, address: int, data: bytes) -> None:
        start = address - self.base
        self.data[start : start + len(data)] = data

    def iter_writable_regions(self) -> list[tuple[int, int, int]]:
        return self.regions

    def read(self, address: int, size: int) -> bytes:
        if self.read_failures_remaining > 0:
            self.read_failures_remaining -= 1
            raise self.module.MemoryAccessError("injected transient read failure")
        if (
            address == self.anchor_addr + self.module.JOYSTICK_OFFSET
            and size == 8
            and self.clear_joystick_after_reads is not None
            and self.pulse_seen
        ):
            self._joystick_reads_after_write += 1
            if self._joystick_reads_after_write >= self.clear_joystick_after_reads:
                self._write_raw(address, struct.pack("<ff", 0.0, 0.0))
                self.clear_joystick_after_reads = None
        start = address - self.base
        if start < 0 or start + size > len(self.data):
            raise self.module.MemoryAccessError("fake read out of bounds")
        return bytes(self.data[start : start + size])

    def write(self, address: int, data: bytes) -> None:
        self.write_calls += 1
        if self.write_calls in self.fail_write_numbers:
            raise self.module.MemoryAccessError("injected write failure")
        if self.zero_fail_after_pulse and data == struct.pack("<ff", 0.0, 0.0) and self.pulse_seen:
            raise self.module.MemoryAccessError("injected zero failure")
        self.writes.append((address, bytes(data)))
        self._write_raw(address, data)
        if address == self.anchor_addr + self.module.JOYSTICK_OFFSET:
            x, y = struct.unpack("<ff", data)
            if x != 0.0 or y != 0.0:
                self.pulse_seen = True
                self._joystick_reads_after_write = 0
                if self.write_responder:
                    sx, sy, radius = struct.unpack(
                        "<fff", self.read(self.self_base, 12)
                    )
                    self._write_raw(
                        self.self_base,
                        struct.pack("<fff", sx + x * 10.0, sy + y * 10.0, radius),
                    )


def _control(module: ModuleType, memory: FakeMemory) -> object:
    return module.Ld9InternalControl(memory)


def test_locate_and_read_state_uses_unique_patterns() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    control = _control(module, memory)
    state = control.read_state(rescan=True)
    assert state.anchor_addr == memory.anchor_addr
    assert state.self_base_addr == memory.self_base
    assert state.view_addr == memory.view_base
    assert state.joystick_x == 0.0 and state.joystick_y == 0.0
    assert state.self_x == -50.0 and state.self_y == -50.0
    assert state.radius == 750.0
    assert state.view_range == pytest.approx(17.664848, rel=1e-5)
    assert state.view_candidate_count == 2
    payload = state.as_dict()
    assert payload["anchor_addr"] == f"0x{memory.anchor_addr:x}"


@pytest.mark.parametrize("duplicate", ["anchor", "self"])
def test_duplicate_required_pattern_fails_closed(duplicate: str) -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    if duplicate == "anchor":
        memory._write_raw(memory.anchor_addr + 0x500, module.ANCHOR_PATTERN)
    else:
        memory._write_raw(memory.self_feature_hit + 0x500, module.SELF_FEATURE)
    control = _control(module, memory)
    with pytest.raises(module.StateValidationError):
        control.read_state(rescan=True)
    assert memory.writes == []


def test_missing_valid_view_candidate_fails_closed() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory._write_raw(memory.view_base, struct.pack("<f", -2.0))
    control = _control(module, memory)
    with pytest.raises(module.StateValidationError):
        control.read_state(rescan=True)


def test_non_finite_self_coordinate_fails_closed() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory._write_raw(memory.self_base, struct.pack("<fff", float("nan"), 0.0, 750.0))
    control = _control(module, memory)
    with pytest.raises(module.StateValidationError):
        control.read_state(rescan=True)


def test_scan_retries_transient_read_failure() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.read_failures_remaining = 2
    control = _control(module, memory)
    state = control.read_state(rescan=True)
    assert state.anchor_addr == memory.anchor_addr
    assert memory.read_failures_remaining == 0


def test_persistent_scan_read_failure_fails_closed() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.read_failures_remaining = 10
    control = _control(module, memory)
    with pytest.raises(module.MemoryAccessError):
        control.read_state(rescan=True)
    assert memory.writes == []


@pytest.mark.parametrize(
    "x,y,duration",
    [
        (1.01, 0.0, 100.0),
        (0.0, -1.2, 100.0),
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 500.1),
        (float("nan"), 0.0, 100.0),
        (0.0, float("inf"), 100.0),
    ],
)
def test_invalid_pulse_arguments_are_rejected_without_write(
    x: float, y: float, duration: float
) -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.ControlValidationError):
        control.pulse_joystick(x, y, duration)
    assert memory.writes == []


def test_pulse_writes_only_joystick_pair_and_always_zeroes(tmp_path: Path) -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.write_responder = True
    control = _control(module, memory)
    control.read_state(rescan=True)
    before = bytes(memory.data)
    log_path = tmp_path / "writes.jsonl"
    report = control.pulse_joystick(
        0.5, 0.0, 70.0, sample_ms=20.0, log_path=log_path
    )
    assert report["status"] == "ok"
    assert report["zero_verified"] is True
    assert report["after"]["joystick_x"] == 0.0
    assert report["after"]["joystick_y"] == 0.0
    assert report["peak_abs_dx"] > 0.0
    assert all(
        "joystick_x" in item and "joystick_y" in item for item in report["samples"]
    )
    assert any(
        item["joystick_x"] == 0.5 and item["joystick_y"] == 0.0
        for item in report["samples"]
    )
    assert report["after"]["radius"] == 750.0
    assert report["write_count"] >= 2
    expected_addr = memory.anchor_addr + module.JOYSTICK_OFFSET
    assert memory.writes
    assert all(address == expected_addr for address, _ in memory.writes)
    assert memory.data[memory.anchor_addr - BASE + 0x3C : memory.anchor_addr - BASE + 0x44] == struct.pack("<ff", 0.0, 0.0)
    # Only the joystick pair and responder-updated self coordinate may differ.
    changed = [i for i, (a, b) in enumerate(zip(before, memory.data)) if a != b]
    allowed_ranges = {
        (memory.anchor_addr - BASE + 0x3C, memory.anchor_addr - BASE + 0x44),
        (memory.self_base - BASE, memory.self_base - BASE + 12),
    }
    assert all(any(start <= i < end for start, end in allowed_ranges) for i in changed)
    text = log_path.read_text(encoding="utf-8")
    assert '"kind": "write"' in text and '"kind": "zero"' in text


def test_write_exception_still_zeroes_joystick() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.fail_write_numbers = {2}
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.MemoryAccessError):
        control.pulse_joystick(0.5, 0.0, 60.0, sample_ms=20.0)
    raw = memory.read(memory.anchor_addr + module.JOYSTICK_OFFSET, 8)
    assert struct.unpack("<ff", raw) == (0.0, 0.0)
    assert memory.writes[-1][1] == struct.pack("<ff", 0.0, 0.0)


def test_zero_failure_is_reported() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.zero_fail_after_pulse = True
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.ControlWriteError):
        control.pulse_joystick(0.5, 0.0, 50.0, sample_ms=20.0)


def test_read_only_backend_refuses_pulse() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.writable = False
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.ControlValidationError):
        control.pulse_joystick(0.5, 0.0, 50.0)
    assert memory.writes == []


def test_probe_detects_overwrite_and_zeroes() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.clear_joystick_after_reads = 2
    control = _control(module, memory)
    control.read_state(rescan=True)
    report = control.probe_joystick_overwrite(
        0.5, 0.0, observe_ms=60.0, sample_ms=10.0
    )
    assert report["status"] == "ok"
    assert report["write_count"] == 1
    assert report["overwritten"] is True
    assert report["first_change_ms"] is not None
    assert report["first_change_ms"] >= 0.0
    assert report["zero_verified"] is True
    assert report["after"]["joystick_x"] == 0.0
    expected_addr = memory.anchor_addr + module.JOYSTICK_OFFSET
    assert all(address == expected_addr for address, _ in memory.writes)
    assert memory.writes[-1][1] == struct.pack("<ff", 0.0, 0.0)


def test_probe_reports_no_overwrite_and_zeroes() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    control = _control(module, memory)
    control.read_state(rescan=True)
    report = control.probe_joystick_overwrite(
        0.5, 0.0, observe_ms=50.0, sample_ms=10.0
    )
    assert report["status"] == "ok"
    assert report["overwritten"] is False
    assert report["first_change_ms"] is None
    assert report["immediate_readback"] == [0.5, 0.0]
    assert report["zero_verified"] is True
    assert all("joystick_x" in sample for sample in report["samples"])
    expected_addr = memory.anchor_addr + module.JOYSTICK_OFFSET
    assert all(address == expected_addr for address, _ in memory.writes)


def test_probe_rejects_invalid_observe_and_read_only() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.ControlValidationError):
        control.probe_joystick_overwrite(0.5, 0.0, observe_ms=20.0)
    memory.writable = False
    with pytest.raises(module.ControlValidationError):
        control.probe_joystick_overwrite(0.5, 0.0, observe_ms=50.0)
    assert memory.writes == []


def test_candidate_pulse_restricts_offsets_amplitude_and_restores() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.ControlValidationError):
        control.pulse_candidate(0x40, 0.5, 0.0, 50.0)
    with pytest.raises(module.ControlValidationError):
        control.pulse_candidate(0x3C, 0.61, 0.0, 50.0)
    assert memory.writes == []
    report = control.pulse_candidate(0x3C, 0.5, 0.0, 70.0, sample_ms=20.0)
    assert report["status"] == "ok"
    assert report["candidate_offset"] == "0x3c"
    assert report["original_value"] == [0.0, 0.0]
    assert report["restore_verified"] is True
    assert report["restore_readback"] == [0.0, 0.0]
    assert all("candidate_x" in item for item in report["samples"])
    expected_addr = memory.anchor_addr + 0x3C
    assert memory.writes
    assert all(address == expected_addr for address, _ in memory.writes)
    assert memory.writes[-1][1] == struct.pack("<ff", 0.0, 0.0)


def test_candidate_pulse_rejects_nonzero_original() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory._write_raw(memory.anchor_addr + 0x50, struct.pack("<ff", 0.2, 0.0))
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.ControlWriteError):
        control.pulse_candidate(0x50, 0.5, 0.0, 50.0)
    assert memory.writes == []


def test_candidate_pulse_restores_after_write_exception() -> None:
    module = _load_tool()
    memory = FakeMemory(module)
    memory.fail_write_numbers = {2}
    control = _control(module, memory)
    control.read_state(rescan=True)
    with pytest.raises(module.MemoryAccessError):
        control.pulse_candidate(0x3C, 0.5, 0.0, 70.0, sample_ms=20.0)
    raw = memory.read(memory.anchor_addr + 0x3C, 8)
    assert struct.unpack("<ff", raw) == (0.0, 0.0)
    assert memory.writes[-1][1] == struct.pack("<ff", 0.0, 0.0)


def test_primary_joystick_pair_is_the_m7c_verified_pair() -> None:
    """M7C proved +0x3C/+0x40 is the live joystick pair; +0x38 is not."""
    module = _load_tool()
    assert module.JOYSTICK_OFFSET == 0x3C
    assert module.JOYSTICK_Y_OFFSET == 0x40
