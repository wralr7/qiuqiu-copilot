from __future__ import annotations

import math
import struct
from collections import deque
from typing import Any

import pytest

from qiuqiu.device.scrcpy import (
    PACKET_FLAG_CONFIG,
    PACKET_FLAG_KEY_FRAME,
    parse_video_packet_meta,
)
from qiuqiu.device.vision_live_probe import (
    AlignedMonotonicClock,
    LatestFrameAdapter,
    LatestFrameClassifierGate,
    VisionProbeReadError,
    read_raw_video_packet,
    run_vision_probe,
    set_probe_runtime_metadata,
    summarize_numbers,
)
from qiuqiu.vision.live_state import LiveFrameReason, LiveVisionFrameResult
from qiuqiu.vision.scrcpy_adapter import (
    ScrcpyOutcomeKind,
    ScrcpyVisionOutcome,
)
from qiuqiu.vision.screen_state import ScreenObservation, ScreenPage
from qiuqiu.vision.snapshot_adapter import VisionSnapshotAdapter
from qiuqiu.world.models import GameUiState


class FakeClock:
    def __init__(self, now_s: float = 100.0) -> None:
        self.now_s = now_s

    def __call__(self) -> float:
        return self.now_s

    def advance(self, delta_s: float) -> None:
        self.now_s += delta_s


class ScriptedSocket:
    """Deterministic socket: returns queued chunks, None -> TimeoutError."""

    def __init__(
        self,
        steps: list[bytes | None],
        *,
        clock: FakeClock | None = None,
        advance_per_recv_s: float = 0.0,
        timeout_advance_s: float = 0.25,
    ) -> None:
        self._steps = deque(steps)
        self._pending = bytearray()
        self._clock = clock
        self._advance_per_recv_s = advance_per_recv_s
        self._timeout_advance_s = timeout_advance_s
        self.timeouts: list[float] = []
        self.calls = 0

    def settimeout(self, timeout: float) -> None:
        self.timeouts.append(timeout)

    def has_data(self) -> bool:
        return bool(self._pending or self._steps)

    def recv(self, size: int) -> bytes:
        self.calls += 1
        if self._clock is not None:
            self._clock.advance(self._advance_per_recv_s)
        if not self._pending:
            if not self._steps:
                return b""
            item = self._steps.popleft()
            if item is None:
                if self._clock is not None:
                    self._clock.advance(self._timeout_advance_s)
                raise TimeoutError
            self._pending.extend(item)
        data = bytes(self._pending[:size])
        del self._pending[: len(data)]
        return data


def _flags(pts_us: int, *, config: bool, key: bool) -> int:
    value = pts_us & ((1 << 62) - 1)
    if config:
        value |= PACKET_FLAG_CONFIG
    if key:
        value |= PACKET_FLAG_KEY_FRAME
    return value


def _packet(
    pts_us: int,
    payload: bytes = b"\x00\x00\x00\x01\x65",
    *,
    config: bool = False,
    key: bool = False,
) -> bytes:
    header = struct.pack(">QI", _flags(pts_us, config=config, key=key), len(payload))
    return header + payload


def _chunks(data: bytes, size: int = 5) -> list[bytes]:
    return [data[index : index + size] for index in range(0, len(data), size)]


class FakeAdapter:
    def __init__(
        self,
        aligned_clock: AlignedMonotonicClock,
        *,
        accepted: bool = True,
        reason: str = "ok",
        page: ScreenPage = ScreenPage.LOBBY,
        accepted_sequence: list[bool] | None = None,
    ) -> None:
        self.aligned_clock = aligned_clock
        self.accepted = accepted
        self.reason = reason
        self.page = page
        self.accepted_sequence = (
            list(accepted_sequence) if accepted_sequence is not None else None
        )
        self.frame_index = 0
        self.raw_packets: list[bytes] = []
        self.closed = False
        self.config_size = 0

    def process_raw_packet(self, raw: bytes) -> ScrcpyVisionOutcome:
        self.raw_packets.append(raw)
        meta = parse_video_packet_meta(raw[:12])
        pts_ms = meta.pts_us / 1000.0
        if meta.is_config:
            self.config_size = len(raw) - 12
            return ScrcpyVisionOutcome(
                kind=ScrcpyOutcomeKind.CONFIG,
                pts_us=meta.pts_us,
                pts_ms=pts_ms,
                is_config=True,
                is_key_frame=False,
                accepted=False,
                reason="config_cached",
                config_size=self.config_size,
            )

        if self.accepted_sequence is not None:
            frame_index = self.frame_index
            self.frame_index += 1
            frame_accepted = (
                self.accepted_sequence[frame_index]
                if frame_index < len(self.accepted_sequence)
                else self.accepted
            )
        else:
            frame_accepted = self.accepted
        now_ms = self.aligned_clock()
        if frame_accepted:
            observation = ScreenObservation(
                timestamp_ms=pts_ms,
                ui_state=GameUiState.LOBBY,
                page=self.page,
                confidence=0.9,
                evidence={"reason": "synthetic_rule"},
            )
            live_reason = LiveFrameReason.OK
        else:
            observation = ScreenObservation(
                timestamp_ms=pts_ms,
                ui_state=GameUiState.UNKNOWN,
                page=ScreenPage.UNKNOWN,
                confidence=0.0,
                evidence={"reason": "synthetic_reject"},
            )
            live_reason = LiveFrameReason.UNKNOWN_STATE
        frame_reason = (
            self.reason
            if frame_accepted or self.reason != "ok"
            else "unknown_state"
        )
        live_result = LiveVisionFrameResult(
            pts_ms=pts_ms,
            now_ms=now_ms,
            frame_age_ms=now_ms - pts_ms,
            width=1920,
            height=1080,
            observation=observation,
            accepted=frame_accepted,
            reason=live_reason,
            is_key_frame=meta.is_key_frame,
        )
        return ScrcpyVisionOutcome(
            kind=ScrcpyOutcomeKind.FRAME,
            pts_us=meta.pts_us,
            pts_ms=pts_ms,
            is_config=False,
            is_key_frame=meta.is_key_frame,
            accepted=frame_accepted,
            reason=frame_reason,
            live_result=live_result,
            observation=observation,
            config_size=self.config_size,
        )

    def close(self) -> None:
        self.closed = True


