from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from qiuqiu.speech.asr_engine import ASRError, sha256_file
from qiuqiu.speech.audio_io import AudioIOError, write_wav
from qiuqiu.speech.faster_whisper_engine import (
    DEFAULT_MODEL_DIR,
    REQUIRED_MODEL_FILES,
    FasterWhisperConfig,
    FasterWhisperEngine,
    verify_faster_whisper_files,
)


def _sine(seconds: float = 0.2, sr: int = 16000, freq: float = 440.0):
    t = np.arange(round(seconds * sr), dtype=np.float32) / float(sr)
    return (0.01 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


class FakeSegment:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeModel:
    def __init__(self, texts: list[str] | None = None, *, fail: bool = False) -> None:
        self.texts = ["停。"] if texts is None else list(texts)
        self.fail = fail
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append({"audio": np.asarray(audio).copy(), "kwargs": kwargs})
        if self.fail:
            raise RuntimeError("transcribe boom")
        texts = self.texts

        def generator():
            for text in texts:
                yield FakeSegment(text)

        return generator(), SimpleNamespace(language=kwargs.get("language"))


class FakeFactory:
    def __init__(self, model: FakeModel | None = None) -> None:
        self.model = model or FakeModel()
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.model


def _make_model_dir(tmp_path: Path) -> Path:
    root = tmp_path / "fw-model"
    root.mkdir()
    for name in REQUIRED_MODEL_FILES:
        (root / name).write_bytes(b"dummy-" + name.encode("utf-8"))
    return root


def _config(root: Path, **overrides) -> FasterWhisperConfig:
    values = {
        "model_dir": root,
        "verify_hash": False,
        "local_files_only": True,
        "device": "cpu",
        "compute_type": "int8",
        "num_threads": 4,
        "language": "zh",
        "beam_size": 1,
        "best_of": 1,
    }
    values.update(overrides)
    return FasterWhisperConfig(**values)


def test_lazy_load_passes_local_only_cpu_int8_and_transcribe_options(
    tmp_path: Path,
) -> None:
    root = _make_model_dir(tmp_path)
    fake_model = FakeModel(["停", "。"])
    factory = FakeFactory(fake_model)
    engine = FasterWhisperEngine(_config(root), model_factory=factory)
    assert engine.is_loaded is False
    assert engine.model_info is None

    result = engine.recognize_samples(_sine(0.2), 16000)

    assert engine.is_loaded is True
    assert len(factory.calls) == 1
    load_kwargs = factory.calls[0]
    assert load_kwargs["model_dir"] == str(root)
    assert load_kwargs["device"] == "cpu"
    assert load_kwargs["compute_type"] == "int8"
    assert load_kwargs["num_threads"] == 4
    assert load_kwargs["local_files_only"] is True

    assert len(fake_model.calls) == 1
    transcribe_kwargs = fake_model.calls[0]["kwargs"]
    assert transcribe_kwargs["language"] == "zh"
    assert transcribe_kwargs["task"] == "transcribe"
    assert transcribe_kwargs["beam_size"] == 1
    assert transcribe_kwargs["best_of"] == 1
    assert transcribe_kwargs["temperature"] == 0.0
    assert transcribe_kwargs["condition_on_previous_text"] is False
    assert transcribe_kwargs["without_timestamps"] is True
    assert transcribe_kwargs["vad_filter"] is False
    assert transcribe_kwargs["initial_prompt"] is None

    assert result.text == "停。"
    assert result.raw_text == "停。"
    assert result.model == "faster-whisper-base-int8"
    assert result.sample_rate == 16000
    assert result.audio_duration_s == pytest.approx(0.2, abs=0.01)
    assert result.latency_ms >= 0.0
    assert result.wall_ms >= result.latency_ms

    info = engine.model_info
    assert info is not None
    assert info["engine"] == "faster-whisper"
    assert info["model"] == "faster-whisper-base"
    assert info["device"] == "cpu"
    assert info["compute_type"] == "int8"
    assert info["local_files_only"] is True
    assert info["use_itn_supported"] is False
    assert set(info["files"]) == set(REQUIRED_MODEL_FILES)
    assert info["load_ms"] >= 0.0


def test_empty_segments_return_empty_text(tmp_path: Path) -> None:
    root = _make_model_dir(tmp_path)
    factory = FakeFactory(FakeModel([]))
    engine = FasterWhisperEngine(_config(root), model_factory=factory)
    result = engine.recognize_samples(_sine(0.1), 16000)
    assert result.text == ""
    assert result.raw_text == ""


def test_resamples_non_16k_audio_and_preserves_duration(tmp_path: Path) -> None:
    root = _make_model_dir(tmp_path)
    fake_model = FakeModel(["取消。"])
    factory = FakeFactory(fake_model)
    engine = FasterWhisperEngine(_config(root), model_factory=factory)
    x32 = _sine(0.5, sr=32000)
    result = engine.recognize_samples(x32, 32000)
    sent_audio = fake_model.calls[0]["audio"]
    assert len(sent_audio) == pytest.approx(8000, abs=2)
    assert result.audio_duration_s == pytest.approx(0.5, abs=0.01)
    assert result.text == "取消。"
    assert len(factory.calls) == 1


def test_empty_audio_fails_closed(tmp_path: Path) -> None:
    root = _make_model_dir(tmp_path)
    fake_model = FakeModel()
    engine = FasterWhisperEngine(
        _config(root), model_factory=FakeFactory(fake_model)
    )
    with pytest.raises(ASRError, match="empty audio"):
        engine.recognize_samples(np.zeros(0, dtype=np.float32), 16000)
    assert fake_model.calls == []


def test_transcribe_exception_is_wrapped(tmp_path: Path) -> None:
    root = _make_model_dir(tmp_path)
    engine = FasterWhisperEngine(
        _config(root), model_factory=FakeFactory(FakeModel(fail=True))
    )
    with pytest.raises(ASRError, match="faster-whisper recognition failed"):
        engine.recognize_samples(_sine(0.1), 16000)
    assert engine.is_loaded is True


def test_missing_model_files_fail_closed_without_factory_call(tmp_path: Path) -> None:
    factory = FakeFactory()
    engine = FasterWhisperEngine(
        _config(tmp_path / "missing"), model_factory=factory
    )
    with pytest.raises(ASRError, match="missing faster-whisper model file"):
        engine.load()
    assert factory.calls == []
    assert engine.is_loaded is False


def test_hash_verification_accepts_matching_mapping_and_rejects_mismatch(
    tmp_path: Path,
) -> None:
    root = _make_model_dir(tmp_path)
    actual = {
        name: sha256_file(root / name) for name in REQUIRED_MODEL_FILES
    }
    report = verify_faster_whisper_files(
        root, verify_hash=True, expected_sha256=actual
    )
    assert set(report) == set(REQUIRED_MODEL_FILES)
    for name in REQUIRED_MODEL_FILES:
        assert report[name]["sha256"] == actual[name]
        assert report[name]["size"] == (root / name).stat().st_size

    wrong = dict(actual)
    wrong["model.bin"] = "0" * 64
    with pytest.raises(ASRError, match="hash mismatch"):
        verify_faster_whisper_files(root, verify_hash=True, expected_sha256=wrong)

    # Default pinned manifest must reject dummy files.
    factory = FakeFactory()
    engine = FasterWhisperEngine(
        _config(root, verify_hash=True), model_factory=factory
    )
    with pytest.raises(ASRError, match="hash mismatch"):
        engine.load()
    assert factory.calls == []

    # A precomputed report skips verification but still guards file presence
    # through the caller-supplied report.
    engine_ok = FasterWhisperEngine(
        _config(root, verify_hash=True),
        model_factory=FakeFactory(),
        model_report=report,
    )
    assert engine_ok.load() >= 0.0
    assert engine_ok.is_loaded is True


def test_config_validation_defaults_and_rejections(tmp_path: Path) -> None:
    default = FasterWhisperConfig()
    assert default.device == "cpu"
    assert default.compute_type == "int8"
    assert default.num_threads == 4
    assert default.language == "zh"
    assert default.local_files_only is True
    assert default.verify_hash is True
    assert default.beam_size == 1
    assert default.best_of == 1

    root = _make_model_dir(tmp_path)
    with pytest.raises(ValueError, match="local_files_only"):
        FasterWhisperEngine(_config(root, local_files_only=False))
    with pytest.raises(ValueError, match="device='cpu'"):
        FasterWhisperEngine(_config(root, device="cuda"))
    with pytest.raises(ValueError, match="compute_type"):
        FasterWhisperEngine(_config(root, compute_type="bogus"))
    with pytest.raises(ValueError, match="num_threads"):
        FasterWhisperEngine(_config(root, num_threads=0))
    with pytest.raises(ValueError, match="beam_size"):
        FasterWhisperEngine(_config(root, beam_size=0))
    with pytest.raises(ValueError, match="best_of"):
        FasterWhisperEngine(_config(root, best_of=0))
    with pytest.raises(ValueError, match="temperature"):
        FasterWhisperEngine(_config(root, temperature=-1.0))
    with pytest.raises(ValueError, match="temperature"):
        FasterWhisperEngine(_config(root, temperature=float("nan")))
    with pytest.raises(TypeError, match="model_dir"):
        FasterWhisperEngine(_config(root, model_dir=None))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="model_dir"):
        FasterWhisperEngine(_config(root, model_dir=""))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="language"):
        FasterWhisperEngine(_config(root, language=123))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="FasterWhisperConfig"):
        FasterWhisperEngine(object())  # type: ignore[arg-type]


