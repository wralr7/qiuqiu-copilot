"""Streaming PC voice pipeline: audio -> VAD -> ASR -> VoiceRuntime.

The pipeline is synchronous and device-independent by default. Callers feed
16 kHz (or other-rate, resampled per chunk) samples with ``feed(samples,
sample_rate, now_ms)`` or attach a fake/real ``AudioSource`` and call
``pump_source()``. ``flush()`` finalizes the current turn and ``stop()``
synchronously preempts everything: it clears pending VAD segments/audio,
calls the VoiceRuntime stop path (sink + TTS stop), and closes the audio
source.

Silero VAD is fed exactly 512-sample windows across arbitrary chunk sizes so
streaming segments match the offline ``SileroVAD.process`` baseline. An
energy fallback with identical frame boundaries is included.

Exceptions are fail-closed: VAD errors halt the pipeline after an emergency
``stop``; ASR/runtime errors emit an error result, run the runtime stop path
(``sink.stop_all`` + TTS stop), and halt further processing until stopped.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import numpy as np

from qiuqiu.runtime.voice_loop import VoiceRuntimeResult
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.audio_io import TARGET_SAMPLE_RATE, resample
from qiuqiu.speech.intents import IntentParser, normalize_command_text
from qiuqiu.speech.vad import (
    EnergyVADConfig,
    VADConfig,
    VADError,
    verify_vad_model,
)

__all__ = [
    "AudioChunk",
    "AudioSource",
    "PipelineResult",
    "PipelineStopResult",
    "SoundDeviceAudioSource",
    "StreamingEnergyVAD",
    "StreamingSileroVAD",
    "VoicePipeline",
    "VoicePipelineError",
]

SR = TARGET_SAMPLE_RATE


class VoicePipelineError(RuntimeError):
    """Raised for invalid pipeline wiring, stopped/halted use or VAD errors."""


@runtime_checkable
class Recognizer(Protocol):
    def recognize_samples(
        self, samples: np.ndarray | Sequence[float], sample_rate: int = SR
    ) -> ASRResult: ...


@runtime_checkable
class RuntimeLike(Protocol):
    def handle_transcript(self, text: str, now_ms: int) -> VoiceRuntimeResult: ...


@runtime_checkable
class StreamingVAD(Protocol):
    @property
    def pending_samples(self) -> int: ...

    def push(self, samples: np.ndarray) -> list[RawSegment]: ...

    def flush(self) -> list[RawSegment]: ...

    def reset(self) -> None: ...


@runtime_checkable
class AudioSource(Protocol):
    def read(self) -> AudioChunk | None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class RawSegment:
    start_sample: int
    end_sample: int
    ready_at_sample: int
    samples: np.ndarray


@dataclass(frozen=True)
class AudioChunk:
    samples: np.ndarray
    sample_rate: int
    now_ms: int


@dataclass(frozen=True)
class PipelineResult:
    segment_index: int
    start_sample: int
    end_sample: int
    ready_at_sample: int
    asr_start_sample: int
    asr_end_sample: int
    segment_padding_ms: int
    start_ms: float
    end_ms: float
    vad_ready_sample_ms: float
    ready_at_ms: float
    segment_end_at_ms: float
    vad_lag_ms: float
    asr_ms: float
    decision_ms: float
    e2e_latency_ms: float
    asr_text: str | None
    voice_result: VoiceRuntimeResult | None
    error: str | None = None
    primary_asr_text: str | None = None
    stop_recheck_used: bool = False
    stop_recheck_text: str | None = None
    stop_recheck_ms: float = 0.0


@dataclass(frozen=True)
class PipelineStopResult:
    runtime_result: VoiceRuntimeResult | None
    cleared_segments: int
    cleared_audio_samples: int
    source_closed: bool
    errors: tuple[str, ...] = ()


def _validate_now(value: object, name: str = "now_ms") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0")
    return value


def _validate_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return value


def _validate_nonnegative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0")
    return value


class _AudioHistory:
    """Bounded rolling buffer of the current turn's 16 kHz samples."""

    def __init__(self, capacity_samples: int) -> None:
        self._capacity = max(1, int(capacity_samples))
        self._chunks: deque[np.ndarray] = deque()
        self._start = 0
        self._end = 0

    @property
    def total_samples(self) -> int:
        return self._end - self._start

    def append(self, samples: np.ndarray) -> None:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return
        self._chunks.append(x.copy())
        self._end += len(x)
        while self._end - self._start > self._capacity and self._chunks:
            first = self._chunks[0]
            excess = (self._end - self._start) - self._capacity
            if len(first) <= excess:
                self._chunks.popleft()
                self._start += len(first)
            else:
                self._chunks[0] = first[excess:].copy()
                self._start += excess

    def slice(self, start_sample: int, end_sample: int) -> np.ndarray:
        a = max(self._start, int(start_sample))
        b = min(self._end, int(end_sample))
        if b <= a:
            return np.zeros(0, dtype=np.float32)
        parts: list[np.ndarray] = []
        cursor = self._start
        for chunk in self._chunks:
            chunk_start = cursor
            chunk_end = cursor + len(chunk)
            cursor = chunk_end
            if chunk_end <= a:
                continue
            if chunk_start >= b:
                break
            lo = max(a, chunk_start) - chunk_start
            hi = min(b, chunk_end) - chunk_start
            parts.append(chunk[lo:hi])
        if not parts:
            return np.zeros(0, dtype=np.float32)
        return np.ascontiguousarray(np.concatenate(parts), dtype=np.float32)

    def reset(self) -> None:
        self._chunks.clear()
        self._start = 0
        self._end = 0