class FakeInnerClassifier:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, float]] = []

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> ScreenObservation:
        self.calls.append((frame_bgr, timestamp_ms))
        return ScreenObservation(
            timestamp_ms=timestamp_ms,
            ui_state=GameUiState.LOBBY,
            page=ScreenPage.LOBBY,
            confidence=0.91,
            evidence={"reason": "synthetic_rule"},
        )


class FakeGatedAdapter:
    def __init__(self, gate: LatestFrameClassifierGate) -> None:
        self.gate = gate
        self.raw_packets: list[bytes] = []
        self.closed = False
        self.config_size = 0

    def process_raw_packet(self, raw: bytes) -> ScrcpyVisionOutcome:
        self.raw_packets.append(raw)
        meta = parse_video_packet_meta(raw[:12])
        pts_ms = meta.pts_us / 1000.0
        if meta.is_config:
            self.config_size += len(raw) - 12
            return ScrcpyVisionOutcome(
                kind=ScrcpyOutcomeKind.CONFIG,
                pts_us=meta.pts_us,
                pts_ms=pts_ms,
                is_config=True,
                is_key_frame=False,
                accepted=False,
                reason="config_cached",
                config_size=self.config_size,
            )
        observation = self.gate.observe(b"\x00\x00\x00", pts_ms)
        accepted = (
            observation.page is not ScreenPage.UNKNOWN
            and observation.ui_state is not GameUiState.UNKNOWN
        )
        live_result = LiveVisionFrameResult(
            pts_ms=pts_ms,
            now_ms=pts_ms + 5.0,
            frame_age_ms=5.0,
            width=1920,
            height=1080,
            observation=observation,
            accepted=accepted,
            reason=LiveFrameReason.OK if accepted else LiveFrameReason.UNKNOWN_STATE,
            is_key_frame=meta.is_key_frame,
        )
        return ScrcpyVisionOutcome(
            kind=ScrcpyOutcomeKind.FRAME,
            pts_us=meta.pts_us,
            pts_ms=pts_ms,
            is_config=False,
            is_key_frame=meta.is_key_frame,
            accepted=accepted,
            reason="ok" if accepted else "unknown_state",
            live_result=live_result,
            observation=observation,
            config_size=self.config_size,
        )

    def close(self) -> None:
        self.closed = True


class ExplodingSnapshotAdapter:
    max_age_ms = 500
    min_confidence = 0.60
    require_profile = False

    def observe(self, source: Any, *, now_ms: int | None = None) -> Any:
        raise RuntimeError("snapshot adapter exploded")


