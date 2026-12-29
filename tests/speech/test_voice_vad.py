from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from qiuqiu.speech.audio_io import load_audio
from qiuqiu.speech.vad import (
    DEFAULT_VAD_MODEL_PATH,
    VAD_MODEL_SHA256,
    VAD_MODEL_SIZE,
    EnergyVAD,
    EnergyVADConfig,
    SileroVAD,
    VADConfig,
    VADError,
    verify_vad_model,
)

ROOT = Path(__file__).resolve().parents[2]
SAPI_CLIP = ROOT / "artifacts" / "voice_bench" / "sapi" / "feed_all_to_player__00.wav"


def _sine(freq: float, sr: int, seconds: float, amp: float = 0.4) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float64) / float(sr)
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def _zeros(seconds: float, sr: int = 16000) -> np.ndarray:
    return np.zeros(int(sr * seconds), dtype=np.float32)


class FakeSegment:
    def __init__(self, start: int, samples: np.ndarray) -> None:
        self.start = start
        self.samples = samples


class FakeDetector:
    def __init__(self, *, emit_after: int = 3, window_size: int = 512) -> None:
        self.emit_after = emit_after
        self.window_size = window_size
        self.reset_calls = 0
        self.flushed = False
        self.chunks: list[np.ndarray] = []
        self.queue: list[FakeSegment] = []
        self._fed = 0
        self._emitted = False

    def reset(self) -> None:
        self.reset_calls += 1
        self._fed = 0
        self._emitted = False
        self.queue = []
        self.chunks = []
        self.flushed = False

    def accept_waveform(self, chunk) -> None:
        arr = np.asarray(chunk, dtype=np.float32)
        assert len(arr) == self.window_size
        self.chunks.append(arr.copy())
        self._fed += len(arr)
        if not self._emitted and self._fed >= self.emit_after * self.window_size:
            self._emitted = True
            self.queue.append(FakeSegment(512, np.ones(512, dtype=np.float32)))

    def flush(self) -> None:
        self.flushed = True
        self.queue.append(FakeSegment(1500, np.ones(100, dtype=np.float32)))

    def empty(self) -> bool:
        return not self.queue

    @property
    def front(self):
        return self.queue[0]

    def pop(self) -> None:
        self.queue.pop(0)


def test_energy_vad_detects_two_bursts_with_boundaries_and_lag() -> None:
    sr = 16000
    x = np.concatenate(
        [
            _zeros(0.2, sr),
            _sine(440.0, sr, 0.3),
            _zeros(0.5, sr),
            _sine(660.0, sr, 0.2),
            _zeros(0.5, sr),
        ]
    )
    vad = EnergyVAD(
        EnergyVADConfig(
            frame_ms=20.0,
            threshold_dbfs=-35.0,
            min_speech_ms=100.0,
            min_silence_ms=200.0,
        )
    )
    result = vad.process(x, sr)
    assert result.backend == "energy"
    assert len(result.segments) == 2
    first, second = result.segments
    assert abs(first.start_ms - 200.0) <= 25.0
    assert abs(first.end_ms - 500.0) <= 25.0
    assert abs(second.start_ms - 1000.0) <= 25.0
    assert abs(second.end_ms - 1200.0) <= 25.0
    assert first.duration_ms >= 280.0
    assert 180.0 <= first.decision_lag_ms <= 260.0
    assert second.ready_at_ms >= second.end_ms
    assert result.speech_duration_ms == pytest.approx(
        first.duration_ms + second.duration_ms
    )
    assert np.array_equal(first.samples, x[first.start_sample : first.end_sample])


def test_energy_vad_merges_short_gap_and_filters_short_blip() -> None:
    sr = 16000
    burst = _sine(440.0, sr, 0.25)
    short_gap = np.concatenate(
        [
            _zeros(0.2, sr),
            burst,
            _zeros(0.1, sr),
            burst,
            _zeros(0.4, sr),
        ]
    )
    vad = EnergyVAD(
        EnergyVADConfig(
            threshold_dbfs=-35.0, min_speech_ms=100.0, min_silence_ms=250.0
        )
    )
    merged = vad.process(short_gap, sr)
    assert len(merged.segments) == 1
    assert merged.segments[0].duration_ms >= 550.0

    blip = np.concatenate([_zeros(0.2, sr), _sine(440.0, sr, 0.06), _zeros(0.4, sr)])
    assert vad.process(blip, sr).segments == []


def test_energy_vad_silence_noise_and_limitations() -> None:
    sr = 16000
    vad = EnergyVAD(
        EnergyVADConfig(
            threshold_dbfs=-35.0, min_speech_ms=100.0, min_silence_ms=200.0
        )
    )
    assert vad.process(_zeros(1.0, sr), sr).segments == []
    quiet_noise = (0.01 * np.random.default_rng(1).standard_normal(sr)).astype(
        np.float32
    )
    assert vad.process(quiet_noise, sr).segments == []
    # Fixed threshold limitation: loud stationary white noise is flagged.
    loud_noise = (0.2 * np.random.default_rng(2).standard_normal(sr)).astype(
        np.float32
    )
    assert len(vad.process(loud_noise, sr).segments) >= 1


def test_energy_vad_resamples_and_handles_empty() -> None:
    sr = 24000
    x = np.concatenate([_zeros(0.1, sr), _sine(440.0, sr, 0.3), _zeros(0.3, sr)])
    vad = EnergyVAD(EnergyVADConfig(threshold_dbfs=-35.0, min_speech_ms=100.0))
    result = vad.process(x, sr)
    assert result.sample_rate == 16000
    assert len(result.segments) == 1
    assert result.segments[0].duration_ms >= 250.0
    empty = vad.process(np.array([], dtype=np.float32), sr)
    assert empty.segments == []
    assert empty.audio_duration_ms == 0.0
    with pytest.raises(ValueError):
        vad.process(x, 0)


