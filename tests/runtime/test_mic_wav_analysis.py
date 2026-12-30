from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from qiuqiu.speech.audio_io import write_wav
from tools.voice_bench.analyze_mic_wav import (
    SR,
    MicWavError,
    analyze_wav_file,
    apply_gain_limited,
    apply_noise_gate,
    build_conditions,
    detect_active_regions,
    frame_rms_db,
    load_wav_for_analysis,
    main,
    noise_floor_stats,
    parse_gain_list,
    prepare_condition,
    signal_stats,
    summarize_condition,
    summarize_conditions,
)


def _sine(seconds: float, amplitude: float, sr: int = SR, freq: float = 440.0):
    t = np.arange(round(sr * seconds), dtype=np.float32) / float(sr)
    return (amplitude * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def _empty_analysis() -> dict:
    return {
        "results": [],
        "dispatched_intents": [],
        "dispatched_count": 0,
        "error_results": 0,
        "halted": False,
        "last_error": None,
    }


def test_signal_stats_and_noise_floor() -> None:
    zeros = np.zeros(SR, dtype=np.float32)
    stats = signal_stats(zeros)
    assert stats["rms_dbfs"] == -150.0
    assert stats["peak_dbfs"] == -150.0
    assert stats["peak_lsb16"] == 0.0
    assert stats["zero_fraction"] == 1.0

    tone = _sine(1.0, 0.5)
    tone_stats = signal_stats(tone)
    assert tone_stats["rms_dbfs"] == pytest.approx(-9.03, abs=0.05)
    assert tone_stats["peak_dbfs"] == pytest.approx(-6.02, abs=0.05)
    assert tone_stats["peak_lsb16"] == pytest.approx(16384.0, rel=0.01)
    assert tone_stats["zero_fraction"] < 0.01

    floor = noise_floor_stats(zeros)
    assert floor["frames"] == 20
    assert floor["p20_dbfs"] == -150.0
    assert floor["p50_dbfs"] == -150.0
    assert len(frame_rms_db(zeros)) == 20
    assert len(frame_rms_db(np.zeros(10, dtype=np.float32))) == 0


def test_detect_active_regions_merge_filter_and_short_blip() -> None:
    x = np.concatenate(
        [
            np.zeros(SR, dtype=np.float32),
            _sine(0.5, 0.01),
            np.zeros(int(0.2 * SR), dtype=np.float32),
            _sine(0.4, 0.01),
            np.zeros(SR, dtype=np.float32),
        ]
    )
    regions = detect_active_regions(x, noise_floor_dbfs=-150.0)
    assert len(regions) == 1
    assert regions[0]["start_s"] == pytest.approx(1.0, abs=0.06)
    assert regions[0]["end_s"] == pytest.approx(2.1, abs=0.06)
    assert regions[0]["rms_dbfs"] == pytest.approx(-43.88, abs=0.3)
    assert regions[0]["peak_dbfs"] == pytest.approx(-40.0, abs=0.3)
    assert regions[0]["peak_lsb16"] > 0.0
    assert regions[0]["distinct_int16_levels"] > 1

    split = detect_active_regions(
        x, noise_floor_dbfs=-150.0, merge_gap_s=0.1
    )
    assert len(split) == 2

    blip = np.concatenate(
        [
            np.zeros(SR, dtype=np.float32),
            _sine(0.1, 0.1),
            np.zeros(SR, dtype=np.float32),
        ]
    )
    assert detect_active_regions(blip, noise_floor_dbfs=-150.0) == []
    assert detect_active_regions(np.zeros(0, dtype=np.float32), noise_floor_dbfs=-150.0) == []


def test_apply_gain_limited_clips_and_validates() -> None:
    x = np.array([0.2, -0.2, 0.05, -0.05], dtype=np.float32)
    scaled, meta = apply_gain_limited(x, 20.0)
    assert meta["applied_gain_db"] == 20.0
    assert meta["linear_gain"] == pytest.approx(10.0)
    assert meta["clipped_fraction"] == 0.5
    assert float(np.max(np.abs(scaled))) == pytest.approx(0.98)
    assert scaled.dtype == np.float32

    unchanged, raw_meta = apply_gain_limited(x, 0.0)
    assert raw_meta["clipped_fraction"] == 0.0
    assert np.array_equal(unchanged, x)

    small = np.array([0.0005, -0.0005], dtype=np.float32)
    boosted, boost_meta = apply_gain_limited(small, 40.0)
    assert boost_meta["clipped_fraction"] == 0.0
    assert np.allclose(boosted, small * 100.0, atol=1e-6)

    with pytest.raises(ValueError, match="finite"):
        apply_gain_limited(x, float("nan"))


def test_apply_noise_gate_does_not_amplify_pure_noise() -> None:
    x = np.concatenate(
        [
            np.zeros(int(0.1 * SR), dtype=np.float32),
            _sine(0.2, 0.01),
            np.zeros(int(0.1 * SR), dtype=np.float32),
        ]
    )
    gated, meta = apply_noise_gate(x, threshold_dbfs=-60.0)
    assert meta["gated_fraction"] > 0.4
    assert float(np.max(np.abs(gated))) == pytest.approx(0.01, abs=1e-4)
    assert float(np.max(np.abs(gated[: int(0.09 * SR)]))) == 0.0
    assert float(np.max(np.abs(gated[int(0.35 * SR) :]))) == 0.0

    quiet_noise = _sine(0.5, 1e-4, freq=500.0)
    blocked, blocked_meta = apply_noise_gate(
        quiet_noise, threshold_dbfs=-60.0
    )
    assert blocked_meta["gated_fraction"] == 1.0
    assert float(np.max(np.abs(blocked))) == 0.0


def test_build_conditions_and_parse_gain_list() -> None:
    conditions = build_conditions((0.0, 20.0, 40.0))
    assert [c["name"] for c in conditions] == [
        "raw_0db",
        "gain_20db",
        "gain_40db",
        "gated_raw_0db",
        "gated_gain_20db",
        "gated_gain_40db",
        "auto_gated_max60db",
    ]
    inserted = build_conditions((20.0,))
    assert inserted[0]["name"] == "raw_0db"
    assert any(c["name"] == "gated_raw_0db" for c in inserted)

    assert parse_gain_list("0, 20, 30,40") == (0.0, 20.0, 30.0, 40.0)
    assert parse_gain_list("60,60,0") == (0.0, 60.0)
    for bad in ("", "abc", "-5", "81", "nan", "inf"):
        with pytest.raises(ValueError):
            parse_gain_list(bad)


def test_prepare_condition_gain_gate_and_auto_metadata() -> None:
    x = _sine(0.5, 0.05)
    y, meta = prepare_condition(
        x, {"name": "gain_20db", "gain_db": 20.0, "gate": False}, gate_threshold_dbfs=-60.0
    )
    assert meta["applied_gain_db"] == 20.0
    assert meta["gated_fraction"] == 0.0
    assert meta["clipped_fraction"] == 0.0
    assert float(np.max(np.abs(y))) == pytest.approx(0.5, abs=0.01)
    assert len(y) == len(x)

    z = np.concatenate([np.zeros(SR // 2, dtype=np.float32), x])
    gated, gate_meta = prepare_condition(
        z, {"name": "gated_gain_20db", "gain_db": 20.0, "gate": True}, gate_threshold_dbfs=-60.0
    )
    assert gate_meta["gated_fraction"] == pytest.approx(0.5, abs=0.02)
    assert float(np.max(np.abs(gated[: SR // 2 - SR // 20]))) == 0.0
    assert float(np.max(np.abs(gated))) == pytest.approx(0.5, abs=0.01)

    tiny = _sine(0.2, 0.0005)
    auto_y, auto_meta = prepare_condition(
        tiny,
        {
            "name": "auto_gated_max60db",
            "gain_db": 0.0,
            "gate": True,
            "auto_gain": True,
            "max_gain_db": 60.0,
        },
        gate_threshold_dbfs=-140.0,
    )
    assert auto_meta["gate_threshold_dbfs"] == -140.0
    assert auto_meta["applied_gain_db"] == 60.0
    assert auto_meta["auto_gain_max_db"] == 60.0
    assert float(np.max(np.abs(auto_y))) == pytest.approx(0.5, abs=0.01)

    empty_y, empty_meta = prepare_condition(
        np.zeros(0, dtype=np.float32),
        {"name": "auto", "gain_db": 0.0, "gate": True, "auto_gain": True},
        gate_threshold_dbfs=-60.0,
    )
    assert empty_y.size == 0
    assert empty_meta["applied_gain_db"] == 0.0


def _rows_for_summary() -> dict:
    return {
        "results": [
            {"asr_text": "停。", "action": "stop", "intent_id": "stop", "executable": True, "e2e_latency_ms": 300.0},
            {"asr_text": "取消。", "action": "stop", "intent_id": "stop", "executable": True, "e2e_latency_ms": 310.0},
            {"asr_text": "别动。", "action": "stop", "intent_id": "stop", "executable": True, "e2e_latency_ms": 320.0},
            {"asr_text": "你辅助。", "action": "dispatch", "intent_id": "switch_role_support", "executable": True, "e2e_latency_ms": 330.0},
            {"asr_text": "顶给我。", "action": "clarification", "intent_id": "feed_all_to_player", "executable": False, "e2e_latency_ms": 340.0},
        ],
        "dispatched_intents": ["switch_role_support"],
        "dispatched_count": 1,
        "error_results": 0,
        "halted": False,
        "last_error": None,
    }


def test_summarize_condition_alignment_and_high_risk_gating() -> None:
    x = _sine(0.5, 0.05)
    condition = {"name": "gain_20db", "gain_db": 20.0, "gate": False}
    processed, transform = prepare_condition(
        x, condition, gate_threshold_dbfs=-60.0
    )
    summary = summarize_condition(
        condition, processed, transform, _rows_for_summary()
    )
    assert summary["vad_segments"] == 5
    assert summary["aligned_to_expected_sequence"] is True
    assert summary["sequence_matches"] == [True, True, True, True, True]
    assert summary["sequence_hit_count"] == 5
    assert summary["stop_actions"] == 3
    assert summary["expected_stop_position_hits"] == 3
    assert summary["recognized_expected_intents"] == 5
    assert summary["high_risk_dispatched"] is False
    assert summary["dispatched_count"] == 1
    assert summary["e2e_latency_ms"]["p50_ms"] == 320.0

    unsafe = _rows_for_summary()
    unsafe["results"][4] = {
        "asr_text": "顶给我。",
        "action": "dispatch",
        "intent_id": "feed_all_to_player",
        "executable": True,
        "e2e_latency_ms": 341.0,
    }
    unsafe["dispatched_intents"] = ["switch_role_support", "feed_all_to_player"]
    unsafe["dispatched_count"] = 2
    unsafe_summary = summarize_condition(condition, processed, transform, unsafe)
    assert unsafe_summary["high_risk_dispatched"] is True

    misaligned = summarize_condition(
        condition,
        processed,
        transform,
        {
            "results": [{"asr_text": "。", "action": "ignored", "intent_id": None, "executable": False}],
            "dispatched_intents": [],
            "dispatched_count": 0,
            "error_results": 0,
            "halted": False,
            "last_error": None,
        },
    )
    assert misaligned["aligned_to_expected_sequence"] is False
    assert misaligned["sequence_matches"] is None
    assert misaligned["sequence_hit_count"] is None
    assert misaligned["expected_stop_position_hits"] is None


def test_summarize_conditions_verdicts() -> None:
    empty = summarize_conditions(
        [
            {
                "name": "raw_0db",
                "vad_segments": 3,
                "recognized_expected_intents": 0,
                "stop_actions": 0,
                "dispatched_count": 0,
                "high_risk_dispatched": False,
                "sequence_hit_count": None,
            }
        ]
    )
    assert empty["verdict"] == "sample_not_sufficient_for_command_recognition"
    assert empty["conditions_with_vad_segments"] == 1
    assert empty["conditions_with_stop_actions"] == 0

    partial = summarize_conditions(
        [
            {
                "name": "gain_40db",
                "vad_segments": 5,
                "recognized_expected_intents": 1,
                "stop_actions": 1,
                "dispatched_count": 1,
                "high_risk_dispatched": True,
                "sequence_hit_count": 1,
            }
        ]
    )
    assert partial["verdict"] == "partial_command_signal_recovered_requires_review"
    assert partial["conditions_with_expected_intent_hits"] == 1
    assert partial["conditions_with_high_risk_dispatch"] == 1
    assert partial["high_risk_dispatch_conditions"] == ["gain_40db"]
    assert partial["best_aligned_sequence_hits"] == 1


def test_load_wav_errors_and_stereo_mono_average(tmp_path: Path) -> None:
    with pytest.raises(MicWavError, match="not found"):
        load_wav_for_analysis(tmp_path / "missing.wav")

    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"not a real wav")
    with pytest.raises(MicWavError, match="cannot decode"):
        load_wav_for_analysis(corrupt)

    stereo = tmp_path / "stereo.wav"
    left = _sine(0.25, 0.5, sr=44100)
    right = np.zeros_like(left)
    sf.write(str(stereo), np.stack([left, right], axis=1), 44100, subtype="PCM_16")
    loaded = load_wav_for_analysis(stereo)
    assert loaded["file"] == "stereo.wav"
    assert loaded["channels"] == 2
    assert loaded["sample_rate"] == 44100
    assert loaded["duration_s"] == pytest.approx(0.25, abs=0.01)
    assert loaded["sha256"]
    assert len(loaded["samples16k"]) == pytest.approx(SR * 0.25, abs=2)
    assert "_" not in str(loaded["file"])
    assert "samples16k" not in " ".join(k for k in loaded if k != "samples16k")

    mono = tmp_path / "mono.wav"
    write_wav(mono, _sine(0.2, 0.1, sr=16000), 16000)
    mono_loaded = load_wav_for_analysis(mono)
    assert len(mono_loaded["samples16k"]) == round(0.2 * SR)


def test_analyze_wav_file_with_fake_analyzer_writes_sanitized_json(
    tmp_path: Path,
) -> None:
    wav = tmp_path / "mic_sample.wav"
    write_wav(wav, _sine(1.0, 0.001, sr=44100), 44100)
    out = tmp_path / "human_mic_analysis.json"

    def fake_analyze(samples):
        return _empty_analysis()

    data = analyze_wav_file(
        wav, gains=(0.0, 20.0, 40.0), output_json=out, analyze_fn=fake_analyze
    )
    assert data["bench"] == "m4j_human_mic_calibration"
    assert data["milestone"] == "M4J"
    assert data["input"]["file"] == "mic_sample.wav"
    assert data["input"]["sample_rate"] == 44100
    assert data["raw_stats"]["peak_lsb16"] == pytest.approx(32.77, abs=0.5)
    assert data["models"] == {"injected_analyzer": True}
    names = [c["name"] for c in data["conditions"]]
    assert names == [
        "raw_0db",
        "gain_20db",
        "gain_40db",
        "gated_raw_0db",
        "gated_gain_20db",
        "gated_gain_40db",
        "auto_gated_max60db",
    ]
    assert all(c["vad_segments"] == 0 for c in data["conditions"])
    assert data["summary"]["verdict"] == "sample_not_sufficient_for_command_recognition"
    assert data["summary"]["conditions_with_stop_actions"] == 0
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    loaded = json.loads(text)
    assert loaded["bench"] == "m4j_human_mic_calibration"
    assert "samples16k" not in text
    assert str(tmp_path) not in text
    assert "mic_sample.wav" in text


def test_analyze_wav_file_partial_verdict_with_fake_stop(tmp_path: Path) -> None:
    wav = tmp_path / "synthetic.wav"
    write_wav(wav, _sine(0.5, 0.01, sr=16000), 16000)

    def fake_stop(samples):
        return {
            "results": [
                {
                    "asr_text": "停。",
                    "action": "stop",
                    "intent_id": "stop",
                    "executable": True,
                    "e2e_latency_ms": 100.0,
                }
            ],
            "dispatched_intents": [],
            "dispatched_count": 0,
            "error_results": 0,
            "halted": False,
            "last_error": None,
        }

    data = analyze_wav_file(wav, gains=(0.0,), analyze_fn=fake_stop)
    assert data["summary"]["verdict"] == "partial_command_signal_recovered_requires_review"
    assert data["summary"]["conditions_with_stop_actions"] >= 1


def test_cli_rejects_missing_wav_and_bad_gain_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--wav", str(tmp_path / "missing.wav")]) == 2
    assert "not found" in capsys.readouterr().err

    wav = tmp_path / "x.wav"
    write_wav(wav, _sine(0.1, 0.01), 16000)
    assert main(["--wav", str(wav), "--gain-db", "abc"]) == 2
    assert "invalid --gain-db" in capsys.readouterr().err

    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"junk")
    assert main(["--wav", str(corrupt)]) == 2
    assert "cannot decode" in capsys.readouterr().err
