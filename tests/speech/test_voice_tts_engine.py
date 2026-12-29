from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from qiuqiu.speech.audio_io import load_audio, write_wav
from qiuqiu.speech.tts_engine import (
    CachedPhraseBank,
    NullPlayer,
    TTSError,
    TTSResult,
    WinsoundPlayer,
    build_sapi_script,
    synthesize_edge_tts,
    synthesize_sapi,
)


def _write_tone(path: Path, seconds: float = 0.1, sr: int = 16000) -> None:
    t = np.arange(int(sr * seconds), dtype=np.float32) / float(sr)
    write_wav(path, 0.25 * np.sin(2 * np.pi * 440 * t), sr)


class FakeSynth:
    def __init__(self, fail_on: str | None = None, write_file: bool = True) -> None:
        self.calls: list[tuple[str, Path]] = []
        self.fail_on = fail_on
        self.write_file = write_file

    def __call__(self, text: str, out_path: Path) -> TTSResult:
        self.calls.append((text, Path(out_path)))
        if self.fail_on is not None and text == self.fail_on:
            raise RuntimeError("synth boom")
        if self.write_file:
            _write_tone(Path(out_path))
        return TTSResult(
            path=str(out_path),
            text=text,
            engine="fake",
            voice="fake-voice",
            sample_rate=16000,
            duration_s=0.1,
            size_bytes=Path(out_path).stat().st_size if Path(out_path).exists() else 0,
            latency_ms=5.0,
        )


def test_phrase_bank_prepare_cold_then_warm_hits(tmp_path):
    synth = FakeSynth()
    bank = CachedPhraseBank(tmp_path / "bank")
    phrases = ["停", "全喂我", "跟着我", "停", "  "]
    report = bank.prepare(phrases, synth)
    assert report.phrases_total == 3
    assert report.hits == 0
    assert report.misses == 3
    assert len(synth.calls) == 3
    assert report.synth_latency_ms == pytest.approx(15.0)
    assert report.wall_ms >= 0.0

    manifest = json.loads((tmp_path / "bank" / "manifest.json").read_text("utf-8"))
    assert manifest["version"] == 1
    assert set(manifest["phrases"]) == {"停", "全喂我", "跟着我"}
    entry = manifest["phrases"]["停"]
    assert entry["engine"] == "fake"
    assert entry["sample_rate"] == 16000
    assert entry["file"] == CachedPhraseBank.filename_for("停")
    assert len(entry["sha256"]) == 64
    for phrase in ("停", "全喂我", "跟着我"):
        assert bank.get(phrase) is not None
        assert bank.get(phrase).is_file()

    def forbidden(text, out):
        raise AssertionError("warm cache path must not synthesize")

    warm = bank.prepare(phrases, forbidden)
    assert warm.hits == 3
    assert warm.misses == 0


def test_phrase_bank_reload_prepare_play_stop(tmp_path):
    bank = CachedPhraseBank(tmp_path / "bank")
    bank.prepare(["停", "报点"], FakeSynth())

    player = NullPlayer()
    reloaded = CachedPhraseBank(tmp_path / "bank", player=player)
    assert set(reloaded.phrases) == {"停", "报点"}
    assert "停" in reloaded

    first = reloaded.prepare_playback("停")
    assert first.decoded_hit is False
    assert first.sample_rate == 16000
    assert first.audio.samples.ndim == 1
    assert first.prepare_ms >= 0.0

    second = reloaded.prepare_playback("停")
    assert second.decoded_hit is True

    result = reloaded.play_phrase("报点")
    assert result.decoded_hit is False
    assert result.player == "null"
    assert result.path == str(reloaded.get("报点"))
    assert result.play_call_ms >= 0.0
    assert result.total_ms >= result.prepare_ms
    assert player.played == [reloaded.get("报点")]

    stop_ms = reloaded.stop()
    assert player.stop_calls == 1
    assert stop_ms >= 0.0


def test_phrase_bank_missing_phrase_fails_closed(tmp_path):
    player = NullPlayer()
    bank = CachedPhraseBank(tmp_path / "bank", player=player)
    bank.prepare(["停"], FakeSynth())
    with pytest.raises(TTSError, match="not cached"):
        bank.prepare_playback("不存在")
    with pytest.raises(TTSError, match="not cached"):
        bank.play_phrase("不存在")
    assert player.played == []


def test_phrase_bank_overwrite_resynthesizes(tmp_path):
    synth = FakeSynth()
    bank = CachedPhraseBank(tmp_path / "bank")
    bank.prepare(["停"], synth)
    assert len(synth.calls) == 1
    report = bank.prepare(["停"], synth, overwrite=True)
    assert report.misses == 1
    assert report.hits == 0
    assert len(synth.calls) == 2


def test_phrase_bank_failure_keeps_prior_entries_and_cleans_tmp(tmp_path):
    bank = CachedPhraseBank(tmp_path / "bank")
    synth = FakeSynth(fail_on="坏口令")
    with pytest.raises(RuntimeError, match="synth boom"):
        bank.prepare(["停", "坏口令"], synth)
    assert bank.get("停") is not None
    assert bank.get("坏口令") is None
    assert not list((tmp_path / "bank").glob("*.tmp.wav"))

    reloaded = CachedPhraseBank(tmp_path / "bank")
    assert set(reloaded.phrases) == {"停"}


def test_phrase_bank_rejects_synthesizer_without_output(tmp_path):
    bank = CachedPhraseBank(tmp_path / "bank")
    synth = FakeSynth(write_file=False)
    with pytest.raises(TTSError, match="produced no file"):
        bank.prepare(["停"], synth)
    assert bank.get("停") is None