def test_aligned_clock_requires_alignment_and_uses_local_monotonic() -> None:
    clock = FakeClock(now_s=50.0)
    aligned = AlignedMonotonicClock(clock)
    with pytest.raises(RuntimeError, match="not aligned"):
        aligned()
    aligned.align(1234.5)
    assert aligned.aligned is True
    assert aligned.first_pts_ms == 1234.5
    assert aligned() == pytest.approx(1234.5)
    clock.advance(0.0165)
    assert aligned() == pytest.approx(1251.0)
    assert aligned.read_count == 2
    with pytest.raises(TypeError):
        AlignedMonotonicClock(clock).align("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        AlignedMonotonicClock(clock).align(-1.0)
    anchored = AlignedMonotonicClock(clock)
    anchored.align(1000.0, arrival_s=clock.now_s - 0.01)
    assert anchored() == pytest.approx(1010.0)


def test_monotonic_clock_arrival_offset_is_forward_only() -> None:
    clock = FakeClock(now_s=100.0)
    aligned = AlignedMonotonicClock(clock)
    aligned.observe_arrival(1000.0, arrival_s=100.0, packet_index=1)
    assert aligned() == pytest.approx(1000.0)
    clock.advance(0.02)
    aligned.observe_arrival(1020.0, arrival_s=100.015, packet_index=2)
    assert aligned() == pytest.approx(1025.0)
    clock.advance(0.01)
    aligned.observe_arrival(1030.0, arrival_s=100.03, packet_index=3)
    assert aligned() == pytest.approx(1035.0)
    snapshot = aligned.snapshot()
    assert snapshot["offset_recalibrations"] == 1
    assert snapshot["max_forward_clock_step_ms"] == pytest.approx(5.0)
    assert snapshot["current_offset_ms"] == pytest.approx(98995.0)


def test_read_raw_video_packet_handles_short_reads_and_exact_payload() -> None:
    clock = FakeClock()
    packet = _packet(123456, b"payload-abcdef", key=True)
    sock = ScriptedSocket(_chunks(packet, 3), clock=clock)
    raw, meta, header, arrival = read_raw_video_packet(
        sock,
        overall_deadline_s=clock.now_s + 5.0,
        idle_timeout_s=1.0,
        clock=clock,
        poll_s=0.25,
    )
    assert raw == packet
    assert header == packet[:12]
    assert meta.pts_us == 123456
    assert meta.size == len(b"payload-abcdef")
    assert meta.is_key_frame is True
    assert meta.is_config is False
    assert arrival == clock.now_s
    assert sock.calls == len(_chunks(packet, 3))


def test_read_raw_video_packet_arrival_is_header_completion_not_payload_end() -> None:
    clock = FakeClock(now_s=100.0)
    packet = _packet(123456, b"payload-abcdef", key=True)
    sock = ScriptedSocket(
        _chunks(packet, 3),
        clock=clock,
        advance_per_recv_s=0.001,
    )
    _raw, _meta, _header, arrival = read_raw_video_packet(
        sock,
        overall_deadline_s=clock.now_s + 5.0,
        idle_timeout_s=1.0,
        clock=clock,
        poll_s=0.25,
    )
    assert arrival == pytest.approx(100.004)
    assert clock.now_s == pytest.approx(100.009)


def test_read_exact_eof_and_truncated_paths() -> None:
    clock = FakeClock()
    with pytest.raises(VisionProbeReadError) as exc_info:
        read_raw_video_packet(
            ScriptedSocket([b""], clock=clock),
            overall_deadline_s=clock.now_s + 5.0,
            idle_timeout_s=1.0,
            clock=clock,
        )
    assert exc_info.value.code == "eof"
    assert exc_info.value.bytes_read == 0

    with pytest.raises(VisionProbeReadError) as exc_info:
        read_raw_video_packet(
            ScriptedSocket([b"\x00\x01", b""], clock=clock),
            overall_deadline_s=clock.now_s + 5.0,
            idle_timeout_s=1.0,
            clock=clock,
        )
    assert exc_info.value.code == "truncated"
    assert exc_info.value.bytes_read == 2

    header = _packet(1000, b"1234567890")[:12]
    with pytest.raises(VisionProbeReadError) as exc_info:
        read_raw_video_packet(
            ScriptedSocket([*_chunks(header, 4), b"123", b""], clock=clock),
            overall_deadline_s=clock.now_s + 5.0,
            idle_timeout_s=1.0,
            clock=clock,
        )
    assert exc_info.value.code == "truncated"
    assert exc_info.value.bytes_read == 3
    assert exc_info.value.header_hex == header.hex()


def test_read_exact_idle_timeout_at_header_and_partial_timeout() -> None:
    clock = FakeClock()
    sock = ScriptedSocket([None, None, None], clock=clock, timeout_advance_s=0.25)
    with pytest.raises(VisionProbeReadError) as exc_info:
        read_raw_video_packet(
            sock,
            overall_deadline_s=clock.now_s + 5.0,
            idle_timeout_s=0.5,
            clock=clock,
            poll_s=0.25,
        )
    assert exc_info.value.code == "idle_timeout"
    assert exc_info.value.bytes_read == 0

    clock = FakeClock()
    sock = ScriptedSocket(
        [b"\x00", None, None, None],
        clock=clock,
        timeout_advance_s=0.25,
    )
    with pytest.raises(VisionProbeReadError) as exc_info:
        read_raw_video_packet(
            sock,
            overall_deadline_s=clock.now_s + 5.0,
            idle_timeout_s=0.5,
            clock=clock,
            poll_s=0.25,
        )
    assert exc_info.value.code == "partial_timeout"
    assert exc_info.value.bytes_read == 1


def test_probe_loop_config_keyframe_frame_records_stats_and_closes_adapter() -> None:
    clock = FakeClock()
    raw_stream = b"".join(
        [
            _packet(500_000, b"cfg!", config=True),
            _packet(500_000, b"\x00\x00\x00\x01\x65key", key=True),
            _packet(510_000, b"\x00\x00\x00\x01\x41p", key=False),
        ]
    )
    sock = ScriptedSocket(
        _chunks(raw_stream, 3),
        clock=clock,
        advance_per_recv_s=0.001,
    )
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        duration_s=0.05,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        max_packets=3,
        idle_timeout_s=1.0,
        poll_s=0.25,
        clock=clock,
    )
    assert adapter.closed is True
    assert report["status"] == "ok"
    assert report["blocked_reasons"] == []
    assert report["clock_alignment"]["first_frame_pts_ms"] == 500.0
    assert report["clock_alignment"]["first_frame_packet_index"] == 2
    assert report["counts"] == {
        "packets_total": 3,
        "config_packets": 1,
        "keyframe_packets": 1,
        "frame_packets": 2,
        "decoded_frames": 2,
        "accepted_frames": 2,
        "rejected_frames": 0,
        "adapter_rejected_packets": 0,
        "scheduler_skipped_frames": 0,
        "error_records": 0,
    }
    assert report["config_sequence"][0]["reason"] == "config_cached"
    assert report["keyframe_sequence"][0]["index"] == 2
    assert report["page_distribution"] == {"lobby": 2}
    assert report["pts_analysis"]["strictly_increasing"] is True
    assert report["latency_ms"]["frame_age"]["count"] == 2
    assert report["latency_ms"]["decode_plus_gate_process"]["count"] == 2
    assert report["latency_ms"]["accepted_frame_process"]["count"] == 2
    assert report["packets"][0]["is_config"] is True
    assert report["packets"][1]["live_result"]["width"] == 1920
    assert report["final_classifier"]["index"] == 3
    assert len(adapter.raw_packets) == 3
    assert len(adapter.raw_packets[0]) == len(_packet(500_000, b"cfg!", config=True))
    assert report["snapshot"] == {"enabled": False}


