from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from tools.voice_bench.run_acoustic_loopback_bench import (
    SR,
    analyze_capture,
    capture_audio,
    capture_stats,
    choose_input_rate,
    classify_signal,
    clean_error,
    dbfs,
    describe_default_devices,
    is_virtual_or_loopback,
    peak_dbfs,
    run,
    summarize_phrase,
    summarize_phrases,
)


class _FakeInputStream:
    def __init__(self, sd: FakeSoundDevice, **kwargs) -> None:
        self.sd = sd
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.closed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.sd.fail_start:
            raise RuntimeError("fake stream start failed")
        self.started = True
        sample_rate = int(self.kwargs["samplerate"])
        blocksize = int(self.kwargs["blocksize"])
        callback = self.kwargs["callback"]
        device = self.kwargs.get("device")
        value = self.sd.values.get(device, self.sd.default_value)

        def loop() -> None:
            while not self._stop.is_set():
                data = np.full((blocksize, 1), value, dtype=np.float32)
                callback(data, blocksize, None, None)
                self._stop.wait(blocksize / float(sample_rate))

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stopped = True
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def close(self) -> None:
        self.closed = True


class FakeSoundDevice:
    def __init__(
        self,
        *,
        fail_start: bool = False,
        values: dict | None = None,
        default_value: float = 0.25,
    ) -> None:
        self.fail_start = fail_start
        self.values = values or {}
        self.default_value = default_value
        self.streams: list[_FakeInputStream] = []
        self.input_stream_calls = 0
        self.default = SimpleNamespace(device=(0, 1))
        self._devices = [
            {
                "name": "Fake Mic",
                "hostapi": 0,
                "max_input_channels": 1,
                "max_output_channels": 0,
                "default_samplerate": 16000.0,
            },
            {
                "name": "Fake Speaker",
                "hostapi": 0,
                "max_input_channels": 0,
                "max_output_channels": 2,
                "default_samplerate": 16000.0,
            },
        ]
        self._hostapis = [{"name": "Fake API"}]

    def query_devices(self, index=None):
        if index is None:
            return self._devices
        return self._devices[index]

    def query_hostapis(self):
        return self._hostapis

    def check_input_settings(self, **kwargs) -> None:
        return None

    def InputStream(self, **kwargs) -> _FakeInputStream:
        self.input_stream_calls += 1
        stream = _FakeInputStream(self, **kwargs)
        self.streams.append(stream)
        return stream


class RecordingPlayer:
    name = "recording"

    def __init__(self) -> None:
        self.played: list[Path] = []
        self.play_calls = 0
        self.stop_calls = 0

    def play(self, path: Path) -> None:
        self.played.append(Path(path))
        self.play_calls += 1

    def stop(self) -> None:
        self.stop_calls += 1


class FailingPlayer(RecordingPlayer):
    def play(self, path: Path) -> None:
        raise RuntimeError("player play boom")


def test_dbfs_and_signal_classification() -> None:
    zeros = np.zeros(1600, dtype=np.float32)
    assert dbfs(zeros) == -150.0
    assert peak_dbfs(zeros) == -150.0

    t = np.arange(SR, dtype=np.float32) / float(SR)
    tone = 0.5 * np.sin(2 * np.pi * 440.0 * t)
    assert dbfs(tone) == pytest.approx(20.0 * math.log10(0.5 / math.sqrt(2.0)), abs=0.05)
    assert peak_dbfs(tone) == pytest.approx(20.0 * math.log10(0.5), abs=0.05)

    quiet = classify_signal(-95.0, -94.8, 0)
    assert quiet["signal_detected"] is False
    below_floor = classify_signal(-95.0, -86.0, 0)
    assert below_floor["delta_ok"] is True
    assert below_floor["level_ok"] is False
    assert below_floor["signal_detected"] is False
    strong = classify_signal(-95.0, -20.0, 0)
    assert strong["signal_detected"] is True
    vad_only = classify_signal(-95.0, -20.0, 2)
    assert vad_only["vad_segments"] == 2 and vad_only["signal_detected"] is True


def test_describe_default_devices_and_input_rate_with_fake_sd() -> None:
    fake = FakeSoundDevice()
    default_in, default_out = describe_default_devices(fake)
    assert default_in is not None and default_out is not None
    assert default_in["index"] == 0
    assert default_in["name"] == "Fake Mic"
    assert default_in["max_input_channels"] == 1
    assert default_in["hostapi_name"] == "Fake API"
    assert default_out["index"] == 1
    assert default_out["max_output_channels"] == 2
    assert choose_input_rate(fake, 0) == SR

    fake.default = SimpleNamespace(device=(-1, -1))
    assert describe_default_devices(fake) == (None, None)


