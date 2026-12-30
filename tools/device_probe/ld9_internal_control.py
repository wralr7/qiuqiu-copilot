"""M7A/M7C LDPlayer 9 host-memory joystick control (training-camp only).

Only two float32 fields at anchor+0x3C/+0x40 may be written (M7C verified:
+0x3C = X, +0x40 = Y; anchor+0x38 is not the live joystick). The tool rescans
writable committed memory for unique anchor/self patterns on every process
attachment, fails closed on ambiguity or invalid values, and always writes
(0, 0) back with read-back verification in a finally block.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import struct
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

ANCHOR_PATTERN = bytes.fromhex("D8 00 00 00 63 04 00 00")
SELF_FEATURE = bytes.fromhex("00 80 3B 44 00 00 80 3F 00 00 80 3F 00 00 00 00")
VIEW_FEATURE = bytes.fromhex("00 00 48 44 FF FF FF FF")
JOYSTICK_OFFSET = 0x3C
JOYSTICK_Y_OFFSET = JOYSTICK_OFFSET + 4
# M7C observed copies of the same vector at +0x50/+0x54 and +0x5C/+0x60.
CANDIDATE_JOYSTICK_OFFSETS = (0x3C, 0x50, 0x5C)
SELF_BASE_FROM_HIT = -8
PATTERNS = {
    "anchor": ANCHOR_PATTERN,
    "self_feature": SELF_FEATURE,
    "view_feature": VIEW_FEATURE,
}
SCAN_CHUNK_BYTES = 4 * 1024 * 1024
MEM_COMMIT = 0x1000
PAGE_GUARD = 0x100
PAGE_NOACCESS = 0x01
PAGE_NOCACHE = 0x200
PAGE_WRITECOMBINE = 0x400
WRITABLE_PROTECTIONS = {0x04, 0x08, 0x40, 0x80}


class MemoryAccessError(RuntimeError):
    pass


class ProcessFindError(RuntimeError):
    pass


class StateValidationError(RuntimeError):
    pass


class ControlValidationError(ValueError):
    pass


class ControlWriteError(RuntimeError):
    pass


class MemoryBackend(Protocol):
    writable: bool

    def iter_writable_regions(self) -> list[tuple[int, int, int]]: ...

    def read(self, address: int, size: int) -> bytes: ...

    def write(self, address: int, data: bytes) -> None: ...


@dataclass(frozen=True)
class Ld9State:
    anchor_addr: int
    self_base_addr: int
    view_addr: int | None
    joystick_x: float
    joystick_y: float
    self_x: float
    self_y: float
    radius: float
    view_range: float | None
    view_candidate_count: int

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        for key in ("anchor_addr", "self_base_addr", "view_addr"):
            value = payload.get(key)
            payload[key] = f"0x{value:x}" if isinstance(value, int) else None
        return payload


class _MEMORY_BASIC_INFORMATION64:
    """Filled by WindowsProcessMemory after lazy ctypes import."""


def _as_float32_pair(data: bytes) -> tuple[float, float]:
    if len(data) != 8:
        raise StateValidationError("joystick read must be 8 bytes")
    x, y = struct.unpack("<ff", data)
    if not (math.isfinite(x) and math.isfinite(y)):
        raise StateValidationError("joystick value is not finite")
    return float(x), float(y)


def _as_self_triplet(data: bytes) -> tuple[float, float, float]:
    if len(data) != 12:
        raise StateValidationError("self read must be 12 bytes")
    x, y, radius = struct.unpack("<fff", data)
    if not all(math.isfinite(value) for value in (x, y, radius)):
        raise StateValidationError("self coordinates are not finite")
    if radius <= 0.0 or radius > 1_000_000.0 or abs(x) > 1_000_000 or abs(y) > 1_000_000:
        raise StateValidationError("self coordinates/radius outside sane bounds")
    return float(x), float(y), float(radius)


def _validate_pulse_args(x: float, y: float, duration_ms: float) -> tuple[float, float, float]:
    try:
        fx, fy, fd = float(x), float(y), float(duration_ms)
    except (TypeError, ValueError) as exc:
        raise ControlValidationError("x, y and duration_ms must be numeric") from exc
    if not all(math.isfinite(value) for value in (fx, fy, fd)):
        raise ControlValidationError("x, y and duration_ms must be finite")
    if abs(fx) > 1.0 or abs(fy) > 1.0:
        raise ControlValidationError("joystick vector must satisfy |x|,|y| <= 1.0")
    if fd <= 0.0 or fd > 500.0:
        raise ControlValidationError("duration_ms must be in (0, 500]")
    return fx, fy, fd


def scan_patterns(
    memory: MemoryBackend,
    patterns: dict[str, bytes] = PATTERNS,
) -> dict[str, list[int]]:
    """Scan writable committed regions once for all byte patterns."""
    hits: dict[str, set[int]] = {name: set() for name in patterns}
    max_len = max(len(value) for value in patterns.values())
    for base, size, _protect in memory.iter_writable_regions():
        if size <= 0:
            continue
        carry = b""
        offset = 0
        while offset < size:
            chunk_size = min(SCAN_CHUNK_BYTES, size - offset)
            chunk_addr = base + offset
            data: bytes | None = None
            last_error: MemoryAccessError | None = None
            for attempt in range(3):
                try:
                    candidate = memory.read(chunk_addr, chunk_size)
                    if len(candidate) != chunk_size:
                        raise MemoryAccessError("short read while scanning memory")
                    data = candidate
                    break
                except MemoryAccessError as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(0.02)
            if data is None:
                raise MemoryAccessError(
                    f"scan read failed at 0x{chunk_addr:x} after retries: {last_error}"
                ) from last_error
            buffer = carry + data
            buffer_base = base + offset - len(carry)
            for name, pattern in patterns.items():
                search_from = 0
                while True:
                    found = buffer.find(pattern, search_from)
                    if found < 0:
                        break
                    address = buffer_base + found
                    if base <= address and address + len(pattern) <= base + offset + chunk_size:
                        hits[name].add(address)
                    search_from = found + 1
            keep = max_len - 1
            carry = buffer[-keep:] if keep > 0 else b""
            offset += chunk_size
    return {name: sorted(addresses) for name, addresses in hits.items()}


class Ld9InternalControl:
    """Validated state reader and bounded joystick-two-float pulse writer."""

    def __init__(self, memory: MemoryBackend) -> None:
        self.memory = memory
        self._located = False
        self._anchor_addr: int | None = None
        self._self_base_addr: int | None = None
        self._view_addr: int | None = None
        self._view_range: float | None = None
        self._view_candidate_count = 0

    def locate(self) -> None:
        hits = scan_patterns(self.memory, PATTERNS)
        anchors = hits["anchor"]
        self_hits = hits["self_feature"]
        view_hits = hits["view_feature"]
        if len(anchors) != 1:
            raise StateValidationError(
                f"anchor unique match required, found {len(anchors)}"
            )
        if len(self_hits) != 1:
            raise StateValidationError(
                f"self feature unique match required, found {len(self_hits)}"
            )
        self._anchor_addr = anchors[0]
        self._self_base_addr = self_hits[0] + SELF_BASE_FROM_HIT
        self._view_candidate_count = len(view_hits)
        self._view_addr = None
        self._view_range = None
        for hit in sorted(view_hits):
            candidate_addr = hit - 8
            raw = self.memory.read(candidate_addr, 4)
            if len(raw) != 4:
                raise MemoryAccessError("short read for view feature candidate")
            value = float(struct.unpack("<f", raw)[0])
            if math.isfinite(value) and 0.1 <= value <= 100_000.0:
                self._view_addr = candidate_addr
                self._view_range = value
                break
        if self._view_addr is None:
            raise StateValidationError("no sane viewFeature candidate found")
        self._located = True
        # Validate all values before any write-capable session uses the state.
        self.read_state()

    def _require_located(self) -> None:
        if not self._located:
            self.locate()

    def _read_joystick(self) -> tuple[float, float]:
        self._require_located()
        assert self._anchor_addr is not None
        raw = self.memory.read(self._anchor_addr + JOYSTICK_OFFSET, 8)
        return _as_float32_pair(raw)

    def _read_self(self) -> tuple[float, float, float]:
        self._require_located()
        assert self._self_base_addr is not None
        raw = self.memory.read(self._self_base_addr, 12)
        return _as_self_triplet(raw)

    def _read_view(self) -> float | None:
        self._require_located()
        if self._view_addr is None:
            return None
        raw = self.memory.read(self._view_addr, 4)
        if len(raw) != 4:
            raise MemoryAccessError("short read for view range")
        value = float(struct.unpack("<f", raw)[0])
        if not math.isfinite(value):
            raise StateValidationError("view range became non-finite")
        return value

    def read_state(self, *, rescan: bool = False) -> Ld9State:
        if rescan:
            self._located = False
        self._require_located()
        assert self._anchor_addr is not None
        assert self._self_base_addr is not None
        jx, jy = self._read_joystick()
        sx, sy, radius = self._read_self()
        view = self._read_view()
        return Ld9State(
            anchor_addr=self._anchor_addr,
            self_base_addr=self._self_base_addr,
            view_addr=self._view_addr,
            joystick_x=jx,
            joystick_y=jy,
            self_x=sx,
            self_y=sy,
            radius=radius,
            view_range=view,
            view_candidate_count=self._view_candidate_count,
        )

    def _append_log(self, path: Path | None, event: dict[str, Any]) -> None:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def pulse_joystick(
        self,
        x: float,
        y: float,
        duration_ms: float,
        *,
        sample_ms: float = 50.0,
        log_path: Path | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> dict[str, Any]:
        fx, fy, fduration = _validate_pulse_args(x, y, duration_ms)
        if not isinstance(sample_ms, (int, float)) or isinstance(sample_ms, bool):
            raise ControlValidationError("sample_ms must be numeric")
        fsample = float(sample_ms)
        if not math.isfinite(fsample) or not 10.0 <= fsample <= 500.0:
            raise ControlValidationError("sample_ms must be in [10, 500]")
        if not getattr(self.memory, "writable", False):
            raise ControlValidationError("writable process handle is required for pulse")
        self._require_located()
        assert self._anchor_addr is not None
        assert self._self_base_addr is not None
        write_addr = self._anchor_addr + JOYSTICK_OFFSET
        target_raw = struct.pack("<ff", fx, fy)
        zero_raw = struct.pack("<ff", 0.0, 0.0)
        pre_state = self.read_state()
        started_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        events: list[dict[str, Any]] = []
        samples: list[dict[str, Any]] = []
        primary_error: BaseException | None = None
        zero_verified = False
        zero_readback: tuple[float, float] | None = None
        zero_attempts = 0
        write_latencies_ms: list[float] = []
        write_count = 0
        try:
            if (
                abs(pre_state.joystick_x) > 1e-6
                or abs(pre_state.joystick_y) > 1e-6
            ):
                raise ControlWriteError("joystick is not zero before pulse")
            start = clock()

            def sample(t_ms: float) -> None:
                jx, jy = self._read_joystick()
                sx, sy, radius = self._read_self()
                view = self._read_view()
                item = {
                    "t_ms": round(t_ms, 2),
                    "joystick_x": jx,
                    "joystick_y": jy,
                    "self_x": sx,
                    "self_y": sy,
                    "radius": radius,
                    "view_range": view,
                }
                samples.append(item)
                self._append_log(
                    log_path,
                    {
                        "kind": "sample",
                        "wall": started_wall,
                        "target": [fx, fy],
                        "anchor_offset": hex(JOYSTICK_OFFSET),
                        **item,
                    },
                )

            samples.append(
                {
                    "t_ms": 0.0,
                    "joystick_x": pre_state.joystick_x,
                    "joystick_y": pre_state.joystick_y,
                    "self_x": pre_state.self_x,
                    "self_y": pre_state.self_y,
                    "radius": pre_state.radius,
                    "view_range": pre_state.view_range,
                }
            )
            next_sample_ms = fsample
            while True:
                elapsed_before = (clock() - start) * 1000.0
                if elapsed_before >= fduration:
                    break
                write_start = clock()
                self.memory.write(write_addr, target_raw)
                write_end = clock()
                write_count += 1
                latency_ms = (write_end - write_start) * 1000.0
                write_latencies_ms.append(latency_ms)
                readback = self._read_joystick()
                t_ms = (write_end - start) * 1000.0
                write_event = {
                    "kind": "write",
                    "wall": started_wall,
                    "t_ms": round(t_ms, 2),
                    "anchor_offset": hex(JOYSTICK_OFFSET),
                    "target": [fx, fy],
                    "readback": [readback[0], readback[1]],
                    "write_ms": round(latency_ms, 4),
                }
                events.append(write_event)
                self._append_log(log_path, write_event)
                if t_ms >= next_sample_ms:
                    sample(t_ms)
                    next_sample_ms += fsample
                remaining_s = (fduration - (clock() - start) * 1000.0) / 1000.0
                if remaining_s <= 0:
                    break
                time.sleep(min(0.02, remaining_s))
            sample((clock() - start) * 1000.0)
        except BaseException as exc:  # noqa: BLE001 - zero below in finally
            primary_error = exc
        finally:
            # Mandatory zero write with read-back verification.
            for attempt in range(3):
                zero_attempts += 1
                try:
                    zero_start = clock()
                    self.memory.write(write_addr, zero_raw)
                    zero_latency = (clock() - zero_start) * 1000.0
                    rb = self._read_joystick()
                    zero_readback = rb
                    self._append_log(
                        log_path,
                        {
                            "kind": "zero",
                            "wall": started_wall,
                            "attempt": zero_attempts,
                            "anchor_offset": hex(JOYSTICK_OFFSET),
                            "readback": [rb[0], rb[1]],
                            "write_ms": round(zero_latency, 4),
                        },
                    )
                    if abs(rb[0]) <= 1e-6 and abs(rb[1]) <= 1e-6:
                        zero_verified = True
                        break
                except BaseException as zero_exc:  # noqa: BLE001
                    self._append_log(
                        log_path,
                        {
                            "kind": "zero_error",
                            "wall": started_wall,
                            "attempt": zero_attempts,
                            "error": f"{type(zero_exc).__name__}: {zero_exc}",
                        },
                    )
                    time.sleep(0.01)
            try:
                after_state = self.read_state()
            except BaseException as state_exc:  # noqa: BLE001
                after_state = None
                if primary_error is None:
                    primary_error = state_exc
            if not zero_verified and primary_error is None:
                primary_error = ControlWriteError(
                    f"zero readback failed after {zero_attempts} attempts: {zero_readback}"
                )
        if primary_error is not None:
            if isinstance(primary_error, ControlWriteError):
                raise primary_error
            if not zero_verified:
                raise ControlWriteError(
                    f"pulse failed ({type(primary_error).__name__}: {primary_error}); "
                    f"zero readback failed: {zero_readback}"
                ) from primary_error
            raise primary_error
        assert after_state is not None
        assert zero_readback is not None
        peak_dx = max(abs(item["self_x"] - pre_state.self_x) for item in samples)
        peak_dy = max(abs(item["self_y"] - pre_state.self_y) for item in samples)
        end_delta = {
            "dx": round(after_state.self_x - pre_state.self_x, 4),
            "dy": round(after_state.self_y - pre_state.self_y, 4),
            "d_radius": round(after_state.radius - pre_state.radius, 4),
        }
        ordered_lat = sorted(write_latencies_ms)
        report = {
            "status": "ok",
            "started_wall": started_wall,
            "pid": getattr(self.memory, "pid", None),
            "anchor_addr": f"0x{self._anchor_addr:x}",
            "self_base_addr": f"0x{self._self_base_addr:x}",
            "view_addr": f"0x{self._view_addr:x}" if self._view_addr is not None else None,
            "target": [fx, fy],
            "duration_ms": fduration,
            "sample_ms": fsample,
            "before": pre_state.as_dict(),
            "after": after_state.as_dict(),
            "write_count": write_count,
            "write_ms_p50": ordered_lat[len(ordered_lat) // 2] if ordered_lat else None,
            "write_ms_max": max(ordered_lat) if ordered_lat else None,
            "samples": samples,
            "peak_abs_dx": round(peak_dx, 4),
            "peak_abs_dy": round(peak_dy, 4),
            "after_delta": end_delta,
            "zero_verified": zero_verified,
            "zero_readback": [zero_readback[0], zero_readback[1]],
            "zero_attempts": zero_attempts,
            "radius_values": sorted({round(item["radius"], 4) for item in samples}),
            "view_range_values": sorted(
                {
                    round(item["view_range"], 6)
                    for item in samples
                    if item["view_range"] is not None
                }
            ),
        }
        return report

    def probe_joystick_overwrite(
        self,
        x: float,
        y: float,
        *,
        observe_ms: float = 250.0,
        sample_ms: float = 10.0,
        log_path: Path | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> dict[str, Any]:
        """Write one target once without rewriting and watch readback."""
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError) as exc:
            raise ControlValidationError("x and y must be numeric") from exc
        if not (math.isfinite(fx) and math.isfinite(fy)):
            raise ControlValidationError("x and y must be finite")
        if abs(fx) > 1.0 or abs(fy) > 1.0:
            raise ControlValidationError("joystick vector must satisfy |x|,|y| <= 1.0")
        if not isinstance(observe_ms, (int, float)) or isinstance(observe_ms, bool):
            raise ControlValidationError("observe_ms must be numeric")
        fobs = float(observe_ms)
        if not math.isfinite(fobs) or not 50.0 <= fobs <= 1000.0:
            raise ControlValidationError("observe_ms must be in [50, 1000]")
        if not isinstance(sample_ms, (int, float)) or isinstance(sample_ms, bool):
            raise ControlValidationError("sample_ms must be numeric")
        fsample = float(sample_ms)
        if not math.isfinite(fsample) or not 5.0 <= fsample <= 50.0:
            raise ControlValidationError("sample_ms must be in [5, 50]")
        if not getattr(self.memory, "writable", False):
            raise ControlValidationError("writable process handle is required for probe")
        self._require_located()
        assert self._anchor_addr is not None
        assert self._self_base_addr is not None
        write_addr = self._anchor_addr + JOYSTICK_OFFSET
        target_raw = struct.pack("<ff", fx, fy)
        zero_raw = struct.pack("<ff", 0.0, 0.0)
        pre_state = self.read_state()
        if abs(pre_state.joystick_x) > 1e-6 or abs(pre_state.joystick_y) > 1e-6:
            raise ControlWriteError("joystick is not zero before probe")
        started_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        samples: list[dict[str, Any]] = []
        primary_error: BaseException | None = None
        zero_verified = False
        zero_readback: tuple[float, float] | None = None
        zero_attempts = 0
        write_latency_ms: float | None = None
        immediate_readback: tuple[float, float] | None = None
        overwritten = False
        first_change_ms: float | None = None
        first_change_value: list[float] | None = None
        try:
            write_start = clock()
            self.memory.write(write_addr, target_raw)
            write_end = clock()
            write_latency_ms = (write_end - write_start) * 1000.0
            self._append_log(
                log_path,
                {
                    "kind": "probe_write",
                    "wall": started_wall,
                    "t_ms": 0.0,
                    "anchor_offset": hex(JOYSTICK_OFFSET),
                    "target": [fx, fy],
                    "write_ms": round(write_latency_ms, 4),
                },
            )
            start = write_end
            immediate_readback = self._read_joystick()
            sample0 = {
                "t_ms": 0.0,
                "joystick_x": immediate_readback[0],
                "joystick_y": immediate_readback[1],
                "matches_target": (
                    abs(immediate_readback[0] - fx) <= 1e-4
                    and abs(immediate_readback[1] - fy) <= 1e-4
                ),
            }
            samples.append(sample0)
            self._append_log(
                log_path,
                {"kind": "probe_sample", "wall": started_wall, "target": [fx, fy], **sample0},
            )
            if not sample0["matches_target"]:
                overwritten = True
                first_change_ms = 0.0
                first_change_value = [immediate_readback[0], immediate_readback[1]]
            next_sample_ms = fsample
            while True:
                elapsed_ms = (clock() - start) * 1000.0
                if elapsed_ms >= fobs:
                    break
                sleep_ms = min(max(0.0, next_sample_ms - elapsed_ms), 5.0)
                if sleep_ms > 0.0:
                    time.sleep(sleep_ms / 1000.0)
                readback = self._read_joystick()
                t_ms = (clock() - start) * 1000.0
                t_ms = min(t_ms, fobs)
                matches = (
                    abs(readback[0] - fx) <= 1e-4 and abs(readback[1] - fy) <= 1e-4
                )
                item = {
                    "t_ms": round(t_ms, 2),
                    "joystick_x": readback[0],
                    "joystick_y": readback[1],
                    "matches_target": matches,
                }
                samples.append(item)
                self._append_log(
                    log_path,
                    {"kind": "probe_sample", "wall": started_wall, "target": [fx, fy], **item},
                )
                if not matches and not overwritten:
                    overwritten = True
                    first_change_ms = item["t_ms"]
                    first_change_value = [readback[0], readback[1]]
                next_sample_ms += fsample
                if t_ms >= fobs:
                    break
        except BaseException as exc:  # noqa: BLE001 - zero below in finally
            primary_error = exc
        finally:
            for attempt in range(3):
                zero_attempts += 1
                try:
                    zero_start = clock()
                    self.memory.write(write_addr, zero_raw)
                    zero_latency_ms = (clock() - zero_start) * 1000.0
                    rb = self._read_joystick()
                    zero_readback = rb
                    self._append_log(
                        log_path,
                        {
                            "kind": "zero",
                            "wall": started_wall,
                            "attempt": zero_attempts,
                            "anchor_offset": hex(JOYSTICK_OFFSET),
                            "readback": [rb[0], rb[1]],
                            "write_ms": round(zero_latency_ms, 4),
                        },
                    )
                    if abs(rb[0]) <= 1e-6 and abs(rb[1]) <= 1e-6:
                        zero_verified = True
                        break
                except BaseException as zero_exc:  # noqa: BLE001
                    self._append_log(
                        log_path,
                        {
                            "kind": "zero_error",
                            "wall": started_wall,
                            "attempt": zero_attempts,
                            "error": f"{type(zero_exc).__name__}: {zero_exc}",
                        },
                    )
                    time.sleep(0.01)
            try:
                after_state = self.read_state()
            except BaseException as state_exc:  # noqa: BLE001
                after_state = None
                if primary_error is None:
                    primary_error = state_exc
            if not zero_verified and primary_error is None:
                primary_error = ControlWriteError(
                    f"zero readback failed after {zero_attempts} attempts: {zero_readback}"
                )
        if primary_error is not None:
            if isinstance(primary_error, ControlWriteError):
                raise primary_error
            if not zero_verified:
                raise ControlWriteError(
                    f"probe failed ({type(primary_error).__name__}: {primary_error}); "
                    f"zero readback failed: {zero_readback}"
                ) from primary_error
            raise primary_error
        assert after_state is not None
        assert zero_readback is not None
        end_delta = {
            "dx": round(after_state.self_x - pre_state.self_x, 4),
            "dy": round(after_state.self_y - pre_state.self_y, 4),
            "d_radius": round(after_state.radius - pre_state.radius, 4),
        }
        return {
            "status": "ok",
            "started_wall": started_wall,
            "pid": getattr(self.memory, "pid", None),
            "anchor_addr": f"0x{self._anchor_addr:x}",
            "self_base_addr": f"0x{self._self_base_addr:x}",
            "target": [fx, fy],
            "observe_ms": fobs,
            "sample_ms": fsample,
            "write_count": 1,
            "write_ms": round(write_latency_ms, 4) if write_latency_ms is not None else None,
            "immediate_readback": (
                [immediate_readback[0], immediate_readback[1]]
                if immediate_readback is not None
                else None
            ),
            "overwritten": overwritten,
            "first_change_ms": first_change_ms,
            "first_change_value": first_change_value,
            "samples": samples,
            "before": pre_state.as_dict(),
            "after": after_state.as_dict(),
            "after_delta": end_delta,
            "zero_verified": zero_verified,
            "zero_readback": [zero_readback[0], zero_readback[1]],
            "zero_attempts": zero_attempts,
        }

    def pulse_candidate(
        self,
        offset: int,
        x: float,
        y: float,
        duration_ms: float,
        *,
        sample_ms: float = 20.0,
        log_path: Path | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> dict[str, Any]:
        """Pulse a diff-verified candidate joystick pair, then restore original bytes."""
        if offset not in CANDIDATE_JOYSTICK_OFFSETS:
            raise ControlValidationError(
                f"candidate offset must be one of {CANDIDATE_JOYSTICK_OFFSETS}"
            )
        fx, fy, fduration = _validate_pulse_args(x, y, duration_ms)
        if abs(fx) > 0.6 or abs(fy) > 0.6 or math.hypot(fx, fy) > 0.6:
            raise ControlValidationError(
                "candidate amplitude must satisfy |x|,|y|<=0.6 and hypot<=0.6"
            )
        if not isinstance(sample_ms, (int, float)) or isinstance(sample_ms, bool):
            raise ControlValidationError("sample_ms must be numeric")
        fsample = float(sample_ms)
        if not math.isfinite(fsample) or not 10.0 <= fsample <= 500.0:
            raise ControlValidationError("sample_ms must be in [10, 500]")
        if not getattr(self.memory, "writable", False):
            raise ControlValidationError(
                "writable process handle is required for candidate pulse"
            )
        self._require_located()
        assert self._anchor_addr is not None
        assert self._self_base_addr is not None
        write_addr = self._anchor_addr + offset
        original_raw = self.memory.read(write_addr, 8)
        if len(original_raw) != 8:
            raise MemoryAccessError("short read for candidate original value")
        original = _as_float32_pair(original_raw)
        if abs(original[0]) > 1e-6 or abs(original[1]) > 1e-6:
            raise ControlWriteError(
                f"candidate original value is not zero: {original}"
            )
        target_raw = struct.pack("<ff", fx, fy)
        pre_state = self.read_state()
        if abs(pre_state.joystick_x) > 1e-6 or abs(pre_state.joystick_y) > 1e-6:
                raise ControlWriteError(
                    "primary joystick pair is not zero before candidate pulse"
                )
        started_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        samples: list[dict[str, Any]] = []
        uses: list[dict[str, Any]] = []
        primary_error: BaseException | None = None
        restore_verified = False
        restore_readback: tuple[float, float] | None = None
        restore_attempts = 0
        write_latencies_ms: list[float] = []
        write_count = 0
        try:
            start = clock()

            def sample(t_ms: float) -> None:
                raw = self.memory.read(write_addr, 8)
                cx, cy = _as_float32_pair(raw)
                sx, sy, radius = self._read_self()
                view = self._read_view()
                item = {
                    "t_ms": round(t_ms, 2),
                    "candidate_x": cx,
                    "candidate_y": cy,
                    "self_x": sx,
                    "self_y": sy,
                    "radius": radius,
                    "view_range": view,
                }
                samples.append(item)
                self._append_log(
                    log_path,
                    {"kind": "candidate_sample", "target_offset": hex(offset), **item},
                )

            samples.append(
                {
                    "t_ms": 0.0,
                    "candidate_x": original[0],
                    "candidate_y": original[1],
                    "self_x": pre_state.self_x,
                    "self_y": pre_state.self_y,
                    "radius": pre_state.radius,
                    "view_range": pre_state.view_range,
                }
            )
            next_sample_ms = fsample
            while True:
                elapsed_before = (clock() - start) * 1000.0
                if elapsed_before >= fduration:
                    break
                write_start = clock()
                self.memory.write(write_addr, target_raw)
                write_end = clock()
                write_count += 1
                latency_ms = (write_end - write_start) * 1000.0
                write_latencies_ms.append(latency_ms)
                readback = _as_float32_pair(self.memory.read(write_addr, 8))
                t_ms = (write_end - start) * 1000.0
                use_event = {
                    "kind": "candidate_write",
                    "wall": started_wall,
                    "t_ms": round(t_ms, 2),
                    "target_offset": hex(offset),
                    "target": [fx, fy],
                    "readback": [readback[0], readback[1]],
                    "write_ms": round(latency_ms, 4),
                }
                uses.append(use_event)
                self._append_log(log_path, use_event)
                if t_ms >= next_sample_ms:
                    sample(t_ms)
                    next_sample_ms += fsample
                remaining_s = (fduration - (clock() - start) * 1000.0) / 1000.0
                if remaining_s <= 0:
                    break
                time.sleep(min(0.02, remaining_s))
            sample((clock() - start) * 1000.0)
        except BaseException as exc:  # noqa: BLE001 - restore below in finally
            primary_error = exc
        finally:
            for attempt in range(3):
                restore_attempts += 1
                try:
                    restore_start = clock()
                    self.memory.write(write_addr, original_raw)
                    restore_latency = (clock() - restore_start) * 1000.0
                    rb = _as_float32_pair(self.memory.read(write_addr, 8))
                    restore_readback = rb
                    self._append_log(
                        log_path,
                        {
                            "kind": "candidate_restore",
                            "wall": started_wall,
                            "attempt": restore_attempts,
                            "target_offset": hex(offset),
                            "readback": [rb[0], rb[1]],
                            "write_ms": round(restore_latency, 4),
                        },
                    )
                    if (
                        abs(rb[0] - original[0]) <= 1e-5
                        and abs(rb[1] - original[1]) <= 1e-5
                    ):
                        restore_verified = True
                        break
                except BaseException as restore_exc:  # noqa: BLE001
                    self._append_log(
                        log_path,
                        {
                            "kind": "candidate_restore_error",
                            "wall": started_wall,
                            "attempt": restore_attempts,
                            "error": f"{type(restore_exc).__name__}: {restore_exc}",
                        },
                    )
                    time.sleep(0.01)
            try:
                after_state = self.read_state()
            except BaseException as state_exc:  # noqa: BLE001
                after_state = None
                if primary_error is None:
                    primary_error = state_exc
            if not restore_verified and primary_error is None:
                primary_error = ControlWriteError(
                    f"candidate restore failed after {restore_attempts} attempts: "
                    f"{restore_readback}"
                )
        if primary_error is not None:
            if isinstance(primary_error, ControlWriteError):
                raise primary_error
            if not restore_verified:
                raise ControlWriteError(
                    f"candidate pulse failed ({type(primary_error).__name__}: "
                    f"{primary_error}); restore failed: {restore_readback}"
                ) from primary_error
            raise primary_error
        assert after_state is not None
        assert restore_readback is not None
        peak_dx = max(abs(item["self_x"] - pre_state.self_x) for item in samples)
        peak_dy = max(abs(item["self_y"] - pre_state.self_y) for item in samples)
        ordered_lat = sorted(write_latencies_ms)
        return {
            "status": "ok",
            "started_wall": started_wall,
            "pid": getattr(self.memory, "pid", None),
            "anchor_addr": f"0x{self._anchor_addr:x}",
            "self_base_addr": f"0x{self._self_base_addr:x}",
            "candidate_offset": hex(offset),
            "original_value": [original[0], original[1]],
            "target": [fx, fy],
            "duration_ms": fduration,
            "sample_ms": fsample,
            "before": pre_state.as_dict(),
            "after": after_state.as_dict(),
            "write_count": write_count,
            "write_ms_p50": ordered_lat[len(ordered_lat) // 2] if ordered_lat else None,
            "write_ms_max": max(ordered_lat) if ordered_lat else None,
            "samples": samples,
            "writes": uses,
            "peak_abs_dx": round(peak_dx, 4),
            "peak_abs_dy": round(peak_dy, 4),
            "after_delta": {
                "dx": round(after_state.self_x - pre_state.self_x, 4),
                "dy": round(after_state.self_y - pre_state.self_y, 4),
                "d_radius": round(after_state.radius - pre_state.radius, 4),
            },
            "restore_verified": restore_verified,
            "restore_readback": [restore_readback[0], restore_readback[1]],
            "restore_attempts": restore_attempts,
            "radius_values": sorted({round(item["radius"], 4) for item in samples}),
            "view_range_values": sorted(
                {
                    round(item["view_range"], 6)
                    for item in samples
                    if item["view_range"] is not None
                }
            ),
        }


def _build_windows_backend(pid: int, *, writable: bool) -> Any:
    """Construct WindowsProcessMemory; ctypes is imported only on this path."""
    import ctypes
    from ctypes import wintypes

    class MBI64(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_ulonglong),
            ("AllocationBase", ctypes.c_ulonglong),
            ("AllocationProtect", wintypes.DWORD),
            ("__alignment1", wintypes.DWORD),
            ("RegionSize", ctypes.c_ulonglong),
            ("State", wintypes.DWORD),
            ("Protect", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("__alignment2", wintypes.DWORD),
        ]

    class WindowsProcessMemory:
        def __init__(self, process_id: int, *, writable: bool) -> None:
            self.pid = int(process_id)
            self.writable = bool(writable)
            self._ctypes = ctypes
            self._k = ctypes.WinDLL("kernel32", use_last_error=True)
            self._k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            self._k.OpenProcess.restype = wintypes.HANDLE
            self._k.ReadProcessMemory.argtypes = [
                wintypes.HANDLE,
                wintypes.LPCVOID,
                wintypes.LPVOID,
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_size_t),
            ]
            self._k.ReadProcessMemory.restype = wintypes.BOOL
            self._k.WriteProcessMemory.argtypes = [
                wintypes.HANDLE,
                wintypes.LPCVOID,
                wintypes.LPCVOID,
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_size_t),
            ]
            self._k.WriteProcessMemory.restype = wintypes.BOOL
            self._k.VirtualQueryEx.argtypes = [
                wintypes.HANDLE,
                wintypes.LPCVOID,
                ctypes.POINTER(MBI64),
                ctypes.c_size_t,
            ]
            self._k.VirtualQueryEx.restype = ctypes.c_size_t
            self._k.CloseHandle.argtypes = [wintypes.HANDLE]
            self._k.CloseHandle.restype = wintypes.BOOL
            access = 0x0400 | 0x0010
            if writable:
                access |= 0x0020 | 0x0008
            handle = self._k.OpenProcess(access, False, self.pid)
            if not handle:
                raise MemoryAccessError(
                    f"OpenProcess failed pid={self.pid} err={ctypes.get_last_error()}"
                )
            self._handle = handle

        def read(self, address: int, size: int) -> bytes:
            if size < 0 or size > 64 * 1024 * 1024:
                raise MemoryAccessError("invalid read size")
            buffer = self._ctypes.create_string_buffer(size)
            transferred = self._ctypes.c_size_t(0)
            ok = self._k.ReadProcessMemory(
                self._handle,
                self._ctypes.c_void_p(int(address)),
                buffer,
                size,
                self._ctypes.byref(transferred),
            )
            if not ok or transferred.value != size:
                raise MemoryAccessError(
                    f"ReadProcessMemory failed addr=0x{address:x} err={self._ctypes.get_last_error()}"
                )
            return buffer.raw[: size]

        def write(self, address: int, data: bytes) -> None:
            if not self.writable:
                raise MemoryAccessError("process opened read-only")
            buffer = self._ctypes.create_string_buffer(data, len(data))
            transferred = self._ctypes.c_size_t(0)
            ok = self._k.WriteProcessMemory(
                self._handle,
                self._ctypes.c_void_p(int(address)),
                buffer,
                len(data),
                self._ctypes.byref(transferred),
            )
            if not ok or transferred.value != len(data):
                raise MemoryAccessError(
                    f"WriteProcessMemory failed addr=0x{address:x} err={self._ctypes.get_last_error()}"
                )

        def iter_writable_regions(self) -> list[tuple[int, int, int]]:
            regions: list[tuple[int, int, int]] = []
            address = 0x10000
            limit = 0x7FFFFFFF0000
            mbi = MBI64()
            while address < limit:
                result = self._k.VirtualQueryEx(
                    self._handle,
                    self._ctypes.c_void_p(address),
                    self._ctypes.byref(mbi),
                    self._ctypes.sizeof(mbi),
                )
                if not result or mbi.RegionSize == 0:
                    break
                base = int(mbi.BaseAddress)
                size = int(mbi.RegionSize)
                protect = int(mbi.Protect)
                if (
                    int(mbi.State) == MEM_COMMIT
                    and (protect & 0xFF) in WRITABLE_PROTECTIONS
                    and not (protect & PAGE_NOACCESS)
                    and not (protect & PAGE_NOCACHE)
                    and not (protect & PAGE_GUARD)
                    and not (protect & PAGE_WRITECOMBINE)
                ):
                    regions.append((base, size, protect))
                next_address = base + size
                if next_address <= address:
                    break
                address = next_address
            return regions

        def close(self) -> None:
            handle = getattr(self, "_handle", None)
            if handle:
                self._k.CloseHandle(handle)
                self._handle = None

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            self.close()

    return WindowsProcessMemory(pid, writable=writable)


def find_process_pids(image_name: str = "Ld9BoxHeadless.exe") -> list[int]:
    result = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    pids: list[int] = []
    for row in csv.reader(result.stdout.splitlines()):
        if len(row) >= 2 and row[0].strip().lower() == image_name.lower():
            try:
                pids.append(int(row[1]))
            except ValueError:
                continue
    return sorted(set(pids))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, default=None)
    parser.add_argument("--process-name", default="Ld9BoxHeadless.exe")
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument("--artifact-dir", default="artifacts/m7a")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("state", help="read-only scan/validate state")
    pulse = sub.add_parser("pulse", help="bounded joystick pulse and mandatory zero")
    pulse.add_argument("--x", type=float, required=True)
    pulse.add_argument("--y", type=float, required=True)
    pulse.add_argument("--duration-ms", type=float, default=400.0)
    pulse.add_argument("--sample-ms", type=float, default=50.0)
    pulse.add_argument("--report-name", default="last_pulse.json")
    probe = sub.add_parser(
        "probe", help="single write without rewriting, high-frequency readback timeline"
    )
    probe.add_argument("--x", type=float, required=True)
    probe.add_argument("--y", type=float, required=True)
    probe.add_argument("--observe-ms", type=float, default=250.0)
    probe.add_argument("--sample-ms", type=float, default=10.0)
    probe.add_argument("--report-name", default="probe.json")
    candidate = sub.add_parser(
        "pulse-candidate",
        help="bounded pulse on a diff-verified candidate pair, then restore original",
    )
    candidate.add_argument(
        "--offset", type=lambda value: int(value, 0), required=True
    )
    candidate.add_argument("--x", type=float, required=True)
    candidate.add_argument("--y", type=float, required=True)
    candidate.add_argument("--duration-ms", type=float, default=400.0)
    candidate.add_argument("--sample-ms", type=float, default=20.0)
    candidate.add_argument("--report-name", default="candidate_pulse.json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = Path(args.artifact_dir)
    pid = args.pid
    if pid is None:
        pids = find_process_pids(args.process_name)
        if len(pids) != 1:
            raise ProcessFindError(
                f"{args.process_name}: expected unique PID, found {pids}"
            )
        pid = pids[0]
    controllable = {"pulse", "probe", "pulse-candidate"}
    writable = args.command in controllable and not args.read_only
    if args.command in controllable and args.read_only:
        raise ControlValidationError(f"{args.command} refused in --read-only mode")
    memory = _build_windows_backend(pid, writable=writable)
    try:
        control = Ld9InternalControl(memory)
        state = control.read_state(rescan=True)
        if args.command == "state":
            payload = {
                "status": "ok",
                "pid": pid,
                "read_only": True,
                "state": state.as_dict(),
            }
            _write_json(out / "state_readonly.json", payload)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command == "pulse":
            report = control.pulse_joystick(
                args.x,
                args.y,
                args.duration_ms,
                sample_ms=args.sample_ms,
                log_path=out / "writes.jsonl",
            )
            report["pid"] = pid
            _write_json(out / args.report_name, report)
            with (out / "pulse_reports.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(report, ensure_ascii=False) + "\n")
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if args.command == "pulse-candidate":
            candidate_report = control.pulse_candidate(
                args.offset,
                args.x,
                args.y,
                args.duration_ms,
                sample_ms=args.sample_ms,
                log_path=out / "writes_candidate.jsonl",
            )
            candidate_report["pid"] = pid
            _write_json(out / args.report_name, candidate_report)
            with (out / "candidate_reports.jsonl").open(
                "a", encoding="utf-8"
            ) as handle:
                handle.write(
                    json.dumps(candidate_report, ensure_ascii=False) + "\n"
                )
            print(json.dumps(candidate_report, ensure_ascii=False, indent=2))
            return 0
        probe_report = control.probe_joystick_overwrite(
            args.x,
            args.y,
            observe_ms=args.observe_ms,
            sample_ms=args.sample_ms,
            log_path=out / "writes.jsonl",
        )
        probe_report["pid"] = pid
        _write_json(out / args.report_name, probe_report)
        with (out / "probe_reports.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(probe_report, ensure_ascii=False) + "\n")
        print(json.dumps(probe_report, ensure_ascii=False, indent=2))
        return 0
    finally:
        close = getattr(memory, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BaseException as exc:
        if isinstance(exc, SystemExit):
            raise
        print(json.dumps({"status": "blocked", "error": f"{type(exc).__name__}: {exc}"}))
        raise SystemExit(1) from exc
