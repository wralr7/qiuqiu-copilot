from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np
import pytest

from qiuqiu.runtime.voice_loop import VoiceAction, VoiceRuntime
from qiuqiu.runtime.voice_pipeline import (
    AudioChunk,
    RawSegment,
    VoicePipeline,
)
from qiuqiu.runtime.voice_service import (
    ServiceSnapshot,
    VoiceServiceError,
    VoiceServiceState,
    VoiceStreamService,
)
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.intents import IntentParser


class StopSpyBank:
    def __init__(self) -> None:
        self.stop_calls = 0
        self.stop_times: list[float] = []

    def get(self, phrase: str):
        return None

    def play_phrase(self, phrase: str, player=None):
        raise AssertionError("cache miss must not play")

    def stop(self, player=None) -> float:
        self.stop_calls += 1
        self.stop_times.append(time.perf_counter())
        return 0.0


class FakeSink:
    def __init__(self, *, fail_stop: bool = False, fail_dispatch: bool = False) -> None:
        self.dispatched: list = []
        self.stop_calls = 0
        self.stop_times: list[float] = []
        self.fail_stop = fail_stop
        self.fail_dispatch = fail_dispatch

    def dispatch(self, envelope) -> None:
        if self.fail_dispatch:
            raise RuntimeError("sink dispatch failed")
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1
        self.stop_times.append(time.perf_counter())
        if self.fail_stop:
            raise RuntimeError("sink stop failed")


def _make_runtime(*, fail_stop: bool = False, fail_dispatch: bool = False):
    sink = FakeSink(fail_stop=fail_stop, fail_dispatch=fail_dispatch)
    bank = StopSpyBank()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        parser=IntentParser(),
        cooldown_ms=0,
        min_interval_ms=0,
    )
    return runtime, sink, bank


class OneShotVAD:
    """Emits one scripted RawSegment on the first push, then none."""

    def __init__(
        self,
        segments: list[RawSegment] | None = None,
        *,
        raise_on_push: str | None = None,
    ) -> None:
        self._segments = list(segments or [])
        self._emitted = False
        self.raise_on_push = raise_on_push
        self.pending_samples = 0
        self.reset_calls = 0

    def push(self, samples: np.ndarray) -> list[RawSegment]:
        if self.raise_on_push is not None:
            raise RuntimeError(self.raise_on_push)
        if not self._emitted:
            self._emitted = True
            return self._segments
        return []

    def flush(self) -> list[RawSegment]:
        return []

    def reset(self) -> None:
        self.reset_calls += 1
        self.pending_samples = 0


def _segment(start: int = 0, end: int = 400) -> RawSegment:
    return RawSegment(
        start_sample=start,
        end_sample=end,
        ready_at_sample=end,
        samples=np.ones(max(1, end - start), dtype=np.float32),
    )


class FakeASR:
    def __init__(self, text: str = "你辅助", delay_s: float = 0.0) -> None:
        self.text = text
        self.delay_s = delay_s
        self.calls = 0
        self.received_lengths: list[int] = []

    def recognize_samples(self, samples, sample_rate: int = 16000) -> ASRResult:
        self.calls += 1
        self.received_lengths.append(len(np.asarray(samples)))
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.0,
            audio_duration_s=0.1,
            rtf=0.1,
        )


class BlockingASR:
    def __init__(self, text: str = "你辅助", timeout_s: float = 5.0) -> None:
        self.text = text
        self.timeout_s = timeout_s
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = 16000) -> ASRResult:
        self.calls += 1
        self.entered.set()
        self.release.wait(timeout=self.timeout_s)
        self.finished.set()
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.0,
            audio_duration_s=0.1,
            rtf=0.1,
        )


class RaisingASR:
    def __init__(self, message: str = "asr boom") -> None:
        self.message = message
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = 16000) -> ASRResult:
        self.calls += 1
        raise RuntimeError(self.message)


class FiniteSource:
    def __init__(self, chunks: list[AudioChunk]) -> None:
        self._chunks = list(chunks)
        self._lock = threading.Lock()
        self.read_calls = 0
        self.close_calls = 0
        self.closed_event = threading.Event()

    def read(self, timeout_s: float = 0.1) -> AudioChunk | None:
        with self._lock:
            self.read_calls += 1
            if self.close_calls > 0:
                return None
            if self._chunks:
                return self._chunks.pop(0)
            return None

    def close(self) -> None:
        with self._lock:
            self.close_calls += 1
        self.closed_event.set()