def test_silero_vad_mock_windows_padding_and_timing() -> None:
    detector = FakeDetector(emit_after=3, window_size=512)
    vad = SileroVAD(
        VADConfig(window_size=512, min_silence_duration=0.25),
        detector_factory=lambda cfg: detector,
        model_report={"size": 1},
    )
    assert not vad.is_loaded
    x = np.arange(1500, dtype=np.float32) / 1500.0
    result = vad.process(x, 16000)
    assert vad.is_loaded
    assert vad.verify_ms is None
    assert vad.load_ms is not None and vad.load_ms >= 0.0
    assert detector.reset_calls == 1
    assert detector.flushed is True
    assert len(detector.chunks) == 3
    assert all(len(chunk) == 512 for chunk in detector.chunks)
    assert np.allclose(detector.chunks[0], x[:512])
    assert np.allclose(detector.chunks[2][:1500 - 1024], x[1024:1500])
    assert np.all(detector.chunks[2][1500 - 1024 :] == 0.0)
    assert len(result.segments) == 2
    first, second = result.segments
    assert first.start_sample == 512
    assert first.end_sample == 1024
    assert first.start_ms == pytest.approx(32.0)
    assert first.end_ms == pytest.approx(64.0)
    assert first.ready_at_ms == pytest.approx(1500 / 16000 * 1000.0)
    assert first.decision_lag_ms == pytest.approx(
        first.ready_at_ms - first.end_ms
    )
    assert second.start_sample == 1500
    assert second.end_sample == 1600
    assert second.ready_at_ms == pytest.approx(1500 / 16000 * 1000.0)
    assert result.audio_duration_ms == pytest.approx(1500 / 16000 * 1000.0)
    assert result.windows_processed == 3


def test_silero_vad_mock_resamples_input() -> None:
    detector = FakeDetector(emit_after=1, window_size=512)
    vad = SileroVAD(
        VADConfig(window_size=512),
        detector_factory=lambda cfg: detector,
        model_report={"size": 1},
    )
    # 0.1 s at 8 kHz -> 1600 samples at 16 kHz -> 4 windows.
    x = _sine(440.0, 8000, 0.1)
    result = vad.process(x, 8000)
    assert result.sample_rate == 16000
    assert len(detector.chunks) == 4
    assert result.audio_duration_ms == pytest.approx(100.0, abs=1.0)


def test_silero_vad_empty_input_returns_without_loading() -> None:
    detector = FakeDetector()
    vad = SileroVAD(
        VADConfig(),
        detector_factory=lambda cfg: detector,
        model_report={"size": 1},
    )
    result = vad.process(np.array([], dtype=np.float32), 16000)
    assert result.segments == []
    assert result.audio_duration_ms == 0.0
    assert not vad.is_loaded


def test_verify_vad_model_missing_and_hash(tmp_path: Path) -> None:
    with pytest.raises(VADError, match="missing VAD model"):
        verify_vad_model(tmp_path / "missing.onnx")

    model = tmp_path / "silero_vad.onnx"
    model.write_bytes(b"not-the-real-model")
    with pytest.raises(VADError, match="hash mismatch"):
        verify_vad_model(model, verify_hash=True, expected_sha256="0" * 64)
    info = verify_vad_model(model, verify_hash=False)
    assert info == {"size": len(b"not-the-real-model")}
    with pytest.raises(VADError, match="hash mismatch"):
        SileroVAD(
            VADConfig(model_path=model, verify_hash=True)
        ).load()


def test_silero_vad_factory_failure_wrapped() -> None:
    def broken_factory(config: VADConfig):
        raise RuntimeError("onnx init failed")

    vad = SileroVAD(
        VADConfig(), detector_factory=broken_factory, model_report={"size": 1}
    )
    with pytest.raises(VADError, match="failed to initialise Silero VAD"):
        vad.load()


def test_vad_config_validation() -> None:
    with pytest.raises(ValueError):
        VADConfig(threshold=1.5)
    with pytest.raises(ValueError):
        VADConfig(min_speech_duration=2.0, max_speech_duration=1.0)
    with pytest.raises(ValueError):
        VADConfig(window_size=0)
    with pytest.raises(ValueError):
        EnergyVADConfig(frame_ms=0)
    with pytest.raises(ValueError):
        EnergyVADConfig(min_speech_ms=-1)


@pytest.mark.skipif(
    not (DEFAULT_VAD_MODEL_PATH.is_file() and SAPI_CLIP.is_file()),
    reason="Silero VAD model or synthetic fixture not present locally",
)
def test_real_silero_model_detects_synthetic_command_if_available() -> None:
    info = verify_vad_model(DEFAULT_VAD_MODEL_PATH, verify_hash=True)
    assert info["sha256"] == VAD_MODEL_SHA256
    assert info["size"] == VAD_MODEL_SIZE
    audio = load_audio(SAPI_CLIP, 16000)
    sr = 16000
    padded = np.concatenate(
        [np.zeros(6400, dtype=np.float32), audio.samples, np.zeros(12800, dtype=np.float32)]
    )
    vad = SileroVAD()
    load_ms = vad.load()
    assert load_ms >= 0.0
    result = vad.process(padded, sr)
    assert result.backend == "silero_vad"
    assert result.has_speech
    active_start = 6400 + 2240
    active_end = 6400 + 12160
    covered = sum(
        max(
            0,
            min(seg.end_sample, active_end) - max(seg.start_sample, active_start),
        )
        for seg in result.segments
    )
    coverage = covered / float(active_end - active_start)
    assert coverage >= 0.9
    assert result.audio_duration_ms == pytest.approx(len(padded) / sr * 1000.0)