def _default_silero_detector_factory(config: VADConfig) -> Any:
    try:
        import sherpa_onnx
    except Exception as exc:  # pragma: no cover - depends on environment
        raise VADError(
            "sherpa-onnx is not installed; run: uv pip install --python "
            ".venv/Scripts/python.exe -r requirements-voice.txt"
        ) from exc
    try:
        model_config = sherpa_onnx.VadModelConfig()
        model_config.silero_vad.model = str(config.model_path)
        model_config.silero_vad.threshold = float(config.threshold)
        model_config.silero_vad.min_silence_duration = float(
            config.min_silence_duration
        )
        model_config.silero_vad.min_speech_duration = float(
            config.min_speech_duration
        )
        model_config.silero_vad.max_speech_duration = float(
            config.max_speech_duration
        )
        model_config.silero_vad.window_size = int(config.window_size)
        model_config.sample_rate = int(config.sample_rate)
        model_config.num_threads = int(config.num_threads)
        model_config.provider = config.provider
        if not model_config.validate():  # pragma: no cover - pybind bool
            raise VADError("invalid Silero VAD model configuration")
        return sherpa_onnx.VoiceActivityDetector(
            model_config, config.buffer_size_in_seconds
        )
    except VADError:
        raise
    except Exception as exc:  # pragma: no cover - pybind error text varies
        raise VADError(f"failed to initialise Silero VAD: {exc}") from exc


class StreamingSileroVAD:
    """Incremental Silero VAD with exact 512-sample window accumulation."""

    def __init__(
        self,
        config: VADConfig | None = None,
        *,
        detector_factory: Callable[[VADConfig], Any] | None = None,
        model_report: dict | None = None,
    ) -> None:
        self.config = config or VADConfig()
        self._factory = detector_factory or _default_silero_detector_factory
        self._detector: Any = None
        self._model_report: dict | None = model_report
        self.verify_ms: float | None = None
        self.load_ms: float | None = None
        self._remainder = np.zeros(0, dtype=np.float32)
        self._fed_actual = 0

    @property
    def is_loaded(self) -> bool:
        return self._detector is not None

    @property
    def model_info(self) -> dict | None:
        return self._model_report

    @property
    def pending_samples(self) -> int:
        return len(self._remainder)

    def load(self) -> float:
        if self._detector is not None:
            return float(self.load_ms or 0.0)
        if self._model_report is None:
            t0 = time.perf_counter()
            self._model_report = verify_vad_model(
                self.config.model_path, verify_hash=self.config.verify_hash
            )
            self.verify_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        try:
            self._detector = self._factory(self.config)
        except VADError:
            raise
        except Exception as exc:
            raise VADError(f"failed to initialise Silero VAD: {exc}") from exc
        self.load_ms = (time.perf_counter() - t0) * 1000.0
        return self.load_ms

    def _collect(self, ready_at_sample: int, out: list[RawSegment]) -> None:
        while not self._detector.empty():
            segment = self._detector.front
            samples = np.asarray(segment.samples, dtype=np.float32).reshape(-1)
            start = int(segment.start)
            out.append(
                RawSegment(
                    start_sample=start,
                    end_sample=start + len(samples),
                    ready_at_sample=ready_at_sample,
                    samples=samples,
                )
            )
            self._detector.pop()

    def push(self, samples: np.ndarray | Sequence[float]) -> list[RawSegment]:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return []
        if self._detector is None:
            self.load()
        buf = x.copy() if self._remainder.size == 0 else np.concatenate(
            [self._remainder, x]
        )
        window = int(self.config.window_size)
        out: list[RawSegment] = []
        offset = 0
        total = len(buf)
        while total - offset >= window:
            chunk = np.ascontiguousarray(buf[offset : offset + window])
            self._detector.accept_waveform(chunk)
            self._fed_actual += window
            offset += window
            self._collect(self._fed_actual, out)
        self._remainder = (
            np.ascontiguousarray(buf[offset:])
            if offset < total
            else np.zeros(0, dtype=np.float32)
        )
        return out

    def flush(self) -> list[RawSegment]:
        if self._detector is None:
            return []
        out: list[RawSegment] = []
        window = int(self.config.window_size)
        actual_total = self._fed_actual + int(self._remainder.size)
        if self._remainder.size:
            padded = np.pad(self._remainder, (0, window - self._remainder.size))
            self._detector.accept_waveform(np.ascontiguousarray(padded))
            self._collect(actual_total, out)
            self._remainder = np.zeros(0, dtype=np.float32)
        self._detector.flush()
        self._collect(actual_total, out)
        self._detector.reset()
        self._fed_actual = 0
        return out

    def reset(self) -> None:
        if self._detector is not None:
            self._detector.reset()
        self._remainder = np.zeros(0, dtype=np.float32)
        self._fed_actual = 0