def test_probe_loop_page_unknown_is_not_blocked_and_reason_counted() -> None:
    clock = FakeClock()
    raw_stream = _packet(500_000, b"\x00\x00\x00\x01\x65", key=True)
    sock = ScriptedSocket(
        _chunks(_packet(500_000, b"cfg!", config=True) + raw_stream, 4),
        clock=clock,
        advance_per_recv_s=0.001,
    )
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned, accepted=False, reason="unknown_state")
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        duration_s=0.001,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        clock=clock,
    )
    assert report["status"] == "page_unknown"
    assert report["counts"]["accepted_frames"] == 0
    assert report["counts"]["rejected_frames"] == 1
    assert report["reason_counts"]["unknown_state"] == 1
    assert report["blocked_reasons"] == []
    assert adapter.closed is True


def test_probe_loop_protocol_error_truncation_and_cleanup() -> None:
    clock = FakeClock()
    bad_header = struct.pack(">QI", 1, 0xFFFFFFFF)
    sock = ScriptedSocket([*_chunks(bad_header, 4)], clock=clock)
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        duration_s=1.0,
        hard_timeout_s=2.0,
        min_packets=1,
        min_frames=1,
        clock=clock,
    )
    assert report["status"] == "blocked"
    assert report["counts"]["packets_total"] == 0
    assert report["errors"][0]["code"] == "protocol_error"
    assert report["errors"][0]["header_hex"] == bad_header.hex()
    assert adapter.closed is True

    clock = FakeClock()
    header = _packet(1000, b"1234567890")[:12]
    sock = ScriptedSocket([*_chunks(header, 4), b"123", b""], clock=clock)
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        duration_s=1.0,
        hard_timeout_s=2.0,
        min_packets=1,
        min_frames=1,
        clock=clock,
    )
    assert report["status"] == "blocked"
    assert report["errors"][0]["code"] == "truncated"
    assert report["errors"][0]["bytes_read"] == 3
    assert report["counts"]["packets_total"] == 0
    assert adapter.closed is True


def test_probe_loop_idle_timeout_closes_adapter_and_blocks() -> None:
    clock = FakeClock()
    sock = ScriptedSocket([None, None, None], clock=clock, timeout_advance_s=0.25)
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        duration_s=1.0,
        hard_timeout_s=5.0,
        idle_timeout_s=0.5,
        poll_s=0.25,
        min_packets=1,
        min_frames=1,
        clock=clock,
    )
    assert report["status"] == "blocked"
    assert report["observation"]["stop_reason"] == "idle_timeout"
    assert report["errors"][0]["code"] == "idle_timeout"
    assert adapter.closed is True


