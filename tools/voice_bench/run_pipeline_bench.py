"""M4B streaming pipeline benchmark over synthetic command streams.

Feeds the same 38 SAPI clips x 4 VAD conditions used by ``run_vad_bench.py``
(same deterministic seeds) through ``VoicePipeline`` with real Silero VAD,
real LocalASREngine, and real VoiceRuntime (fake sink + cache-less phrase bank
so TTS never synthesizes or plays). Compares streaming segments with the
committed offline ``vad_bench.json`` reference and records synthetic
end-to-end latency: audio speech end -> VAD ready -> ASR -> decision.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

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
    from common import (  # type: ignore
        ARTIFACTS_DIR,
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        read_json,
        write_json,
    )
    from run_vad_bench import (  # type: ignore
        CONDITIONS,
        GENERATION_JSON,
        SR,
        build_fixture,
        energy_active_bounds,
    )

from qiuqiu.runtime.voice_loop import VoiceAction, VoiceRuntime
from qiuqiu.runtime.voice_pipeline import (
    StreamingSileroVAD,
    VoicePipeline,
)
from qiuqiu.speech.asr_engine import ASRConfig, LocalASREngine
from qiuqiu.speech.audio_io import load_audio
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.vad import VADConfig

VAD_BENCH_JSON = RESULTS_DIR / "vad_bench.json"
OUTPUT_JSON = RESULTS_DIR / "pipeline_bench.json"
ROLE_SWITCH_INTENTS = ("switch_role_support", "switch_role_commander")


class _NullPhraseBank:
    """Cache-less phrase bank: announcements fail closed with CACHE_MISS."""

    def get(self, phrase: str):
        return None

    def play_phrase(self, phrase: str, player=None):
        raise AssertionError("cache miss must not call play_phrase")

    def stop(self, player=None) -> float:
        return 0.0


class _FakeSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1


def _offline_reference() -> dict[tuple[str, str], list[list[float]]]:
    if not VAD_BENCH_JSON.is_file():
        raise SystemExit(
            "results/vad_bench.json missing; run tools/voice_bench/run_vad_bench.py"
        )
    data = read_json(VAD_BENCH_JSON)
    reference: dict[tuple[str, str], list[list[float]]] = {}
    for row in data.get("speech_rows", []):
        if row.get("backend") != "silero_vad":
            continue
        key = (str(row["slug"]), str(row["condition"]))
        reference[key] = [
            [float(seg[0]), float(seg[1]), float(seg[2])]
            for seg in row.get("segments_ms", [])
        ]
    return reference


def _segments_equal(
    streaming: list[list[float]], offline: list[list[float]], tolerance_ms: float = 0.11
) -> bool:
    if len(streaming) != len(offline):
        return False
    for got, want in zip(streaming, offline, strict=True):
        if len(got) != len(want):
            return False
        if any(abs(a - b) > tolerance_ms for a, b in zip(got, want, strict=True)):
            return False
    return True


def _summarize(rows: list[dict]) -> dict:
    if not rows:
        return {"count": 0}
    results = [result for row in rows for result in row["results"]]
    if not results:
        return {"count": len(rows), "segments": 0}
    return {
        "streams": len(rows),
        "segments": len(results),
        "offline_match_streams": sum(1 for row in rows if row["offline_match"]),
        "offline_match_rate": round(
            sum(1 for row in rows if row["offline_match"]) / len(rows), 4
        ),
        "error_results": sum(1 for result in results if result.get("error")),
        "vad_lag_ms": latency_stats([r["vad_lag_ms"] for r in results]),
        "asr_ms": latency_stats([r["asr_ms"] for r in results]),
        "decision_ms": latency_stats([r["decision_ms"] for r in results]),
        "e2e_latency_ms": latency_stats([r["e2e_latency_ms"] for r in results]),
        "tail_from_ref_end_ms": latency_stats(
            [
                r["tail_from_ref_end_ms"]
                for r in results
                if r["tail_from_ref_end_ms"] is not None
            ]
        ),
        "e2e_from_ref_end_ms": latency_stats(
            [
                r["e2e_from_ref_end_ms"]
                for r in results
                if r["e2e_from_ref_end_ms"] is not None
            ]
        ),
        "actions": _count_by(results, "action"),
    }


def _count_by(results: list[dict], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in results:
        value = str(result.get(key))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def run(
    *,
    limit: int | None = None,
    chunk_ms: float = 20.0,
    output: Path = OUTPUT_JSON,
) -> dict:
    generation = read_json(GENERATION_JSON)
    entries = [e for e in generation.get("entries", []) if e.get("engine") == "sapi"]
    if limit is not None:
        entries = entries[: max(0, limit)]
    if not entries:
        raise SystemExit("no SAPI entries in generation.json")
    offline_ref = _offline_reference()

    chunk_samples = max(1, round(SR * float(chunk_ms) / 1000.0))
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
    t0 = time.perf_counter()
    asr.load()
    asr_load_wall_ms = (time.perf_counter() - t0) * 1000.0
    asr_model_info = {
        name: {"size": info.get("size"), "sha256": info.get("sha256")}
        for name, info in (asr.model_info or {}).items()
    }
    stream_vad = StreamingSileroVAD(vad_config)
    t0 = time.perf_counter()
    stream_vad.load()
    vad_load_wall_ms = (time.perf_counter() - t0) * 1000.0

    parser = IntentParser(enable_pinyin=True)
    rows: list[dict] = []
    all_dispatched_intents: list[str] = []
    intent_hits = 0
    intent_hits_by_condition: dict[str, int] = {}
    high_risk_total = 0
    high_risk_gated = 0
    high_risk_fail_closed = 0
    high_risk_bad = 0
    stop_expected = 0
    stop_detected = 0
    stop_missed = 0
    false_stops = 0

    for entry_index, entry in enumerate(entries):
        audio = load_audio(ARTIFACTS_DIR / entry["file"], target_sample_rate=SR)
        clip = audio.samples
        active_bounds = energy_active_bounds(clip)
        for cond_index, condition in enumerate(CONDITIONS):
            seed = 20260000 + cond_index * 1000 + entry_index
            signal, refs = build_fixture(clip, active_bounds, condition, seed=seed)
            sink = _FakeSink()
            runtime = VoiceRuntime(
                tts_bank=_NullPhraseBank(),
                sink=sink,
                parser=parser,
                cooldown_ms=0,
                min_interval_ms=0,
            )
            pipeline = VoicePipeline(
                vad=stream_vad,
                asr=asr,
                runtime=runtime,
            )
            t_stream = time.perf_counter()
            results = []
            fed = 0
            for offset in range(0, len(signal), chunk_samples):
                chunk = signal[offset : offset + chunk_samples]
                fed += len(chunk)
                now_ms = round(fed / float(SR) * 1000.0)
                results.extend(pipeline.feed(chunk, SR, now_ms))
                if pipeline.is_failed or pipeline.is_stopped:
                    break
            if not pipeline.is_failed and not pipeline.is_stopped:
                results.extend(pipeline.flush())
            else:
                stream_vad.reset()
            stream_wall_ms = (time.perf_counter() - t_stream) * 1000.0

            streaming_segments = [
                [
                    round(result.start_ms, 1),
                    round(result.end_ms, 1),
                    round(result.vad_ready_sample_ms, 1),
                ]
                for result in results
            ]
            offline_segments = offline_ref.get((entry["slug"], condition), [])
            offline_match = _segments_equal(streaming_segments, offline_segments)

            result_rows = []
            for result in results:
                voice = result.voice_result
                action = voice.action.value if voice is not None else None
                intent_id = voice.decision.intent_id if voice is not None else None
                executable = (
                    bool(voice.decision.executable) if voice is not None else None
                )
                if voice is not None and intent_id == entry["intent"]:
                    intent_hits += 1
                    intent_hits_by_condition[condition] = (
                        intent_hits_by_condition.get(condition, 0) + 1
                    )
                expected_intent = entry["intent"]
                if expected_intent in ("feed_all_to_player", "merge_to_player"):
                    high_risk_total += 1
                    if (
                        intent_id in ("feed_all_to_player", "merge_to_player")
                        and action == VoiceAction.CLARIFICATION.value
                        and executable is False
                    ):
                        high_risk_gated += 1
                    elif (
                        intent_id not in ("feed_all_to_player", "merge_to_player")
                        and executable is False
                        and action
                        in (VoiceAction.IGNORED.value, VoiceAction.CLARIFICATION.value)
                    ):
                        high_risk_fail_closed += 1
                    else:
                        high_risk_bad += 1
                if expected_intent == "stop":
                    stop_expected += 1
                    if action == VoiceAction.STOP.value:
                        stop_detected += 1
                    else:
                        stop_missed += 1
                elif action == VoiceAction.STOP.value:
                    false_stops += 1
                best_ref = None
                best_overlap = -1
                for ref_start, ref_end in refs:
                    overlap = min(result.end_sample, ref_end) - max(
                        result.start_sample, ref_start
                    )
                    if overlap >= best_overlap:
                        best_overlap = overlap
                        best_ref = (ref_start, ref_end)
                ref_end_ms = (
                    round(best_ref[1] / float(SR) * 1000.0, 1)
                    if best_ref is not None
                    else None
                )
                tail_from_ref = (
                    round(result.vad_ready_sample_ms - ref_end_ms, 2)
                    if ref_end_ms is not None
                    else None
                )
                e2e_from_ref = (
                    round(tail_from_ref + result.asr_ms + result.decision_ms, 2)
                    if tail_from_ref is not None
                    else None
                )
                result_rows.append(
                    {
                        "segment_index": result.segment_index,
                        "start_ms": round(result.start_ms, 1),
                        "end_ms": round(result.end_ms, 1),
                        "vad_ready_sample_ms": round(result.vad_ready_sample_ms, 1),
                        "vad_lag_ms": round(result.vad_lag_ms, 2),
                        "asr_ms": round(result.asr_ms, 2),
                        "decision_ms": round(result.decision_ms, 2),
                        "e2e_latency_ms": round(result.e2e_latency_ms, 2),
                        "reference_end_ms": ref_end_ms,
                        "tail_from_ref_end_ms": tail_from_ref,
                        "e2e_from_ref_end_ms": e2e_from_ref,
                        "asr_text": result.asr_text,
                        "action": action,
                        "intent_id": intent_id,
                        "executable": executable,
                        "announcement_status": (
                            voice.announcement.status.value
                            if voice is not None and voice.announcement is not None
                            else None
                        ),
                        "error": result.error,
                    }
                )
            dispatched = [envelope.intent for envelope in sink.dispatched]
            all_dispatched_intents.extend(dispatched)
            rows.append(
                {
                    "slug": entry["slug"],
                    "intent": entry["intent"],
                    "text": entry["text"],
                    "condition": condition,
                    "chunk_samples": chunk_samples,
                    "stream_samples": len(signal),
                    "stream_wall_ms": round(stream_wall_ms, 2),
                    "offline_segments": offline_segments,
                    "streaming_segments": streaming_segments,
                    "offline_match": offline_match,
                    "offline_segment_count": len(offline_segments),
                    "streaming_segment_count": len(streaming_segments),
                    "dispatched_intents": dispatched,
                    "results": result_rows,
                }
            )

    summary_by_condition = {}
    for condition in CONDITIONS:
        subset = [row for row in rows if row["condition"] == condition]
        summary_by_condition[condition] = _summarize(subset)
    overall = _summarize(rows)
    total_segments = sum(row["streaming_segment_count"] for row in rows)
    non_role_dispatch = [
        intent for intent in all_dispatched_intents if intent not in ROLE_SWITCH_INTENTS
    ]
    payload = {
        "bench": "m4b_streaming_pipeline_bench",
        "timestamp": now_iso(),
        "synthetic_loopback": True,
        "notice": (
            "合成 TTS 夹具 + 内存白噪声/静音间隔，经流式分窗喂入；不等同真实"
            "麦克风、房间噪声或口音环境。"
        ),
        "environment": environment_summary(),
        "config": {
            "chunk_samples": chunk_samples,
            "chunk_ms": float(chunk_ms),
            "vad": {
                "backend": "silero_vad",
                "threshold": vad_config.threshold,
                "min_silence_duration": vad_config.min_silence_duration,
                "min_speech_duration": vad_config.min_speech_duration,
                "max_speech_duration": vad_config.max_speech_duration,
                "window_size": vad_config.window_size,
                "sample_rate": SR,
            },
            "asr": {
                "model": "sherpa-onnx SenseVoiceSmall int8",
                "num_threads": 4,
                "provider": "cpu",
                "language": "zh",
                "use_itn": True,
            },
            "runtime": {
                "tts_bank": "cache-less fail-closed bench double",
                "sink": "fake sink recording envelopes",
                "confidence_notes": "intent parser pinyin enabled",
            },
        },
        "models": {
            "asr": asr_model_info,
            "asr_load_wall_ms": round(asr_load_wall_ms, 3),
            "vad_load_wall_ms": round(vad_load_wall_ms, 3),
        },
        "offline_reference": "tools/voice_bench/results/vad_bench.json (silero_vad rows)",
        "summary": {
            "streams": len(rows),
            "segments": total_segments,
            "offline_matching_streams": sum(1 for row in rows if row["offline_match"]),
            "offline_mismatch_streams": sum(
                1 for row in rows if not row["offline_match"]
            ),
            "intent_hits": intent_hits,
            "intent_hit_rate": round(intent_hits / total_segments, 4)
            if total_segments
            else 0.0,
            "intent_hits_by_condition": intent_hits_by_condition,
            "high_risk_total": high_risk_total,
            "high_risk_confirmation_gated": high_risk_gated,
            "high_risk_unrecognized_fail_closed": high_risk_fail_closed,
            "high_risk_unsafe_or_dispatched": high_risk_bad,
            "stop_expected": stop_expected,
            "stop_detected": stop_detected,
            "stop_missed": stop_missed,
            "false_stops": false_stops,
            "overall": overall,
            "by_condition": summary_by_condition,
            "dispatched_intents": sorted(set(all_dispatched_intents)),
            "dispatch_count": len(all_dispatched_intents),
            "non_role_switch_dispatch_count": len(non_role_dispatch),
            "stop_results": sum(
                1
                for row in rows
                for result in row["results"]
                if result["action"] == VoiceAction.STOP.value
            ),
            "clarification_results": sum(
                1
                for row in rows
                for result in row["results"]
                if result["action"] == VoiceAction.CLARIFICATION.value
            ),
            "error_results": sum(
                1 for row in rows for result in row["results"] if result["error"]
            ),
        },
        "rows": rows,
    }
    write_json(Path(output), payload)
    print(
        f"Pipeline bench: streams={len(rows)} segments={total_segments} "
        f"offline_match={payload['summary']['offline_matching_streams']}/{len(rows)} "
        f"intent_hits={intent_hits}/{total_segments}"
    )
    for condition, info in summary_by_condition.items():
        if not info.get("segments"):
            continue
        print(
            f"  {condition}: streams={info['streams']} segs={info['segments']} "
            f"match={info['offline_match_streams']}/{info['streams']} "
            f"vad_p50={info['vad_lag_ms']['p50_ms']}ms "
            f"asr_p50={info['asr_ms']['p50_ms']}ms "
            f"decision_p50={info['decision_ms']['p50_ms']}ms "
            f"e2e_p50={info['e2e_latency_ms']['p50_ms']}ms "
            f"e2e_p95={info['e2e_latency_ms']['p95_ms']}ms "
            f"e2e_ref_p50={info['e2e_from_ref_end_ms'].get('p50_ms')}ms "
            f"e2e_ref_p95={info['e2e_from_ref_end_ms'].get('p95_ms')}ms"
        )
    print(
        f"  dispatch_count={len(all_dispatched_intents)} "
        f"non_role={len(non_role_dispatch)} errors={payload['summary']['error_results']}"
    )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--chunk-ms", type=float, default=20.0)
    parser.add_argument("--output", type=Path, default=OUTPUT_JSON)
    args = parser.parse_args(argv)
    run(limit=args.limit, chunk_ms=args.chunk_ms, output=args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
