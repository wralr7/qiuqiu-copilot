"""Optional local faster-whisper (base) adapter; not the default ASR path.

The default voice pipeline keeps using SenseVoiceSmall int8 from
``asr_engine.py``. This module only implements the same Recognizer surface
(``recognize_samples`` / ``recognize_file`` -> ``ASRResult``) for offline
evaluation of a pre-downloaded CTranslate2 Whisper model directory.

Safety properties:

* lazy loading; the CTranslate2 model is constructed with
  ``local_files_only=True`` and CPU execution (default ``int8``);
* model files must exist locally and match the pinned SHA-256 manifest;
* no LLM, network, device or game access; empty audio fails closed;
* runtime recognition never downloads or synthesizes anything.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .asr_engine import ASRError, ASRResult, clean_asr_text, sha256_file
from .audio_io import TARGET_SAMPLE_RATE, load_audio, resample

DEFAULT_MODEL_DIRNAME = "faster-whisper-base"
DEFAULT_MODEL_DIR = (
    Path(__file__).resolve().parents[3]
    / "artifacts"
    / "voice_models"
    / DEFAULT_MODEL_DIRNAME
)
REQUIRED_MODEL_FILES: tuple[str, ...] = (
    "config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.txt",
)

# Pinned from https://huggingface.co/Systran/faster-whisper-base
# (downloaded 2026-12-30 via huggingface_hub snapshot_download into the
# gitignored artifacts/voice_models directory).
PINNED_SHA256: Mapping[str, str] = {
    "config.json": "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a",
    "model.bin": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
    "tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    "vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
}

ALLOWED_COMPUTE_TYPES: tuple[str, ...] = (
    "int8",
    "int8_float32",
    "int8_float16",
    "float32",
    "float16",
    "default",
)

ModelFactory = Callable[..., Any]


def verify_faster_whisper_files(
    model_dir: str | Path = DEFAULT_MODEL_DIR,
    *,
    verify_hash: bool = True,
    expected_sha256: Mapping[str, str] | None = None,
) -> dict:
    """Verify a local CTranslate2 Whisper model directory (fail closed)."""
    root = Path(model_dir)
    expected = PINNED_SHA256 if expected_sha256 is None else expected_sha256
    report: dict = {}
    for name in REQUIRED_MODEL_FILES:
        path = root / name
        if not path.is_file():
            raise ASRError(
                f"missing faster-whisper model file: {name} in {root}. "
                "Download Systran/faster-whisper-base into the gitignored "
                "artifacts/voice_models directory first."
            )
        info: dict = {"size": path.stat().st_size}
        if verify_hash:
            digest = sha256_file(path)
            info["sha256"] = digest
            want = expected.get(name)
            if want and digest != want:
                raise ASRError(
                    f"faster-whisper model hash mismatch for {name}: got "
                    f"{digest}, expected {want}. Re-download the model."
                )
        report[name] = info
    return report


def _default_model_factory(
    *,
    model_dir: str,
    device: str,
    compute_type: str,
    num_threads: int,
    local_files_only: bool,
) -> Any:
    if not local_files_only:
        raise ASRError("faster-whisper runtime requires local_files_only=True")
    try:
        from faster_whisper import WhisperModel
    except Exception as exc:  # pragma: no cover - optional dependency
        raise ASRError(
            "faster-whisper is not installed; install requirements-whisper.txt "
            "into the local venv"
        ) from exc
    try:
        return WhisperModel(
            model_dir,
            device=device,
            compute_type=compute_type,
            cpu_threads=int(num_threads),
            local_files_only=True,
        )
    except Exception as exc:
        raise ASRError(f"failed to initialise faster-whisper model: {exc}") from exc


@dataclass
class FasterWhisperConfig:
    """Runtime configuration for :class:`FasterWhisperEngine`."""

    model_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("QIUQIU_FASTER_WHISPER_DIR", str(DEFAULT_MODEL_DIR))
        )
    )
    device: str = "cpu"
    compute_type: str = "int8"
    num_threads: int = 4
    language: str = "zh"
    # Kept for interface parity with SenseVoice; faster-whisper has no
    # separate ITN switch and this adapter never rewrites recognized text.
    use_itn: bool = False
    verify_hash: bool = True
    local_files_only: bool = True
    beam_size: int = 1
    best_of: int = 1
    temperature: float = 0.0
    condition_on_previous_text: bool = False
    without_timestamps: bool = True
    vad_filter: bool = False
    initial_prompt: str | None = None


class FasterWhisperEngine:
    """Lazy local CTranslate2 Whisper recognizer (CPU, local files only)."""

    def __init__(
        self,
        config: FasterWhisperConfig | None = None,
        *,
        model_factory: ModelFactory | None = None,
        model_report: dict | None = None,
    ) -> None:
        self.config = config or FasterWhisperConfig()
        self._validate_config(self.config)
        self._factory = model_factory or _default_model_factory
        self._model: Any = None
        self._model_report: dict | None = model_report
        self.verify_ms: float | None = None
        self.load_ms: float | None = None

    @staticmethod
    def _validate_config(config: FasterWhisperConfig) -> None:
        if not isinstance(config, FasterWhisperConfig):
            raise TypeError("config must be a FasterWhisperConfig or None")
        if config.device != "cpu":
            raise ValueError("FasterWhisperEngine only supports device='cpu'")
        if config.compute_type not in ALLOWED_COMPUTE_TYPES:
            raise ValueError(
                f"compute_type must be one of {ALLOWED_COMPUTE_TYPES}"
            )
        if (
            isinstance(config.num_threads, bool)
            or not isinstance(config.num_threads, int)
            or config.num_threads < 1
        ):
            raise ValueError("num_threads must be an integer >= 1")
        if not isinstance(config.language, str):
            raise TypeError("language must be a string")
        if not config.local_files_only:
            raise ValueError(
                "FasterWhisperEngine requires local_files_only=True; "
                "runtime network model resolution is disabled"
            )
        if (
            isinstance(config.beam_size, bool)
            or not isinstance(config.beam_size, int)
            or config.beam_size < 1
        ):
            raise ValueError("beam_size must be an integer >= 1")
        if (
            isinstance(config.best_of, bool)
            or not isinstance(config.best_of, int)
            or config.best_of < 1
        ):
            raise ValueError("best_of must be an integer >= 1")
        if not isinstance(config.temperature, (int, float)) or isinstance(
            config.temperature, bool
        ) or not math.isfinite(float(config.temperature)) or float(
            config.temperature
        ) < 0.0:
            raise ValueError("temperature must be a finite number >= 0")
        if not isinstance(config.model_dir, (str, Path)):
            raise TypeError("model_dir must be a path")
        if not str(config.model_dir).strip():
            raise ValueError("model_dir must not be empty")

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def model_info(self) -> dict | None:
        if self._model_report is None:
            return None
        return {
            "engine": "faster-whisper",
            "model": DEFAULT_MODEL_DIRNAME,
            "device": self.config.device,
            "compute_type": self.config.compute_type,
            "num_threads": self.config.num_threads,
            "language": self.config.language,
            "use_itn_supported": False,
            "verify_hash": self.config.verify_hash,
            "local_files_only": self.config.local_files_only,
            "beam_size": self.config.beam_size,
            "best_of": self.config.best_of,
            "temperature": self.config.temperature,
            "condition_on_previous_text": self.config.condition_on_previous_text,
            "without_timestamps": self.config.without_timestamps,
            "vad_filter": self.config.vad_filter,
            "initial_prompt": self.config.initial_prompt,
            "files": self._model_report,
            "load_ms": round(float(self.load_ms or 0.0), 3),
            "verify_ms": round(float(self.verify_ms or 0.0), 3),
        }

    def load(self) -> float:
        """Verify local files and construct the CTranslate2 model (no network)."""
        if self._model is not None:
            return float(self.load_ms or 0.0)
        if self._model_report is None:
            t0 = time.perf_counter()
            self._model_report = verify_faster_whisper_files(
                self.config.model_dir, verify_hash=self.config.verify_hash
            )
            self.verify_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        try:
            self._model = self._factory(
                model_dir=str(self.config.model_dir),
                device=self.config.device,
                compute_type=self.config.compute_type,
                num_threads=self.config.num_threads,
                local_files_only=True,
            )
        except ASRError:
            raise
        except Exception as exc:
            raise ASRError(
                f"failed to initialise faster-whisper model: {exc}"
            ) from exc
        self.load_ms = (time.perf_counter() - t0) * 1000.0
        return self.load_ms

    def recognize_samples(
        self,
        samples: np.ndarray | Sequence[float],
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> ASRResult:
        """Recognize mono PCM samples; non-16 kHz input is resampled first."""
        if self._model is None:
            self.load()
        t_wall = time.perf_counter()
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            raise ASRError("cannot recognize empty audio")
        if int(sample_rate) != TARGET_SAMPLE_RATE:
            x = resample(x, int(sample_rate), TARGET_SAMPLE_RATE)
        x = np.ascontiguousarray(x, dtype=np.float32)
        duration_s = float(x.size) / float(TARGET_SAMPLE_RATE)

        t0 = time.perf_counter()
        try:
            segments, _info = self._model.transcribe(
                x,
                language=self.config.language or None,
                task="transcribe",
                beam_size=self.config.beam_size,
                best_of=self.config.best_of,
                temperature=self.config.temperature,
                condition_on_previous_text=self.config.condition_on_previous_text,
                without_timestamps=self.config.without_timestamps,
                vad_filter=self.config.vad_filter,
                initial_prompt=self.config.initial_prompt,
            )
            raw_text = "".join(
                str(getattr(segment, "text", "") or "") for segment in segments
            ).strip()
        except Exception as exc:
            raise ASRError(
                f"faster-whisper recognition failed: {type(exc).__name__}: {exc}"
            ) from exc
        latency_ms = (time.perf_counter() - t0) * 1000.0
        wall_ms = (time.perf_counter() - t_wall) * 1000.0
        text = clean_asr_text(raw_text)
        rtf = (
            latency_ms / (duration_s * 1000.0)
            if duration_s > 0.0
            else float("inf")
        )
        return ASRResult(
            text=text,
            raw_text=raw_text,
            latency_ms=latency_ms,
            wall_ms=wall_ms,
            audio_duration_s=duration_s,
            rtf=rtf,
            sample_rate=TARGET_SAMPLE_RATE,
            model=f"faster-whisper-base-{self.config.compute_type}",
        )

    def recognize_file(
        self, path: str | Path, *, target_sample_rate: int = TARGET_SAMPLE_RATE
    ) -> ASRResult:
        """Decode an audio file to mono 16 kHz and recognize it."""
        audio = load_audio(path, target_sample_rate=target_sample_rate)
        return self.recognize_samples(audio.samples, audio.sample_rate)

    def close(self) -> None:
        self._model = None
