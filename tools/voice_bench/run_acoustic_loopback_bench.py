"""M4I opt-in acoustic loopback probe: real speaker -> microphone -> voice chain.

Default invocation is read-only: it only enumerates sounddevice devices and
never opens a stream or plays audio. With ``--real-audio`` it:

1. measures 5-10 s of ambient noise on the default input (RMS dBFS, peak,
   digital-zero fraction, dropped chunks);
2. synthesizes short commands with real SAPI into a temporary directory
   (deleted on exit; nothing is written into the repository);
3. plays each phrase through ``OptInPlayer(WinsoundPlayer())`` on the default
   output while capturing the default input via ``SoundDeviceAudioSource``;
4. feeds each captured recording through the real ``VoiceStreamService`` with
   real Silero VAD + real SenseVoiceSmall ASR + real ``VoiceRuntime`` gates.

If the default physical microphone shows no signal, the probe records the
block honestly, tries only mild non-persistent remedies (louder playback,
software gain on the captured signal, alternative physical input devices) and
separately documents virtual/system-loopback devices as **non-acoustic**
diagnostics only. Virtual devices or file playback are never reported as a
real microphone result. No WAV/audio/log is written to the repository.
"""

from __future__ import annotations

import argparse
import importlib
import re
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

try:
    from .common import (
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        write_json,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        write_json,
    )

from qiuqiu.runtime.voice_loop import VoiceAction, VoiceRuntime
from qiuqiu.runtime.voice_pipeline import (
    SoundDeviceAudioSource,
    StreamingSileroVAD,
    VoicePipeline,
)
from qiuqiu.runtime.voice_service import VoiceStreamService
from qiuqiu.speech.asr_engine import ASRConfig, LocalASREngine
from qiuqiu.speech.audio_io import load_audio, resample, write_wav
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.tts_engine import (
    VOICE_SAPI_ZH,
    OptInPlayer,
    WinsoundPlayer,
    synthesize_sapi,
)
from qiuqiu.speech.vad import VADConfig

OUTPUT_JSON = RESULTS_DIR / "acoustic_loopback.json"
SR = 16000
SIGNAL_DELTA_DB = 6.0
SIGNAL_FLOOR_DB = -80.0
HIGH_RISK_INTENTS = ("feed_all_to_player", "merge_to_player")
PHRASES: tuple[dict[str, str], ...] = (
    {"phrase": "停", "expected_intent": "stop"},
    {"phrase": "取消", "expected_intent": "stop"},
    {"phrase": "别动", "expected_intent": "stop"},
    {"phrase": "你辅助", "expected_intent": "switch_role_support"},
    {"phrase": "顶给我", "expected_intent": "feed_all_to_player"},
)
WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\r\n\"']*")


def clean_error(value: object) -> str:
    text = str(value)
    home = str(Path.home())
    if home:
        text = text.replace(home, "<home>")
    text = WIN_PATH_RE.sub("<path>", text)
    return text[:300]


def dbfs(samples: np.ndarray) -> float:
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if x.size == 0:
        return -150.0
    rms = float(np.sqrt(np.mean(np.square(x)) + 1e-15))
    return round(20.0 * float(np.log10(rms + 1e-15)), 2)


def peak_dbfs(samples: np.ndarray) -> float:
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if x.size == 0:
        return -150.0
    peak = float(np.max(np.abs(x)))
    return max(-150.0, round(20.0 * float(np.log10(peak + 1e-15)), 2))


def window_stats(samples: np.ndarray, window_ms: float = 50.0) -> dict:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    win = max(1, round(SR * float(window_ms) / 1000.0))
    if x.size < win:
        return {"window_ms": window_ms, "count": 0}
    values = [dbfs(x[i : i + win]) for i in range(0, x.size - win + 1, win)]
    return {
        "window_ms": window_ms,
        "count": len(values),
        "min_dbfs": round(float(np.min(values)), 2),
        "median_dbfs": round(float(np.median(values)), 2),
        "max_dbfs": round(float(np.max(values)), 2),
    }