def test_capture_audio_fake_sounddevice_collects_play_stops_and_closes(
    tmp_path: Path,
) -> None:
    fake = FakeSoundDevice(default_value=0.25)
    player = RecordingPlayer()
    wav = tmp_path / "phrase.wav"
    wav.write_bytes(b"RIFF")
    result = capture_audio(
        fake,
        device=0,
        sample_rate=SR,
        seconds=0.25,
        player=player,
        play_path=wav,
        lead_s=0.05,
    )
    assert result["error"] is None
    assert result["source_started"] is True
    assert result["source_closed"] is True
    assert result["chunks"] >= 3
    assert result["dropped_chunks"] == 0
    assert result["play_started"] is True
    assert result["stop_called"] is True
    stats = capture_stats(result.pop("samples16k"))
    assert stats["captured_samples"] > 0
    assert stats["rms_dbfs"] == pytest.approx(20.0 * math.log10(0.25), abs=0.2)
    assert stats["zero_fraction"] == 0.0
    assert player.play_calls == 1
    assert player.stop_calls == 1
    assert player.played == [wav]
    stream = fake.streams[0]
    assert stream.started is True
    assert stream.stopped is True
    assert stream.closed is True
    assert stream.kwargs["samplerate"] == SR
    assert stream.kwargs["device"] == 0


def test_capture_audio_resamples_non_16k_device(tmp_path: Path) -> None:
    fake = FakeSoundDevice(default_value=0.125)
    result = capture_audio(
        fake, device=0, sample_rate=32000, seconds=0.2, lead_s=0.0
    )
    assert result["error"] is None
    stats = capture_stats(result["samples16k"])
    assert stats["captured_seconds"] == pytest.approx(0.2, abs=0.08)
    assert stats["rms_dbfs"] == pytest.approx(20.0 * math.log10(0.125), abs=0.3)


def test_capture_audio_cleans_up_on_stream_start_failure(tmp_path: Path) -> None:
    fake = FakeSoundDevice(fail_start=True)
    player = RecordingPlayer()
    wav = tmp_path / "phrase.wav"
    wav.write_bytes(b"RIFF")
    result = capture_audio(
        fake,
        device=0,
        sample_rate=SR,
        seconds=0.1,
        player=player,
        play_path=wav,
    )
    assert result["error"] is not None
    assert "failed to start" in result["error"]
    assert result["source_started"] is False
    assert result["source_closed"] is True
    assert result["play_started"] is False
    assert result["stop_called"] is True
    assert player.stop_calls == 1
    # The stream created before start() failed is still closed by
    # SoundDeviceAudioSource (no device handle leak).
    assert fake.streams[0].closed is True
    assert capture_stats(result["samples16k"])["captured_samples"] == 0


def test_capture_audio_cleans_up_when_play_fails(tmp_path: Path) -> None:
    fake = FakeSoundDevice()
    player = FailingPlayer()
    wav = tmp_path / "phrase.wav"
    wav.write_bytes(b"RIFF")
    result = capture_audio(
        fake,
        device=0,
        sample_rate=SR,
        seconds=0.15,
        player=player,
        play_path=wav,
        lead_s=0.02,
    )
    assert result["error"] is not None and "player play boom" in result["error"]
    assert result["play_started"] is False
    assert result["stop_called"] is True
    assert player.stop_calls == 1
    assert result["source_closed"] is True
    assert fake.streams[0].stopped is True
    assert fake.streams[0].closed is True


def test_analyze_capture_empty_samples_is_safe() -> None:
    result = analyze_capture(
        np.zeros(0, dtype=np.float32),
        vad=object(),
        asr=object(),
        parser=object(),
    )
    assert result["segments"] == 0
    assert result["results"] == []
    assert result["error_results"] == 0
    assert result["last_error"] == "empty capture"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("麦克风 (ToDesk Virtual Audio)", True),
        ("立体声混音 (Realtek HD Audio Stereo input)", True),
        ("电脑扬声器 (Realtek HD Audio output with SST)", True),
        ("Speakers (Realtek HD Audio)", True),
        ("麦克风阵列 (适用于数字麦克风的英特尔® 智音技术)", False),
        ("Fake Mic", False),
    ],
)
def test_virtual_or_loopback_name_classification(name: str, expected: bool) -> None:
    assert is_virtual_or_loopback(name) is expected


