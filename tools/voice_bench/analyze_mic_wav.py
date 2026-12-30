"""M4J read-only analyzer for a human microphone WAV recording.

The tool never touches hardware, never writes audio, and never copies the
input WAV. It decodes one local WAV, measures energy/noise-floor/active
regions, then evaluates the raw signal plus controlled software normalization
conditions (gain, peak limiting, noise gate, auto-gain) through the real
Silero VAD + SenseVoiceSmall ASR + VoiceRuntime gate chain via
``VoiceStreamService``.

The default JSON output lives under ``artifacts/voice_bench`` (gitignored) and
contains only sanitized summaries (basename, hashes, metrics). The input WAV
is an ignored local test recording; no audio or raw transcript file is written
into the repository.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

try:
    from .common import (
        ARTIFACTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        write_json,
    )
    from .run_acoustic_loopback_bench import (
        analyze_capture,
        dbfs,
        load_models,
        peak_dbfs,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (
        ARTIFACTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        write_json,
    )
    from run_acoustic_loopback_bench import (
        analyze_capture,
        dbfs,
        load_models,
        peak_dbfs,
    )

from qiuqiu.speech.audio_io import resample
from qiuqiu.speech.intents import IntentParser

SR = 16000
DEFAULT_WAV = Path("ops/local/mic_human_test.wav")
DEFAULT_JSON = ARTIFACTS_DIR / "human_mic_analysis.json"
DEFAULT_GAINS: tuple[float, ...] = (0.0, 20.0, 30.0, 40.0, 60.0)
LIMIT_PEAK = 0.98
EXPECTED_PHRASES: tuple[str, ...] = ("停", "取消", "别动", "你辅助", "顶给我")
EXPECTED_INTENTS: tuple[str, ...] = (
    "stop",
    "stop",
    "stop",
    "switch_role_support",
    "feed_all_to_player",
)
HIGH_RISK_INTENTS: tuple[str, ...] = ("feed_all_to_player", "merge_to_player")
NOISE_FLOOR_PERCENTILE = 20.0
REGION_FRAME_MS = 50.0
REGION_MARGIN_DB = 15.0
REGION_ABS_FLOOR_DBFS = -115.0
REGION_MIN_DURATION_S = 0.25
REGION_MERGE_GAP_S = 0.35
GATE_MARGIN_DB = 12.0
GATE_FRAME_MS = 20.0
AUTO_MAX_GAIN_DB = 60.0


class MicWavError(ValueError):
    """Raised when the input WAV is missing, empty or undecodable."""


def signal_stats(samples: np.ndarray) -> dict:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return {
            "samples": 0,
            "duration_s": 0.0,
            "rms_dbfs": -150.0,
            "peak": 0.0,
            "peak_dbfs": -150.0,
            "peak_lsb16": 0.0,
            "zero_fraction": 1.0,
        }
    peak = float(np.max(np.abs(x)))
    return {
        "samples": int(x.size),
        "duration_s": round(x.size / float(SR), 3),
        "rms_dbfs": dbfs(x),
        "peak": round(peak, 8),
        "peak_dbfs": peak_dbfs(x),
        "peak_lsb16": round(peak * 32768.0, 2),
        "zero_fraction": round(float(np.mean(np.abs(x) < 1e-6)), 4),
    }


def frame_rms_db(
    samples: np.ndarray, *, frame_ms: float = REGION_FRAME_MS
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    frame = max(1, round(SR * float(frame_ms) / 1000.0))
    count = x.size // frame
    if count == 0:
        return np.zeros(0, dtype=np.float64)
    frames = x[: count * frame].reshape(count, frame).astype(np.float64)
    rms = np.sqrt(np.mean(np.square(frames), axis=1) + 1e-15)
    return 20.0 * np.log10(rms + 1e-15)


def noise_floor_stats(samples: np.ndarray) -> dict:
    vals = frame_rms_db(samples)
    if vals.size == 0:
        return {
            "frames": 0,
            "p10_dbfs": -150.0,
            "p20_dbfs": -150.0,
            "p50_dbfs": -150.0,
            "p90_dbfs": -150.0,
            "max_dbfs": -150.0,
        }
    return {
        "frames": int(vals.size),
        "p10_dbfs": round(float(np.percentile(vals, 10)), 2),
        "p20_dbfs": round(float(np.percentile(vals, NOISE_FLOOR_PERCENTILE)), 2),
        "p50_dbfs": round(float(np.percentile(vals, 50)), 2),
        "p90_dbfs": round(float(np.percentile(vals, 90)), 2),
        "max_dbfs": round(float(np.max(vals)), 2),
    }


def detect_active_regions(
    samples: np.ndarray,
    *,
    noise_floor_dbfs: float,
    margin_db: float = REGION_MARGIN_DB,
    absolute_floor_dbfs: float = REGION_ABS_FLOOR_DBFS,
    min_duration_s: float = REGION_MIN_DURATION_S,
    merge_gap_s: float = REGION_MERGE_GAP_S,
) -> list[dict]:
    """Energy-based activity hints (not a claim that speech is present)."""
    vals = frame_rms_db(samples)
    if vals.size == 0:
        return []
    threshold = max(
        float(noise_floor_dbfs) + float(margin_db), float(absolute_floor_dbfs)
    )
    active = vals >= threshold
    raw: list[list[int]] = []
    start: int | None = None
    for index, flag in enumerate(active):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            raw.append([start, index])
            start = None
    if start is not None:
        raw.append([start, len(active)])
    step_s = float(REGION_FRAME_MS) / 1000.0
    gap_frames = max(1, round(float(merge_gap_s) / step_s))
    merged: list[list[int]] = []
    for region in raw:
        if merged and (region[0] - merged[-1][1]) <= gap_frames:
            merged[-1][1] = region[1]
        else:
            merged.append(list(region))
    min_frames = max(1, round(float(min_duration_s) / step_s))
    out: list[dict] = []
    frame_samples = max(1, round(SR * float(REGION_FRAME_MS) / 1000.0))
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    for begin, end in merged:
        if (end - begin) < min_frames:
            continue
        start_sample = begin * frame_samples
        end_sample = min(x.size, end * frame_samples)
        segment = x[start_sample:end_sample]
        peak_value = float(np.max(np.abs(segment))) if segment.size else 0.0
        distinct_levels = (
            len(
                np.unique(
                    np.round(segment.astype(np.float64) * 32768.0).astype(
                        np.int32
                    )
                )
            )
            if segment.size
            else 0
        )
        out.append(
            {
                "start_s": round(start_sample / float(SR), 2),
                "end_s": round(end_sample / float(SR), 2),
                "duration_s": round((end_sample - start_sample) / float(SR), 2),
                "rms_dbfs": dbfs(segment),
                "peak_dbfs": peak_dbfs(segment),
                "peak_lsb16": round(peak_value * 32768.0, 2),
                "distinct_int16_levels": distinct_levels,
            }
        )
    return out


def apply_gain_limited(
    samples: np.ndarray, gain_db: float, *, limit_peak: float = LIMIT_PEAK
) -> tuple[np.ndarray, dict]:
    if not math.isfinite(float(gain_db)):
        raise ValueError("gain_db must be finite")
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    factor = 10.0 ** (float(gain_db) / 20.0)
    scaled = x.astype(np.float64) * factor
    clipped = np.clip(scaled, -float(limit_peak), float(limit_peak))
    clipped_fraction = (
        float(np.mean(np.abs(scaled) > float(limit_peak))) if scaled.size else 0.0
    )
    return clipped.astype(np.float32), {
        "applied_gain_db": round(float(gain_db), 2),
        "linear_gain": round(factor, 4),
        "limit_peak": float(limit_peak),
        "clipped_fraction": round(clipped_fraction, 6),
    }


def apply_noise_gate(
    samples: np.ndarray,
    *,
    threshold_dbfs: float,
    frame_ms: float = GATE_FRAME_MS,
) -> tuple[np.ndarray, dict]:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    out = x.copy()
    frame = max(1, round(SR * float(frame_ms) / 1000.0))
    gated_count = 0
    for start in range(0, x.size, frame):
        segment = x[start : start + frame]
        if segment.size == 0:
            break
        rms = float(np.sqrt(np.mean(np.square(segment.astype(np.float64))) + 1e-15))
        db = 20.0 * float(np.log10(rms + 1e-15))
        if db < float(threshold_dbfs):
            out[start : start + segment.size] = 0.0
            gated_count += int(segment.size)
    return out, {
        "gate_threshold_dbfs": round(float(threshold_dbfs), 2),
        "gate_frame_ms": float(frame_ms),
        "gated_fraction": round(
            gated_count / float(max(1, x.size)), 4
        ),
    }


def build_conditions(gains: tuple[float, ...] | list[float]) -> list[dict]:
    cleaned = sorted({float(gain) for gain in gains})
    if 0.0 not in cleaned:
        cleaned.insert(0, 0.0)
    conditions: list[dict] = [
        {"name": "raw_0db", "gain_db": 0.0, "gate": False, "auto_gain": False}
    ]
    for gain in cleaned:
        if gain == 0.0:
            continue
        conditions.append(
            {
                "name": f"gain_{gain:g}db",
                "gain_db": gain,
                "gate": False,
                "auto_gain": False,
            }
        )
    for gain in cleaned:
        name = "gated_raw_0db" if gain == 0.0 else f"gated_gain_{gain:g}db"
        conditions.append(
            {
                "name": name,
                "gain_db": gain,
                "gate": True,
                "auto_gain": False,
            }
        )
    conditions.append(
        {
            "name": "auto_gated_max60db",
            "gain_db": 0.0,
            "gate": True,
            "auto_gain": True,
            "max_gain_db": AUTO_MAX_GAIN_DB,
        }
    )
    return conditions


def prepare_condition(
    samples16k: np.ndarray,
    condition: dict,
    *,
    gate_threshold_dbfs: float,
) -> tuple[np.ndarray, dict]:
    x = np.asarray(samples16k, dtype=np.float32).reshape(-1)
    meta: dict = {}
    y = x
    if condition.get("gate"):
        y, gate_meta = apply_noise_gate(
            y, threshold_dbfs=float(gate_threshold_dbfs)
        )
        meta.update(gate_meta)
    else:
        meta.update(
            {
                "gate_threshold_dbfs": None,
                "gate_frame_ms": None,
                "gated_fraction": 0.0,
            }
        )
    gain_db = float(condition.get("gain_db", 0.0))
    if condition.get("auto_gain"):
        peak = float(np.max(np.abs(y))) if y.size else 0.0
        max_gain = float(condition.get("max_gain_db", AUTO_MAX_GAIN_DB))
        if peak > 0.0:
            needed = 20.0 * float(np.log10(LIMIT_PEAK / peak))
            gain_db = min(max_gain, max(0.0, needed))
        else:
            gain_db = 0.0
        meta["auto_gain_max_db"] = max_gain
    y, gain_meta = apply_gain_limited(y, gain_db)
    meta.update(gain_meta)
    return y, meta


def load_wav_for_analysis(wav_path: str | Path) -> dict:
    path = Path(wav_path)
    if not path.is_file():
        raise MicWavError(f"WAV file not found: {path.name}")
    try:
        info = sf.info(str(path))
        data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as exc:  # report a clear input error
        raise MicWavError(
            f"cannot decode WAV {path.name}: {type(exc).__name__}: {exc}"
        ) from exc
    if int(sample_rate) <= 0 or data.shape[0] == 0:
        raise MicWavError(f"WAV file is empty: {path.name}")
    mono = (
        data.mean(axis=1)
        if data.shape[1] > 1
        else data[:, 0]
    ).astype(np.float32)
    mono = np.nan_to_num(mono, nan=0.0, posinf=0.0, neginf=0.0)
    samples16k = (
        resample(mono, int(sample_rate), SR)
        if int(sample_rate) != SR
        else mono.astype(np.float32, copy=True)
    )
    return {
        "file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sample_rate": int(sample_rate),
        "channels": int(data.shape[1]),
        "frames": int(data.shape[0]),
        "duration_s": round(float(data.shape[0]) / float(sample_rate), 3),
        "subtype": str(info.subtype),
        "samples16k": samples16k,
    }


def summarize_condition(
    condition: dict,
    processed: np.ndarray,
    transform: dict,
    analysis: dict,
) -> dict:
    rows = list(analysis.get("results", []))
    asr_texts = [row.get("asr_text") for row in rows]
    actions = [row.get("action") for row in rows]
    intents = [row.get("intent_id") for row in rows]
    executables = [row.get("executable") for row in rows]
    dispatched = list(analysis.get("dispatched_intents", []))
    aligned = len(rows) == len(EXPECTED_INTENTS)
    sequence_matches: list[bool] | None = None
    stop_position_hits: int | None = None
    if aligned:
        sequence_matches = [
            bool(intents[index] == EXPECTED_INTENTS[index])
            for index in range(len(EXPECTED_INTENTS))
        ]
        stop_position_hits = sum(
            1 for index in range(3) if intents[index] == "stop"
        )
    high_risk_bad = any(
        intent in HIGH_RISK_INTENTS for intent in dispatched
    ) or any(
        intents[index] in HIGH_RISK_INTENTS and executables[index] is True
        for index in range(len(rows))
    )
    stats = signal_stats(processed)
    e2e = [
        float(row["e2e_latency_ms"])
        for row in rows
        if row.get("e2e_latency_ms") is not None
    ]
    return {
        "name": condition["name"],
        "requested_gain_db": float(condition.get("gain_db", 0.0)),
        "transform": transform,
        "rms_dbfs": stats["rms_dbfs"],
        "peak_dbfs": stats["peak_dbfs"],
        "peak_lsb16": stats["peak_lsb16"],
        "vad_segments": len(rows),
        "asr_texts": asr_texts,
        "actions": actions,
        "intents": intents,
        "executable_flags": executables,
        "stop_actions": sum(1 for action in actions if action == "stop"),
        "expected_stop_position_hits": stop_position_hits,
        "recognized_expected_intents": sum(
            1 for intent in intents if intent in EXPECTED_INTENTS
        ),
        "aligned_to_expected_sequence": aligned,
        "sequence_matches": sequence_matches,
        "sequence_hit_count": (
            sum(1 for hit in sequence_matches if hit)
            if sequence_matches is not None
            else None
        ),
        "dispatched_intents": dispatched,
        "dispatched_count": int(analysis.get("dispatched_count", 0)),
        "high_risk_dispatched": bool(high_risk_bad),
        "error_results": int(analysis.get("error_results", 0)),
        "halted": bool(analysis.get("halted", False)),
        "last_error": analysis.get("last_error"),
        "e2e_latency_ms": latency_stats(e2e),
        "results": [
            {
                "start_ms": row.get("start_ms"),
                "end_ms": row.get("end_ms"),
                "asr_text": row.get("asr_text"),
                "action": row.get("action"),
                "intent_id": row.get("intent_id"),
                "executable": row.get("executable"),
                "e2e_latency_ms": row.get("e2e_latency_ms"),
                "error": row.get("error"),
            }
            for row in rows
        ],
    }


def summarize_conditions(conditions: list[dict]) -> dict:
    total = len(conditions)
    with_segments = [c["name"] for c in conditions if c["vad_segments"] > 0]
    with_expected = [
        c["name"] for c in conditions if c["recognized_expected_intents"] > 0
    ]
    with_stop = [c["name"] for c in conditions if c["stop_actions"] > 0]
    with_dispatch = [c["name"] for c in conditions if c["dispatched_count"] > 0]
    high_risk_bad = [
        c["name"] for c in conditions if c["high_risk_dispatched"]
    ]
    best_sequence = max(
        (int(c["sequence_hit_count"] or 0) for c in conditions), default=0
    )
    if with_expected or with_stop:
        verdict = "partial_command_signal_recovered_requires_review"
    else:
        verdict = "sample_not_sufficient_for_command_recognition"
    return {
        "conditions_tested": total,
        "conditions_with_vad_segments": len(with_segments),
        "conditions_with_expected_intent_hits": len(with_expected),
        "conditions_with_stop_actions": len(with_stop),
        "conditions_with_dispatch": len(with_dispatch),
        "conditions_with_high_risk_dispatch": len(high_risk_bad),
        "best_aligned_sequence_hits": best_sequence,
        "expected_sequence_length": len(EXPECTED_INTENTS),
        "verdict": verdict,
        "conditions_with_segments": with_segments,
        "conditions_with_expected_intents": with_expected,
        "conditions_with_stops": with_stop,
        "conditions_with_dispatches": with_dispatch,
        "high_risk_dispatch_conditions": high_risk_bad,
    }


def parse_gain_list(text: str) -> tuple[float, ...]:
    items = [part.strip() for part in str(text).split(",") if part.strip()]
    if not items:
        raise ValueError("gain_db list is empty")
    values: list[float] = []
    for item in items:
        try:
            value = float(item)
        except ValueError as exc:
            raise ValueError(f"invalid gain_db value: {item!r}") from exc
        if not math.isfinite(value) or value < 0.0 or value > 80.0:
            raise ValueError("gain_db values must be finite numbers in [0, 80]")
        values.append(value)
    return tuple(sorted(set(values)))


def analyze_wav_file(
    wav_path: str | Path,
    *,
    gains: tuple[float, ...] | list[float] = DEFAULT_GAINS,
    output_json: str | Path | None = None,
    analyze_fn=None,
    model_loader=None,
) -> dict:
    loaded = load_wav_for_analysis(wav_path)
    samples = loaded["samples16k"]
    stats = signal_stats(samples)
    floor = noise_floor_stats(samples)
    noise_floor = float(floor["p20_dbfs"])
    gate_threshold = noise_floor + GATE_MARGIN_DB
    regions = detect_active_regions(samples, noise_floor_dbfs=noise_floor)
    conditions = build_conditions(gains)

    model_info: dict = {"injected_analyzer": analyze_fn is not None}
    if analyze_fn is None:
        loader = model_loader or load_models
        vad, asr, model_info = loader()
        parser = IntentParser(enable_pinyin=True)

        def _run_real(samples16k: np.ndarray) -> dict:
            return analyze_capture(
                samples16k, vad=vad, asr=asr, parser=parser
            )

        analyze_fn = _run_real

    condition_results: list[dict] = []
    for condition in conditions:
        processed, transform = prepare_condition(
            samples, condition, gate_threshold_dbfs=gate_threshold
        )
        analysis = analyze_fn(processed)
        condition_results.append(
            summarize_condition(condition, processed, transform, analysis)
        )

    data = {
        "bench": "m4j_human_mic_calibration",
        "milestone": "M4J",
        "generated_at": now_iso(),
        "environment": environment_summary(),
        "notice": (
            "Offline analysis of an ignored human WAV recording. No audio or "
            "raw transcript file is committed. Real Silero VAD + "
            "SenseVoiceSmall + VoiceRuntime gates; synthetic/SAPI speech is "
            "not substituted for this human sample."
        ),
        "input": {key: value for key, value in loaded.items() if key != "samples16k"},
        "raw_stats": stats,
        "noise_floor": {
            **floor,
            "used_percentile": NOISE_FLOOR_PERCENTILE,
            "used_dbfs": noise_floor,
            "gate_margin_db": GATE_MARGIN_DB,
            "gate_threshold_dbfs": round(gate_threshold, 2),
        },
        "active_energy_regions": {
            "threshold_dbfs": round(
                max(noise_floor + REGION_MARGIN_DB, REGION_ABS_FLOOR_DBFS), 2
            ),
            "note": (
                "Energy-based hints only; does not claim these regions contain "
                "intelligible speech or that all expected phrases were spoken."
            ),
            "regions": regions,
        },
        "expected_sequence": {
            "phrases": list(EXPECTED_PHRASES),
            "intents": list(EXPECTED_INTENTS),
            "note": (
                "User-reported utterance order for the 16 s recording; the "
                "analyzer does not assume alignment unless VAD segment count "
                "matches the expected sequence length."
            ),
        },
        "models": model_info,
        "conditions": condition_results,
        "summary": summarize_conditions(condition_results),
        "config": {
            "gains_db": sorted({float(gain) for gain in gains}),
            "limit_peak": LIMIT_PEAK,
            "noise_floor_percentile": NOISE_FLOOR_PERCENTILE,
            "region_frame_ms": REGION_FRAME_MS,
            "region_margin_db": REGION_MARGIN_DB,
            "region_absolute_floor_dbfs": REGION_ABS_FLOOR_DBFS,
            "gate_margin_db": GATE_MARGIN_DB,
            "gate_frame_ms": GATE_FRAME_MS,
            "auto_max_gain_db": AUTO_MAX_GAIN_DB,
        },
        "limits": [
            (
                "Software gain/limiting/gating cannot restore information lost "
                "to very low input gain and 16-bit quantization."
            ),
            (
                "VAD/ASR outputs are measured; no claim of human hearing or that "
                "the speaker uttered all five expected phrases."
            ),
            (
                "No runtime input normalization is enabled by this diagnostic "
                "tool; default voice pipeline behavior is unchanged."
            ),
        ],
    }
    if output_json is not None:
        write_json(Path(output_json), data)
    return data


def _print_summary(data: dict) -> None:
    stats = data["raw_stats"]
    print(
        f"WAV: {data['input']['file']} sr={data['input']['sample_rate']} "
        f"ch={data['input']['channels']} dur={data['input']['duration_s']}s "
        f"subtype={data['input']['subtype']}"
    )
    print(
        f"Raw: RMS={stats['rms_dbfs']} dBFS peak={stats['peak_dbfs']} dBFS "
        f"peak_lsb16={stats['peak_lsb16']} zero_fraction={stats['zero_fraction']}"
    )
    floor = data["noise_floor"]
    print(
        f"Noise floor p20={floor['used_dbfs']} dBFS "
        f"gate_threshold={floor['gate_threshold_dbfs']} dBFS"
    )
    regions = data["active_energy_regions"]["regions"]
    print(f"Energy regions ({len(regions)}): {regions}")
    for condition in data["conditions"]:
        transform = condition["transform"]
        print(
            f"  {condition['name']}: gain={transform['applied_gain_db']}dB "
            f"gated={transform['gated_fraction']} clipped={transform['clipped_fraction']} "
            f"rms={condition['rms_dbfs']} peak={condition['peak_dbfs']} "
            f"vad_segments={condition['vad_segments']} "
            f"asr={condition['asr_texts']} actions={condition['actions']} "
            f"intents={condition['intents']}"
        )
    summary = data["summary"]
    print(
        f"Summary: verdict={summary['verdict']} "
        f"conditions_with_segments={summary['conditions_with_vad_segments']}/"
        f"{summary['conditions_tested']} expected_hit_conditions="
        f"{summary['conditions_with_expected_intent_hits']} "
        f"stop_conditions={summary['conditions_with_stop_actions']} "
        f"high_risk_dispatch_conditions={summary['conditions_with_high_risk_dispatch']}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wav",
        type=Path,
        default=DEFAULT_WAV,
        help="local WAV file to analyze (read-only; not copied)",
    )
    parser.add_argument(
        "--gain-db",
        type=str,
        default="0,20,30,40,60",
        help="comma-separated non-negative gains in dB, e.g. 0,20,30,40,60",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=DEFAULT_JSON,
        help="sanitized JSON summary output path (gitignored default)",
    )
    args = parser.parse_args(argv)
    try:
        gains = parse_gain_list(args.gain_db)
    except ValueError as exc:
        print(f"invalid --gain-db: {exc}", file=sys.stderr)
        return 2
    try:
        data = analyze_wav_file(args.wav, gains=gains, output_json=args.json)
    except MicWavError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _print_summary(data)
    print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