def test_default_factory_calls_whisper_model_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_model_dir(tmp_path)
    created: list[dict] = []

    class RecorderWhisperModel:
        def __init__(self, model_dir, **kwargs) -> None:
            created.append({"model_dir": model_dir, **kwargs})

        def transcribe(self, audio, **kwargs):
            return iter([FakeSegment("停。")]), SimpleNamespace(language="zh")

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=RecorderWhisperModel),
    )
    engine = FasterWhisperEngine(_config(root))
    result = engine.recognize_samples(_sine(0.1), 16000)
    assert result.text == "停。"
    assert created == [
        {
            "model_dir": str(root),
            "device": "cpu",
            "compute_type": "int8",
            "cpu_threads": 4,
            "local_files_only": True,
        }
    ]
    # local_files_only can never be disabled by the config path.
    with pytest.raises(ValueError, match="local_files_only"):
        FasterWhisperEngine(_config(root, local_files_only=False))


def test_default_factory_reports_missing_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_model_dir(tmp_path)
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    engine = FasterWhisperEngine(_config(root, verify_hash=False))
    with pytest.raises(ASRError, match="faster-whisper is not installed"):
        engine.load()


def test_recognize_file_decodes_wav(tmp_path: Path) -> None:
    root = _make_model_dir(tmp_path)
    wav = tmp_path / "sample.wav"
    write_wav(wav, _sine(0.25, sr=16000), 16000)
    fake_model = FakeModel(["别动。"])
    engine = FasterWhisperEngine(
        _config(root), model_factory=FakeFactory(fake_model)
    )
    result = engine.recognize_file(wav)
    assert result.text == "别动。"
    assert result.audio_duration_s == pytest.approx(0.25, abs=0.01)
    with pytest.raises(AudioIOError):
        engine.recognize_file(tmp_path / "missing.wav")