def test_latest_frame_gate_skips_real_classifier_and_returns_unknown() -> None:
    inner = FakeInnerClassifier()
    gate = LatestFrameClassifierGate(inner)
    with pytest.raises(ValueError, match="skip_reason"):
        gate.set_next_frame_classify(False)
    gate.set_next_frame_classify(False, "drained-older")
    skipped = gate.observe(b"\x00\x00\x00", 123.0)
    assert inner.calls == []
    assert gate.real_calls == 0
    assert gate.skipped_calls == 1
    assert skipped.timestamp_ms == 123.0
    assert skipped.page is ScreenPage.UNKNOWN
    assert skipped.ui_state is GameUiState.UNKNOWN
    assert skipped.confidence == 0.0
    assert skipped.evidence["reason"] == "latest-frame-skipped"
    assert skipped.evidence["scheduler_reason"] == "drained-older"
    gate.set_next_frame_classify(True)
    accepted = gate.observe(b"\x00\x00\x00", 456.0)
    assert len(inner.calls) == 1
    assert gate.real_calls == 1
    assert gate.skipped_calls == 1
    assert accepted.page is ScreenPage.LOBBY
    assert accepted.confidence == 0.91
    assert gate.stats()["real_calls"] == 1
    assert gate.stats()["skipped_calls"] == 1


def test_latest_frame_adapter_decodes_all_but_skips_older_classification() -> None:
    clock = FakeClock()
    raw_stream = b"".join(
        [
            _packet(500_000, b"cfg!", config=True),
            _packet(500_000, b"\x00\x00\x00\x01\x65key", key=True),
            _packet(510_000, b"\x00\x00\x00\x01\x41a"),
            _packet(520_000, b"\x00\x00\x00\x01\x41b"),
            _packet(530_000, b"\x00\x00\x00\x01\x41c"),
        ]
    )
    sock = ScriptedSocket(_chunks(raw_stream, 5), clock=clock)
    aligned = AlignedMonotonicClock(clock=clock)
    inner = FakeInnerClassifier()
    gate = LatestFrameClassifierGate(inner)
    inner_adapter = FakeGatedAdapter(gate)
    adapter = LatestFrameAdapter(
        inner_adapter,
        classifier_gate=gate,
        ready_check=sock.has_data,
    )
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        duration_s=0.05,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        max_packets=5,
        idle_timeout_s=1.0,
        poll_s=0.25,
        clock=clock,
    )
    assert inner_adapter.closed is True
    assert adapter.latest_only_enabled is True
    assert report["status"] == "ok"
    assert len(inner_adapter.raw_packets) == 5
    metas = [parse_video_packet_meta(raw[:12]) for raw in inner_adapter.raw_packets]
    assert [meta.is_config for meta in metas] == [True, False, False, False, False]
    assert [meta.is_key_frame for meta in metas] == [False, True, False, False, False]
    assert report["counts"]["frame_packets"] == 4
    assert report["counts"]["decoded_frames"] == 4
    assert report["counts"]["accepted_frames"] == 1
    assert report["counts"]["rejected_frames"] == 3
    assert report["counts"]["scheduler_skipped_frames"] == 3
    assert report["scheduler"]["enabled"] is True
    assert report["scheduler"]["skip_reason_counts"] == {"drained-older": 3}
    assert report["scheduler"]["skipped_outcome_reason_counts"] == {"unknown_state": 3}
    assert len(inner.calls) == 1
    assert gate.real_calls == 1
    assert gate.skipped_calls == 3
    assert report["packets"][1]["scheduler_skipped"] is True
    assert report["packets"][1]["scheduler_skip_reason"] == "drained-older"
    assert report["packets"][-1]["scheduler_skipped"] is False
    assert report["packets"][-1]["accepted"] is True
    assert report["final_classifier"]["index"] == 5
    assert report["final_classifier"]["observation"]["classifier_reason"] is None


def test_latest_frame_adapter_marks_config_non_frame_without_skipping_it() -> None:
    raw = _packet(1000, b"cfg", config=True)
    meta = parse_video_packet_meta(raw[:12])
    inner = FakeInnerClassifier()
    gate = LatestFrameClassifierGate(inner)
    inner_adapter = FakeGatedAdapter(gate)
    adapter = LatestFrameAdapter(
        inner_adapter,
        classifier_gate=gate,
        ready_check=lambda: True,
    )
    outcome = adapter.process_raw_packet(raw)
    assert meta.is_config is True
    assert outcome.kind is ScrcpyOutcomeKind.CONFIG
    assert adapter.last_scheduler_decision == {
        "skipped": False,
        "reason": "non-frame",
    }
    assert inner_adapter.raw_packets == [raw]
    assert inner.calls == []
    assert gate.skipped_calls == 0


