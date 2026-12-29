"""Local voice-activity detection adapters (Silero VAD + energy fallback).

Primary backend: Silero VAD through ``sherpa_onnx.VoiceActivityDetector``
(CPU, 16 kHz, 512-sample windows). The ONNX model is verified by SHA-256 and
kept under the gitignored ``artifacts/voice_models/`` directory.

Fallback backend: a conservative frame-energy segmenter used only when the
Silero model is unavailable or as a comparison baseline. It has no adaptive
noise floor and its limits are reported by the VAD benchmark.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .asr_engine import sha256_file
from .audio_io import TARGET_SAMPLE_RATE, resample

__all__ = [
    "DEFAULT_VAD_MODEL_PATH",
    "VAD_MODEL_SHA256",
    "EnergyVAD",
    "EnergyVADConfig",
    "SileroVAD",
    "SpeechSegment",
    "VADConfig",
    "VADError",
    "VADResult",
    "verify_vad_model",
]

VAD_MODEL_FILENAME = "silero_vad.onnx"
DEFAULT_VAD_MODEL_PATH = (
    Path(__file__).resolve().parents[3]
    / "artifacts"
    / "voice_models"
    / VAD_MODEL_FILENAME
)
# Downloaded 2026-12-30 from
# https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
VAD_MODEL_SHA256 = "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"
VAD_MODEL_SIZE = 643_854


class VADError(RuntimeError):
    """Raised when the VAD model or runtime cannot be initialised."""


def verify_vad_model(
    model_path: str | Path = DEFAULT_VAD_MODEL_PATH,
    *,
    verify_hash: bool = True,
    expected_sha256: str = VAD_MODEL_SHA256,
) -> dict:
    """Validate that the Silero VAD model exists and matches its pinned hash."""
    path = Path(model_path)
    if not path.is_file():
        raise VADError(
            f"missing VAD model: {path}. Download {VAD_MODEL_FILENAME} into "
            f"{path.parent} (see docs/workstreams/m3-voice-runtime.md)."
        )
    info: dict[str, Any] = {"size": path.stat().st_size}
    if verify_hash:
        digest = sha256_file(path)
        info["sha256"] = digest
        if digest != expected_sha256:
            raise VADError(
                f"VAD model hash mismatch: got {digest}, expected {expected_sha256}"
            )
    return info


@dataclass(frozen=True)
class SpeechSegment:
    start_sample: int
    end_sample: int
    start_ms: float
    end_ms: float
    duration_ms: float
    ready_at_ms: float
    decision_lag_ms: float
    samples: np.ndarray = field(repr=False)


@dataclass
class VADResult:
    backend: str
    sample_rate: int
    audio_duration_ms: float
    windows_processed: int
    segments: list[SpeechSegment]

    @property
    def has_speech(self) -> bool:
        return bool(self.segments)

    @property
    def speech_duration_ms(self) -> float:
        return sum(segment.duration_ms for segment in self.segments)


@dataclass(frozen=True)
class VADConfig:
    """Silero VAD parameters tuned for quiet 16 kHz command clips."""

    model_path: Path = DEFAULT_VAD_MODEL_PATH
    threshold: float = 0.3
    min_silence_duration: float = 0.25
    min_speech_duration: float = 0.15
    max_speech_duration: float = 8.0
    window_size: int = 512
    sample_rate: int = TARGET_SAMPLE_RATE
    num_threads: int = 1
    provider: str = "cpu"
    buffer_size_in_seconds: float = 30.0
    verify_hash: bool = True

    def __post_init__(self) -> None:
        if not 0.0 <= float(self.threshold) <= 1.0:
            raise ValueError("threshold must be in [0, 1]")
        if min(self.min_silence_duration, self.min_speech_duration) < 0.0:
            raise ValueError("VAD durations must be non-negative")
        if self.max_speech_duration < self.min_speech_duration:
            raise ValueError("max_speech_duration must be >= min_speech_duration")
        if self.window_size < 1 or self.sample_rate <= 0:
            raise ValueError("window_size and sample_rate must be positive")
        if self.num_threads < 1 or self.buffer_size_in_seconds <= 0:
            raise ValueError("num_threads and buffer_size_in_seconds must be positive")


def _default_detector_factory(config: VADConfig) -> Any:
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


class SileroVAD:
    """Lazy Silero VAD adapter with segment timing metadata."""

    def __init__(
        self,
        config: VADConfig | None = None,
        *,
        detector_factory: Callable[[VADConfig], Any] | None = None,
        model_report: dict | None = None,
    ) -> None:
        self.config = config or VADConfig()
        self._factory = detector_factory or _default_detector_factory
        self._detector: Any = None
        self._model_report: dict | None = model_report
        self.verify_ms: float | None = None
        self.load_ms: float | None = None

    @property
    def is_loaded(self) -> bool:
        return self._detector is not None

    @property
    def model_info(self) -> dict | None:
        return self._model_report

    def load(self) -> float:
        """Verify the model and construct the detector; returns load ms."""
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

    def process(
        self,
        samples: np.ndarray | Sequence[float],
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> VADResult:
        """Detect speech segments and record when each segment became ready."""
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        sr = int(sample_rate)
        if sr <= 0:
            raise ValueError("sample_rate must be positive")
        if x.size == 0:
            return VADResult(
                backend="silero_vad",
                sample_rate=sr,
                audio_duration_ms=0.0,
                windows_processed=0,
                segments=[],
            )
        if sr != self.config.sample_rate:
            x = resample(x, sr, self.config.sample_rate)
            sr = self.config.sample_rate
        if self._detector is None:
            self.load()

        detector = self._detector
        detector.reset()
        window_size = int(self.config.window_size)
        total = len(x)
        segments: list[SpeechSegment] = []
        windows = 0

        def _collect(ready_samples: int) -> None:
            ready_ms = float(ready_samples) / sr * 1000.0
            while not detector.empty():
                segment = detector.front
                segment_samples = np.asarray(
                    segment.samples, dtype=np.float32
                ).reshape(-1)
                start = int(segment.start)
                end = start + len(segment_samples)
                start_ms = float(start) / sr * 1000.0
                end_ms = float(end) / sr * 1000.0
                segments.append(
                    SpeechSegment(
                        start_sample=start,
                        end_sample=end,
                        start_ms=start_ms,
                        end_ms=end_ms,
                        duration_ms=end_ms - start_ms,
                        ready_at_ms=ready_ms,
                        decision_lag_ms=max(0.0, ready_ms - end_ms),
                        samples=segment_samples,
                    )
                )
                detector.pop()

        for offset in range(0, total, window_size):
            chunk = np.ascontiguousarray(x[offset : offset + window_size])
            actual = len(chunk)
            if actual < window_size:
                chunk = np.pad(chunk, (0, window_size - actual))
            detector.accept_waveform(chunk)
            windows += 1
            _collect(min(offset + actual, total))
        detector.flush()
        _collect(total)
        return VADResult(
            backend="silero_vad",
            sample_rate=sr,
            audio_duration_ms=float(total) / sr * 1000.0,
            windows_processed=windows,
            segments=segments,
        )


@dataclass(frozen=True)
class EnergyVADConfig:
    frame_ms: float = 20.0
    threshold_dbfs: float = -42.0
    min_speech_ms: float = 120.0
    min_silence_ms: float = 250.0
    sample_rate: int = TARGET_SAMPLE_RATE

    def __post_init__(self) -> None:
        if self.frame_ms <= 0 or self.sample_rate <= 0:
            raise ValueError("frame_ms and sample_rate must be positive")
        if min(self.min_speech_ms, self.min_silence_ms) < 0:
            raise ValueError("durations must be non-negative")


class EnergyVAD:
    """Conservative frame-energy segmenter (fallback/comparison baseline)."""

    def __init__(self, config: EnergyVADConfig | None = None) -> None:
        self.config = config or EnergyVADConfig()

    def process(
        self,
        samples: np.ndarray | Sequence[float],
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> VADResult:
        sr = int(sample_rate)
        if sr <= 0:
            raise ValueError("sample_rate must be positive")
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return VADResult(
                backend="energy",
                sample_rate=sr,
                audio_duration_ms=0.0,
                windows_processed=0,
                segments=[],
            )
        if sr != self.config.sample_rate:
            x = resample(x, sr, self.config.sample_rate)
            sr = self.config.sample_rate
        total = len(x)
        frame_len = max(1, round(sr * float(self.config.frame_ms) / 1000.0))
        pad = (frame_len - total % frame_len) % frame_len
        padded = np.pad(x, (0, pad)) if pad else x
        frames = padded.reshape(-1, frame_len).astype(np.float64)
        rms = np.sqrt(np.mean(np.square(frames), axis=1) + 1e-12)
        dbfs = 20.0 * np.log10(rms + 1e-12)
        active = dbfs >= float(self.config.threshold_dbfs)

        min_silence_samples = round(
            sr * float(self.config.min_silence_ms) / 1000.0
        )
        min_speech_samples = max(
            1, round(sr * float(self.config.min_speech_ms) / 1000.0)
        )
        raw: list[tuple[int, int, int]] = []
        in_speech = False
        seg_start = 0
        last_active_end = 0
        for index, is_active in enumerate(active):
            frame_start = index * frame_len
            frame_end = min((index + 1) * frame_len, total)
            if frame_start >= total:
                break
            if is_active:
                if not in_speech:
                    in_speech = True
                    seg_start = frame_start
                last_active_end = frame_end
            elif in_speech and frame_end - last_active_end >= min_silence_samples:
                raw.append((seg_start, min(last_active_end, total), frame_end))
                in_speech = False
        if in_speech:
            raw.append((seg_start, min(last_active_end, total), total))

        segments: list[SpeechSegment] = []
        for start, end, ready in raw:
            if end - start < min_speech_samples:
                continue
            start_ms = float(start) / sr * 1000.0
            end_ms = float(end) / sr * 1000.0
            ready_ms = float(min(ready, total)) / sr * 1000.0
            segments.append(
                SpeechSegment(
                    start_sample=start,
                    end_sample=end,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    duration_ms=end_ms - start_ms,
                    ready_at_ms=ready_ms,
                    decision_lag_ms=max(0.0, ready_ms - end_ms),
                    samples=np.ascontiguousarray(x[start:end], dtype=np.float32),
                )
            )
        return VADResult(
            backend="energy",
            sample_rate=sr,
            audio_duration_ms=float(total) / sr * 1000.0,
            windows_processed=len(active),
            segments=segments,
        )