def test_close_clears_model_and_next_call_reloads_lazily(tmp_path: Path) -> None:
    root = _make_model_dir(tmp_path)
    factory = FakeFactory(FakeModel(["停。"]))
    engine = FasterWhisperEngine(_config(root), model_factory=factory)
    engine.recognize_samples(_sine(0.1), 16000)
    assert engine.is_loaded is True
    assert len(factory.calls) == 1
    engine.close()
    assert engine.is_loaded is False
    engine.recognize_samples(_sine(0.1), 16000)
    assert engine.is_loaded is True
    assert len(factory.calls) == 2


@pytest.mark.skipif(
    not all((DEFAULT_MODEL_DIR / name).is_file() for name in REQUIRED_MODEL_FILES),
    reason="local faster-whisper base model is not present",
)
def test_real_faster_whisper_model_smoke() -> None:
    engine = FasterWhisperEngine(
        FasterWhisperConfig(
            model_dir=DEFAULT_MODEL_DIR,
            verify_hash=True,
            local_files_only=True,
            num_threads=2,
        )
    )
    engine.load()
    assert engine.is_loaded is True
    info = engine.model_info
    assert info is not None and info["compute_type"] == "int8"
    assert info["local_files_only"] is True
    assert "model.bin" in info["files"]
    result = engine.recognize_samples(_sine(0.5, sr=16000), 16000)
    assert result.model == "faster-whisper-base-int8"
    assert result.sample_rate == 16000
    assert isinstance(result.text, str)
    assert result.latency_ms >= 0.0
    engine.close()
    assert engine.is_loaded is False
