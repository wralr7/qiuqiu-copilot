"""M4L benchmark: faster-whisper base int8 (CT2 CPU) vs SenseVoiceSmall int8.

Synthetic part reuses the exact M4D 152-stream matrix (38 SAPI clips x 4 VAD
conditions, same seeds, 20 ms chunks, 160 ms ASR padding, stop recheck,
pinyin + repeat folding + stop-fragment protection, same fail-closed runtime
gates). The human part reads one ignored real-microphone WAV read-only and
runs raw 0 dB plus the same analysis-only auto-gated condition through both
engines. No audio, model or raw transcript is written to the repository; only
the sanitized result JSON is tracked.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

try:
    from .analyze_mic_wav import (
        load_wav_for_analysis,
        noise_floor_stats,
        prepare_condition,
        summarize_condition,
    )
    from .common import (
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        now_iso,
        read_json,
        write_json,
    )
    from .run_acoustic_loopback_bench import analyze_capture, clean_error
    from .run_pipeline_bench import _build_streams, _offline_reference, _run_config
    from .run_vad_bench import GENERATION_JSON, SR
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from analyze_mic_wav import (
        load_wav_for_analysis,
        noise_floor_stats,
        prepare_condition,
        summarize_condition,
    )
    from common import (
        MODEL_DIR,
        RESULTS_DIR,
        environment_summary,
        now_iso,
        read_json,
        write_json,
    )
    from run_acoustic_loopback_bench import analyze_capture, clean_error
    from run_pipeline_bench import _build_streams, _offline_reference, _run_config
    from run_vad_bench import GENERATION_JSON, SR

from qiuqiu.runtime.voice_pipeline import StreamingSileroVAD
from qiuqiu.speech.asr_engine import (
    ASRConfig,
    LocalASREngine,
    verify_model_files,
)
from qiuqiu.speech.faster_whisper_engine import DEFAULT_MODEL_DIR as FW_MODEL_DIR
from qiuqiu.speech.faster_whisper_engine import (
    FasterWhisperConfig,
    FasterWhisperEngine,
)
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.vad import VADConfig

OUTPUT_JSON = RESULTS_DIR / "faster_whisper_bench.json"
DEFAULT_HUMAN_WAV = Path("ops/local/mic_human_test3.wav")
TARGET_MS = 500.0
HIGH_RISK_INTENTS = ("feed_all_to_player", "merge_to_player")
GATE_MARGIN_DB = 12.0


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


def build_sensevoice_engine() -> tuple[LocalASREngine, dict]:
    engine = LocalASREngine(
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
    engine.load()
    load_wall_ms = (time.perf_counter() - t0) * 1000.0
    report = verify_model_files(MODEL_DIR, verify_hash=True)
    files = {
        name: {"size": meta.get("size"), "sha256": meta.get("sha256")}
        for name, meta in report.items()
    }
    info = {
        "engine": "sherpa-onnx SenseVoiceSmall int8",
        "model": "sensevoice-small-int8-2024-07-17",
        "device": "cpu",
        "provider": "cpu",
        "compute_type": "int8",
        "num_threads": 4,
        "language": "zh",
        "use_itn": True,
        "model_load_wall_ms": round(load_wall_ms, 3),
        "engine_load_ms": round(float(engine.load_ms or 0.0), 3),
        "files": files,
    }
    return engine, info


def build_faster_whisper_engine(beam_size: int) -> tuple[FasterWhisperEngine, dict]:
    config = FasterWhisperConfig(
        model_dir=FW_MODEL_DIR,
        device="cpu",
        compute_type="int8",
        num_threads=4,
        language="zh",
        local_files_only=True,
        verify_hash=True,
        beam_size=int(beam_size),
        best_of=int(beam_size),
    )
    engine = FasterWhisperEngine(config)
    t0 = time.perf_counter()
    engine.load()
    load_wall_ms = (time.perf_counter() - t0) * 1000.0
    info = dict(engine.model_info or {})
    info["model_source"] = "https://huggingface.co/Systran/faster-whisper-base"
    info["model_load_wall_ms"] = round(load_wall_ms, 3)
    return engine, info


def run_synthetic(
    engine,
    *,
    streams: list[dict],
    vad_config: VADConfig,
    chunk_samples: int,
) -> dict:
    t0 = time.perf_counter()
    result = _run_config(
        streams=streams,
        asr=engine,
        vad_config=vad_config,
        chunk_samples=chunk_samples,
        segment_padding_ms=160,
        enable_repeat_folding=True,
        enable_stop_fragment_protection=True,
        enable_stop_recheck=True,
        collect_rows=False,
    )
    wall_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "wall_ms": round(wall_ms, 2),
        "summary": result["summary"],
        "dispatched_intents": result["dispatched_intents"],
    }


def _human_conditions(samples, noise_floor_dbfs: float):
    gate_threshold = float(noise_floor_dbfs) + GATE_MARGIN_DB
    specs = [
        {"name": "raw_0db", "gain_db": 0.0, "gate": False, "auto_gain": False},
        {
            "name": "auto_gated_max60db",
            "gain_db": 0.0,
            "gate": True,
            "auto_gain": True,
            "max_gain_db": 60.0,
        },
    ]
    prepared = []
    for spec in specs:
        processed, transform = prepare_condition(
            samples, spec, gate_threshold_dbfs=gate_threshold
        )
        prepared.append((spec, processed, transform))
    return prepared


def run_human_sample(
    engine,
    *,
    samples,
    noise_floor_dbfs: float,
    parser: IntentParser,
    vad_config: VADConfig,
) -> dict:
    vad = StreamingSileroVAD(vad_config)
    vad.load()
    conditions: dict = {}
    for spec, processed, transform in _human_conditions(
        samples, noise_floor_dbfs
    ):
        analysis = analyze_capture(
            processed, vad=vad, asr=engine, parser=parser
        )
        conditions[spec["name"]] = summarize_condition(
            spec, processed, transform, analysis
        )
    return conditions


def _synthetic_compact(summary: dict) -> dict:
    overall = summary.get("overall", {})
    keys = (
        "streams",
        "segments",
        "offline_matching_streams",
        "intent_hits",
        "intent_hit_rate",
        "intent_hits_by_condition",
        "stop_expected",
        "stop_detected",
        "stop_missed",
        "false_stops",
        "high_risk_total",
        "high_risk_confirmation_gated",
        "high_risk_unrecognized_fail_closed",
        "high_risk_unsafe_or_dispatched",
        "dispatch_count",
        "non_role_switch_dispatch_count",
        "dispatched_intents",
        "error_results",
    )
    out = {key: summary.get(key) for key in keys}
    out["latency"] = {
        "asr_ms": overall.get("asr_ms"),
        "vad_lag_ms": overall.get("vad_lag_ms"),
        "decision_ms": overall.get("decision_ms"),
        "e2e_latency_ms": overall.get("e2e_latency_ms"),
        "tail_from_ref_end_ms": overall.get("tail_from_ref_end_ms"),
        "e2e_from_ref_end_ms": overall.get("e2e_from_ref_end_ms"),
    }
    return out


def _human_compact(condition: dict) -> dict:
    keys = (
        "phrase",
        "expected_intent",
        "transform",
        "rms_dbfs",
        "peak_dbfs",
        "vad_segments",
        "asr_texts",
        "actions",
        "intents",
        "executable_flags",
        "stop_actions",
        "expected_stop_position_hits",
        "recognized_expected_intents",
        "aligned_to_expected_sequence",
        "sequence_matches",
        "sequence_hit_count",
        "dispatched_intents",
        "dispatched_count",
        "high_risk_dispatched",
        "error_results",
        "halted",
        "last_error",
        "e2e_latency_ms",
        "results",
    )
    return {key: condition.get(key) for key in keys}


def _p50_under(latency: dict | None, threshold: float = TARGET_MS) -> bool | None:
    if not latency or latency.get("p50_ms") is None:
        return None
    return bool(float(latency["p50_ms"]) < threshold)


def _p95_under(latency: dict | None, threshold: float = TARGET_MS) -> bool | None:
    if not latency or latency.get("p95_ms") is None:
        return None
    return bool(float(latency["p95_ms"]) < threshold)


def run(
    *,
    limit: int | None = None,
    beam_size: int = 1,
    sensitivity_beam: int | None = 5,
    human_wav: Path = DEFAULT_HUMAN_WAV,
    output: Path = OUTPUT_JSON,
) -> dict:
    generation = read_json(GENERATION_JSON)
    entries = [
        entry
        for entry in generation.get("entries", [])
        if entry.get("engine") == "sapi"
    ]
    if limit is not None:
        entries = entries[: max(0, int(limit))]
    if not entries:
        raise SystemExit("no SAPI entries in generation.json")
    offline_ref = _offline_reference()
    streams = _build_streams(entries, offline_ref)
    chunk_samples = max(1, round(SR * 20.0 / 1000.0))
    vad_config = _vad_config()

    sensevoice, sensevoice_info = build_sensevoice_engine()
    fw_engine, fw_info = build_faster_whisper_engine(beam_size)

    data: dict = {
        "bench": "m4l_faster_whisper_eval",
        "milestone": "M4L",
        "generated_at": now_iso(),
        "environment": environment_summary(),
        "config": {
            "synthetic_streams": len(streams),
            "synthetic_clips": len(entries),
            "conditions": ["quiet", "white_low", "white_mid", "short_gap"],
            "chunk_ms": 20.0,
            "chunk_samples": chunk_samples,
            "segment_padding_ms": 160,
            "enable_stop_recheck": True,
            "enable_repeat_folding": True,
            "enable_stop_fragment_protection": True,
            "intent_parser": "IntentParser(enable_pinyin=True, repeat folding, stop fragment protection)",
            "vad": {
                "threshold": 0.3,
                "min_silence_duration": 0.25,
                "min_speech_duration": 0.15,
                "max_speech_duration": 8.0,
                "window_size": 512,
                "sample_rate": SR,
                "num_threads": 1,
                "provider": "cpu",
            },
            "faster_whisper_beam_size": int(beam_size),
            "target_ms": TARGET_MS,
            "human_sample_conditions": ["raw_0db", "auto_gated_max60db"],
            "note": (
                "Same VAD/ASR-padding/runtime gates as M4D for both engines; "
                "auto-gated human condition is analysis-only and not enabled "
                "in the runtime."
            ),
        },
        "engines": {},
    }

    # Synthetic 152 streams: same harness/gates for both engines.
    sv_syn = run_synthetic(
        sensevoice,
        streams=streams,
        vad_config=vad_config,
        chunk_samples=chunk_samples,
    )
    fw_syn = run_synthetic(
        fw_engine,
        streams=streams,
        vad_config=vad_config,
        chunk_samples=chunk_samples,
    )

    human_info: dict = {
        "file": human_wav.name,
        "error": None,
        "conditions": {},
    }
    human_sv: dict = {}
    human_fw: dict = {}
    sensitivity_info: dict = {}
    sensitivity_human: dict = {}
    if human_wav.is_file():
        try:
            loaded = load_wav_for_analysis(human_wav)
            samples = loaded["samples16k"]
            input_info = {
                key: value
                for key, value in loaded.items()
                if key != "samples16k"
            }
            floor = noise_floor_stats(samples)
            noise_floor = float(floor["p20_dbfs"])
            parser = IntentParser(enable_pinyin=True)
            human_info.update(
                {
                    "input": input_info,
                    "noise_floor": floor,
                    "gate_threshold_dbfs": round(
                        noise_floor + GATE_MARGIN_DB, 2
                    ),
                }
            )
            human_sv = run_human_sample(
                sensevoice,
                samples=samples,
                noise_floor_dbfs=noise_floor,
                parser=parser,
                vad_config=vad_config,
            )
            human_fw = run_human_sample(
                fw_engine,
                samples=samples,
                noise_floor_dbfs=noise_floor,
                parser=parser,
                vad_config=vad_config,
            )
            human_info["conditions"]["sensevoice"] = list(human_sv)
            human_info["conditions"]["faster_whisper"] = list(human_fw)
            if sensitivity_beam is not None and int(sensitivity_beam) != int(
                beam_size
            ):
                sens_engine, sens_model = build_faster_whisper_engine(
                    int(sensitivity_beam)
                )
                sensitivity_human = run_human_sample(
                    sens_engine,
                    samples=samples,
                    noise_floor_dbfs=noise_floor,
                    parser=parser,
                    vad_config=vad_config,
                )
                sensitivity_info = {
                    "model_info": sens_model,
                    "human_sample3": {
                        name: _human_compact(cond)
                        for name, cond in sensitivity_human.items()
                    },
                }
        except Exception as exc:  # noqa: BLE001 - report honest failure
            human_info["error"] = clean_error(
                f"{type(exc).__name__}: {exc}"
            )
    else:
        human_info["error"] = "human sample WAV not found; skipped"

    data["engines"]["sensevoice_small_int8"] = {
        "model_info": sensevoice_info,
        "synthetic": sv_syn,
        "human_sample3": {
            "input": human_info.get("input"),
            "noise_floor": human_info.get("noise_floor"),
            "gate_threshold_dbfs": human_info.get("gate_threshold_dbfs"),
            "conditions": {
                name: _human_compact(cond)
                for name, cond in human_sv.items()
            },
            "error": human_info["error"] if not human_sv else None,
        },
    }
    data["engines"]["faster_whisper_base_int8"] = {
        "model_info": fw_info,
        "synthetic": fw_syn,
        "human_sample3": {
            "input": human_info.get("input"),
            "noise_floor": human_info.get("noise_floor"),
            "gate_threshold_dbfs": human_info.get("gate_threshold_dbfs"),
            "conditions": {
                name: _human_compact(cond)
                for name, cond in human_fw.items()
            },
            "error": human_info["error"] if not human_fw else None,
        },
    }
    if sensitivity_info:
        data["engines"]["faster_whisper_base_int8_beam5_human_only"] = (
            sensitivity_info
        )

    sv_compact = _synthetic_compact(sv_syn["summary"])
    fw_compact = _synthetic_compact(fw_syn["summary"])
    sv_lat = sv_compact["latency"]
    fw_lat = fw_compact["latency"]
    comparison: dict = {
        "synthetic_152": {
            "sensevoice": sv_compact,
            "faster_whisper": fw_compact,
        },
        "target_ms": TARGET_MS,
        "targets_sensevoice": {
            "asr_only_p50_under_500": _p50_under(sv_lat["asr_ms"]),
            "asr_only_p95_under_500": _p95_under(sv_lat["asr_ms"]),
            "e2e_ref_end_p50_under_500": _p50_under(
                sv_lat["e2e_from_ref_end_ms"]
            ),
            "e2e_ref_end_p95_under_500": _p95_under(
                sv_lat["e2e_from_ref_end_ms"]
            ),
        },
        "targets_faster_whisper": {
            "asr_only_p50_under_500": _p50_under(fw_lat["asr_ms"]),
            "asr_only_p95_under_500": _p95_under(fw_lat["asr_ms"]),
            "e2e_ref_end_p50_under_500": _p50_under(
                fw_lat["e2e_from_ref_end_ms"]
            ),
            "e2e_ref_end_p95_under_500": _p95_under(
                fw_lat["e2e_from_ref_end_ms"]
            ),
        },
        "human_sample3": {},
    }
    for cond_name in ("raw_0db", "auto_gated_max60db"):
        if cond_name in human_sv and cond_name in human_fw:
            comparison["human_sample3"][cond_name] = {
                "sensevoice": _human_compact(human_sv[cond_name]),
                "faster_whisper": _human_compact(human_fw[cond_name]),
            }
    if sensitivity_human:
        comparison["human_sample3_beam5_sensitivity"] = {
            name: _human_compact(cond)
            for name, cond in sensitivity_human.items()
        }
    data["comparison"] = comparison
    data["human_hearing_verified"] = False
    data["e6_full_pass"] = False
    data["e6_status"] = {
        "state": "one_quiet_default_gain_positive_sample_full_E6_not_passed",
        "note": (
            "Human sample3 is a single quiet-environment default-gain positive "
            "sample; noise/distance/multi-round/false-stop E6 gates remain "
            "unverified. No runtime normalization is enabled."
        ),
    }
    data["conclusion"] = {
        "default_engine_unchanged": "SenseVoiceSmall int8 remains the default",
        "faster_whisper_optional_only": True,
        "runtime_normalization_enabled": False,
    }
    write_json(output, data)
    return data


def _print_summary(data: dict) -> None:
    for name in ("sensevoice_small_int8", "faster_whisper_base_int8"):
        engine = data["engines"][name]
        info = engine["model_info"]
        summary = engine["synthetic"]["summary"]
        overall = summary["overall"]
        print(
            f"== {name} == load_ms={info.get('model_load_wall_ms')} "
            f"intent={summary['intent_hits']}/{summary['segments']} "
            f"stop={summary['stop_detected']}/{summary['stop_expected']} "
            f"false_stop={summary['false_stops']} "
            f"hr_bad={summary['high_risk_unsafe_or_dispatched']} "
            f"dispatch={summary['dispatch_count']} "
            f"non_role={summary['non_role_switch_dispatch_count']} "
            f"errors={summary['error_results']}"
        )
        print(
            "   asr_ms p50="
            f"{overall['asr_ms'].get('p50_ms')} p95={overall['asr_ms'].get('p95_ms')} "
            "e2e_ref_end p50="
            f"{overall['e2e_from_ref_end_ms'].get('p50_ms')} p95="
            f"{overall['e2e_from_ref_end_ms'].get('p95_ms')} "
            "e2e_ready p50="
            f"{overall['e2e_latency_ms'].get('p50_ms')} "
            f"wall_ms={engine['synthetic']['wall_ms']}"
        )
        human = engine.get("human_sample3", {})
        for cond_name, cond in human.get("conditions", {}).items():
            print(
                f"   human[{cond_name}] segs={cond.get('vad_segments')} "
                f"asr={cond.get('asr_texts')} actions={cond.get('actions')} "
                f"stops={cond.get('stop_actions')} "
                f"aligned={cond.get('aligned_to_expected_sequence')} "
                f"e2e_p50={cond.get('e2e_latency_ms', {}).get('p50_ms')}"
            )
    targets = data.get("comparison", {})
    print(
        "Targets: sensevoice "
        f"{targets.get('targets_sensevoice')} faster_whisper "
        f"{targets.get('targets_faster_whisper')}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--fw-beam-size", type=int, default=1)
    parser.add_argument("--fw-sensitivity-beam", type=int, default=5)
    parser.add_argument("--human-wav", type=Path, default=DEFAULT_HUMAN_WAV)
    parser.add_argument("--output", type=Path, default=OUTPUT_JSON)
    args = parser.parse_args(argv)
    data = run(
        limit=args.limit,
        beam_size=args.fw_beam_size,
        sensitivity_beam=args.fw_sensitivity_beam,
        human_wav=args.human_wav,
        output=args.output,
    )
    _print_summary(data)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