class LiveSource:
    """Live source: ``None`` is a read timeout while started, EOF after close."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._chunks: deque[AudioChunk] = deque()
        self._closed = False
        self.close_calls = 0
        self.read_calls = 0
        self.dropped_chunks = 0
        self.closed_event = threading.Event()

    @property
    def is_started(self) -> bool:
        with self._cond:
            return not self._closed

    def push(self, *chunks: AudioChunk) -> None:
        with self._cond:
            self._chunks.extend(chunks)
            self._cond.notify_all()

    def read(self, timeout_s: float = 0.1) -> AudioChunk | None:
        with self._cond:
            self.read_calls += 1
            if self._chunks:
                return self._chunks.popleft()
            if self._closed:
                return None
            self._cond.wait(timeout_s)
            if self._chunks:
                return self._chunks.popleft()
            return None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self.close_calls += 1
            self._cond.notify_all()
        self.closed_event.set()


class ErrorSource:
    def __init__(self) -> None:
        self.read_calls = 0
        self.close_calls = 0

    def read(self, timeout_s: float = 0.1) -> AudioChunk | None:
        self.read_calls += 1
        raise RuntimeError("source boom")

    def close(self) -> None:
        self.close_calls += 1


def _chunk(now_ms: int = 20, size: int = 320) -> AudioChunk:
    return AudioChunk(
        samples=(0.1 * np.ones(size, dtype=np.float32)),
        sample_rate=16000,
        now_ms=now_ms,
    )


def _pipeline(vad, asr, runtime) -> VoicePipeline:
    return VoicePipeline(
        vad=vad,
        asr=asr,
        runtime=runtime,
        segment_padding_ms=160,
        enable_stop_recheck=False,
    )


def _wait_until(predicate, timeout: float = 2.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def test_normal_finite_stream_dispatches_and_gracefully_stops() -> None:
    source = FiniteSource([_chunk(20), _chunk(40), _chunk(60)])
    asr = FakeASR("你辅助")
    runtime, sink, bank = _make_runtime()
    collected = []
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD([_segment()]), asr, runtime),
        source=source,
        queue_capacity=8,
        on_result=collected.append,
    )
    service.start()
    assert service.join(timeout=5.0) is True
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.stopped is True
    assert snap.running is False
    assert snap.stopping is False
    assert snap.halted is False
    assert snap.stop_requested is True
    assert snap.stop_reason == "source_exhausted"
    assert snap.received_chunks == 3
    assert snap.processed_chunks == 3
    assert snap.processed_segments == 1
    assert snap.dispatched_commands == 1
    assert snap.dropped_late_results == 0
    assert snap.queue_depth == 0
    assert 1 <= snap.queue_peak <= 8
    assert snap.last_error is None
    assert snap.source_closed is True
    assert snap.stop_duration_ms is not None and snap.stop_duration_ms >= 0.0
    assert snap.worker_alive is False
    assert snap.producer_alive is False
    assert len(collected) == 1
    assert collected[0].voice_result is not None
    assert collected[0].voice_result.action is VoiceAction.DISPATCH
    assert len(sink.dispatched) == 1
    assert sink.dispatched[0].intent == "switch_role_support"
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert source.close_calls == 1
    with pytest.raises(VoiceServiceError, match="cannot restart"):
        service.start()


def test_start_while_running_is_idempotent_noop() -> None:
    source = LiveSource()
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD(), FakeASR(), runtime), source=source
    )
    service.start()
    service.start()  # no-op while RUNNING
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.RUNNING
    assert snap.running is True
    assert snap.stop_requested is False
    assert service.request_stop("user") is True
    assert service.join(timeout=2.0) is True
    final = service.snapshot()
    assert final.state is VoiceServiceState.STOPPED
    assert final.stop_reason == "user"
    assert sink.stop_calls == 1
    assert bank.stop_calls == 1
    assert source.close_calls == 1


def test_slow_asr_request_stop_preempts_before_asr_returns_and_discards_late_dispatch() -> None:
    source = LiveSource()
    asr = BlockingASR("你辅助")
    runtime, sink, bank = _make_runtime()
    collected = []
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD([_segment()]), asr, runtime),
        source=source,
        queue_capacity=4,
        on_result=collected.append,
    )
    service.start()
    source.push(_chunk(20))
    assert asr.entered.wait(timeout=2.0) is True
    assert asr.finished.is_set() is False
    assert service.snapshot().running is True

    t0 = time.perf_counter()
    first = service.request_stop("user")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    stop_wall = time.perf_counter()
    assert first is True
    assert elapsed_ms < 500.0
    # request_stop returned while ASR is still blocked; sink/TTS are already stopped.
    assert asr.finished.is_set() is False
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert sink.stop_times[0] <= stop_wall
    assert bank.stop_times[0] <= stop_wall
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.stop_requested is True
    assert snap.stop_reason == "user"
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert snap.queue_depth == 0
    assert snap.dropped_late_results == 0  # ASR has not returned yet
    assert snap.dispatched_commands == 0
    assert sink.dispatched == []
    assert collected == []

    asr.release.set()
    assert service.join(timeout=2.0) is True
    assert asr.finished.is_set() is True
    final = service.snapshot()
    assert final.dropped_late_results >= 1
    assert final.processed_segments == 0
    assert final.dispatched_commands == 0
    assert sink.dispatched == []
    assert collected == []

    stop_calls = sink.stop_calls
    tts_calls = bank.stop_calls
    close_calls = source.close_calls
    assert service.request_stop("again") is False
    assert service.request_stop("again") is False
    assert sink.stop_calls == stop_calls
    assert bank.stop_calls == tts_calls
    assert source.close_calls == close_calls


def test_block_overflow_backpressure_never_drops_and_stop_wakes_producer() -> None:
    source = LiveSource()
    asr = BlockingASR("全喂我")
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD([_segment()]), asr, runtime),
        source=source,
        queue_capacity=2,
        overflow_policy="block",
    )
    service.start()
    source.push(_chunk(20))
    assert asr.entered.wait(timeout=2.0) is True
    total = 5
    for index in range(1, total):
        source.push(_chunk(20 + index * 20))
    assert _wait_until(
        lambda: (
            service.snapshot().queue_depth == 2
            and service.snapshot().queue_peak == 2
            and service.snapshot().received_chunks == 3
        ),
        timeout=2.0,
    )
    mid = service.snapshot()
    assert mid.state is VoiceServiceState.RUNNING
    assert mid.halted is False
    assert mid.received_chunks == 3  # 1 in-flight + 2 queued; one read waiting
    assert mid.queue_depth == 2
    assert mid.queue_peak == 2
    assert mid.dropped_late_results == 0
    assert source.close_calls == 0

    asr.release.set()
    assert _wait_until(
        lambda: service.snapshot().processed_chunks == total, timeout=3.0
    )
    done = service.snapshot()
    assert done.received_chunks == total
    assert done.processed_chunks == total
    assert done.processed_segments == 1
    assert done.queue_peak == 2
    assert done.queue_depth == 0
    assert done.halted is False
    assert service.request_stop("done") is True
    assert service.join(timeout=2.0) is True
    final = service.snapshot()
    assert final.state is VoiceServiceState.STOPPED
    assert final.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1 and bank.stop_calls >= 1
    assert sink.dispatched == []


def test_emergency_stop_overflow_policy_stops_while_asr_blocked() -> None:
    source = LiveSource()
    asr = BlockingASR("你辅助")
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD([_segment()]), asr, runtime),
        source=source,
        queue_capacity=1,
        overflow_policy="emergency_stop",
    )
    service.start()
    source.push(_chunk(20))
    assert asr.entered.wait(timeout=2.0) is True
    source.push(_chunk(40), _chunk(60), _chunk(80))
    assert service.wait_stopped(timeout=2.0) is True
    assert asr.finished.is_set() is False
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.halted is True
    assert snap.stop_reason == "queue_overflow"
    assert snap.last_error is not None and "queue_overflow" in snap.last_error
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert snap.queue_depth == 0
    assert snap.queue_peak == 1
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert sink.dispatched == []

    asr.release.set()
    assert service.join(timeout=2.0) is True
    final = service.snapshot()
    assert final.dropped_late_results >= 1
    assert final.dispatched_commands == 0
    assert sink.dispatched == []


def test_source_dropped_chunks_detection_fails_closed() -> None:
    source = LiveSource()
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD(), FakeASR("全喂我"), runtime),
        source=source,
        queue_capacity=4,
    )
    service.start()
    source.dropped_chunks = 2
    assert service.wait_stopped(timeout=2.0) is True
    snap = service.snapshot()
    assert snap.halted is True
    assert snap.stop_reason == "source_dropped_chunks"
    assert snap.last_error is not None and "dropped chunks" in snap.last_error
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert service.join(timeout=2.0) is True
    assert sink.dispatched == []


def test_never_started_stop_idempotent_and_no_restart() -> None:
    source = FiniteSource([])
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD(), FakeASR(), runtime), source=source
    )
    initial = service.snapshot()
    assert initial.state is VoiceServiceState.IDLE
    assert initial.running is False and initial.stopped is False
    assert service.request_stop("never_started") is True
    assert service.request_stop("again") is False
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.stopped is True
    assert snap.halted is False
    assert snap.stop_requested is True
    assert snap.stop_reason == "never_started"
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls == 1
    assert bank.stop_calls == 1
    assert service.join(timeout=0.5) is True
    with pytest.raises(VoiceServiceError, match="cannot restart"):
        service.start()


def test_concurrent_request_stop_one_winner_and_join_waits() -> None:
    source = LiveSource()
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD(), FakeASR(), runtime), source=source
    )
    service.start()
    assert _wait_until(lambda: service.snapshot().running, timeout=2.0)
    barrier = threading.Barrier(4)
    results: list[bool] = []
    result_lock = threading.Lock()
    threads: list[threading.Thread] = []

    def stopper(index: int) -> None:
        barrier.wait(timeout=2.0)
        value = service.request_stop(f"concurrent_{index}")
        with result_lock:
            results.append(value)

    for i in range(4):
        thread = threading.Thread(target=stopper, args=(i,))
        threads.append(thread)
        thread.start()
    join_result: list[bool] = []
    joiner = threading.Thread(target=lambda: join_result.append(service.join(timeout=3.0)))
    joiner.start()
    for thread in threads:
        thread.join(timeout=3.0)
        assert thread.is_alive() is False
    joiner.join(timeout=3.0)
    assert join_result == [True]
    assert results.count(True) == 1
    assert results.count(False) == 3
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.stop_reason is not None and snap.stop_reason.startswith("concurrent_")
    assert sink.stop_calls == 1
    assert bank.stop_calls == 1
    assert source.close_calls == 1
    assert service.wait_stopped(timeout=0.1) is True


def test_source_exception_fails_closed() -> None:
    source = ErrorSource()
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD(), FakeASR(), runtime), source=source
    )
    service.start()
    assert service.wait_stopped(timeout=2.0) is True
    assert service.join(timeout=2.0) is True
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.halted is True
    assert snap.stop_reason == "source_error"
    assert snap.last_error is not None and "source boom" in snap.last_error
    assert isinstance(service.last_exception, RuntimeError)
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert sink.dispatched == []


def test_asr_exception_fails_closed_no_dispatch() -> None:
    source = FiniteSource([_chunk(20)])
    runtime, sink, bank = _make_runtime()
    asr = RaisingASR("asr boom")
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD([_segment()]), asr, runtime), source=source
    )
    service.start()
    assert service.wait_stopped(timeout=2.0) is True
    assert service.join(timeout=2.0) is True
    snap = service.snapshot()
    assert snap.halted is True
    assert snap.stop_reason == "pipeline_error"
    assert snap.last_error is not None and "asr boom" in snap.last_error
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert sink.dispatched == []
    assert asr.calls == 1


def test_vad_exception_fails_closed() -> None:
    source = FiniteSource([_chunk(20)])
    runtime, sink, bank = _make_runtime()
    service = VoiceStreamService(
        pipeline=_pipeline(
            OneShotVAD(raise_on_push="vad boom"), FakeASR("你辅助"), runtime
        ),
        source=source,
    )
    service.start()
    assert service.wait_stopped(timeout=2.0) is True
    assert service.join(timeout=2.0) is True
    snap = service.snapshot()
    assert snap.halted is True
    assert snap.stop_reason == "pipeline_error"
    assert snap.last_error is not None and "vad boom" in snap.last_error
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert sink.dispatched == []


def test_runtime_error_result_halts_service() -> None:
    source = FiniteSource([_chunk(20)])
    runtime, sink, bank = _make_runtime(fail_dispatch=True)
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD([_segment()]), FakeASR("你辅助"), runtime),
        source=source,
    )
    service.start()
    assert service.wait_stopped(timeout=2.0) is True
    assert service.join(timeout=2.0) is True
    snap = service.snapshot()
    assert snap.halted is True
    assert snap.stop_reason == "runtime_error"
    assert snap.last_error is not None and "runtime error" in snap.last_error
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1
    assert bank.stop_calls >= 1
    assert sink.dispatched == []


def test_stop_path_errors_recorded_and_halted() -> None:
    source = FiniteSource([])
    runtime, sink, bank = _make_runtime(fail_stop=True)
    service = VoiceStreamService(
        pipeline=_pipeline(OneShotVAD(), FakeASR(), runtime), source=source
    )
    assert service.request_stop("user") is True
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.halted is True
    assert snap.last_error is not None and "sink stop failed" in snap.last_error
    assert sink.stop_calls == 1
    assert bank.stop_calls == 1
    assert source.close_calls == 1


def test_context_manager_and_snapshot_during_concurrent_stream() -> None:
    source = FiniteSource([_chunk(20), _chunk(40), _chunk(60)])
    runtime, sink, bank = _make_runtime()
    collected: list = []
    snapshots: list[ServiceSnapshot] = []
    with VoiceStreamService(
        pipeline=_pipeline(
            OneShotVAD([_segment()]), FakeASR("全喂我", delay_s=0.002), runtime
        ),
        source=source,
        queue_capacity=4,
        on_result=collected.append,
    ) as service:
        assert service.snapshot().running is True
        assert service.wait_stopped(timeout=3.0) is True
        for _ in range(50):
            snapshots.append(service.snapshot())
        assert service.join(timeout=2.0) is True
    final = service.snapshot()
    assert final.state is VoiceServiceState.STOPPED
    assert final.halted is False
    assert final.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls >= 1 and bank.stop_calls >= 1
    assert len(collected) == 1
    assert collected[0].voice_result is not None
    assert collected[0].voice_result.action is VoiceAction.CLARIFICATION
    assert sink.dispatched == []
    for snap in snapshots:
        assert snap.running is (snap.state is VoiceServiceState.RUNNING)
        assert snap.stopping is (snap.state is VoiceServiceState.STOPPING)
        assert snap.stopped is (snap.state is VoiceServiceState.STOPPED)
        assert 0 <= snap.queue_depth <= snap.queue_capacity
        assert 0 <= snap.queue_peak <= snap.queue_capacity
        assert snap.processed_chunks <= snap.received_chunks


def test_validation_errors() -> None:
    runtime, _, _ = _make_runtime()
    pipeline = _pipeline(OneShotVAD(), FakeASR(), runtime)
    source = FiniteSource([])
    with pytest.raises(ValueError):
        VoiceStreamService(pipeline=pipeline, source=source, queue_capacity=0)
    with pytest.raises(ValueError):
        VoiceStreamService(pipeline=pipeline, source=source, queue_capacity=True)
    with pytest.raises(ValueError):
        VoiceStreamService(
            pipeline=pipeline, source=source, overflow_policy="drop_oldest"
        )
    with pytest.raises(ValueError):
        VoiceStreamService(pipeline=pipeline, source=source, read_timeout_s=0)
    with pytest.raises(TypeError):
        VoiceStreamService(
            pipeline=pipeline, source=source, on_result="not-callable"  # type: ignore[arg-type]
        )
    with pytest.raises(VoiceServiceError):
        VoiceStreamService(pipeline=None, source=source)  # type: ignore[arg-type]