class StreamingEnergyVAD:
    """Incremental frame-energy VAD matching ``EnergyVAD`` boundaries."""

    def __init__(self, config: EnergyVADConfig | None = None) -> None:
        self.config = config or EnergyVADConfig()
        self._frame_len = max(
            1, round(self.config.sample_rate * float(self.config.frame_ms) / 1000.0)
        )
        self._min_silence = round(
            self.config.sample_rate * float(self.config.min_silence_ms) / 1000.0
        )
        self._min_speech = max(
            1,
            round(
                self.config.sample_rate
                * float(self.config.min_speech_ms)
                / 1000.0
            ),
        )
        self._remainder = np.zeros(0, dtype=np.float32)
        self._frame_offset = 0
        self._total_pushed = 0
        self._in_speech = False
        self._seg_start = 0
        self._last_active_end = 0
        self._parts: list[np.ndarray] = []

    @property
    def pending_samples(self) -> int:
        return len(self._remainder) + sum(len(part) for part in self._parts)

    def _close_segment(
        self,
        *,
        start: int,
        end: int,
        ready: int,
        parts: list[np.ndarray],
        out: list[RawSegment],
    ) -> None:
        if end - start < self._min_speech:
            return
        joined = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        need = max(0, end - start)
        samples = np.ascontiguousarray(joined[:need], dtype=np.float32)
        out.append(
            RawSegment(
                start_sample=start,
                end_sample=end,
                ready_at_sample=min(ready, self._total_pushed),
                samples=samples,
            )
        )

    def _handle_frame(
        self,
        frame: np.ndarray,
        *,
        frame_start: int,
        actual_total: int,
        out: list[RawSegment],
    ) -> None:
        if frame_start >= actual_total:
            return
        frame_end = min(frame_start + self._frame_len, actual_total)
        values = frame.astype(np.float64)
        rms = float(np.sqrt(np.mean(np.square(values)) + 1e-12))
        dbfs = 20.0 * float(np.log10(rms + 1e-12))
        active = dbfs >= float(self.config.threshold_dbfs)
        if active:
            if not self._in_speech:
                self._in_speech = True
                self._seg_start = frame_start
                self._parts = []
            self._parts.append(frame.copy())
            self._last_active_end = frame_end
        elif self._in_speech:
            self._parts.append(frame.copy())
            if frame_end - self._last_active_end >= self._min_silence:
                self._close_segment(
                    start=self._seg_start,
                    end=min(self._last_active_end, actual_total),
                    ready=frame_end,
                    parts=self._parts,
                    out=out,
                )
                self._in_speech = False
                self._parts = []

    def push(self, samples: np.ndarray | Sequence[float]) -> list[RawSegment]:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return []
        self._total_pushed += len(x)
        buf = x.copy() if self._remainder.size == 0 else np.concatenate(
            [self._remainder, x]
        )
        out: list[RawSegment] = []
        offset = 0
        total = len(buf)
        while total - offset >= self._frame_len:
            frame = np.ascontiguousarray(buf[offset : offset + self._frame_len])
            frame_start = self._frame_offset
            self._frame_offset += self._frame_len
            offset += self._frame_len
            self._handle_frame(
                frame,
                frame_start=frame_start,
                actual_total=self._total_pushed,
                out=out,
            )
        self._remainder = (
            np.ascontiguousarray(buf[offset:])
            if offset < total
            else np.zeros(0, dtype=np.float32)
        )
        return out

    def flush(self) -> list[RawSegment]:
        out: list[RawSegment] = []
        if self._remainder.size:
            padded = np.pad(
                self._remainder,
                (0, self._frame_len - self._remainder.size),
            )
            frame_start = self._frame_offset
            self._frame_offset += self._frame_len
            self._handle_frame(
                np.ascontiguousarray(padded),
                frame_start=frame_start,
                actual_total=self._total_pushed,
                out=out,
            )
            self._remainder = np.zeros(0, dtype=np.float32)
        if self._in_speech:
            self._close_segment(
                start=self._seg_start,
                end=min(self._last_active_end, self._total_pushed),
                ready=self._total_pushed,
                parts=self._parts,
                out=out,
            )
        self.reset()
        return out

    def reset(self) -> None:
        self._remainder = np.zeros(0, dtype=np.float32)
        self._frame_offset = 0
        self._total_pushed = 0
        self._in_speech = False
        self._seg_start = 0
        self._last_active_end = 0
        self._parts = []


