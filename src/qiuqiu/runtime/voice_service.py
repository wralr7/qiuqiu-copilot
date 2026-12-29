"""Long-running local voice stream service with preemptive external stop.

``VoiceStreamService`` runs two daemon threads:

* **producer**: pulls :class:`AudioChunk` blocks from an injected
  :class:`AudioChunkSource`, enforces monotonic ``now_ms`` and enqueues them
  into a bounded condition-variable queue;
* **worker**: dequeues blocks and feeds the existing synchronous
  :class:`VoicePipeline` (VAD -> ASR -> VoiceRuntime).

``request_stop()`` is safe to call from any thread, including while the worker
is blocked in slow ASR. It sets the stop flag/event, wakes the queue, closes the
audio source, clears pending buffers via ``pipeline.stop()`` and runs the
runtime stop path (``sink.stop_all`` + TTS stop) **without waiting for ASR**.
Late ASR results returned after stop are discarded and never dispatched.

Queue overflow policy is fail-closed and configurable:

* ``"block"`` (default): producer waits for space; no audio chunk is dropped
  by the service (backpressure). Stop wakes the producer immediately.
* ``"emergency_stop"``: a full queue triggers an immediate emergency stop
  with ``stop_reason="queue_overflow"`` (the unqueued chunk is irrelevant
  because stop is already being executed).

The service only orchestrates capture/scheduling/stop; all intent gates and
actions remain inside ``VoiceRuntime`` / ``CommandSink``.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, Self, runtime_checkable

import numpy as np

from qiuqiu.runtime.voice_loop import VoiceAction
from qiuqiu.runtime.voice_pipeline import (
    AudioChunk,
    PipelineResult,
    PipelineStopResult,
    VoicePipeline,
    VoicePipelineError,
)

__all__ = [
    "AudioChunkSource",
    "ServiceSnapshot",
    "VoiceServiceError",
    "VoiceServiceState",
    "VoiceStreamService",
]


class VoiceServiceError(RuntimeError):
    """Raised for invalid service configuration or illegal lifecycle calls."""


@runtime_checkable
class AudioChunkSource(Protocol):
    """Chunk source with bounded read; ``None`` means EOF or read timeout."""

    def read(self, timeout_s: float = 0.1) -> AudioChunk | None: ...

    def close(self) -> None: ...


class VoiceServiceState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


@dataclass(frozen=True)
class ServiceSnapshot:
    state: VoiceServiceState
    running: bool
    stopping: bool
    stopped: bool
    halted: bool
    stop_requested: bool
    stop_reason: str | None
    received_chunks: int
    processed_chunks: int
    processed_segments: int
    dispatched_commands: int
    dropped_late_results: int
    queue_depth: int
    queue_peak: int
    queue_capacity: int
    last_error: str | None
    source_closed: bool
    stop_duration_ms: float | None
    worker_alive: bool
    producer_alive: bool


@dataclass(frozen=True)
class _QueueItem:
    samples: np.ndarray
    sample_rate: int
    now_ms: int


def _require_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return value


class VoiceStreamService:
    """Background producer/worker service around a synchronous VoicePipeline."""

    def __init__(
        self,
        *,
        pipeline: VoicePipeline,
        source: AudioChunkSource,
        queue_capacity: int = 16,
        overflow_policy: str = "block",
        read_timeout_s: float = 0.1,
        check_source_drops: bool = True,
        on_result: Callable[[PipelineResult], None] | None = None,
    ) -> None:
        if pipeline is None or source is None:
            raise VoiceServiceError("pipeline and source are required")
        self._queue_capacity = _require_positive_int(
            "queue_capacity", queue_capacity
        )
        if overflow_policy not in ("block", "emergency_stop"):
            raise ValueError(
                "overflow_policy must be 'block' or 'emergency_stop'"
            )
        if (
            isinstance(read_timeout_s, bool)
            or not isinstance(read_timeout_s, (int, float))
            or not math.isfinite(float(read_timeout_s))
            or float(read_timeout_s) <= 0.0
        ):
            raise ValueError("read_timeout_s must be a positive finite number")
        if on_result is not None and not callable(on_result):
            raise TypeError("on_result must be callable or None")
        self._pipeline = pipeline
        self._source = source
        self._overflow_policy = overflow_policy
        self._read_timeout_s = float(read_timeout_s)
        self._check_source_drops = bool(check_source_drops)
        self._on_result = on_result

        self._cond = threading.Condition()
        self._queue: deque[_QueueItem] = deque()
        self._state = VoiceServiceState.IDLE
        self._halted = False
        self._last_error: str | None = None
        self._last_exception: BaseException | None = None
        self._stop_reason: str | None = None
        self._stop_requested = False
        self._stop_event = threading.Event()
        self._stop_done = threading.Event()
        self._stop_owner: int | None = None
        self._source_eof = False
        self._source_closed = False
        self._received_chunks = 0
        self._processed_chunks = 0
        self._processed_segments = 0
        self._dispatched_commands = 0
        self._dropped_late_results = 0
        self._queue_peak = 0
        self._last_now_ms: int | None = None
        self._stop_duration_ms: float | None = None
        self._pipeline_stop_result: PipelineStopResult | None = None
        self._producer_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self._initial_source_dropped = self._source_dropped_chunks()

    # -- read-only state ---------------------------------------------------

    def snapshot(self) -> ServiceSnapshot:
        with self._cond:
            state = self._state
            producer_alive = bool(
                self._producer_thread is not None
                and self._producer_thread.is_alive()
            )
            worker_alive = bool(
                self._worker_thread is not None
                and self._worker_thread.is_alive()
            )
            return ServiceSnapshot(
                state=state,
                running=state is VoiceServiceState.RUNNING,
                stopping=state is VoiceServiceState.STOPPING,
                stopped=state is VoiceServiceState.STOPPED,
                halted=self._halted,
                stop_requested=self._stop_requested,
                stop_reason=self._stop_reason,
                received_chunks=self._received_chunks,
                processed_chunks=self._processed_chunks,
                processed_segments=self._processed_segments,
                dispatched_commands=self._dispatched_commands,
                dropped_late_results=self._dropped_late_results,
                queue_depth=len(self._queue),
                queue_peak=self._queue_peak,
                queue_capacity=self._queue_capacity,
                last_error=self._last_error,
                source_closed=self._source_closed,
                stop_duration_ms=self._stop_duration_ms,
                worker_alive=worker_alive,
                producer_alive=producer_alive,
            )

    @property
    def state(self) -> VoiceServiceState:
        with self._cond:
            return self._state

    @property
    def halted(self) -> bool:
        with self._cond:
            return self._halted

    @property
    def last_error(self) -> str | None:
        with self._cond:
            return self._last_error

    @property
    def last_exception(self) -> BaseException | None:
        with self._cond:
            return self._last_exception

    @property
    def stop_reason(self) -> str | None:
        with self._cond:
            return self._stop_reason

    @property
    def pipeline_stop_result(self) -> PipelineStopResult | None:
        with self._cond:
            return self._pipeline_stop_result

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        with self._cond:
            if self._state is VoiceServiceState.RUNNING:
                return
            if self._state in (
                VoiceServiceState.STOPPING,
                VoiceServiceState.STOPPED,
            ):
                raise VoiceServiceError(
                    "cannot restart a stopped VoiceStreamService; create a new instance"
                )
            if self._state is not VoiceServiceState.IDLE:
                raise VoiceServiceError(
                    f"cannot start service from state {self._state.value}"
                )
            self._state = VoiceServiceState.RUNNING
            self._producer_thread = threading.Thread(
                target=self._producer_main,
                name="voice-stream-producer",
                daemon=True,
            )
            self._worker_thread = threading.Thread(
                target=self._worker_main,
                name="voice-stream-worker",
                daemon=True,
            )
            producer = self._producer_thread
            worker = self._worker_thread
        producer.start()
        worker.start()

    def request_stop(self, reason: str = "user") -> bool:
        """Preemptively stop sink/TTS/source without waiting for slow ASR.

        Returns True for the caller that initiated the stop, False for
        repeated/concurrent calls (which wait until the stop path finished).
        """
        t0 = time.perf_counter()
        reason_text = str(reason) if str(reason).strip() else "stop"
        with self._cond:
            if self._stop_requested:
                first = False
                same_thread = self._stop_owner == threading.get_ident()
            else:
                first = True
                same_thread = False
                self._stop_requested = True
                self._stop_owner = threading.get_ident()
                self._stop_reason = reason_text
                self._stop_event.set()
                if self._state in (
                    VoiceServiceState.IDLE,
                    VoiceServiceState.RUNNING,
                ):
                    self._state = VoiceServiceState.STOPPING
                self._queue.clear()
                self._cond.notify_all()
            now_ms = self._last_now_ms if self._last_now_ms is not None else 0
        if not first:
            if not same_thread:
                self._stop_done.wait(timeout=5.0)
            return False

        errors: list[str] = []
        stop_result: PipelineStopResult | None = None
        try:
            stop_result = self._pipeline.stop(now_ms)
        except Exception as exc:  # noqa: BLE001 - still close source below
            errors.append(f"pipeline.stop: {type(exc).__name__}: {exc}")
        if stop_result is not None and stop_result.errors:
            errors.extend(stop_result.errors)
        if stop_result is not None:
            runtime_stop = stop_result.runtime_result
            if runtime_stop is not None and runtime_stop.errors:
                # A failed runtime stop path (e.g. sink.stop_all raised) means
                # the hard stop could not be confirmed: record it and halt.
                errors.extend(runtime_stop.errors)
        with self._cond:
            already_closed = self._source_closed
        source_closed_now = False
        if not already_closed:
            try:
                self._source.close()
                source_closed_now = True
            except Exception as exc:  # noqa: BLE001 - report close failure
                errors.append(f"source.close: {type(exc).__name__}: {exc}")
        with self._cond:
            self._source_closed = self._source_closed or source_closed_now
            if errors:
                self._halted = True
                message = "; ".join(errors)
                self._last_error = (
                    f"{self._last_error}; {message}"
                    if self._last_error
                    else message
                )
            self._pipeline_stop_result = stop_result
            self._stop_duration_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self._state = VoiceServiceState.STOPPED
            self._cond.notify_all()
            self._stop_done.set()
        return True

    def wait_stopped(self, timeout: float | None = None) -> bool:
        return self._stop_done.wait(timeout=timeout)

    def join(self, timeout: float | None = None) -> bool:
        """Wait for producer/worker threads; returns True when both exited."""
        threads = [
            thread
            for thread in (self._producer_thread, self._worker_thread)
            if thread is not None and thread is not threading.current_thread()
        ]
        if not threads:
            return True
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        for thread in threads:
            if deadline is None:
                thread.join()
            else:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in threads)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.request_stop("context_exit")
        self.join(timeout=5.0)
        return False

    # -- source helpers ----------------------------------------------------

    def _read_source(self) -> AudioChunk | None:
        try:
            return self._source.read(timeout_s=self._read_timeout_s)
        except TypeError:
            return self._source.read()

    def _source_is_live(self) -> bool:
        started = getattr(self._source, "is_started", False)
        return bool(started)

    def _source_dropped_chunks(self) -> int | None:
        value = getattr(self._source, "dropped_chunks", None)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    # -- producer ----------------------------------------------------------

    def _producer_main(self) -> None:
        try:
            while not self._stop_event.is_set():
                if self._check_source_drops:
                    dropped = self._source_dropped_chunks()
                    if (
                        dropped is not None
                        and dropped > self._initial_source_dropped
                    ):
                        self._fail(
                            f"source dropped chunks: {dropped} > "
                            f"{self._initial_source_dropped}",
                            reason="source_dropped_chunks",
                        )
                        return
                chunk = self._read_source()
                if self._stop_event.is_set():
                    return
                if chunk is None:
                    if self._source_is_live():
                        continue
                    with self._cond:
                        self._source_eof = True
                        self._cond.notify_all()
                    return
                if not isinstance(chunk, AudioChunk):
                    raise TypeError("source.read() must return AudioChunk or None")
                samples = np.asarray(chunk.samples, dtype=np.float32).reshape(-1)
                sample_rate = int(chunk.sample_rate)
                raw_now = chunk.now_ms
                if (
                    isinstance(raw_now, bool)
                    or not isinstance(raw_now, int)
                    or raw_now < 0
                ):
                    raise ValueError("chunk.now_ms must be an integer >= 0")
                overflow_reason: str | None = None
                with self._cond:
                    if self._stop_event.is_set():
                        return
                    if self._last_now_ms is not None and raw_now < self._last_now_ms:
                        now_ms = self._last_now_ms
                    else:
                        now_ms = raw_now
                    self._last_now_ms = now_ms
                    item = _QueueItem(
                        samples=samples, sample_rate=sample_rate, now_ms=now_ms
                    )
                    while (
                        len(self._queue) >= self._queue_capacity
                        and not self._stop_event.is_set()
                    ):
                        if self._overflow_policy == "emergency_stop":
                            overflow_reason = "queue_overflow"
                            break
                        self._cond.wait(
                            timeout=min(self._read_timeout_s, 0.05)
                        )
                        if self._check_source_drops:
                            dropped = self._source_dropped_chunks()
                            if (
                                dropped is not None
                                and dropped > self._initial_source_dropped
                            ):
                                overflow_reason = "source_dropped_chunks"
                                break
                    if not self._stop_event.is_set() and overflow_reason is None:
                        self._queue.append(item)
                        self._received_chunks += 1
                        self._queue_peak = max(
                            self._queue_peak, len(self._queue)
                        )
                        self._cond.notify_all()
                if overflow_reason is not None:
                    self._fail(
                        f"queue/source overflow: {overflow_reason}",
                        reason=overflow_reason,
                    )
                    return
        except Exception as exc:  # noqa: BLE001 - record and fail closed
            if not self._stop_event.is_set():
                self._fail(
                    f"source: {type(exc).__name__}: {exc}",
                    exc,
                    reason="source_error",
                )

    # -- worker ------------------------------------------------------------

    def _worker_main(self) -> None:
        try:
            while True:
                with self._cond:
                    while (
                        not self._queue
                        and not self._stop_event.is_set()
                        and not self._source_eof
                    ):
                        self._cond.wait(timeout=0.1)
                    if self._stop_event.is_set():
                        break
                    if not self._queue and self._source_eof:
                        break
                    item = self._queue.popleft()
                    self._processed_chunks += 1
                    self._cond.notify_all()
                if self._stop_event.is_set():
                    break
                try:
                    results = self._pipeline.feed(
                        item.samples, item.sample_rate, item.now_ms
                    )
                except VoicePipelineError:
                    if self._stop_event.is_set():
                        break
                    raise
                with self._cond:
                    stopped = self._stop_event.is_set()
                if stopped:
                    with self._cond:
                        self._dropped_late_results += len(results)
                    break
                if self._handle_results(results):
                    break
                if self._pipeline.is_failed:
                    self._fail(
                        f"pipeline halted: {self._pipeline.last_error}",
                        reason="pipeline_error",
                    )
                    break

            if not self._stop_event.is_set() and self._source_eof:
                try:
                    results = self._pipeline.flush()
                except VoicePipelineError as exc:
                    if not self._stop_event.is_set():
                        self._fail(
                            f"pipeline flush: {type(exc).__name__}: {exc}",
                            exc,
                            reason="pipeline_error",
                        )
                    return
                with self._cond:
                    stopped = self._stop_event.is_set()
                if stopped:
                    with self._cond:
                        self._dropped_late_results += len(results)
                    return
                if self._handle_results(results):
                    return
                if not self._stop_event.is_set():
                    self.request_stop("source_exhausted")
        except VoicePipelineError as exc:
            if not self._stop_event.is_set():
                self._fail(
                    f"pipeline: {type(exc).__name__}: {exc}",
                    exc,
                    reason="pipeline_error",
                )
        except Exception as exc:  # noqa: BLE001 - fail closed on worker errors
            if not self._stop_event.is_set():
                self._fail(
                    f"worker: {type(exc).__name__}: {exc}",
                    exc,
                    reason="worker_error",
                )

    def _handle_results(self, results: tuple[PipelineResult, ...]) -> bool:
        """Account results; returns True if a failure halted the service."""
        total = len(results)
        for index, result in enumerate(results):
            with self._cond:
                if self._stop_event.is_set():
                    self._dropped_late_results += total - index
                    return False
            if result.error is not None:
                with self._cond:
                    if self._stop_event.is_set():
                        self._dropped_late_results += total - index
                        return False
                self._fail(
                    f"pipeline result error: {result.error}",
                    reason="pipeline_error",
                )
                return True
            voice = result.voice_result
            action = voice.action if voice is not None else None
            if action is VoiceAction.ERROR:
                detail = "; ".join(voice.errors) if voice is not None else ""
                self._fail(
                    f"runtime error: {detail or 'unknown'}",
                    reason="runtime_error",
                )
                return True
            with self._cond:
                if self._stop_event.is_set():
                    self._dropped_late_results += total - index
                    return False
                self._processed_segments += 1
                if action is VoiceAction.DISPATCH:
                    self._dispatched_commands += 1
            if self._on_result is not None:
                self._on_result(result)
        return False

    # -- failure -----------------------------------------------------------

    def _fail(
        self,
        message: str,
        exc: BaseException | None = None,
        *,
        reason: str = "error",
    ) -> None:
        with self._cond:
            self._halted = True
            if exc is not None and self._last_exception is None:
                self._last_exception = exc
            if self._last_error is None:
                self._last_error = message
            else:
                self._last_error = f"{self._last_error}; {message}"
        self.request_stop(reason)
