from __future__ import annotations

import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from qiuqiu.speech.asr_engine import (
    ASRConfig,
    ASRError,
    LocalASREngine,
    MODEL_FILENAME,
    TOKENS_FILENAME,
    clean_asr_text,
    verify_model_files,
)
from qiuqiu.speech.audio_io import write_wav


class FakeStream:
    def __init__(self, text: str) -> None:
        self.result = SimpleNamespace(text=text)
        self.accepted = None

    def accept_waveform(self, sample_rate, samples):
        self.accepted = (sample_rate, np.asarray(samples))


class FakeRecognizer:
    def __init__(self, text: str) -> None:
        self.text = text
        self.streams: list[FakeStream] = []
        self.decode_calls = 0

    def create_stream(self):
        stream = FakeStream(self.text)
        self.streams.append(stream)
        return stream

    def decode_stream(self, stream):
        self.decode_calls += 1


class FakeFactory:
    def __init__(self, text: str = "<|zh|><|NEUTRAL|> 全喂我 <|woitn|>") -> None:
        self.text = text
        self.calls: list[dict] = []
        self.recognizer = FakeRecognizer(text)

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.recognizer


def _engine(factory: FakeFactory, **cfg) -> LocalASREngine:
    config = ASRConfig(
        model_dir=cfg.pop("model_dir", "unused-model-dir"),
        num_threads=cfg.pop("num_threads", 2),
        provider=cfg.pop("provider", "cpu"),
        verify_hash=False,
        **cfg,
    )
    return LocalASREngine(
        config, recognizer_factory=factory, model_report={"fake": {"size": 1}}
    )


def test_clean_asr_text_strips_sensevoice_tags():
    assert clean_asr_text("<|zh|><|NEUTRAL|><|Speech|> 全喂我 <|woitn|>") == "全喂我"
    assert clean_asr_text("") == ""
    assert clean_asr_text("  报点， ") == "报点，"
    assert clean_asr_text(None) == ""


def test_engine_is_lazy_and_loads_once():
    factory = FakeFactory()
    engine = _engine(factory)
    assert not engine.is_loaded
    assert factory.calls == []

    result = engine.recognize_samples(np.zeros(16000, dtype=np.float32), 16000)
    assert engine.is_loaded
    assert len(factory.calls) == 1
    from pathlib import Path

    assert factory.calls[0] == {
        "model": str(Path("unused-model-dir") / MODEL_FILENAME),
        "tokens": str(Path("unused-model-dir") / TOKENS_FILENAME),
        "num_threads": 2,
        "provider": "cpu",
        "language": "zh",
        "use_itn": True,
    }
    assert result.text == "全喂我"
    assert result.raw_text.startswith("<|zh|>")
    assert result.sample_rate == 16000
    assert result.latency_ms >= 0.0
    assert result.wall_ms >= result.latency_ms
    assert result.audio_duration_s == pytest.approx(1.0, abs=1e-3)
    assert result.rtf >= 0.0
    assert factory.recognizer.decode_calls == 1

    engine.load()
    assert len(factory.calls) == 1


def test_recognize_samples_resamples_non_16k():
    factory = FakeFactory("报点。")
    engine = _engine(factory)
    sr = 24000
    samples = np.zeros(sr // 2, dtype=np.float32)
    result = engine.recognize_samples(samples, sample_rate=sr)
    stream = factory.recognizer.streams[0]
    accepted_sr, accepted = stream.accepted
    assert accepted_sr == 16000
    assert len(accepted) == pytest.approx(len(samples) * 16000 / 24000, abs=2)
    assert result.audio_duration_s == pytest.approx(0.5, abs=0.01)
    assert result.text == "报点。"


def test_recognize_file_decodes_wav(tmp_path):
    factory = FakeFactory("别浪")
    engine = _engine(factory)
    wav = tmp_path / "cmd.wav"
    t = np.arange(24000, dtype=np.float32) / 24000.0
    write_wav(wav, 0.3 * np.sin(2 * np.pi * 300 * t), 24000)
    result = engine.recognize_file(wav)
    assert result.text == "别浪"
    assert result.audio_duration_s == pytest.approx(1.0, abs=0.01)
    assert factory.recognizer.streams[0].accepted[0] == 16000


def test_recognize_empty_audio_raises():
    engine = _engine(FakeFactory())
    with pytest.raises(ASRError):
        engine.recognize_samples(np.array([], dtype=np.float32), 16000)


def test_factory_failure_wrapped_as_asr_error():
    def broken_factory(**kwargs):
        raise RuntimeError("onnx init failed")

    engine = LocalASREngine(
        ASRConfig(model_dir="unused", verify_hash=False),
        recognizer_factory=broken_factory,
        model_report={"fake": {}},
    )
    with pytest.raises(ASRError, match="failed to initialise"):
        engine.load()


def test_close_resets_loaded_state():
    factory = FakeFactory()
    engine = _engine(factory)
    engine.load()
    assert engine.is_loaded
    engine.close()
    assert not engine.is_loaded
    engine.load()
    assert len(factory.calls) == 2


def test_verify_model_files_missing(tmp_path):
    with pytest.raises(ASRError, match="missing ASR model file"):
        verify_model_files(tmp_path)


def test_verify_model_files_hashes(tmp_path):
    (tmp_path / MODEL_FILENAME).write_bytes(b"model-bytes")
    (tmp_path / TOKENS_FILENAME).write_bytes(b"tokens-bytes")
    expected = {
        MODEL_FILENAME: hashlib.sha256(b"model-bytes").hexdigest(),
        TOKENS_FILENAME: hashlib.sha256(b"tokens-bytes").hexdigest(),
    }
    report = verify_model_files(tmp_path, verify_hash=True, expected_sha256=expected)
    assert report[MODEL_FILENAME]["size"] == len(b"model-bytes")
    assert report[MODEL_FILENAME]["sha256"] == expected[MODEL_FILENAME]

    bad = dict(expected)
    bad[MODEL_FILENAME] = "0" * 64
    with pytest.raises(ASRError, match="hash mismatch"):
        verify_model_files(tmp_path, verify_hash=True, expected_sha256=bad)

    no_hash = verify_model_files(tmp_path, verify_hash=False)
    assert "sha256" not in no_hash[MODEL_FILENAME]