def test_phrase_bank_corrupt_manifest_raises(tmp_path):
    cache = tmp_path / "bank"
    cache.mkdir()
    (cache / "manifest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(TTSError, match="invalid phrase-bank manifest"):
        CachedPhraseBank(cache)


def test_phrase_bank_stop_without_player_is_noop(tmp_path):
    bank = CachedPhraseBank(tmp_path / "bank")
    assert bank.stop() == 0.0


def test_build_sapi_script_contains_format_and_voice():
    script = build_sapi_script()
    assert "System.Speech" in script
    assert "SpeechAudioFormatInfo" in script
    assert "16000" in script
    assert "Sixteen" in script and "Mono" in script
    assert "Speak($text)" in script


def test_synthesize_sapi_invokes_runner_and_decodes_payload(tmp_path):
    captured = {}

    def fake_runner(cmd, env, timeout):
        captured["cmd"] = list(cmd)
        captured["env"] = dict(env)
        captured["timeout"] = timeout
        text = base64.b64decode(env["QQ_TTS_TEXT_B64"]).decode("utf-8")
        voice = base64.b64decode(env["QQ_TTS_VOICE_B64"]).decode("utf-8")
        assert text == "全喂我"
        assert voice == "Microsoft Huihui Desktop"
        _write_tone(Path(env["QQ_TTS_OUT"]), seconds=0.2)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    out = tmp_path / "out.wav"
    result = synthesize_sapi("全喂我", out, rate=99, volume=-5, command_runner=fake_runner)
    assert "powershell" in captured["cmd"][0].lower()
    assert "-NoProfile" in captured["cmd"]
    assert captured["env"]["QQ_TTS_RATE"] == "10"
    assert captured["env"]["QQ_TTS_VOLUME"] == "0"
    assert captured["timeout"] == 30.0
    assert result.engine == "sapi"
    assert result.text == "全喂我"
    assert result.sample_rate == 16000
    assert result.duration_s == pytest.approx(0.2, abs=0.01)
    assert result.size_bytes == out.stat().st_size
    assert result.latency_ms >= 0.0


def test_synthesize_sapi_error_paths(tmp_path):
    with pytest.raises(TTSError, match="empty text"):
        synthesize_sapi("  ", tmp_path / "x.wav")

    def fail_runner(cmd, env, timeout):
        return SimpleNamespace(returncode=1, stdout="", stderr="voice missing")

    with pytest.raises(TTSError, match="voice missing"):
        synthesize_sapi("停", tmp_path / "x.wav", command_runner=fail_runner)

    def no_file_runner(cmd, env, timeout):
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with pytest.raises(TTSError, match="produced no WAV"):
        synthesize_sapi("停", tmp_path / "x.wav", command_runner=no_file_runner)

    def timeout_runner(cmd, env, timeout):
        raise subprocess.TimeoutExpired(cmd="powershell", timeout=timeout)

    with pytest.raises(TTSError, match="timed out"):
        synthesize_sapi("停", tmp_path / "y.wav", command_runner=timeout_runner)


def test_synthesize_edge_tts_with_injected_generator(tmp_path):
    seen = {}

    def fake_synth(text, raw_path, voice, rate):
        seen["text"] = text
        seen["voice"] = voice
        seen["rate"] = rate
        Path(raw_path).write_bytes(b"fake-mp3-bytes")

    def fake_convert(raw_path, out_path):
        assert Path(raw_path).read_bytes() == b"fake-mp3-bytes"
        _write_tone(Path(out_path), seconds=0.15)

    out = tmp_path / "edge.wav"
    result = synthesize_edge_tts(
        "报点",
        out,
        voice="zh-CN-XiaoxiaoNeural",
        rate="+0%",
        synth_fn=fake_synth,
        converter=fake_convert,
    )
    assert seen == {"text": "报点", "voice": "zh-CN-XiaoxiaoNeural", "rate": "+0%"}
    assert result.engine == "edge-tts"
    assert result.sample_rate == 16000
    assert result.duration_s == pytest.approx(0.15, abs=0.01)
    assert result.raw_path == str(out.with_suffix(".mp3"))
    assert Path(result.raw_path).is_file()
    assert load_audio(out).sample_rate == 16000


def test_synthesize_edge_tts_failures(tmp_path):
    with pytest.raises(TTSError, match="empty text"):
        synthesize_edge_tts(" ", tmp_path / "e.wav")

    def broken_synth(text, raw_path, voice, rate):
        raise ConnectionError("offline")

    with pytest.raises(TTSError, match="edge-tts synthesis failed"):
        synthesize_edge_tts("停", tmp_path / "e.wav", synth_fn=broken_synth)

    def silent_synth(text, raw_path, voice, rate):
        pass

    with pytest.raises(TTSError, match="produced no audio"):
        synthesize_edge_tts("停", tmp_path / "e.wav", synth_fn=silent_synth)


class FakeWinsound:
    SND_FILENAME = 1
    SND_ASYNC = 2
    SND_NODEFAULT = 4

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def PlaySound(self, path, flags):
        self.calls.append((path, flags))


def test_winsound_player_flags_and_stop(tmp_path):
    fake = FakeWinsound()
    player = WinsoundPlayer(winsound_module=fake)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    player.play(wav)
    player.stop()
    assert player.name == "winsound"
    assert fake.calls == [
        (str(wav), FakeWinsound.SND_FILENAME | FakeWinsound.SND_ASYNC | FakeWinsound.SND_NODEFAULT),
        (None, 0),
    ]
    with pytest.raises(TTSError, match="not found"):
        player.play(tmp_path / "missing.wav")


def test_null_player_records_calls(tmp_path):
    player = NullPlayer()
    p = tmp_path / "x.wav"
    player.play(p)
    player.stop()
    assert player.played == [p]
    assert player.stop_calls == 1