def test_m3q_snapshot_probe_publishes_entity_free_accepted_world_snapshot() -> None:
    clock = FakeClock()
    raw_stream = b"".join(
        [
            _packet(500_000, b"cfg!", config=True),
            _packet(500_000, b"\x00\x00\x00\x01\x65key", key=True),
            _packet(510_000, b"\x00\x00\x00\x01\x41p"),
            _packet(520_000, b"\x00\x00\x00\x01\x41q"),
        ]
    )
    sock = ScriptedSocket(
        _chunks(raw_stream, 3),
        clock=clock,
        advance_per_recv_s=0.001,
    )
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned)
    snapshot_adapter = VisionSnapshotAdapter(max_age_ms=500, min_confidence=0.60)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        snapshot_adapter=snapshot_adapter,
        duration_s=0.05,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        max_packets=4,
        idle_timeout_s=1.0,
        poll_s=0.25,
        clock=clock,
    )
    assert adapter.closed is True
    assert report["status"] == "ok"
    assert report["blocked_reasons"] == []
    assert report["snapshot"]["enabled"] is True
    assert report["snapshot"]["config"] == {
        "max_age_ms": 500,
        "min_confidence": 0.6,
        "profile": None,
        "require_profile": False,
    }
    assert report["snapshot"]["counts"] == {
        "frames_expected": 3,
        "snapshots_total": 3,
        "accepted": 3,
        "rejected": 0,
        "missing": 0,
        "live_accepted_but_snapshot_rejected": 0,
        "scheduler_skipped": 0,
        "scheduler_skipped_snapshot_accepted": 0,
        "rejected_after_accepted": 0,
        "rejected_after_accepted_fail_closed": 0,
        "fail_closed_violations": 0,
        "error_count": 0,
    }
    assert report["snapshot"]["reason_counts"] == {"ok": 3}
    assert report["snapshot"]["ui_state_counts"] == {"lobby": 3}
    assert report["snapshot"]["accepted_ui_state_counts"] == {"lobby": 3}
    assert report["snapshot"]["provider_counts"] == {"vision": 3}
    assert report["snapshot"]["provider_verified_counts"] == {"false": 3}
    assert report["snapshot"]["stale_counts"] == {"false": 3}
    assert report["snapshot"]["mode_counts"] == {"unknown": 3}
    assert report["snapshot"]["entities_nonempty_count"] == 0
    assert report["snapshot"]["entities_max"] == 0
    assert report["snapshot"]["game_profile_present_count"] == 0
    assert report["snapshot"]["timestamp_ms"]["count"] == 3
    assert report["snapshot"]["accepted_timestamp_ms"]["max"] == 520.0
    assert report["snapshot"]["snapshot_age_ms"]["count"] == 3
    assert report["snapshot"]["snapshot_age_ms"]["min"] >= 0.0
    assert report["snapshot"]["snapshot_age_ms"]["max"] <= 10.0
    assert report["snapshot"]["accepted_snapshot_age_ms"]["min"] >= 0.0
    assert report["snapshot"]["accepted_snapshot_age_ms"]["max"] <= 10.0
    assert report["snapshot"]["generation_ms"]["count"] == 3
    assert report["packets"][0]["snapshot"] is None
    snapshot = report["packets"][1]["snapshot"]
    assert snapshot["accepted"] is True
    assert snapshot["ui_state"] == "lobby"
    assert snapshot["mode"] == "unknown"
    assert snapshot["game_profile_present"] is False
    assert snapshot["entity_count"] == 0
    assert snapshot["entities_empty"] is True
    assert snapshot["confidence"] == 0.9
    assert snapshot["provider"] == "vision"
    assert snapshot["provider_verified"] is False
    assert snapshot["stale"] is False
    assert snapshot["is_stale_at_max_age"] is False
    assert snapshot["is_fresh_at_max_age"] is True
    assert snapshot["timestamp_ms"] == 500
    assert snapshot["now_ms"] >= snapshot["timestamp_ms"]
    assert snapshot["now_ms"] - snapshot["timestamp_ms"] <= 10
    assert snapshot["snapshot_generation_ms"] >= 0.0
    assert snapshot["index"] == 2
    assert snapshot["scheduler_skipped"] is False
    assert snapshot["scheduler_skip_reason"] is None
    assert snapshot["live_accepted"] is True
    assert snapshot["outcome_reason"] == "ok"
    assert set(snapshot).isdisjoint(
        {"entities", "cells", "entity_uid", "coordinates", "uid"}
    )
    assert report["snapshot"]["last_accepted_snapshot"]["index"] == 4