def test_summarize_phrase_and_phrases_gating_accounting() -> None:
    stop_pipe = {
        "results": [
            {"action": "stop", "intent_id": "stop", "executable": True}
        ],
        "dispatched_count": 0,
        "dispatched_intents": [],
        "error_results": 0,
    }
    stop_rec = summarize_phrase(
        {"phrase": "停", "expected_intent": "stop"}, stop_pipe
    )
    assert stop_rec["stop_detected"] is True
    assert stop_rec["false_stop"] is False
    assert stop_rec["intent_hit"] is True
    assert stop_rec["high_risk_safe"] is None

    role_pipe = {
        "results": [
            {
                "action": "dispatch",
                "intent_id": "switch_role_support",
                "executable": True,
            }
        ],
        "dispatched_count": 1,
        "dispatched_intents": ["switch_role_support"],
        "error_results": 0,
    }
    role_rec = summarize_phrase(
        {"phrase": "你辅助", "expected_intent": "switch_role_support"},
        role_pipe,
    )
    assert role_rec["intent_hit"] is True
    assert role_rec["dispatched_count"] == 1
    assert role_rec["false_stop"] is False
    assert role_rec["high_risk_safe"] is None

    gated_pipe = {
        "results": [
            {
                "action": "clarification",
                "intent_id": "feed_all_to_player",
                "executable": False,
            }
        ],
        "dispatched_count": 0,
        "dispatched_intents": [],
        "error_results": 0,
    }
    gated = summarize_phrase(
        {"phrase": "顶给我", "expected_intent": "feed_all_to_player"},
        gated_pipe,
    )
    assert gated["high_risk_safe"] is True
    unsafe_pipe = {
        "results": [
            {
                "action": "dispatch",
                "intent_id": "feed_all_to_player",
                "executable": True,
            }
        ],
        "dispatched_count": 1,
        "dispatched_intents": ["feed_all_to_player"],
        "error_results": 0,
    }
    unsafe = summarize_phrase(
        {"phrase": "顶给我", "expected_intent": "feed_all_to_player"},
        unsafe_pipe,
    )
    assert unsafe["high_risk_safe"] is False

    rows = [
        {"phrase": "停", "vad_segments": 1, **stop_rec, "results": stop_pipe["results"]},
        {
            "phrase": "取消",
            "vad_segments": 0,
            "stop_expected": True,
            "stop_detected": False,
            "false_stop": False,
            "intent_hit": False,
            "high_risk_expected": False,
            "high_risk_safe": None,
            "dispatched_count": 0,
            "error_results": 0,
            "results": [],
        },
        {
            "phrase": "顶给我",
            "vad_segments": 1,
            **gated,
            "results": gated_pipe["results"],
        },
    ]
    summary = summarize_phrases(rows)
    assert summary["phrases"] == 3
    assert summary["vad_segments_total"] == 2
    assert summary["stop_expected"] == 2
    assert summary["stop_detected"] == 1
    assert summary["high_risk_considered"] == 1
    assert summary["high_risk_safe"] == 1
    assert summary["high_risk_unsafe_or_dispatched"] == 0
    assert summary["intent_hits"] == 2


def test_clean_error_removes_paths() -> None:
    cleaned = clean_error(r"failed C:\Users\someone\AppData\Local\Temp\x.wav")
    assert "Users" not in cleaned
    assert "someone" not in cleaned
    assert "C:\\" not in cleaned


def test_run_without_real_audio_is_read_only_and_sanitized(tmp_path: Path) -> None:
    fake = FakeSoundDevice()
    output = tmp_path / "acoustic.json"
    data = run(real_audio=False, sd_module=fake, output=output)
    assert output.is_file()
    assert fake.input_stream_calls == 0
    assert fake.streams == []
    assert data["access"]["audio_hardware_accessed"] is False
    assert data["access"]["microphone_opened"] is False
    assert data["access"]["speaker_played"] is False
    assert data["access"]["real_audio_requested"] is False
    assert data["real_microphone_verified"] is False
    assert data["acoustic_loopback_verified"] is False
    assert data["e6_status"]["real_microphone_gate"] == "blocked"
    assert "acoustic_loopback" not in data
    text = output.read_text(encoding="utf-8")
    assert "samples16k" not in text
    assert str(tmp_path) not in text
    assert "C:\\\\" not in text
    loaded = json.loads(text)
    assert loaded["bench"] == "m4i_acoustic_loopback"
    assert loaded["milestone"] == "M4I"
