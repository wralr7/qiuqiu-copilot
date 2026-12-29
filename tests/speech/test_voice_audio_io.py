from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from qiuqiu.speech.audio_io import (
    AudioData,
    AudioIOError,
    load_audio,
    resample,
    write_wav,
)


def _sine(freq: float, sr: int, seconds: float, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float64) / float(sr)
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _dominant_hz(samples: np.ndarray, sr: int) -> float:
    window = np.hanning(len(samples))
    spectrum = np.abs(np.fft.rfft(samples * window))
    freqs = np.fft.rfftfreq(len(samples), 1.0 / sr)
    return float(freqs[int(np.argmax(spectrum))])


def test_wav_roundtrip_16k(tmp_path):
    samples = _sine(440.0, 16000, 0.25)
    path = write_wav(tmp_path / "tone.wav", samples, 16000)
    assert path.is_file()
    audio = load_audio(path, target_sample_rate=16000)
    assert audio.sample_rate == 16000
    assert isinstance(audio, AudioData)
    assert abs(audio.duration_s - 0.25) < 0.005
    assert audio.samples.dtype == np.float32
    assert audio.samples.ndim == 1
    assert -30.0 < audio.rms_dbfs() < 0.0
    assert _dominant_hz(audio.samples, 16000) == pytest.approx(440.0, abs=10.0)


def test_resample_lengths_and_tone():
    x24 = _sine(440.0, 24000, 0.5)
    y16 = resample(x24, 24000, 16000)
    assert abs(len(y16) - round(len(x24) * 16000 / 24000)) <= 1
    assert y16.dtype == np.float32
    assert _dominant_hz(y16, 16000) == pytest.approx(440.0, abs=12.0)

    x48 = _sine(1000.0, 48000, 0.2)
    y16b = resample(x48, 48000, 16000)
    assert abs(len(y16b) - 3200) <= 1
    assert _dominant_hz(y16b, 16000) == pytest.approx(1000.0, abs=20.0)

    x8 = _sine(300.0, 8000, 0.2)
    y16c = resample(x8, 8000, 16000)
    assert abs(len(y16c) - 3200) <= 1
    assert _dominant_hz(y16c, 16000) == pytest.approx(300.0, abs=15.0)


def test_resample_identity_and_empty():
    x = _sine(440.0, 16000, 0.05)
    same = resample(x, 16000, 16000)
    assert np.array_equal(same, x)
    assert len(resample(np.array([], dtype=np.float32), 16000, 8000)) == 0


def test_resample_rejects_bad_rates():
    with pytest.raises(ValueError):
        resample(np.zeros(10, dtype=np.float32), 0, 16000)
    with pytest.raises(ValueError):
        resample(np.zeros(10, dtype=np.float32), 16000, 16000, taps=1)


def test_load_audio_resamples_and_downmixes(tmp_path):
    left = _sine(500.0, 24000, 0.2, amp=0.4)
    right = _sine(500.0, 24000, 0.2, amp=0.4)
    stereo = np.stack([left, right], axis=1)
    path = tmp_path / "stereo24.wav"
    sf.write(str(path), stereo, 24000, subtype="PCM_16")

    native = load_audio(path, target_sample_rate=None)
    assert native.sample_rate == 24000
    assert native.samples.ndim == 1

    audio16 = load_audio(path, target_sample_rate=16000)
    assert audio16.sample_rate == 16000
    assert abs(audio16.duration_s - 0.2) < 0.01
    assert -40.0 < audio16.rms_dbfs() < 0.0


def test_load_audio_missing_or_corrupt(tmp_path):
    with pytest.raises(AudioIOError):
        load_audio(tmp_path / "missing.wav")
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not audio")
    with pytest.raises(AudioIOError):
        load_audio(bad)


def test_write_wav_rejects_empty_and_bad_rate(tmp_path):
    with pytest.raises(AudioIOError):
        write_wav(tmp_path / "empty.wav", np.array([], dtype=np.float32), 16000)
    with pytest.raises(ValueError):
        write_wav(tmp_path / "bad.wav", np.zeros(10, dtype=np.float32), 0)