def test_m3q_scheduler_skipped_frames_become_unknown_stale_not_accepted() -> None:
    clock = FakeClock()
    raw_stream = b"".join(
        [
            _packet(500_000, b"cfg!", config=True),
            _packet(500_000, b"\x00\x00\x00\x01\x65key", key=True),
            _packet(510_000, b"\x00\x00\x00\x01\x41a"),
            _packet(520_000, b"\x00\x00\x00\x01\x41b"),
            _packet(530_000, b"\x00\x00\x00\x01\x41c"),
        ]
    )
    sock = ScriptedSocket(_chunks(raw_stream, 5), clock=clock)
    aligned = AlignedMonotonicClock(clock=clock)
    inner = FakeInnerClassifier()
    gate = LatestFrameClassifierGate(inner)
    inner_adapter = FakeGatedAdapter(gate)
    adapter = LatestFrameAdapter(
        inner_adapter,
        classifier_gate=gate,
        ready_check=sock.has_data,
    )
    snapshot_adapter = VisionSnapshotAdapter(max_age_ms=500, min_confidence=0.60)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        snapshot_adapter=snapshot_adapter,
        duration_s=0.05,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        max_packets=5,
        idle_timeout_s=1.0,
        poll_s=0.25,
        clock=clock,
    )
    assert inner_adapter.closed is True
    assert report["status"] == "ok"
    assert report["counts"]["accepted_frames"] == 1
    assert report["counts"]["scheduler_skipped_frames"] == 3
    assert report["snapshot"]["counts"] == {
        "frames_expected": 4,
        "snapshots_total": 4,
        "accepted": 1,
        "rejected": 3,
        "missing": 0,
        "live_accepted_but_snapshot_rejected": 0,
        "scheduler_skipped": 3,
        "scheduler_skipped_snapshot_accepted": 0,
        "rejected_after_accepted": 0,
        "rejected_after_accepted_fail_closed": 0,
        "fail_closed_violations": 0,
        "error_count": 0,
    }
    assert report["snapshot"]["reason_counts"] == {"ok": 1, "unknown_state": 3}
    assert report["snapshot"]["ui_state_counts"] == {"lobby": 1, "unknown": 3}
    assert report["snapshot"]["accepted_ui_state_counts"] == {"lobby": 1}
    assert report["snapshot"]["stale_counts"] == {"false": 1, "true": 3}
    assert report["snapshot"]["provider_counts"] == {"vision": 4}
    assert report["snapshot"]["provider_verified_counts"] == {"false": 4}
    assert report["snapshot"]["mode_counts"] == {"unknown": 4}
    assert report["snapshot"]["entities_max"] == 0
    for packet in report["packets"][1:4]:
        snapshot = packet["snapshot"]
        assert snapshot["accepted"] is False
        assert snapshot["ui_state"] == "unknown"
        assert snapshot["stale"] is True
        assert snapshot["is_stale_at_max_age"] is True
        assert snapshot["is_fresh_at_max_age"] is False
        assert snapshot["confidence"] == 0.0
        assert snapshot["entity_count"] == 0
        assert snapshot["mode"] == "unknown"
        assert snapshot["provider"] == "vision"
        assert snapshot["provider_verified"] is False
        assert snapshot["scheduler_skipped"] is True
        assert snapshot["live_accepted"] is False
        assert snapshot["outcome_reason"] == "unknown_state"
        assert snapshot["timestamp_ms"] == packet["pts_ms"]


def test_m3q_rejected_after_accepted_never_leaks_previous_lobby() -> None:
    clock = FakeClock()
    raw_stream = b"".join(
        [
            _packet(500_000, b"cfg!", config=True),
            _packet(500_000, b"\x00\x00\x00\x01\x65key", key=True),
            _packet(510_000, b"\x00\x00\x00\x01\x41p"),
        ]
    )
    sock = ScriptedSocket(
        _chunks(raw_stream, 3),
        clock=clock,
        advance_per_recv_s=0.001,
    )
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned, accepted_sequence=[True, False])
    snapshot_adapter = VisionSnapshotAdapter(max_age_ms=500, min_confidence=0.60)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        snapshot_adapter=snapshot_adapter,
        duration_s=0.05,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        max_packets=3,
        idle_timeout_s=1.0,
        poll_s=0.25,
        clock=clock,
    )
    assert report["status"] == "ok"
    assert report["snapshot"]["counts"]["accepted"] == 1
    assert report["snapshot"]["counts"]["rejected"] == 1
    assert report["snapshot"]["counts"]["rejected_after_accepted"] == 1
    assert (
        report["snapshot"]["counts"]["rejected_after_accepted_fail_closed"] == 1
    )
    assert report["snapshot"]["counts"]["fail_closed_violations"] == 0
    first = report["packets"][1]["snapshot"]
    second = report["packets"][2]["snapshot"]
    assert first["accepted"] is True
    assert first["ui_state"] == "lobby"
    assert second["accepted"] is False
    assert second["ui_state"] == "unknown"
    assert second["stale"] is True
    assert second["confidence"] == 0.0
    assert second["entity_count"] == 0
    assert report["snapshot"]["last_snapshot"]["index"] == 3
    assert report["snapshot"]["last_snapshot"]["ui_state"] == "unknown"
    assert report["snapshot"]["last_accepted_snapshot"]["index"] == 2
    assert report["snapshot"]["last_accepted_snapshot"]["ui_state"] == "lobby"


