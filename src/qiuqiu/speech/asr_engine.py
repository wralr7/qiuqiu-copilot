"""Local Chinese ASR adapter for the M2C voice probe.

Default model: sherpa-onnx SenseVoiceSmall int8 (CPU / Intel iGPU host, CPU
provider). No cloud ASR is used on the hot path. The engine is lazy: model
files are verified and the recognizer is created on first use/``load()``.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, Union

import numpy as np

from .audio_io import TARGET_SAMPLE_RATE, load_audio, resample


class ASRError(RuntimeError):
    """Raised when the local ASR model or runtime is unavailable."""


DEFAULT_MODEL_DIRNAME = "sensevoice-small-int8-2024-07-17"
DEFAULT_MODEL_DIR = (
    Path(__file__).resolve().parents[3]
    / "artifacts"
    / "voice_models"
    / DEFAULT_MODEL_DIRNAME
)
MODEL_FILENAME = "model.int8.onnx"
TOKENS_FILENAME = "tokens.txt"

# Pinned from the Hugging Face repo
# csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17 (downloaded
# 2026-12-30 through hf-mirror.com). Used to detect truncated/wrong downloads.
PINNED_SHA256: Mapping[str, str] = {
    MODEL_FILENAME: "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
    TOKENS_FILENAME: "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
}

_TAG_RE = re.compile(r"<\|[^|]*\|>")


def sha256_file(path: Union[str, Path]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def clean_asr_text(text: str) -> str:
    """Drop SenseVoice metadata tags such as ``<|zh|><|NEUTRAL|>``."""
    if not text:
        return ""
    cleaned = _TAG_RE.sub("", str(text))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def verify_model_files(
    model_dir: Union[str, Path] = DEFAULT_MODEL_DIR,
    *,
    verify_hash: bool = True,
    expected_sha256: Optional[Mapping[str, str]] = None,
) -> dict:
    """Check model files exist and (optionally) match pinned SHA-256.

    Returns ``{filename: {path, size, sha256}}``. Raises ``ASRError`` with an
    actionable message if a file is missing or mismatched.
    """
    root = Path(model_dir)
    expected = PINNED_SHA256 if expected_sha256 is None else expected_sha256
    report: dict = {}
    for name in (MODEL_FILENAME, TOKENS_FILENAME):
        path = root / name
        if not path.is_file():
            raise ASRError(
                f"missing ASR model file: {path}. Download {MODEL_FILENAME} and "
                f"{TOKENS_FILENAME} into {root} (see docs/workstreams/m2-voice.md)."
            )
        info = {"path": str(path), "size": path.stat().st_size}
        if verify_hash:
            info["sha256"] = sha256_file(path)
            want = expected.get(name)
            if want and info["sha256"] != want:
                raise ASRError(
                    f"ASR model hash mismatch for {name}: got {info['sha256']}, "
                    f"expected {want}. Re-download the file."
                )
        report[name] = info
    return report


@dataclass
class ASRConfig:
    """Runtime configuration for :class:`LocalASREngine`."""

    model_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("QIUQIU_SENSEVOICE_DIR", str(DEFAULT_MODEL_DIR))
    ))
    num_threads: int = 4
    provider: str = "cpu"
    language: str = "zh"
    use_itn: bool = True
    verify_hash: bool = True

    @property
    def model_path(self) -> Path:
        return Path(self.model_dir) / MODEL_FILENAME

    @property
    def tokens_path(self) -> Path:
        return Path(self.model_dir) / TOKENS_FILENAME


@dataclass(frozen=True)
class ASRResult:
    """One recognition result plus timing facts."""

    text: str
    raw_text: str
    latency_ms: float
    wall_ms: float
    audio_duration_s: float
    rtf: float
    sample_rate: int = TARGET_SAMPLE_RATE
    model: str = "sensevoice-small-int8"


RecognizerFactory = Callable[..., Any]


def _default_recognizer_factory(
    *,
    model: str,
    tokens: str,
    num_threads: int,
    provider: str,
    language: str,
    use_itn: bool,
) -> Any:
    try:
        import sherpa_onnx  # local import so unit tests need not ship the wheel
    except Exception as exc:  # pragma: no cover - depends on environment
        raise ASRError(
            "sherpa-onnx is not installed; run: uv pip install --python "
            ".venv/Scripts/python.exe -r requirements-voice.txt"
        ) from exc
    try:
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=model,
            tokens=tokens,
            num_threads=int(num_threads),
            provider=provider,
            language=language,
            use_itn=bool(use_itn),
            debug=False,
        )
    except Exception as exc:
        raise ASRError(f"failed to initialise SenseVoice recognizer: {exc}") from exc


class LocalASREngine:
    """Lazy local SenseVoiceSmall int8 recognizer (CPU provider).

    ``recognizer_factory`` is injectable so unit tests can run without the
    real model or sherpa-onnx wheel.
    """

    def __init__(
        self,
        config: Optional[ASRConfig] = None,
        *,
        recognizer_factory: Optional[RecognizerFactory] = None,
        model_report: Optional[dict] = None,
    ) -> None:
        self.config = config or ASRConfig()
        self._factory = recognizer_factory or _default_recognizer_factory
        self._recognizer: Any = None
        self._model_report: Optional[dict] = model_report
        self.verify_ms: Optional[float] = None
        self.load_ms: Optional[float] = None

    @property
    def is_loaded(self) -> bool:
        return self._recognizer is not None

    @property
    def model_info(self) -> Optional[dict]:
        return self._model_report

    def load(self) -> float:
        """Verify files and construct the recognizer; returns load ms.

        Subsequent calls are no-ops returning the recorded construction time.
        """
        if self._recognizer is not None:
            return float(self.load_ms or 0.0)
        if self._model_report is None:
            t0 = time.perf_counter()
            self._model_report = verify_model_files(
                self.config.model_dir, verify_hash=self.config.verify_hash
            )
            self.verify_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        try:
            self._recognizer = self._factory(
                model=str(self.config.model_path),
                tokens=str(self.config.tokens_path),
                num_threads=self.config.num_threads,
                provider=self.config.provider,
                language=self.config.language,
                use_itn=self.config.use_itn,
            )
        except ASRError:
            raise
        except Exception as exc:
            raise ASRError(f"failed to initialise SenseVoice recognizer: {exc}") from exc
        self.load_ms = (time.perf_counter() - t0) * 1000.0
        return self.load_ms

    def recognize_samples(
        self,
        samples: Union[np.ndarray, Sequence[float]],
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> ASRResult:
        """Recognize mono PCM samples; non-16 kHz input is resampled first."""
        if self._recognizer is None:
            self.load()
        t_wall = time.perf_counter()
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            raise ASRError("cannot recognize empty audio")
        if int(sample_rate) != TARGET_SAMPLE_RATE:
            x = resample(x, int(sample_rate), TARGET_SAMPLE_RATE)
        duration_s = float(len(x)) / float(TARGET_SAMPLE_RATE)

        stream = self._recognizer.create_stream()
        stream.accept_waveform(TARGET_SAMPLE_RATE, x)
        t0 = time.perf_counter()
        self._recognizer.decode_stream(stream)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        raw_text = str(stream.result.text or "")
        wall_ms = (time.perf_counter() - t_wall) * 1000.0
        text = clean_asr_text(raw_text)
        rtf = latency_ms / (duration_s * 1000.0) if duration_s > 0 else float("inf")
        return ASRResult(
            text=text,
            raw_text=raw_text,
            latency_ms=latency_ms,
            wall_ms=wall_ms,
            audio_duration_s=duration_s,
            rtf=rtf,
        )

    def recognize_file(
        self,
        path: Union[str, Path],
        *,
        target_sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> ASRResult:
        """Decode an audio file to mono 16 kHz and recognize it."""
        audio = load_audio(path, target_sample_rate=target_sample_rate)
        return self.recognize_samples(audio.samples, audio.sample_rate)

    def close(self) -> None:
        self._recognizer = None
