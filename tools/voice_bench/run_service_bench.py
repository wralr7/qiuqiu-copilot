"""M4E service-layer benchmark for :class:`VoiceStreamService`.

Two synthetic workloads (no microphone, no audio hardware):

1. **preempt_stop** — real Silero VAD + a *fake blocking ASR* (threading
   barrier) + real ``VoiceRuntime``/``IntentParser`` with recording doubles
   for sink/phrase bank. The main thread waits until the ASR call is blocked,
   calls ``service.request_stop()`` and measures wall time from that call to
   ``sink.stop_all()`` and TTS-bank ``stop()`` being invoked. The ASR barrier
   is released only afterwards; the late transcript ("你辅助", a normally
   dispatchable role switch) must never reach the runtime/sink.
2. **synthetic_streams** — the M4D SAPI clip x 4-condition fixture matrix
   (same seeds, same Silero VAD config) fed as AudioChunk streams through the
   service with a bounded queue. Two ASR modes:
   * ``fake_asr``: deterministic fixed-latency fake returning "你辅助"
     (service scheduling/queue/stop-overhead benchmark; NOT speech accuracy);
   * ``real_asr_subset``: real LocalASREngine on a small subset of entries.

Real microphone capture remains unverified and is not measured here.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

try:
    from .common import (
        ARTIFACTS_DIR,
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        read_json,
        write_json,
    )
    from .run_vad_bench import (
        CONDITIONS,
        GENERATION_JSON,
        SR,
        build_fixture,
        energy_active_bounds,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (
        ARTIFACTS_DIR,
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        read_json,
        write_json,
    )
    from run_vad_bench import (
        CONDITIONS,
        GENERATION_JSON,
        SR,
        build_fixture,
        energy_active_bounds,
    )

from qiuqiu.runtime.voice_loop import VoiceAction, VoiceRuntime
from qiuqiu.runtime.voice_pipeline import (
    AudioChunk,
    PipelineResult,
    StreamingSileroVAD,
    VoicePipeline,
)
from qiuqiu.runtime.voice_service import VoiceStreamService
from qiuqiu.speech.asr_engine import ASRConfig, ASRResult, LocalASREngine
from qiuqiu.speech.audio_io import load_audio
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.vad import VADConfig

OUTPUT_JSON = RESULTS_DIR / "service_bench.json"
HIGH_RISK_INTENTS = ("feed_all_to_player", "merge_to_player")


class _BenchPhraseBank:
    """Cache-less phrase bank: announcements never synthesize or play."""

    def __init__(self) -> None:
        self.stop_calls = 0
        self.stop_times: list[float] = []

    def get(self, phrase: str):
        return None

    def play_phrase(self, phrase: str, player=None):
        raise AssertionError("cache miss must not call play_phrase")

    def stop(self, player=None) -> float:
        self.stop_calls += 1
        self.stop_times.append(time.perf_counter())
        return 0.0


class _BenchSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.dispatch_times: list[float] = []
        self.stop_calls = 0
        self.stop_times: list[float] = []

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)
        self.dispatch_times.append(time.perf_counter())

    def stop_all(self) -> None:
        self.stop_calls += 1
        self.stop_times.append(time.perf_counter())


class _ScriptedSource:
    """Finite chunk source: ``None`` means EOF once the script is exhausted."""

    def __init__(self, chunks: list[AudioChunk]) -> None:
        self._chunks: deque[AudioChunk] = deque(chunks)
        self._closed = False
        self.read_calls = 0
        self.close_calls = 0
        self.dropped_chunks = 0

    def read(self, timeout_s: float = 0.1) -> AudioChunk | None:
        if self._closed or not self._chunks:
            return None
        self.read_calls += 1
        return self._chunks.popleft()

    def close(self) -> None:
        self._closed = True
        self.close_calls += 1


class _FixedFakeASR:
    """Deterministic fake ASR with fixed latency (service scheduling only)."""

    def __init__(self, text: str = "你辅助", delay_s: float = 0.005) -> None:
        self.text = text
        self.delay_s = delay_s
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        self.calls += 1
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=round(self.delay_s * 1000.0, 3),
            wall_ms=round(self.delay_s * 1000.0, 3),
            audio_duration_s=round(len(np.asarray(samples)) / float(sample_rate), 3),
            rtf=0.0,
        )


class _BlockingFakeASR:
    """Fake ASR that blocks on an Event until the bench releases it."""

    def __init__(self, text: str = "你辅助", timeout_s: float = 15.0) -> None:
        self.text = text
        self.timeout_s = timeout_s
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        self.calls += 1
        self.entered.set()
        self.release.wait(timeout=self.timeout_s)
        self.finished.set()
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=0.0,
            wall_ms=0.0,
            audio_duration_s=round(len(np.asarray(samples)) / float(sample_rate), 3),
            rtf=0.0,
        )


def _make_runtime(
    parser: IntentParser, sink: _BenchSink, bank: _BenchPhraseBank
) -> VoiceRuntime:
    return VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        parser=parser,
        cooldown_ms=0,
        min_interval_ms=0,
    )


def _vad_config() -> VADConfig:
    return VADConfig(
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


def _load_streams(entries: list[dict]) -> list[dict]:
    streams: list[dict] = []
    for entry_index, entry in enumerate(entries):
        audio = load_audio(ARTIFACTS_DIR / entry["file"], target_sample_rate=SR)
        clip = audio.samples
        active = energy_active_bounds(clip)
        for cond_index, condition in enumerate(CONDITIONS):
            seed = 20260000 + cond_index * 1000 + entry_index
            signal, refs = build_fixture(clip, active, condition, seed=seed)
            streams.append(
                {
                    "entry": entry,
                    "condition": condition,
                    "signal": signal,
                    "refs": refs,
                }
            )
    return streams


def _make_chunks(signal: np.ndarray, chunk_samples: int) -> list[AudioChunk]:
    chunks: list[AudioChunk] = []
    fed = 0
    for offset in range(0, len(signal), chunk_samples):
        chunk = np.asarray(signal[offset : offset + chunk_samples], dtype=np.float32)
        fed += len(chunk)
        now_ms = round(fed / float(SR) * 1000.0)
        chunks.append(AudioChunk(samples=chunk, sample_rate=SR, now_ms=now_ms))
    return chunks


def _new_pipeline(stream_vad: StreamingSileroVAD, asr, runtime) -> VoicePipeline:
    return VoicePipeline(
        vad=stream_vad,
        asr=asr,
        runtime=runtime,
        segment_padding_ms=160,
        enable_stop_recheck=True,
    )


# -- workload 1: preemptive stop while ASR is blocked ----------------------


def _preempt_trial(
    *,
    stream: dict,
    stream_vad: StreamingSileroVAD,
    parser: IntentParser,
    chunk_samples: int,
    queue_capacity: int,
) -> dict:
    signal = stream["signal"]
    sink = _BenchSink()
    bank = _BenchPhraseBank()
    runtime = _make_runtime(parser, sink, bank)
    asr = _BlockingFakeASR("你辅助")
    pipeline = _new_pipeline(stream_vad, asr, runtime)
    source = _ScriptedSource(_make_chunks(signal, chunk_samples))
    service = VoiceStreamService(
        pipeline=pipeline,
        source=source,
        queue_capacity=queue_capacity,
        read_timeout_s=0.05,
    )
    t_start = time.perf_counter()
    service.start()
    entered = asr.entered.wait(timeout=15.0)
    if not entered:
        service.request_stop("bench_asr_not_entered")
        asr.release.set()
        service.join(timeout=5.0)
        return {
            "ok": False,
            "error": "blocking ASR never entered",
            "slug": stream["entry"]["slug"],
            "condition": stream["condition"],
        }
    asr_blocked_before_stop = not asr.finished.is_set()
    t_request = time.perf_counter()
    first = service.request_stop("bench_preempt")
    t_return = time.perf_counter()
    asr_blocked_at_stop_return = not asr.finished.is_set()
    request_call_ms = (t_return - t_request) * 1000.0
    sink_stop_ms = (
        (sink.stop_times[0] - t_request) * 1000.0 if sink.stop_times else None
    )
    tts_stop_ms = (
        (bank.stop_times[0] - t_request) * 1000.0 if bank.stop_times else None
    )
    both_stop_ms = (
        max(sink_stop_ms, tts_stop_ms)
        if sink_stop_ms is not None and tts_stop_ms is not None
        else None
    )
    stop_done_before_release = not asr.finished.is_set()
    # Release the blocked ASR only after the stop + sink/TTS timestamps.
    asr.release.set()
    joined = service.join(timeout=10.0)
    snap = service.snapshot()
    total_ms = (time.perf_counter() - t_start) * 1000.0
    dispatched_after_stop = len(sink.dispatched)
    return {
        "ok": True,
        "slug": stream["entry"]["slug"],
        "intent": stream["entry"]["intent"],
        "condition": stream["condition"],
        "request_stop_first": first,
        "asr_blocked_before_stop": asr_blocked_before_stop,
        "asr_blocked_at_stop_return": asr_blocked_at_stop_return,
        "stop_done_before_asr_release": stop_done_before_release,
        "request_call_ms": round(request_call_ms, 3),
        "request_to_sink_stop_ms": None
        if sink_stop_ms is None
        else round(sink_stop_ms, 3),
        "request_to_tts_stop_ms": None
        if tts_stop_ms is None
        else round(tts_stop_ms, 3),
        "request_to_both_stop_ms": None
        if both_stop_ms is None
        else round(both_stop_ms, 3),
        "total_trial_wall_ms": round(total_ms, 3),
        "joined": joined,
        "state": snap.state.value,
        "stop_reason": snap.stop_reason,
        "halted": snap.halted,
        "last_error": snap.last_error,
        "dropped_late_results": snap.dropped_late_results,
        "processed_segments": snap.processed_segments,
        "dispatched_commands": snap.dispatched_commands,
        "dispatched_after_stop": dispatched_after_stop,
        "sink_stop_calls": sink.stop_calls,
        "tts_stop_calls": bank.stop_calls,
        "source_closed": snap.source_closed,
        "asr_calls": asr.calls,
    }


def _run_preempt_groups(
    *,
    streams: list[dict],
    stream_vad: StreamingSileroVAD,
    parser: IntentParser,
    chunk_samples: int,
    queue_capacity: int,
    trials: int,
) -> dict:
    quiet = [s for s in streams if s["condition"] == "quiet"]
    if not quiet:
        quiet = streams
    rows: list[dict] = []
    for index in range(trials):
        stream = quiet[index % len(quiet)]
        rows.append(
            _preempt_trial(
                stream=stream,
                stream_vad=stream_vad,
                parser=parser,
                chunk_samples=chunk_samples,
                queue_capacity=queue_capacity,
            )
        )
    ok_rows = [row for row in rows if row.get("ok")]

    def _values(key: str) -> list[float]:
        return [
            float(row[key]) for row in ok_rows if row.get(key) is not None
        ]

    return {
        "asr": "fake blocking ASR (threading.Event barrier) - NOT a real model",
        "vad": "real Silero VAD (same config as M4D pipeline bench)",
        "runtime": "real VoiceRuntime/IntentParser with recording sink + cache-less bank",
        "trials": len(rows),
        "summary": {
            "trials_ok": len(ok_rows),
            "trials_asr_blocked_at_stop": sum(
                1 for row in ok_rows if row["asr_blocked_at_stop_return"]
            ),
            "trials_stop_done_before_asr_release": sum(
                1 for row in ok_rows if row["stop_done_before_asr_release"]
            ),
            "request_stop_first_true": sum(
                1 for row in ok_rows if row["request_stop_first"]
            ),
            "dispatched_after_stop_total": sum(
                int(row["dispatched_after_stop"]) for row in ok_rows
            ),
            "late_results_dropped_total": sum(
                int(row["dropped_late_results"]) for row in ok_rows
            ),
            "halted_trials": sum(1 for row in ok_rows if row["halted"]),
            "sink_stop_calls_total": sum(
                int(row["sink_stop_calls"]) for row in ok_rows
            ),
            "tts_stop_calls_total": sum(
                int(row["tts_stop_calls"]) for row in ok_rows
            ),
            "request_stop_call_ms": latency_stats(_values("request_call_ms")),
            "request_to_sink_stop_ms": latency_stats(
                _values("request_to_sink_stop_ms")
            ),
            "request_to_tts_stop_ms": latency_stats(
                _values("request_to_tts_stop_ms")
            ),
            "request_to_both_stop_ms": latency_stats(
                _values("request_to_both_stop_ms")
            ),
        },
        "rows": rows,
    }


# -- workload 2: synthetic streams through the service ---------------------


def _run_streams(
    *,
    streams: list[dict],
    stream_vad: StreamingSileroVAD,
    asr,
    parser: IntentParser,
    chunk_samples: int,
    queue_capacity: int,
) -> dict:
    rows: list[dict] = []
    e2e_values: list[float] = []
    asr_values: list[float] = []
    decision_values: list[float] = []
    vad_lag_values: list[float] = []
    wall_values: list[float] = []
    stop_duration_values: list[float] = []
    queue_peaks: list[int] = []
    error_results = 0
    dispatched_after_stop = 0
    for stream in streams:
        entry = stream["entry"]
        sink = _BenchSink()
        bank = _BenchPhraseBank()
        runtime = _make_runtime(parser, sink, bank)
        pipeline = _new_pipeline(stream_vad, asr, runtime)
        source = _ScriptedSource(_make_chunks(stream["signal"], chunk_samples))
        collected: list[PipelineResult] = []
        service = VoiceStreamService(
            pipeline=pipeline,
            source=source,
            queue_capacity=queue_capacity,
            read_timeout_s=0.05,
            on_result=collected.append,
        )
        t0 = time.perf_counter()
        service.start()
        stopped_in_time = service.wait_stopped(timeout=120.0)
        stop_time = time.perf_counter()
        joined = service.join(timeout=10.0)
        if not stopped_in_time:
            service.request_stop("bench_timeout")
            joined = service.join(timeout=10.0)
            stop_time = time.perf_counter()
        wall_ms = (stop_time - t0) * 1000.0
        snap = service.snapshot()
        for dispatch_time in sink.dispatch_times:
            if dispatch_time > stop_time:
                dispatched_after_stop += 1
        result_rows = []
        for result in collected:
            voice = result.voice_result
            action = voice.action.value if voice is not None else None
            intent_id = voice.decision.intent_id if voice is not None else None
            executable = (
                bool(voice.decision.executable) if voice is not None else None
            )
            if result.error:
                error_results += 1
            e2e_values.append(result.e2e_latency_ms)
            asr_values.append(result.asr_ms)
            decision_values.append(result.decision_ms)
            vad_lag_values.append(result.vad_lag_ms)
            result_rows.append(
                {
                    "vad_lag_ms": round(result.vad_lag_ms, 2),
                    "asr_ms": round(result.asr_ms, 2),
                    "decision_ms": round(result.decision_ms, 2),
                    "e2e_latency_ms": round(result.e2e_latency_ms, 2),
                    "asr_text": result.asr_text,
                    "action": action,
                    "intent_id": intent_id,
                    "executable": executable,
                    "error": result.error,
                }
            )
        wall_values.append(wall_ms)
        if snap.stop_duration_ms is not None:
            stop_duration_values.append(snap.stop_duration_ms)
        queue_peaks.append(snap.queue_peak)
        rows.append(
            {
                "slug": entry["slug"],
                "intent": entry["intent"],
                "text": entry["text"],
                "condition": stream["condition"],
                "stream_samples": len(stream["signal"]),
                "received_chunks": snap.received_chunks,
                "processed_chunks": snap.processed_chunks,
                "processed_segments": snap.processed_segments,
                "dispatched_commands": snap.dispatched_commands,
                "dropped_late_results": snap.dropped_late_results,
                "queue_peak": snap.queue_peak,
                "queue_capacity": snap.queue_capacity,
                "stop_reason": snap.stop_reason,
                "halted": snap.halted,
                "last_error": snap.last_error,
                "source_closed": snap.source_closed,
                "stop_duration_ms": snap.stop_duration_ms,
                "stream_wall_ms": round(wall_ms, 2),
                "stopped_in_time": stopped_in_time,
                "joined": joined,
                "sink_dispatches": len(sink.dispatched),
                "sink_dispatched_intents": [
                    envelope.intent for envelope in sink.dispatched
                ],
                "results": result_rows,
            }
        )

    intent_hits = 0
    stop_expected = 0
    stop_detected = 0
    high_risk_total = 0
    high_risk_gated = 0
    high_risk_bad = 0
    for row in rows:
        results = row["results"]
        for result in results:
            if result["intent_id"] == row["intent"]:
                intent_hits += 1
        if row["intent"] == "stop":
            stop_expected += len(results)
            stop_detected += sum(
                1 for result in results if result["action"] == VoiceAction.STOP.value
            )
        if row["intent"] in HIGH_RISK_INTENTS:
            high_risk_total += 1
            result = results[0] if results else None
            gated = (
                result is not None
                and result["executable"] is False
                and result["action"]
                in (VoiceAction.IGNORED.value, VoiceAction.CLARIFICATION.value)
            )
            if gated:
                high_risk_gated += 1
            else:
                high_risk_bad += 1

    total_segments = sum(row["processed_segments"] for row in rows)
    return {
        "streams": len(rows),
        "rows": rows,
        "summary": {
            "streams": len(rows),
            "segments": total_segments,
            "chunks_received": sum(row["received_chunks"] for row in rows),
            "chunks_processed": sum(row["processed_chunks"] for row in rows),
            "queue_peak_max": max(queue_peaks) if queue_peaks else 0,
            "queue_peak_values": latency_stats([float(v) for v in queue_peaks]),
            "error_results": error_results,
            "halted_streams": sum(1 for row in rows if row["halted"]),
            "dispatched_commands_total": sum(
                row["dispatched_commands"] for row in rows
            ),
            "sink_dispatches_total": sum(row["sink_dispatches"] for row in rows),
            "sink_dispatched_after_stop_total": dispatched_after_stop,
            "dropped_late_results_total": sum(
                row["dropped_late_results"] for row in rows
            ),
            "stopped_in_time": sum(1 for row in rows if row["stopped_in_time"]),
            "joined_all": sum(1 for row in rows if row["joined"]),
            "stop_reasons": {
                reason: sum(1 for row in rows if row["stop_reason"] == reason)
                for reason in sorted(
                    {str(row["stop_reason"]) for row in rows}
                )
            },
            "intent_hits": intent_hits,
            "intent_hit_rate": round(intent_hits / total_segments, 4)
            if total_segments
            else 0.0,
            "stop_expected": stop_expected,
            "stop_detected": stop_detected,
            "high_risk_total": high_risk_total,
            "high_risk_confirmation_gated": high_risk_gated,
            "high_risk_unsafe_or_dispatched": high_risk_bad,
            "e2e_latency_ms": latency_stats(e2e_values),
            "vad_lag_ms": latency_stats(vad_lag_values),
            "asr_ms": latency_stats(asr_values),
            "decision_ms": latency_stats(decision_values),
            "stream_wall_ms": latency_stats(wall_values),
            "stop_duration_ms": latency_stats(stop_duration_values),
        },
    }


def _select_real_streams(streams: list[dict], entries: int) -> list[dict]:
    """Pick complete 4-condition groups, one per distinct intent, up to N."""
    if entries <= 0:
        return []
    chosen: list[str] = []
    seen_intents: set[str] = set()
    for stream in streams:
        intent = stream["entry"]["intent"]
        if intent in seen_intents:
            continue
        seen_intents.add(intent)
        chosen.append(stream["entry"]["slug"])
        if len(chosen) >= entries:
            break
    chosen_set = set(chosen)
    return [stream for stream in streams if stream["entry"]["slug"] in chosen_set]


def run(
    *,
    stop_trials: int = 8,
    fake_limit: int | None = None,
    real_entries: int = 2,
    chunk_ms: float = 20.0,
    queue_capacity: int = 16,
    output: Path = OUTPUT_JSON,
) -> dict:
    if not GENERATION_JSON.is_file():
        raise SystemExit(
            "artifacts/voice_bench/generation.json missing; run tools/voice_bench/run_generation.py"
        )
    generation = read_json(GENERATION_JSON)
    entries = [e for e in generation.get("entries", []) if e.get("engine") == "sapi"]
    if not entries:
        raise SystemExit("no SAPI entries in generation.json")
    streams = _load_streams(entries)
    chunk_samples = max(1, round(SR * float(chunk_ms) / 1000.0))
    parser = IntentParser(enable_pinyin=True)

    vad_config = _vad_config()
    stream_vad = StreamingSileroVAD(vad_config)
    t0 = time.perf_counter()
    stream_vad.load()
    vad_load_wall_ms = (time.perf_counter() - t0) * 1000.0

    preempt = _run_preempt_groups(
        streams=streams,
        stream_vad=stream_vad,
        parser=parser,
        chunk_samples=chunk_samples,
        queue_capacity=queue_capacity,
        trials=stop_trials,
    )

    fake_streams = streams if fake_limit is None else streams[: max(0, fake_limit)]
    fake_asr = _FixedFakeASR("你辅助", delay_s=0.005)
    fake_result = _run_streams(
        streams=fake_streams,
        stream_vad=stream_vad,
        asr=fake_asr,
        parser=parser,
        chunk_samples=chunk_samples,
        queue_capacity=queue_capacity,
    )
    fake_result["asr"] = (
        "fake fixed-latency ASR (text='你辅助', delay=5ms) - service scheduling "
        "benchmark only; NOT real speech recognition"
    )
    fake_result["vad"] = "real Silero VAD (same config as M4D pipeline bench)"

    real_asr_info: dict = {"enabled": real_entries > 0}
    real_result: dict = {}
    if real_entries > 0:
        real_streams = _select_real_streams(streams, real_entries)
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
        t_load = time.perf_counter()
        asr.load()
        asr_load_wall_ms = (time.perf_counter() - t_load) * 1000.0
        real_result = _run_streams(
            streams=real_streams,
            stream_vad=stream_vad,
            asr=asr,
            parser=parser,
            chunk_samples=chunk_samples,
            queue_capacity=queue_capacity,
        )
        real_asr_info = {
            "enabled": True,
            "model": "sherpa-onnx SenseVoiceSmall int8 (real LocalASREngine)",
            "num_threads": 4,
            "provider": "cpu",
            "language": "zh",
            "use_itn": True,
            "entries_selected": real_entries,
            "streams": len(real_streams),
            "asr_load_wall_ms": round(asr_load_wall_ms, 3),
        }
        real_result["asr"] = real_asr_info
        real_result["vad"] = "real Silero VAD (same config as M4D pipeline bench)"

    data = {
        "milestone": "M4E",
        "generated_at": now_iso(),
        "environment": environment_summary(),
        "real_microphone_verified": False,
        "audio_hardware_accessed": False,
        "source_fixtures": (
            "synthetic SAPI clips + in-memory white noise/silence from the M4D "
            "generator (same seeds as pipeline_bench.json)"
        ),
        "config": {
            "chunk_ms": chunk_ms,
            "chunk_samples": chunk_samples,
            "queue_capacity": queue_capacity,
            "overflow_policy": "block",
            "read_timeout_s": 0.05,
            "segment_padding_ms": 160,
            "enable_stop_recheck": True,
            "intent_parser": {
                "enable_pinyin": True,
                "enable_repeat_folding": True,
                "enable_stop_fragment_protection": True,
            },
            "vad": {
                "threshold": 0.3,
                "min_silence_duration": 0.25,
                "min_speech_duration": 0.15,
                "max_speech_duration": 8.0,
                "window_size": 512,
                "sample_rate": SR,
                "num_threads": 1,
                "provider": "cpu",
                "vad_load_wall_ms": round(vad_load_wall_ms, 3),
            },
            "stop_trials": stop_trials,
            "fake_streams": len(fake_streams),
            "real_entries": real_entries,
        },
        "preempt_stop": preempt,
        "synthetic_streams_fake_asr": fake_result,
        "synthetic_streams_real_asr_subset": real_result,
    }
    write_json(output, data)
    return data


def _print_summary(data: dict) -> None:
    preempt = data["preempt_stop"]["summary"]
    print(
        "Preempt stop (fake blocking ASR): "
        f"trials={preempt['trials_ok']}/{data['preempt_stop']['trials']} "
        f"blocked_at_stop={preempt['trials_asr_blocked_at_stop']} "
        f"stop_done_before_release={preempt['trials_stop_done_before_asr_release']} "
        f"dispatched_after_stop={preempt['dispatched_after_stop_total']} "
        f"late_dropped={preempt['late_results_dropped_total']} "
        f"halted={preempt['halted_trials']}"
    )
    for key in (
        "request_stop_call_ms",
        "request_to_sink_stop_ms",
        "request_to_tts_stop_ms",
        "request_to_both_stop_ms",
    ):
        stats = preempt[key]
        print(
            f"  {key}: p50={stats.get('p50_ms')} p95={stats.get('p95_ms')} "
            f"max={stats.get('max_ms')} (n={stats.get('count')})"
        )
    fake = data["synthetic_streams_fake_asr"]
    fs = fake["summary"]
    print(
        "Synthetic streams (FAKE fixed-latency ASR; scheduling only): "
        f"streams={fs['streams']} segments={fs['segments']} "
        f"errors={fs['error_results']} halted={fs['halted_streams']} "
        f"dispatched={fs['dispatched_commands_total']} "
        f"sink_dispatches={fs['sink_dispatches_total']} "
        f"dispatched_after_stop={fs['sink_dispatched_after_stop_total']} "
        f"queue_peak_max={fs['queue_peak_max']} "
        f"e2e_p50={fs['e2e_latency_ms'].get('p50_ms')}ms "
        f"e2e_p95={fs['e2e_latency_ms'].get('p95_ms')}ms "
        f"wall_p50={fs['stream_wall_ms'].get('p50_ms')}ms"
    )
    real = data["synthetic_streams_real_asr_subset"]
    if real:
        rs = real["summary"]
        print(
            "Real ASR subset: "
            f"streams={rs['streams']} segments={rs['segments']} "
            f"intent_hits={rs['intent_hits']}/{rs['segments']} "
            f"stop={rs['stop_detected']}/{rs['stop_expected']} "
            f"high_risk_gated={rs['high_risk_confirmation_gated']}/"
            f"{rs['high_risk_total']} bad={rs['high_risk_unsafe_or_dispatched']} "
            f"errors={rs['error_results']} halted={rs['halted_streams']} "
            f"dispatched_after_stop={rs['sink_dispatched_after_stop_total']} "
            f"e2e_p50={rs['e2e_latency_ms'].get('p50_ms')}ms "
            f"e2e_p95={rs['e2e_latency_ms'].get('p95_ms')}ms "
            f"wall_p50={rs['stream_wall_ms'].get('p50_ms')}ms"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stop-trials", type=int, default=8)
    parser.add_argument("--fake-limit", type=int, default=None)
    parser.add_argument("--real-entries", type=int, default=2)
    parser.add_argument("--chunk-ms", type=float, default=20.0)
    parser.add_argument("--queue-capacity", type=int, default=16)
    parser.add_argument("--output", type=Path, default=OUTPUT_JSON)
    args = parser.parse_args(argv)
    data = run(
        stop_trials=args.stop_trials,
        fake_limit=args.fake_limit,
        real_entries=args.real_entries,
        chunk_ms=args.chunk_ms,
        queue_capacity=args.queue_capacity,
        output=args.output,
    )
    _print_summary(data)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
