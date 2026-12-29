"""Audio helpers for the PC-only local voice probe.

All helpers are deterministic and offline: decode WAV/MP3 via libsndfile
(soundfile), convert to mono float32, resample to the ASR rate with a
windowed-sinc kernel, and write PCM16 WAV files.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

import numpy as np
import soundfile as sf

TARGET_SAMPLE_RATE = 16000


class AudioIOError(RuntimeError):
    """Raised when an audio file cannot be decoded or written."""


@dataclass(frozen=True)
class AudioData:
    """Mono float32 PCM in [-1, 1] plus its sample rate."""

    samples: np.ndarray
    sample_rate: int

    @property
    def duration_s(self) -> float:
        if self.sample_rate <= 0:
            return 0.0
        return float(len(self.samples)) / float(self.sample_rate)

    def rms_dbfs(self) -> float:
        if len(self.samples) == 0:
            return float("-inf")
        rms = float(np.sqrt(np.mean(np.square(self.samples.astype(np.float64)))))
        if rms <= 0.0:
            return float("-inf")
        return float(20.0 * np.log10(rms))


def _to_mono_float32(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim == 2:
        arr = arr.mean(axis=1)
    elif arr.ndim > 2:
        arr = arr.reshape(arr.shape[0], -1).mean(axis=1)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    arr = np.clip(arr, -1.0, 1.0)
    return np.ascontiguousarray(arr, dtype=np.float32)


def resample(
    samples: np.ndarray,
    src_sr: int,
    dst_sr: int,
    *,
    taps: int = 16,
) -> np.ndarray:
    """Resample mono float samples with a Hann-windowed sinc kernel.

    The kernel scales its cutoff by ``min(1, dst/src)`` so downsampling
    suppresses aliasing; weights are normalized per output sample. The output
    length is ``round(len(samples) * dst_sr / src_sr)``.
    """
    if src_sr <= 0 or dst_sr <= 0:
        raise ValueError("sample rates must be positive")
    if taps < 2:
        raise ValueError("taps must be >= 2")
    x = _to_mono_float32(samples)
    if len(x) == 0:
        return x.copy()
    if src_sr == dst_sr:
        return x.copy()

    n_out = max(1, int(round(len(x) * float(dst_sr) / float(src_sr))))
    step = float(src_sr) / float(dst_sr)
    t_out = np.arange(n_out, dtype=np.float64) * step
    base = np.floor(t_out).astype(np.int64)
    half = taps // 2
    offsets = np.arange(-half + 1, half + 1, dtype=np.int64)  # length == taps
    idx = base[:, None] + offsets[None, :]
    dist = t_out[:, None] - idx.astype(np.float64)
    cutoff = min(1.0, float(dst_sr) / float(src_sr)) * 0.95
    window = 0.5 + 0.5 * np.cos(np.pi * dist / float(half))
    window = np.where(np.abs(dist) < half, window, 0.0)
    weights = cutoff * np.sinc(cutoff * dist) * window
    weight_sum = weights.sum(axis=1, keepdims=True)
    weight_sum[weight_sum == 0.0] = 1.0
    weights = weights / weight_sum

    valid = (idx >= 0) & (idx < len(x))
    clipped = np.clip(idx, 0, len(x) - 1)
    gathered = x[clipped] * valid
    out = np.sum(gathered * weights, axis=1)
    return np.ascontiguousarray(out, dtype=np.float32)


def load_audio(
    path: Union[str, Path],
    target_sample_rate: Optional[int] = TARGET_SAMPLE_RATE,
) -> AudioData:
    """Decode WAV/MP3/FLAC to mono float32, optionally resampling.

    ``target_sample_rate=None`` keeps the file's native rate.
    """
    p = Path(path)
    if not p.is_file():
        raise AudioIOError(f"audio file not found: {p}")
    try:
        data, sr = sf.read(str(p), dtype="float32", always_2d=False)
    except Exception as exc:  # pragma: no cover - libsndfile error text varies
        raise AudioIOError(f"cannot decode audio {p.name}: {exc}") from exc
    mono = _to_mono_float32(data)
    if mono.size == 0:
        raise AudioIOError(f"audio file is empty: {p.name}")
    if target_sample_rate is not None and int(sr) != int(target_sample_rate):
        mono = resample(mono, int(sr), int(target_sample_rate))
        sr = int(target_sample_rate)
    return AudioData(samples=mono, sample_rate=int(sr))


def write_wav(
    path: Union[str, Path],
    samples: np.ndarray,
    sample_rate: int,
    *,
    subtype: str = "PCM_16",
) -> Path:
    """Write mono PCM WAV (default 16-bit) and return the path."""
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    mono = _to_mono_float32(samples)
    if mono.size == 0:
        raise AudioIOError("refusing to write empty audio")
    try:
        sf.write(str(p), mono, int(sample_rate), format="WAV", subtype=subtype)
    except Exception as exc:  # pragma: no cover - disk error text varies
        raise AudioIOError(f"cannot write WAV {p.name}: {exc}") from exc
    return p