class _StreamTimeline:
    """Maps stream sample positions to caller ``now_ms`` timestamps."""

    def __init__(self) -> None:
        self._blocks: list[tuple[int, int, float]] = []

    @property
    def total_samples(self) -> int:
        return self._blocks[-1][1] if self._blocks else 0

    def add_block(self, start_sample: int, end_sample: int, end_ms: float) -> None:
        if end_sample > start_sample:
            self._blocks.append((start_sample, end_sample, float(end_ms)))

    def timestamp_for_sample(self, position: float) -> float:
        if not self._blocks:
            return 0.0
        if position <= self._blocks[0][0]:
            start, end, end_ms = self._blocks[0]
            return end_ms - (end - position) / SR * 1000.0
        for start, end, end_ms in self._blocks:
            if start <= position <= end:
                return end_ms - (end - position) / SR * 1000.0
        start, end, end_ms = self._blocks[-1]
        return end_ms + (position - end) / SR * 1000.0

    def reset(self) -> None:
        self._blocks.clear()


class SoundDeviceAudioSource:
    """Optional sounddevice callback source; no thread starts until ``start()``."""

    def __init__(
        self,
        *,
        sample_rate: int = SR,
        block_ms: float = 20.0,
        device: int | str | None = None,
        max_queue: int = 128,
        sounddevice_module: Any = None,
    ) -> None:
        self._sample_rate = _validate_positive_int(sample_rate, "sample_rate")
        if block_ms <= 0:
            raise ValueError("block_ms must be positive")
        self._block_size = max(1, round(self._sample_rate * float(block_ms) / 1000.0))
        self._device = device
        self._max_queue = _validate_positive_int(max_queue, "max_queue")
        self._sd = sounddevice_module
        self._queue: queue.Queue[AudioChunk | None] | None = None
        self._stream: Any = None
        self._closed = False
        self.dropped_chunks = 0

    @property
    def is_started(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        if self._stream is not None:
            return
        sd = self._sd
        if sd is None:
            try:
                import sounddevice as sd_module
            except Exception as exc:  # pragma: no cover - optional dependency
                raise VoicePipelineError(
                    "sounddevice is not installed; install requirements-voice.txt "
                    "or use an injected AudioSource"
                ) from exc
            sd = sd_module
        self._queue = queue.Queue(maxsize=self._max_queue)
        self._closed = False

        def _callback(indata, frames, time_info, status) -> None:
            if self._closed or self._queue is None:
                return
            mono = np.asarray(indata, dtype=np.float32)
            if mono.ndim == 2:
                mono = mono.mean(axis=1)
            chunk = AudioChunk(
                samples=np.ascontiguousarray(mono.reshape(-1), dtype=np.float32),
                sample_rate=self._sample_rate,
                now_ms=int(time.monotonic() * 1000.0),
            )
            try:
                self._queue.put_nowait(chunk)
            except queue.Full:
                self.dropped_chunks += 1

        stream = None
        try:
            stream = sd.InputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="float32",
                blocksize=self._block_size,
                callback=_callback,
                device=self._device,
            )
            stream.start()
        except Exception as exc:
            # Close a stream whose start() failed so the device is not leaked.
            if stream is not None:
                with suppress(Exception):
                    stream.stop()
                with suppress(Exception):
                    stream.close()
            self._stream = None
            raise VoicePipelineError(f"failed to start sounddevice input: {exc}") from exc
        self._stream = stream

    def read(self, timeout_s: float = 1.0) -> AudioChunk | None:
        if self._queue is None:
            raise VoicePipelineError("audio source has not been started")
        if self._closed and self._queue.empty():
            return None
        try:
            item = self._queue.get(timeout=timeout_s)
        except queue.Empty:
            return None
        return None if item is None else item

    def close(self) -> None:
        self._closed = True
        stream = self._stream
        self._stream = None
        errors: list[str] = []
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:  # noqa: BLE001 - keep closing stream
                errors.append(f"stop: {type(exc).__name__}: {exc}")
            try:
                stream.close()
            except Exception as exc:  # noqa: BLE001 - report close failure
                errors.append(f"close: {type(exc).__name__}: {exc}")
        if self._queue is not None:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        if errors:
            raise VoicePipelineError("; ".join(errors))