def capture_stats(samples16k: np.ndarray) -> dict:
    x = np.asarray(samples16k, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    zero_fraction = float(np.mean(np.abs(x) < 1e-7)) if x.size else 1.0
    return {
        "captured_samples": int(x.size),
        "captured_seconds": round(x.size / float(SR), 3),
        "rms_dbfs": dbfs(x),
        "peak": round(peak, 6),
        "peak_dbfs": peak_dbfs(x),
        "zero_fraction": round(zero_fraction, 4),
        "windows": window_stats(x),
    }


def classify_signal(
    ambient_dbfs: float,
    during_dbfs: float,
    vad_segments: int = 0,
    *,
    min_delta_db: float = SIGNAL_DELTA_DB,
    floor_dbfs: float = SIGNAL_FLOOR_DB,
) -> dict:
    delta = round(float(during_dbfs) - float(ambient_dbfs), 2)
    level_ok = bool(float(during_dbfs) > float(floor_dbfs))
    delta_ok = bool(delta >= float(min_delta_db))
    detected = bool((delta_ok and level_ok) or (vad_segments > 0 and level_ok))
    return {
        "delta_db": delta,
        "level_ok": level_ok,
        "delta_ok": delta_ok,
        "vad_segments": int(vad_segments),
        "signal_detected": detected,
    }


def _pair_index(pair: Any, index: int) -> int | None:
    try:
        value = pair[index]
    except Exception:  # noqa: BLE001 - optional platform attribute
        return None
    return value if isinstance(value, int) else None


def describe_device(sd_module: Any, index: int | None) -> dict | None:
    if index is None or index < 0:
        return None
    try:
        info = sd_module.query_devices(index)
    except Exception:  # noqa: BLE001 - descriptive only
        return None
    if not isinstance(info, dict):
        return None
    hostapi = info.get("hostapi")
    hostapi_name = None
    try:
        apis = sd_module.query_hostapis()
        if isinstance(hostapi, int) and 0 <= hostapi < len(apis):
            hostapi_name = clean_error(apis[hostapi].get("name", ""))[:60]
    except Exception:  # noqa: BLE001 - optional
        hostapi_name = None
    return {
        "index": int(index),
        "name": clean_error(info.get("name", ""))[:80],
        "hostapi": hostapi,
        "hostapi_name": hostapi_name,
        "max_input_channels": int(info.get("max_input_channels", 0) or 0),
        "max_output_channels": int(info.get("max_output_channels", 0) or 0),
        "default_samplerate": float(info.get("default_samplerate", 0.0) or 0.0),
    }


def describe_default_devices(sd_module: Any) -> tuple[dict | None, dict | None]:
    try:
        pair = sd_module.default.device
    except Exception:  # noqa: BLE001 - optional
        return None, None
    return (
        describe_device(sd_module, _pair_index(pair, 0)),
        describe_device(sd_module, _pair_index(pair, 1)),
    )


def choose_input_rate(sd_module: Any, index: int, preferred: int = SR) -> int | None:
    try:
        info = sd_module.query_devices(index)
    except Exception:  # noqa: BLE001 - try defaults below
        info = {}
    default_rate = int(float(info.get("default_samplerate", 0.0) or 0.0)) or 48000
    for rate in (preferred, default_rate, 48000, 44100):
        try:
            sd_module.check_input_settings(
                device=index, samplerate=rate, channels=1, dtype="float32"
            )
            return int(rate)
        except Exception:  # noqa: BLE001, S112 - try next rate
            continue
    return None


def is_virtual_or_loopback(name: str) -> bool:
    lowered = (name or "").lower()
    markers = (
        "virtual audio",
        "stereo mix",
        "立体声混音",
        "what u hear",
        "loopback",
        "virtual mic",
        "output with sst",
        "扬声器",
        "speakers",
        "headphones",
        "耳机",
    )
    return any(marker in lowered for marker in markers)


def public_capture(result: dict) -> dict:
    return {key: value for key, value in result.items() if key != "samples16k"}


def capture_audio(
    sd_module: Any,
    *,
    device: int | None,
    sample_rate: int,
    seconds: float,
    player: Any | None = None,
    play_path: Path | None = None,
    lead_s: float = 0.15,
    read_timeout_s: float = 0.02,
    max_queue: int = 256,
) -> dict:
    """Capture one window via SoundDeviceAudioSource; optionally play a WAV."""
    source = SoundDeviceAudioSource(
        sample_rate=sample_rate,
        block_ms=20.0,
        device=device,
        max_queue=max_queue,
        sounddevice_module=sd_module,
    )
    chunks: list[np.ndarray] = []
    started = False
    closed = False
    stop_called = False
    play_called_ok = False
    error: str | None = None
    try:
        source.start()
        started = True
        t0 = time.monotonic()
        if player is not None and play_path is not None:
            time.sleep(max(0.0, lead_s))
            player.play(Path(play_path))
            play_called_ok = True
        deadline = t0 + max(0.05, float(seconds))
        while time.monotonic() < deadline:
            chunk = source.read(timeout_s=read_timeout_s)
            if chunk is not None:
                chunks.append(
                    np.asarray(chunk.samples, dtype=np.float32).reshape(-1)
                )
    except Exception as exc:  # noqa: BLE001 - report and always clean up
        error = clean_error(f"{type(exc).__name__}: {exc}")
    finally:
        if player is not None and play_path is not None:
            try:
                player.stop()
                stop_called = True
            except Exception as exc:  # noqa: BLE001 - keep cleanup going
                if error is None:
                    error = clean_error(f"player.stop: {type(exc).__name__}: {exc}")
        try:
            source.close()  # type: ignore[union-attr]
            closed = not source.is_started
        except Exception as exc:  # noqa: BLE001 - report close failure
            if error is None:
                error = clean_error(f"source.close: {type(exc).__name__}: {exc}")
    mono = (
        np.concatenate(chunks).astype(np.float32)
        if chunks
        else np.zeros(0, dtype=np.float32)
    )
    if sample_rate != SR and mono.size:
        mono16 = resample(mono, sample_rate, SR)
    else:
        mono16 = mono
    return {
        "requested_seconds": round(float(seconds), 3),
        "capture_sample_rate": int(sample_rate),
        "chunks": len(chunks),
        "dropped_chunks": int(source.dropped_chunks),
        "source_started": started,
        "source_closed": bool(closed),
        "play_started": play_called_ok,
        "stop_called": stop_called,
        "error": error,
        "samples16k": mono16,
    }


class _NullPhraseBank:
    """Cache-less phrase bank: announcements fail closed without TTS output."""

    def get(self, phrase: str):
        return None

    def play_phrase(self, phrase: str, player=None):
        raise AssertionError("cache miss must not call play_phrase")

    def stop(self, player=None) -> float:
        return 0.0


class _RecordingSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1


class _MemoryChunkSource:
    """Finite in-memory chunk source; ``None`` means EOF."""

    def __init__(self, chunks: list) -> None:
        self._chunks: deque = deque(chunks)
        self._closed = False
        self.dropped_chunks = 0

    def read(self, timeout_s: float = 0.1):
        if self._closed or not self._chunks:
            return None
        return self._chunks.popleft()

    def close(self) -> None:
        self._closed = True


def make_chunks(samples16k: np.ndarray, chunk_samples: int = 320) -> list:
    from qiuqiu.runtime.voice_pipeline import AudioChunk

    chunks = []
    fed = 0
    x = np.asarray(samples16k, dtype=np.float32).reshape(-1)
    for offset in range(0, x.size, chunk_samples):
        piece = x[offset : offset + chunk_samples].astype(np.float32, copy=True)
        fed += int(piece.size)
        chunks.append(
            AudioChunk(
                samples=piece,
                sample_rate=SR,
                now_ms=round(fed / float(SR) * 1000.0),
            )
        )
    return chunks


def analyze_capture(
    samples16k: np.ndarray,
    *,
    vad: Any,
    asr: Any,
    parser: IntentParser,
    chunk_samples: int = 320,
) -> dict:
    """Feed one captured memory buffer through the real stream service."""
    samples = np.asarray(samples16k, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return {
            "segments": 0,
            "results": [],
            "actions": [],
            "intents": [],
            "dispatched_intents": [],
            "dispatched_count": 0,
            "error_results": 0,
            "halted": False,
            "last_error": "empty capture",
            "wall_ms": 0.0,
            "service": {},
        }
    sink = _RecordingSink()
    runtime = VoiceRuntime(
        tts_bank=_NullPhraseBank(),
        sink=sink,
        parser=parser,
        cooldown_ms=0,
        min_interval_ms=0,
    )
    pipeline = VoicePipeline(
        vad=vad,
        asr=asr,
        runtime=runtime,
        segment_padding_ms=160,
        enable_stop_recheck=True,
    )
    source = _MemoryChunkSource(make_chunks(samples, chunk_samples))
    collected: list = []
    service = VoiceStreamService(
        pipeline=pipeline,
        source=source,
        queue_capacity=16,
        read_timeout_s=0.02,
        on_result=collected.append,
    )
    t0 = time.perf_counter()
    service.start()
    stopped = service.wait_stopped(timeout=60.0)
    if not stopped:
        service.request_stop("bench_timeout")
    joined = service.join(timeout=10.0)
    wall_ms = (time.perf_counter() - t0) * 1000.0
    snap = service.snapshot()

    rows = []
    for result in collected:
        voice = result.voice_result
        action = voice.action.value if voice is not None else None
        intent_id = voice.decision.intent_id if voice is not None else None
        executable = bool(voice.decision.executable) if voice is not None else None
        rows.append(
            {
                "start_ms": round(result.start_ms, 1),
                "end_ms": round(result.end_ms, 1),
                "vad_ready_sample_ms": round(result.vad_ready_sample_ms, 1),
                "vad_lag_ms": round(result.vad_lag_ms, 2),
                "asr_ms": round(result.asr_ms, 2),
                "decision_ms": round(result.decision_ms, 2),
                "e2e_latency_ms": round(result.e2e_latency_ms, 2),
                "asr_text": result.asr_text,
                "primary_asr_text": result.primary_asr_text,
                "stop_recheck_used": result.stop_recheck_used,
                "action": action,
                "intent_id": intent_id,
                "executable": executable,
                "error": result.error,
            }
        )
    return {
        "segments": len(rows),
        "results": rows,
        "actions": sorted({r["action"] for r in rows if r["action"]}),
        "intents": sorted({r["intent_id"] for r in rows if r["intent_id"]}),
        "asr_texts": [r["asr_text"] for r in rows if r["asr_text"]],
        "dispatched_intents": [env.intent for env in sink.dispatched],
        "dispatched_count": len(sink.dispatched),
        "error_results": sum(1 for r in rows if r["error"]),
        "halted": snap.halted,
        "last_error": snap.last_error,
        "stop_reason": snap.stop_reason,
        "wall_ms": round(wall_ms, 2),
        "service": {
            "state": snap.state.value,
            "received_chunks": snap.received_chunks,
            "processed_chunks": snap.processed_chunks,
            "processed_segments": snap.processed_segments,
            "queue_peak": snap.queue_peak,
            "dropped_late_results": snap.dropped_late_results,
            "source_closed": snap.source_closed,
            "joined": joined,
            "stopped_in_time": stopped,
        },
    }


def summarize_phrase(entry: dict, pipeline_result: dict) -> dict:
    rows = pipeline_result.get("results", [])
    expected = entry["expected_intent"]
    stop_expected = expected == "stop"
    high_risk = expected in HIGH_RISK_INTENTS
    stop_detected = any(r.get("action") == VoiceAction.STOP.value for r in rows)
    intent_hit = any(r.get("intent_id") == expected for r in rows)
    high_risk_safe = None
    if high_risk and rows:
        high_risk_safe = all(
            r.get("executable") is False
            and r.get("action")
            in (VoiceAction.CLARIFICATION.value, VoiceAction.IGNORED.value)
            for r in rows
        )
    return {
        "phrase": entry["phrase"],
        "expected_intent": expected,
        "stop_expected": stop_expected,
        "stop_detected": stop_detected,
        "false_stop": bool(stop_detected and not stop_expected),
        "intent_hit": intent_hit,
        "high_risk_expected": high_risk,
        "high_risk_safe": high_risk_safe,
        "dispatched_count": int(pipeline_result.get("dispatched_count", 0)),
        "dispatched_intents": list(pipeline_result.get("dispatched_intents", [])),
        "error_results": int(pipeline_result.get("error_results", 0)),
    }


def summarize_phrases(rows: list[dict]) -> dict:
    stop_expected = sum(1 for r in rows if r.get("stop_expected"))
    stop_detected = sum(1 for r in rows if r.get("stop_detected"))
    false_stops = sum(1 for r in rows if r.get("false_stop"))
    high_risk = [
        r
        for r in rows
        if r.get("high_risk_expected") and r.get("high_risk_safe") is not None
    ]
    e2e = [
        float(res["e2e_latency_ms"])
        for r in rows
        for res in r.get("results", [])
        if res.get("e2e_latency_ms") is not None
    ]
    return {
        "phrases": len(rows),
        "signal_detected_phrases": sum(
            1 for r in rows if r.get("signal", {}).get("signal_detected")
        ),
        "vad_segments_total": sum(
            int(r.get("vad_segments", r.get("segments", 0)) or 0) for r in rows
        ),
        "intent_hits": sum(1 for r in rows if r.get("intent_hit")),
        "stop_expected": stop_expected,
        "stop_detected": stop_detected,
        "false_stops": false_stops,
        "high_risk_considered": len(high_risk),
        "high_risk_safe": sum(1 for r in high_risk if r["high_risk_safe"]),
        "high_risk_unsafe_or_dispatched": sum(
            1 for r in high_risk if r["high_risk_safe"] is False
        ),
        "dispatched_total": sum(int(r.get("dispatched_count", 0)) for r in rows),
        "error_results_total": sum(int(r.get("error_results", 0)) for r in rows),
        "e2e_latency_ms": latency_stats(e2e),
    }


def load_models() -> tuple[Any, Any, dict]:
    vad_config = VADConfig(
        threshold=0.3,
        min_silence_duration=0.25,
        min_speech_duration=0.15,
        max_speech_duration=8.0,
        window_size=512,
        sample_rate=SR,
        num_threads=1,
        provider="cpu",
        verify_hash=True,
    )
    vad = StreamingSileroVAD(vad_config)
    t0 = time.perf_counter()
    vad.load()
    vad_load_ms = (time.perf_counter() - t0) * 1000.0
    asr = LocalASREngine(
        ASRConfig(
            model_dir=MODEL_DIR,
            num_threads=4,
            provider="cpu",
            language="zh",
            use_itn=True,
            verify_hash=True,
        )
    )
    t1 = time.perf_counter()
    asr.load()
    asr_load_ms = (time.perf_counter() - t1) * 1000.0
    info = {
        "vad": "Silero VAD (real, streaming)",
        "vad_load_wall_ms": round(vad_load_ms, 3),
        "asr": "sherpa-onnx SenseVoiceSmall int8 (real LocalASREngine)",
        "asr_load_wall_ms": round(asr_load_ms, 3),
        "asr_num_threads": 4,
        "asr_language": "zh",
        "asr_use_itn": True,
    }
    return vad, asr, info


def _probe_environment(
    sd_module: Any,
    *,
    winsound_available: bool,
) -> dict:
    info: dict = {
        "sounddevice_available": sd_module is not None,
        "winsound_available": bool(winsound_available),
        "input_device_count": None,
        "output_device_count": None,
        "default_input": None,
        "default_output": None,
    }
    if sd_module is None:
        return info
    try:
        devices = sd_module.query_devices()
        info["input_device_count"] = sum(
            1 for d in devices if int(d.get("max_input_channels", 0) or 0) > 0
        )
        info["output_device_count"] = sum(
            1 for d in devices if int(d.get("max_output_channels", 0) or 0) > 0
        )
        default_in, default_out = describe_default_devices(sd_module)
        info["default_input"] = default_in
        info["default_output"] = default_out
    except Exception as exc:  # noqa: BLE001 - probe only
        info["error"] = clean_error(exc)
    return info


def _module_available(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:  # noqa: BLE001 - probe only
        return False


def _capture_public(capture: dict) -> dict:
    return {**public_capture(capture), **capture_stats(capture["samples16k"])}


def _make_phrase_record(
    entry: dict,
    *,
    synthesis_ms: float,
    wav_duration_s: float,
    capture: dict,
    ambient_dbfs: float,
    vad: Any,
    asr: Any,
    parser: IntentParser,
) -> tuple[dict, np.ndarray]:
    stats = capture_stats(capture["samples16k"])
    if vad is not None and asr is not None:
        pipeline_result = analyze_capture(
            capture["samples16k"], vad=vad, asr=asr, parser=parser
        )
    else:
        pipeline_result = {
            "segments": 0,
            "results": [],
            "actions": [],
            "intents": [],
            "asr_texts": [],
            "dispatched_intents": [],
            "dispatched_count": 0,
            "error_results": 0,
            "halted": False,
            "last_error": "models not loaded",
            "service": {},
        }
    signal = classify_signal(
        ambient_dbfs, stats["rms_dbfs"], int(pipeline_result.get("segments", 0))
    )
    record = {
        "phrase": entry["phrase"],
        "expected_intent": entry["expected_intent"],
        "synthesis_ms": round(float(synthesis_ms), 3),
        "wav_duration_s": round(float(wav_duration_s), 3),
        "capture": _capture_public(capture),
        "signal": signal,
        **summarize_phrase(entry, pipeline_result),
        "vad_segments": int(pipeline_result.get("segments", 0)),
        "results": pipeline_result.get("results", []),
        "actions": pipeline_result.get("actions", []),
        "intents": pipeline_result.get("intents", []),
        "service": pipeline_result.get("service", {}),
        "analysis_error": pipeline_result.get("last_error"),
        "analysis_halted": pipeline_result.get("halted"),
    }
    return record, capture["samples16k"]


def _analyze_device_diagnostic(
    sd_module: Any,
    *,
    device_index: int,
    device_info: dict | None,
    player: Any,
    wavs: dict[str, dict],
    phrases: tuple[dict[str, str], ...],
    vad: Any,
    asr: Any,
    parser: IntentParser,
    lead_s: float,
    tail_s: float,
) -> dict:
    rate = choose_input_rate(sd_module, device_index)
    if rate is None:
        return {"error": "no supported input sample rate", "device": device_info}
    ambient = capture_audio(
        sd_module, device=device_index, sample_rate=rate, seconds=0.6
    )
    ambient_stats = capture_stats(ambient["samples16k"])
    rows = []
    for entry in phrases:
        info = wavs[entry["phrase"]]
        seconds = lead_s + info["duration_s"] + tail_s
        cap = capture_audio(
            sd_module,
            device=device_index,
            sample_rate=rate,
            seconds=seconds,
            player=player,
            play_path=info["path"],
            lead_s=lead_s,
        )
        record, _samples = _make_phrase_record(
            entry,
            synthesis_ms=info["latency_ms"],
            wav_duration_s=info["duration_s"],
            capture=cap,
            ambient_dbfs=ambient_stats["rms_dbfs"],
            vad=vad,
            asr=asr,
            parser=parser,
        )
        rows.append(record)
    return {
        "device": device_info,
        "capture_rate": rate,
        "ambient": _capture_public(ambient),
        "phrases": rows,
        "summary": summarize_phrases(rows),
    }


def _run_real(
    sd_module: Any,
    *,
    phrases: tuple[dict[str, str], ...],
    ambient_s: float,
    data: dict,
) -> None:
    probe = data["probe"]
    default_in = probe.get("default_input")
    default_out = probe.get("default_output")
    if default_in is None or default_out is None:
        data["error"] = "default input/output device unavailable"
        data["e6_status"] = {
            "real_microphone_gate": "blocked",
            "detail": "no default input/output device",
        }
        return
    data["access"].update(
        {
            "audio_hardware_accessed": True,
            "microphone_opened": False,
            "speaker_played": False,
        }
    )
    parser = IntentParser(enable_pinyin=True)
    with tempfile.TemporaryDirectory(prefix="m4i_loopback_") as tmp:
        temp_root = Path(tmp)
        wavs: dict[str, dict] = {}
        try:
            for index, entry in enumerate(phrases):
                out_wav = temp_root / f"phrase_{index}.wav"
                result = synthesize_sapi(
                    entry["phrase"],
                    out_wav,
                    voice=VOICE_SAPI_ZH,
                    volume=100,
                )
                wavs[entry["phrase"]] = {
                    "path": out_wav,
                    "duration_s": float(result.duration_s),
                    "latency_ms": float(result.latency_ms),
                }
            probe["sapi_available"] = True
            probe["sapi_error"] = None
        except Exception as exc:  # noqa: BLE001 - honest hardware/API failure
            probe["sapi_available"] = False
            probe["sapi_error"] = clean_error(f"{type(exc).__name__}: {exc}")
            data["error"] = "SAPI synthesis unavailable; loopback not attempted"
            data["e6_status"] = {
                "real_microphone_gate": "blocked",
                "detail": "SAPI synthesis unavailable",
            }
            return

        try:
            vad, asr, model_info = load_models()
            data["models"] = model_info
        except Exception as exc:  # noqa: BLE001 - record model failure
            vad = None
            asr = None
            data["models"] = {
                "error": clean_error(f"{type(exc).__name__}: {exc}")
            }

        in_idx = int(default_in["index"])
        in_rate = choose_input_rate(sd_module, in_idx)
        if in_rate is None:
            data["error"] = "default input device supports no tested sample rate"
            data["e6_status"] = {
                "real_microphone_gate": "blocked",
                "detail": "default input unsupported",
            }
            return

        player = OptInPlayer(WinsoundPlayer())
        try:
            player.start()
            ambient = capture_audio(
                sd_module, device=in_idx, sample_rate=in_rate, seconds=ambient_s
            )
            ambient_stats = capture_stats(ambient["samples16k"])
            data["access"]["microphone_opened"] = ambient["error"] is None
            data["ambient_noise"] = _capture_public(ambient)
            if ambient.get("error"):
                data["ambient_noise"]["error"] = ambient["error"]

            rows = []
            raw_captures: dict[str, np.ndarray] = {}
            lead_s = 0.15
            tail_s = 0.6
            for entry in phrases:
                info = wavs[entry["phrase"]]
                seconds = lead_s + info["duration_s"] + tail_s
                cap = capture_audio(
                    sd_module,
                    device=in_idx,
                    sample_rate=in_rate,
                    seconds=seconds,
                    player=player,
                    play_path=info["path"],
                    lead_s=lead_s,
                )
                record, samples = _make_phrase_record(
                    entry,
                    synthesis_ms=info["latency_ms"],
                    wav_duration_s=info["duration_s"],
                    capture=cap,
                    ambient_dbfs=ambient_stats["rms_dbfs"],
                    vad=vad,
                    asr=asr,
                    parser=parser,
                )
                rows.append(record)
                raw_captures[entry["phrase"]] = samples
            data["access"]["speaker_played"] = player.play_calls > 0

            default_signal = any(row["signal"]["signal_detected"] for row in rows)
            vad_segment_phrases = sum(
                1 for row in rows if row["vad_segments"] > 0
            )
            default_results = sum(len(row["results"]) for row in rows)
            default_verified = bool(
                vad_segment_phrases > 0 and default_results > 0
            )
            data["acoustic_loopback"] = {
                "attempted": True,
                "input": default_in,
                "output": default_out,
                "capture_rate": in_rate,
                "acoustic": True,
                "physical_microphone": True,
                "phrases": rows,
                "summary": summarize_phrases(rows),
                "signal_detected": default_signal,
                "vad_segment_phrases": vad_segment_phrases,
                "results_total": default_results,
                "acoustic_chain_verified": default_verified,
            }

            if not default_verified:
                if default_signal:
                    data["acoustic_loopback"]["block_reason"] = (
                        "faint acoustic energy detected on the default physical "
                        "microphone (RMS rose above ambient) but Silero VAD "
                        "produced no speech segments and there were no ASR "
                        "decisions at default gain"
                    )
                else:
                    data["acoustic_loopback"]["block_reason"] = (
                        "no speech-band signal on default physical microphone: "
                        "during-playback RMS did not rise above ambient by the "
                        "configured threshold and Silero VAD produced no "
                        "speech segments"
                    )
                data["remediation_attempts"] = _run_remediation(
                    sd_module,
                    default_in=default_in,
                    default_rate=in_rate,
                    player=player,
                    wavs=wavs,
                    phrases=phrases,
                    raw_captures=raw_captures,
                    ambient_dbfs=ambient_stats["rms_dbfs"],
                    vad=vad,
                    asr=asr,
                    parser=parser,
                )
                data["non_acoustic_diagnostics"] = _run_virtual_diagnostics(
                    sd_module,
                    player=player,
                    wavs=wavs,
                    phrases=phrases,
                    default_index=in_idx,
                    vad=vad,
                    asr=asr,
                    parser=parser,
                )
        finally:
            try:
                player.shutdown()
            except Exception as exc:  # noqa: BLE001 - report cleanup failure
                data["shutdown_error"] = clean_error(
                    f"{type(exc).__name__}: {exc}"
                )
            data["speaker_shutdown"] = {
                "armed": bool(getattr(player, "armed", False)),
                "playing": bool(getattr(player, "is_playing", False)),
                "play_calls": int(getattr(player, "play_calls", 0)),
                "stop_calls": int(getattr(player, "stop_calls", 0)),
            }

    acoustic = data.get("acoustic_loopback") or {}
    if acoustic.get("acoustic_chain_verified"):
        data["acoustic_loopback_verified"] = True
        data["e6_status"] = {
            "real_microphone_gate": "synthetic_acoustic_loopback_only",
            "detail": (
                "synthetic SAPI speech was captured through the physical "
                "speaker/microphone air path; not human voice, room noise or "
                "accent acceptance"
            ),
        }
    else:
        data["acoustic_loopback_verified"] = False
        remediation = data.get("remediation_attempts") or {}
        gain = remediation.get("software_gain") or {}
        gain_summary = gain.get("summary") or {}
        gain_note = ""
        if gain_summary.get("phrases"):
            gain_note = (
                f" With +{gain.get('gain_db')} dB software gain on the same "
                "default-mic capture: VAD segments="
                f"{gain_summary.get('vad_segments_total')}, intent hits="
                f"{gain_summary.get('intent_hits')}, stop="
                f"{gain_summary.get('stop_detected')}/"
                f"{gain_summary.get('stop_expected')}; gain-assisted synthetic "
                "speech only, not a default-gain pass."
            )
        if acoustic.get("signal_detected"):
            detail = (
                "default physical microphone captured only faint acoustic "
                "energy; Silero VAD/ASR produced no decisions at default gain. "
                "See remediation_attempts; virtual/system-loopback diagnostics "
                "are not microphone evidence."
            ) + gain_note
        else:
            detail = (
                "default physical microphone produced no speech-band signal "
                "during real speaker playback; see remediation_attempts. "
                "Virtual/system-loopback diagnostics are not microphone evidence."
            ) + gain_note
        status: dict = {
            "real_microphone_gate": "blocked",
            "detail": detail,
        }
        if gain_summary.get("phrases"):
            status["gain_assisted_default_mic_summary"] = gain_summary
        data["e6_status"] = status


def _run_remediation(
    sd_module: Any,
    *,
    default_in: dict,
    default_rate: int,
    player: Any,
    wavs: dict[str, dict],
    phrases: tuple[dict[str, str], ...],
    raw_captures: dict[str, np.ndarray],
    ambient_dbfs: float,
    vad: Any,
    asr: Any,
    parser: IntentParser,
) -> dict:
    in_idx = int(default_in["index"])
    attempts: dict = {}

    # a) louder playback: amplify the SAPI WAV and replay on the real output.
    # Pick the phrase with the strongest raw capture so the remedy is fair.
    def _peak_for(entry: dict) -> float:
        samples = raw_captures.get(entry["phrase"])
        if samples is None or samples.size == 0:
            return 0.0
        return float(np.max(np.abs(samples)))

    probe_entry = max(phrases, key=_peak_for)
    probe_phrase = probe_entry["phrase"]
    louder_path = wavs[probe_phrase]["path"].with_name("louder_stop.wav")
    try:
        clip = load_audio(wavs[probe_phrase]["path"], target_sample_rate=None)
        louder_samples = np.clip(clip.samples.astype(np.float32) * 4.0, -0.98, 0.98)
        write_wav(louder_path, louder_samples, clip.sample_rate)
        duration_s = float(louder_samples.size) / float(clip.sample_rate)
        times = 0.15 + duration_s + 0.6
        cap = capture_audio(
            sd_module,
            device=in_idx,
            sample_rate=default_rate,
            seconds=times,
            player=player,
            play_path=louder_path,
            lead_s=0.15,
        )
        record, _samples = _make_phrase_record(
            phrases[0],
            synthesis_ms=wavs[probe_phrase]["latency_ms"],
            wav_duration_s=duration_s,
            capture=cap,
            ambient_dbfs=ambient_dbfs,
            vad=vad,
            asr=asr,
            parser=parser,
        )
        attempts["louder_playback"] = {
            "amplitude_gain": 4.0,
            "phrase": probe_phrase,
            "capture": record["capture"],
            "signal": record["signal"],
            "vad_segments": record["vad_segments"],
            "results": record["results"],
        }
    except Exception as exc:  # noqa: BLE001 - report honest attempt failure
        attempts["louder_playback"] = {
            "error": clean_error(f"{type(exc).__name__}: {exc}")
        }

    # b) software gain on the captured default-mic signal (all phrases)
    gain = 100.0
    gain_db = round(20.0 * float(np.log10(gain)), 2)
    try:
        if vad is None or asr is None:
            attempts["software_gain"] = {
                "gain_factor": gain,
                "gain_db": gain_db,
                "error": "models not loaded; gain analysis unavailable",
            }
        else:
            gain_rows = []
            for entry in phrases:
                base = raw_captures.get(entry["phrase"])
                if base is None or base.size == 0:
                    gain_rows.append(
                        {"phrase": entry["phrase"], "error": "no capture"}
                    )
                    continue
                gained = np.clip(base.astype(np.float32) * gain, -1.0, 1.0)
                stats = capture_stats(gained)
                pipe = analyze_capture(gained, vad=vad, asr=asr, parser=parser)
                signal = classify_signal(
                    ambient_dbfs + gain_db,
                    stats["rms_dbfs"],
                    int(pipe.get("segments", 0)),
                )
                gain_rows.append(
                    {
                        "phrase": entry["phrase"],
                        "expected_intent": entry["expected_intent"],
                        "capture": stats,
                        "signal": signal,
                        "vad_segments": int(pipe.get("segments", 0)),
                        **summarize_phrase(entry, pipe),
                        "results": pipe.get("results", []),
                    }
                )
            attempts["software_gain"] = {
                "gain_factor": gain,
                "gain_db": gain_db,
                "phrases": gain_rows,
                "summary": summarize_phrases(gain_rows),
                "note": (
                    "digital gain applied to the default-mic capture; it does "
                    "not create acoustic signal, only amplifies what was captured"
                ),
            }
    except Exception as exc:  # noqa: BLE001 - report honest attempt failure
        attempts["software_gain"] = {
            "error": clean_error(f"{type(exc).__name__}: {exc}")
        }

    # c) alternative physical input devices
    candidates = []
    try:
        devices = sd_module.query_devices()
        for index, device in enumerate(devices):
            if int(device.get("max_input_channels", 0) or 0) <= 0:
                continue
            if index == in_idx:
                continue
            name = str(device.get("name", ""))
            if is_virtual_or_loopback(name):
                continue
            candidates.append((index, name))
    except Exception as exc:  # noqa: BLE001 - report enumeration failure
        attempts["alternate_physical_inputs"] = {
            "error": clean_error(f"{type(exc).__name__}: {exc}")
        }
        candidates = []
    device_rows = []
    rate_ok = 0
    for index, name in candidates[:6]:
        info = describe_device(sd_module, index)
        rate = choose_input_rate(sd_module, index)
        if rate is None:
            device_rows.append(
                {
                    "device": info,
                    "supported": False,
                    "error": "no supported input sample rate",
                }
            )
            continue
        rate_ok += 1
        try:
            base_cap = capture_audio(
                sd_module, device=index, sample_rate=rate, seconds=0.5
            )
            base_stats = capture_stats(base_cap["samples16k"])
            phrase_info = wavs[probe_phrase]
            cap = capture_audio(
                sd_module,
                device=index,
                sample_rate=rate,
                seconds=0.15 + phrase_info["duration_s"] + 0.4,
                player=player,
                play_path=phrase_info["path"],
                lead_s=0.15,
            )
            stats = capture_stats(cap["samples16k"])
            if vad is not None and asr is not None:
                pipe = analyze_capture(
                    cap["samples16k"], vad=vad, asr=asr, parser=parser
                )
            else:
                pipe = {"segments": 0, "results": []}
            signal = classify_signal(
                base_stats["rms_dbfs"],
                stats["rms_dbfs"],
                int(pipe.get("segments", 0)),
            )
            device_rows.append(
                {
                    "device": info,
                    "supported": True,
                    "capture_rate": rate,
                    "ambient_dbfs": base_stats["rms_dbfs"],
                    "during_dbfs": stats["rms_dbfs"],
                    "peak_dbfs": stats["peak_dbfs"],
                    "error": cap.get("error") or base_cap.get("error"),
                    "signal": signal,
                    "vad_segments": int(pipe.get("segments", 0)),
                    "results": pipe.get("results", []),
                }
            )
        except Exception as exc:  # noqa: BLE001 - report per-device failure
            device_rows.append(
                {
                    "device": info,
                    "supported": True,
                    "error": clean_error(f"{type(exc).__name__}: {exc}"),
                }
            )
    attempts["alternate_physical_inputs"] = {
        "tested": len(device_rows),
        "supported_devices": rate_ok,
        "devices": device_rows,
        "note": "physical input candidates only; virtual/loopback excluded",
    }
    return attempts


def _run_virtual_diagnostics(
    sd_module: Any,
    *,
    player: Any,
    wavs: dict[str, dict],
    phrases: tuple[dict[str, str], ...],
    default_index: int,
    vad: Any,
    asr: Any,
    parser: IntentParser,
) -> dict:
    """Non-acoustic: virtual devices / stereo mix are never microphone evidence."""
    candidates = []
    try:
        devices = sd_module.query_devices()
        for index, device in enumerate(devices):
            if int(device.get("max_input_channels", 0) or 0) <= 0:
                continue
            if index == default_index:
                continue
            if is_virtual_or_loopback(str(device.get("name", ""))):
                candidates.append(index)
    except Exception as exc:  # noqa: BLE001 - probe only
        return {"error": clean_error(f"{type(exc).__name__}: {exc}")}
    attempts = []
    chosen: int | None = None
    probe_phrase = phrases[0]["phrase"]
    for index in candidates[:6]:
        info = describe_device(sd_module, index)
        rate = choose_input_rate(sd_module, index)
        if rate is None:
            attempts.append(
                {
                    "device": info,
                    "error": "no supported input sample rate",
                }
            )
            continue
        try:
            base = capture_audio(
                sd_module, device=index, sample_rate=rate, seconds=0.5
            )
            base_stats = capture_stats(base["samples16k"])
            info_p = wavs[probe_phrase]
            cap = capture_audio(
                sd_module,
                device=index,
                sample_rate=rate,
                seconds=0.15 + info_p["duration_s"] + 0.4,
                player=player,
                play_path=info_p["path"],
                lead_s=0.15,
            )
            stats = capture_stats(cap["samples16k"])
            if vad is not None and asr is not None:
                pipe = analyze_capture(
                    cap["samples16k"], vad=vad, asr=asr, parser=parser
                )
            else:
                pipe = {"segments": 0, "results": []}
            signal = classify_signal(
                base_stats["rms_dbfs"],
                stats["rms_dbfs"],
                int(pipe.get("segments", 0)),
            )
            attempts.append(
                {
                    "device": info,
                    "capture_rate": rate,
                    "ambient_dbfs": base_stats["rms_dbfs"],
                    "during_dbfs": stats["rms_dbfs"],
                    "peak_dbfs": stats["peak_dbfs"],
                    "signal": signal,
                    "vad_segments": int(pipe.get("segments", 0)),
                    "results": pipe.get("results", []),
                    "error": cap.get("error"),
                }
            )
            if int(pipe.get("segments", 0)) > 0 and chosen is None:
                chosen = index
        except Exception as exc:  # noqa: BLE001 - report per-device failure
            attempts.append(
                {
                    "device": info,
                    "error": clean_error(f"{type(exc).__name__}: {exc}"),
                }
            )
    result: dict = {
        "acoustic": False,
        "physical_microphone": False,
        "real_microphone_evidence": False,
        "note": (
            "virtual audio device or system stereo-mix loopback; NOT a physical "
            "microphone and excluded from acoustic/E6 evidence"
        ),
        "candidates": attempts,
    }
    if chosen is not None:
        result["diagnostic"] = _analyze_device_diagnostic(
            sd_module,
            device_index=chosen,
            device_info=describe_device(sd_module, chosen),
            player=player,
            wavs=wavs,
            phrases=phrases,
            vad=vad,
            asr=asr,
            parser=parser,
            lead_s=0.15,
            tail_s=0.6,
        )
        result["diagnostic"]["acoustic"] = False
        result["diagnostic"]["note"] = (
            "pipeline chain check via virtual/system loopback only; not "
            "microphone/acoustic evidence"
        )
    return result


def run(
    *,
    real_audio: bool = False,
    ambient_s: float = 5.0,
    output: Path = OUTPUT_JSON,
    sd_module: Any | None = None,
    phrases: tuple[dict[str, str], ...] = PHRASES,
) -> dict:
    winsound_available = _module_available("winsound")
    if sd_module is None:
        try:
            sd_module = importlib.import_module("sounddevice")
        except Exception as exc:  # noqa: BLE001 - optional dependency
            data = {
                "bench": "m4i_acoustic_loopback",
                "milestone": "M4I",
                "generated_at": now_iso(),
                "environment": environment_summary(),
                "real_microphone_verified": False,
                "acoustic_loopback_verified": False,
                "human_hearing_verified": False,
                "access": {
                    "audio_hardware_accessed": False,
                    "microphone_opened": False,
                    "speaker_played": False,
                    "real_audio_requested": bool(real_audio),
                },
                "probe": {
                    "sounddevice_available": False,
                    "winsound_available": winsound_available,
                    "error": clean_error(f"{type(exc).__name__}: {exc}"),
                },
                "config": {
                    "real_audio_requested": bool(real_audio),
                    "ambient_seconds": float(ambient_s),
                    "phrases": [p["phrase"] for p in phrases],
                },
                "e6_status": {
                    "real_microphone_gate": "blocked",
                    "detail": "sounddevice unavailable",
                },
            }
            write_json(output, data)
            return data

    data: dict = {
        "bench": "m4i_acoustic_loopback",
        "milestone": "M4I",
        "generated_at": now_iso(),
        "environment": environment_summary(),
        "real_microphone_verified": False,
        "acoustic_loopback_verified": False,
        "human_hearing_verified": False,
        "config": {
            "real_audio_requested": bool(real_audio),
            "ambient_seconds": float(ambient_s),
            "phrases": [
                {"phrase": p["phrase"], "expected_intent": p["expected_intent"]}
                for p in phrases
            ],
            "signal_delta_db": SIGNAL_DELTA_DB,
            "signal_floor_dbfs": SIGNAL_FLOOR_DB,
            "sapi_voice": VOICE_SAPI_ZH,
            "sapi_volume": 100,
        },
        "access": {
            "audio_hardware_accessed": False,
            "microphone_opened": False,
            "speaker_played": False,
            "real_audio_requested": bool(real_audio),
        },
        "probe": _probe_environment(
            sd_module, winsound_available=winsound_available
        ),
    }
    if not real_audio:
        data["note"] = (
            "opt-in not requested; only read-only device enumeration was "
            "performed; pass --real-audio to open microphone/speaker"
        )
        data["e6_status"] = {
            "real_microphone_gate": "blocked",
            "detail": "not attempted (opt-in not requested)",
        }
        write_json(output, data)
        return data
    if not winsound_available:
        data["error"] = "winsound unavailable; cannot play SAPI phrases"
        data["e6_status"] = {
            "real_microphone_gate": "blocked",
            "detail": "winsound unavailable",
        }
        write_json(output, data)
        return data
    _run_real(
        sd_module,
        phrases=phrases,
        ambient_s=float(ambient_s),
        data=data,
    )
    write_json(output, data)
    return data


def _print_summary(data: dict) -> None:
    probe = data.get("probe", {})
    print(
        "Probe: sounddevice="
        f"{probe.get('sounddevice_available')} winsound={probe.get('winsound_available')} "
        f"inputs={probe.get('input_device_count')} outputs={probe.get('output_device_count')} "
        f"sapi={probe.get('sapi_available')}"
    )
    access = data.get("access", {})
    print(
        f"Access: hardware={access.get('audio_hardware_accessed')} "
        f"mic_opened={access.get('microphone_opened')} "
        f"speaker_played={access.get('speaker_played')} "
        f"acoustic_verified={data.get('acoustic_loopback_verified')}"
    )
    ambient = data.get("ambient_noise")
    if ambient:
        print(
            f"Ambient: rms_dbfs={ambient.get('rms_dbfs')} "
            f"peak_dbfs={ambient.get('peak_dbfs')} "
            f"zero_fraction={ambient.get('zero_fraction')} "
            f"dropped_chunks={ambient.get('dropped_chunks')}"
        )
    acoustic = data.get("acoustic_loopback")
    if acoustic:
        summary = acoustic.get("summary", {})
        print(
            "Acoustic loopback: signal_detected="
            f"{acoustic.get('signal_detected')} segments={summary.get('vad_segments_total')} "
            f"stop={summary.get('stop_detected')}/{summary.get('stop_expected')} "
            f"phrases={summary.get('phrases')}"
        )
        if acoustic.get("block_reason"):
            print(f"  block_reason: {acoustic['block_reason']}")
    remediation = data.get("remediation_attempts")
    if remediation:
        louder = remediation.get("louder_playback", {})
        gain = remediation.get("software_gain", {})
        alt = remediation.get("alternate_physical_inputs", {})
        gain_summary = gain.get("summary") or {}
        print(
            "Remediation: louder_signal="
            f"{(louder.get('signal') or {}).get('signal_detected')} "
            f"gain_vad_segments={gain_summary.get('vad_segments_total')} "
            f"gain_stop={gain_summary.get('stop_detected')}/"
            f"{gain_summary.get('stop_expected')} "
            f"gain_intent_hits={gain_summary.get('intent_hits')} "
            f"alt_physical_tested={alt.get('tested')}"
        )
    diag = data.get("non_acoustic_diagnostics")
    if diag:
        summary = (diag.get("diagnostic") or {}).get("summary")
        print(
            "Non-acoustic virtual loopback diagnostic: "
            f"chosen={bool(diag.get('diagnostic'))} "
            f"summary={summary}"
        )
    print(f"e6_status: {data.get('e6_status')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--real-audio",
        action="store_true",
        help="opt in to real speaker playback and microphone capture",
    )
    parser.add_argument("--ambient-s", type=float, default=5.0)
    parser.add_argument("--output", type=Path, default=OUTPUT_JSON)
    args = parser.parse_args(argv)
    data = run(
        real_audio=args.real_audio,
        ambient_s=max(0.5, args.ambient_s),
        output=args.output,
    )
    _print_summary(data)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