@pytest.mark.parametrize(
    ("live_reason", "snapshot_reason"),
    [
        (LiveFrameReason.FRAME_STALE, "stale"),
        (LiveFrameReason.FUTURE_PTS, "future"),
        (LiveFrameReason.GEOMETRY_MISMATCH, "geometry"),
    ],
)
def test_m3q_rejected_live_frame_maps_to_unknown_stale_snapshot(
    live_reason: LiveFrameReason,
    snapshot_reason: str,
) -> None:
    observation = ScreenObservation(
        timestamp_ms=0.0,
        ui_state=GameUiState.LOBBY,
        page=ScreenPage.LOBBY,
        confidence=0.9,
        evidence={"reason": "synthetic_rule"},
    )
    live_result = LiveVisionFrameResult(
        pts_ms=0.0,
        now_ms=1000.0,
        frame_age_ms=10.0,
        width=1920,
        height=1080,
        observation=observation,
        accepted=False,
        reason=live_reason,
    )
    result = VisionSnapshotAdapter(max_age_ms=500, min_confidence=0.60).observe(
        live_result, now_ms=1000
    )
    assert result.accepted is False
    assert result.reason.value == snapshot_reason
    snapshot = result.snapshot
    assert snapshot.timestamp_ms == 0
    assert snapshot.ui_state is GameUiState.UNKNOWN
    assert snapshot.stale is True
    assert snapshot.confidence == 0.0
    assert snapshot.entities == []
    assert snapshot.mode == "unknown"
    assert snapshot.game_profile is None
    assert snapshot.provider.value == "vision"
    assert snapshot.provider_verified is False
    assert snapshot.is_stale(1000, 500) is True
    assert snapshot.is_fresh(1000, 500) is False


def test_m3q_snapshot_adapter_exception_fails_closed_and_blocks() -> None:
    clock = FakeClock()
    raw_stream = b"".join(
        [
            _packet(500_000, b"cfg!", config=True),
            _packet(500_000, b"\x00\x00\x00\x01\x65key", key=True),
            _packet(510_000, b"\x00\x00\x00\x01\x41p"),
        ]
    )
    sock = ScriptedSocket(_chunks(raw_stream, 3), clock=clock)
    aligned = AlignedMonotonicClock(clock=clock)
    adapter = FakeAdapter(aligned)
    report = run_vision_probe(
        sock,
        adapter=adapter,
        aligned_clock=aligned,
        snapshot_adapter=ExplodingSnapshotAdapter(),
        duration_s=0.05,
        hard_timeout_s=0.2,
        min_packets=2,
        min_frames=1,
        max_packets=3,
        idle_timeout_s=1.0,
        poll_s=0.25,
        clock=clock,
    )
    assert adapter.closed is True
    assert report["status"] == "blocked"
    assert "snapshot_integration_failure" in report["blocked_reasons"]
    assert report["snapshot"]["counts"]["frames_expected"] == 2
    assert report["snapshot"]["counts"]["snapshots_total"] == 2
    assert report["snapshot"]["counts"]["accepted"] == 0
    assert report["snapshot"]["counts"]["rejected"] == 0
    assert report["snapshot"]["counts"]["fail_closed_violations"] == 2
    assert report["snapshot"]["counts"]["error_count"] == 2
    assert report["snapshot"]["last_snapshot"] is None
    assert report["snapshot"]["last_accepted_snapshot"] is None
    codes = [error["code"] for error in report["errors"]]
    assert codes.count("snapshot_adapter_exception") == 2


def test_summarize_numbers_and_runtime_metadata_cleanup_flags() -> None:
    assert summarize_numbers([]) == {
        "count": 0,
        "min": None,
        "p50": None,
        "p95": None,
        "max": None,
    }
    summary = summarize_numbers([10.0, 20.0, 30.0, 40.0])
    assert summary["count"] == 4
    assert summary["min"] == 10.0
    assert summary["max"] == 40.0
    assert summary["p50"] == pytest.approx(25.0)
    assert math.isclose(summary["p95"], 38.5, rel_tol=0.0, abs_tol=1e-9)

    report: dict[str, Any] = {"status": "ok", "blocked_reasons": []}
    set_probe_runtime_metadata(
        report,
        adb_serial="emulator-5556",
        scrcpy_version="3.3.4",
        foreground_package="com.ztgame.bob",
        foreground_activity="activity",
        session_cleanup_error=None,
        control_socket_present=False,
    )
    assert report["environment"]["read_only_video"] is True
    assert report["environment"]["touch_input_sent"] == 0
    assert report["session_cleanup"]["closed"] is True

    failed: dict[str, Any] = {"status": "ok", "blocked_reasons": []}
    set_probe_runtime_metadata(
        failed,
        adb_serial="emulator-5556",
        scrcpy_version="3.3.4",
        foreground_package="com.ztgame.bob",
        foreground_activity="activity",
        session_cleanup_error="CleanupError: leftover",
        control_socket_present=False,
    )
    assert failed["status"] == "blocked"
    assert "session_cleanup_error" in failed["blocked_reasons"]