class VoicePipeline:
    """Synchronous streaming audio -> VAD -> ASR -> VoiceRuntime pipeline."""

    def __init__(
        self,
        *,
        vad: StreamingVAD,
        asr: Recognizer,
        runtime: RuntimeLike,
        audio_source: AudioSource | None = None,
        segment_padding_ms: int = 160,
        audio_history_ms: int = 30000,
        stop_parser: IntentParser | None = None,
        enable_stop_recheck: bool = True,
        stop_recheck_max_chars: int = 2,
    ) -> None:
        if vad is None or asr is None or runtime is None:
            raise VoicePipelineError("vad, asr and runtime are required")
        padding_ms = _validate_nonnegative_int(
            segment_padding_ms, "segment_padding_ms"
        )
        if padding_ms > 1000:
            raise ValueError("segment_padding_ms must be <= 1000")
        history_ms = _validate_positive_int(audio_history_ms, "audio_history_ms")
        max_recheck_chars = _validate_positive_int(
            stop_recheck_max_chars, "stop_recheck_max_chars"
        )
        if max_recheck_chars > 4:
            raise ValueError("stop_recheck_max_chars must be <= 4")
        self._segment_padding_ms = padding_ms
        self._segment_padding_samples = round(padding_ms * SR / 1000.0)
        self._history = _AudioHistory(round(history_ms * SR / 1000.0))
        self._enable_stop_recheck = bool(enable_stop_recheck)
        self._stop_recheck_max_chars = max_recheck_chars
        runtime_parser = getattr(runtime, "parser", None)
        if stop_parser is not None:
            self._stop_parser = stop_parser
        elif isinstance(runtime_parser, IntentParser):
            self._stop_parser = runtime_parser
        else:
            self._stop_parser = IntentParser()
        self._vad = vad
        self._asr = asr
        self._runtime = runtime
        self._audio_source = audio_source
        self._timeline = _StreamTimeline()
        self._turn_samples = 0
        self._pending: deque[RawSegment] = deque()
        self._segment_index = 0
        self._last_now_ms: int | None = None
        self._stopped = False
        self._failed = False
        self._last_error: str | None = None
        self._source_closed = False
        self._state_lock = threading.RLock()
        self._preempt_event = threading.Event()

    # -- read-only state ---------------------------------------------------

    @property
    def is_stopped(self) -> bool:
        return self._stopped

    @property
    def is_failed(self) -> bool:
        return self._failed

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def pending_segment_count(self) -> int:
        return len(self._pending)

    @property
    def pending_audio_samples(self) -> int:
        return int(self._vad.pending_samples)

    @property
    def segment_count(self) -> int:
        return self._segment_index

    @property
    def audio_source(self) -> AudioSource | None:
        return self._audio_source

    @property
    def segment_padding_ms(self) -> int:
        return self._segment_padding_ms

    def _ensure_running(self) -> None:
        if self._stopped:
            raise VoicePipelineError("pipeline is stopped")
        if self._failed:
            raise VoicePipelineError(
                f"pipeline is halted after fail-closed error: {self._last_error}"
            )
        if self._preempt_event.is_set():
            raise VoicePipelineError("pipeline is stopping")

    # -- feeding -----------------------------------------------------------

    def feed(
        self,
        samples: np.ndarray | Sequence[float],
        sample_rate: int,
        now_ms: int,
    ) -> tuple[PipelineResult, ...]:
        """Feed an audio chunk; returns results for segments finalized now."""
        with self._state_lock:
            self._ensure_running()
            now = _validate_now(now_ms)
            sr = _validate_positive_int(sample_rate, "sample_rate")
            if self._last_now_ms is not None and now < self._last_now_ms:
                raise ValueError("now_ms must be non-decreasing")
            x = np.asarray(samples, dtype=np.float32).reshape(-1)
            if x.size == 0:
                return ()
            if sr != SR:
                x = resample(x, sr, SR)
            start_sample = self._turn_samples
            end_sample = start_sample + len(x)
            self._timeline.add_block(start_sample, end_sample, float(now))
            self._history.append(x)
            self._turn_samples = end_sample
            self._last_now_ms = now
            try:
                raw_segments = self._vad.push(x)
            except Exception as exc:
                self._emergency_stop(now)
                self._last_error = f"vad: {type(exc).__name__}: {exc}"
                self._failed = True
                raise VoicePipelineError(self._last_error) from exc
            self._pending.extend(raw_segments)
        return self._process_pending(now)

    def flush(self, now_ms: int | None = None) -> tuple[PipelineResult, ...]:
        """Flush remaining buffered audio/segments for the current turn."""
        with self._state_lock:
            self._ensure_running()
            if now_ms is not None:
                _validate_now(now_ms)
            if self._turn_samples == 0 and not self._pending:
                return ()
            now_ctx = self._last_now_ms if self._last_now_ms is not None else 0
            try:
                raw_segments = self._vad.flush()
            except Exception as exc:
                self._emergency_stop(now_ctx)
                self._last_error = f"vad_flush: {type(exc).__name__}: {exc}"
                self._failed = True
                raise VoicePipelineError(self._last_error) from exc
            self._pending.extend(raw_segments)
        results = self._process_pending(now_ctx)
        with self._state_lock:
            if not self._stopped and not self._preempt_event.is_set():
                self._timeline.reset()
                self._history.reset()
                self._turn_samples = 0
                self._pending.clear()
        return results

    def _process_pending(self, now_ctx: int) -> tuple[PipelineResult, ...]:
        results: list[PipelineResult] = []
        while True:
            with self._state_lock:
                if (
                    not self._pending
                    or self._stopped
                    or self._failed
                    or self._preempt_event.is_set()
                ):
                    break
                segment = self._pending.popleft()
            result = self._finalize_segment(segment, now_ctx)
            results.append(result)
            if result.error is not None and self._failed:
                break
        return tuple(results)

    def _finalize_segment(self, segment: RawSegment, now_ctx: int) -> PipelineResult:
        with self._state_lock:
            if self._stopped or self._failed or self._preempt_event.is_set():
                start_ms = float(segment.start_sample) / SR * 1000.0
                end_ms = float(segment.end_sample) / SR * 1000.0
                ready_ms = float(segment.ready_at_sample) / SR * 1000.0
                return PipelineResult(
                    segment_index=self._segment_index,
                    start_sample=segment.start_sample,
                    end_sample=segment.end_sample,
                    ready_at_sample=segment.ready_at_sample,
                    asr_start_sample=segment.start_sample,
                    asr_end_sample=segment.end_sample,
                    segment_padding_ms=self._segment_padding_ms,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    vad_ready_sample_ms=ready_ms,
                    ready_at_ms=ready_ms,
                    segment_end_at_ms=end_ms,
                    vad_lag_ms=0.0,
                    asr_ms=0.0,
                    decision_ms=0.0,
                    e2e_latency_ms=0.0,
                    asr_text=None,
                    voice_result=None,
                    error="stopped_before_decision",
                )
            self._segment_index += 1
            index = self._segment_index
            start_ms = float(segment.start_sample) / SR * 1000.0
            end_ms = float(segment.end_sample) / SR * 1000.0
            vad_ready_sample_ms = float(segment.ready_at_sample) / SR * 1000.0
            segment_end_at_ms = self._timeline.timestamp_for_sample(
                segment.end_sample
            )
            ready_at_ms = self._timeline.timestamp_for_sample(
                segment.ready_at_sample
            )
            vad_lag_ms = max(0.0, ready_at_ms - segment_end_at_ms)
            pad = self._segment_padding_samples
            if pad > 0:
                asr_start = max(0, segment.start_sample - pad)
                asr_end = min(self._turn_samples, segment.end_sample + pad)
                asr_samples = self._history.slice(asr_start, asr_end)
                if asr_samples.size == 0:
                    asr_start = segment.start_sample
                    asr_end = segment.end_sample
                    asr_samples = segment.samples
            else:
                asr_start = segment.start_sample
                asr_end = segment.end_sample
                asr_samples = segment.samples

        asr_ms = 0.0
        decision_ms = 0.0
        asr_text: str | None = None
        primary_asr_text: str | None = None
        stop_recheck_used = False
        stop_recheck_text: str | None = None
        stop_recheck_ms = 0.0
        stop_recheck_hit = False
        voice_result: VoiceRuntimeResult | None = None
        error: str | None = None

        # Slow ASR runs outside the pipeline state lock so concurrent stop()
        # can immediately stop the runtime and clear buffers.
        try:
            t0 = time.perf_counter()
            asr_result = self._asr.recognize_samples(asr_samples, SR)
            asr_ms = (time.perf_counter() - t0) * 1000.0
            primary_asr_text = asr_result.text
            asr_text = primary_asr_text
        except Exception as exc:  # noqa: BLE001 - fail-closed on ASR errors
            with self._state_lock:
                error = f"asr: {type(exc).__name__}: {exc}"
                voice_result = self._emergency_stop(now_ctx)
                self._failed = True
                self._last_error = error
            return self._make_result(
                index, segment, asr_start, asr_end, start_ms, end_ms,
                vad_ready_sample_ms, ready_at_ms, segment_end_at_ms, vad_lag_ms,
                asr_ms, decision_ms, asr_text, voice_result, error,
            )

        primary_norm = normalize_command_text(primary_asr_text or "")
        primary_is_stop = bool(primary_asr_text) and self._stop_parser.parse(
            primary_asr_text
        ).is_stop
        with self._state_lock:
            stopping = self._stopped or self._preempt_event.is_set()
        if stopping:
            return self._make_result(
                index, segment, asr_start, asr_end, start_ms, end_ms,
                vad_ready_sample_ms, ready_at_ms, segment_end_at_ms, vad_lag_ms,
                asr_ms, decision_ms, asr_text, None, "stopped_before_decision",
                primary_asr_text=primary_asr_text,
                stop_recheck_used=stop_recheck_used,
                stop_recheck_text=stop_recheck_text,
                stop_recheck_ms=stop_recheck_ms,
            )

        if (
            self._enable_stop_recheck
            and not primary_is_stop
            and 1 <= len(primary_norm) <= self._stop_recheck_max_chars
        ):
            # Stop-only safety recheck: primary ASR uses padded audio; a short
            # non-stop/unknown transcript is rechecked on the raw VAD segment.
            # Only a stop decision from the recheck is ever adopted.
            stop_recheck_used = True
            t_recheck = time.perf_counter()
            try:
                recheck_result = self._asr.recognize_samples(segment.samples, SR)
                stop_recheck_ms = (time.perf_counter() - t_recheck) * 1000.0
                candidate = recheck_result.text
                stop_recheck_text = candidate
                if candidate and self._stop_parser.parse(candidate).is_stop:
                    stop_recheck_hit = True
                    asr_text = candidate
                asr_ms += stop_recheck_ms
            except Exception:  # noqa: BLE001 - keep primary result on recheck error
                stop_recheck_ms = (time.perf_counter() - t_recheck) * 1000.0
                asr_ms += stop_recheck_ms
            with self._state_lock:
                stopping = self._stopped or self._preempt_event.is_set()
            if stopping:
                return self._make_result(
                    index, segment, asr_start, asr_end, start_ms, end_ms,
                    vad_ready_sample_ms, ready_at_ms, segment_end_at_ms,
                    vad_lag_ms, asr_ms, decision_ms, asr_text, None,
                    "stopped_before_decision",
                    primary_asr_text=primary_asr_text,
                    stop_recheck_used=stop_recheck_used,
                    stop_recheck_text=stop_recheck_text,
                    stop_recheck_ms=stop_recheck_ms,
                )

        with self._state_lock:
            if self._stopped or self._preempt_event.is_set():
                return self._make_result(
                    index, segment, asr_start, asr_end, start_ms, end_ms,
                    vad_ready_sample_ms, ready_at_ms, segment_end_at_ms,
                    vad_lag_ms, asr_ms, decision_ms, asr_text, None,
                    "stopped_before_decision",
                    primary_asr_text=primary_asr_text,
                    stop_recheck_used=stop_recheck_used,
                    stop_recheck_text=stop_recheck_text,
                    stop_recheck_ms=stop_recheck_ms,
                )
            decision_now_ms = max(0, round(ready_at_ms + asr_ms))
            try:
                t1 = time.perf_counter()
                voice_result = self._runtime.handle_transcript(
                    asr_text or "", decision_now_ms
                )
                if stop_recheck_hit and not voice_result.decision.is_stop:
                    # Keep stop semantics even if the runtime parser differs
                    # from the pipeline stop parser.
                    voice_result = self._runtime.handle_transcript(
                        "停", decision_now_ms
                    )
                decision_ms = (time.perf_counter() - t1) * 1000.0
            except Exception as exc:  # noqa: BLE001 - fail-closed on runtime errors
                error = f"runtime: {type(exc).__name__}: {exc}"
                voice_result = self._emergency_stop(now_ctx)
                self._failed = True
                self._last_error = error

        return self._make_result(
            index, segment, asr_start, asr_end, start_ms, end_ms,
            vad_ready_sample_ms, ready_at_ms, segment_end_at_ms, vad_lag_ms,
            asr_ms, decision_ms, asr_text, voice_result, error,
            primary_asr_text=primary_asr_text,
            stop_recheck_used=stop_recheck_used,
            stop_recheck_text=stop_recheck_text,
            stop_recheck_ms=stop_recheck_ms,
        )

    def _make_result(
        self,
        index: int,
        segment: RawSegment,
        asr_start_sample: int,
        asr_end_sample: int,
        start_ms: float,
        end_ms: float,
        vad_ready_sample_ms: float,
        ready_at_ms: float,
        segment_end_at_ms: float,
        vad_lag_ms: float,
        asr_ms: float,
        decision_ms: float,
        asr_text: str | None,
        voice_result: VoiceRuntimeResult | None,
        error: str | None,
        *,
        primary_asr_text: str | None = None,
        stop_recheck_used: bool = False,
        stop_recheck_text: str | None = None,
        stop_recheck_ms: float = 0.0,
    ) -> PipelineResult:
        e2e = vad_lag_ms + asr_ms + decision_ms
        return PipelineResult(
            segment_index=index,
            start_sample=segment.start_sample,
            end_sample=segment.end_sample,
            ready_at_sample=segment.ready_at_sample,
            asr_start_sample=asr_start_sample,
            asr_end_sample=asr_end_sample,
            segment_padding_ms=self._segment_padding_ms,
            start_ms=start_ms,
            end_ms=end_ms,
            vad_ready_sample_ms=vad_ready_sample_ms,
            ready_at_ms=ready_at_ms,
            segment_end_at_ms=segment_end_at_ms,
            vad_lag_ms=vad_lag_ms,
            asr_ms=asr_ms,
            decision_ms=decision_ms,
            e2e_latency_ms=e2e,
            asr_text=asr_text,
            voice_result=voice_result,
            error=error,
            primary_asr_text=primary_asr_text,
            stop_recheck_used=stop_recheck_used,
            stop_recheck_text=stop_recheck_text,
            stop_recheck_ms=stop_recheck_ms,
        )

    # -- audio source ------------------------------------------------------

    def pump_source(
        self,
        *,
        max_chunks: int | None = None,
        flush_at_eof: bool = False,
    ) -> tuple[PipelineResult, ...]:
        """Pull chunks from the injected AudioSource and feed them."""
        self._ensure_running()
        if self._audio_source is None:
            raise VoicePipelineError("no audio source configured")
        if max_chunks is not None:
            _validate_positive_int(max_chunks, "max_chunks")
        results: list[PipelineResult] = []
        pulled = 0
        while max_chunks is None or pulled < max_chunks:
            chunk = self._audio_source.read()
            if chunk is None:
                break
            pulled += 1
            results.extend(
                self.feed(chunk.samples, chunk.sample_rate, chunk.now_ms)
            )
            if self._stopped or self._failed:
                break
        if flush_at_eof and not self._stopped and not self._failed:
            results.extend(self.flush())
        return tuple(results)

    # -- stop / emergency --------------------------------------------------

    def _close_source(self) -> bool:
        if self._audio_source is None or self._source_closed:
            return False
        self._audio_source.close()
        self._source_closed = True
        return True

    def _emergency_stop(self, now_ms: int) -> VoiceRuntimeResult | None:
        self._preempt_event.set()
        with self._state_lock:
            self._pending.clear()
            with suppress(Exception):
                self._vad.reset()
            result: VoiceRuntimeResult | None = None
            try:
                result = self._runtime.handle_transcript("停", max(0, now_ms))
            except Exception as exc:  # noqa: BLE001 - report stop failure
                self._last_error = f"emergency_stop: {type(exc).__name__}: {exc}"
            try:
                self._close_source()
            except Exception as exc:  # noqa: BLE001 - report close failure
                message = f"source.close: {type(exc).__name__}: {exc}"
                self._last_error = (
                    f"{self._last_error}; {message}"
                    if self._last_error
                    else message
                )
            self._timeline.reset()
            self._history.reset()
            self._turn_samples = 0
            return result

    def stop(self, now_ms: int | None = None) -> PipelineStopResult:
        """Synchronously stop sink/TTS, clear buffers and close audio source."""
        now = (
            _validate_now(now_ms)
            if now_ms is not None
            else (self._last_now_ms if self._last_now_ms is not None else 0)
        )
        self._preempt_event.set()
        with self._state_lock:
            self._stopped = True
            cleared_segments = len(self._pending)
            self._pending.clear()
            try:
                cleared_audio = int(self._vad.pending_samples)
            except Exception:  # noqa: BLE001 - reset must still run
                cleared_audio = 0
            with suppress(Exception):
                self._vad.reset()
            self._timeline.reset()
            self._history.reset()
            self._turn_samples = 0

            errors: list[str] = []
            runtime_result: VoiceRuntimeResult | None = None
            try:
                runtime_result = self._runtime.handle_transcript("停", now)
            except Exception as exc:  # noqa: BLE001 - close source regardless
                errors.append(f"runtime.stop: {type(exc).__name__}: {exc}")
            source_closed = False
            try:
                source_closed = self._close_source()
            except Exception as exc:  # noqa: BLE001 - report source close failure
                errors.append(f"source.close: {type(exc).__name__}: {exc}")
            return PipelineStopResult(
                runtime_result=runtime_result,
                cleared_segments=cleared_segments,
                cleared_audio_samples=cleared_audio,
                source_closed=source_closed,
                errors=tuple(errors),
            )
