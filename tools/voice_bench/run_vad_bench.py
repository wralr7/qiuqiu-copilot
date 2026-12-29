"""M3B VAD/noise benchmark over synthetic command fixtures.

Builds padded/noisy/short-gap signals in memory from ``artifacts/voice_bench``
SAPI clips (synthetic TTS loopback, not real microphone speech), measures
Silero VAD and the energy fallback, and checks false positives on silence and
white-noise-only clips. Optional ``--mic-probe`` attempts a short local
capture without writing audio to disk.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

try:
    from .common import (
        ARTIFACTS_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        read_json,
        write_json,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (  # type: ignore
        ARTIFACTS_DIR,
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        read_json,
        write_json,
    )

from qiuqiu.speech.audio_io import TARGET_SAMPLE_RATE, load_audio, resample
from qiuqiu.speech.vad import (
    DEFAULT_VAD_MODEL_PATH,
    VAD_MODEL_SHA256,
    VAD_MODEL_SIZE,
    EnergyVAD,
    EnergyVADConfig,
    SileroVAD,
    VADConfig,
    VADResult,
)

GENERATION_JSON = ARTIFACTS_DIR / "generation.json"
SR = TARGET_SAMPLE_RATE
LEAD_S = 0.4
TRAIL_S = 0.8
SHORT_GAP_S = 0.12
CONDITIONS = ("quiet", "white_low", "white_mid", "short_gap")


def energy_active_bounds(
    samples: np.ndarray,
    sr: int = SR,
    *,
    frame_ms: float = 20.0,
    threshold_dbfs: float = -45.0,
) -> tuple[int, int]:
    """Reference active speech bounds from a simple frame-energy trim."""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    frame = max(1, round(sr * frame_ms / 1000.0))
    n_frames = len(x) // frame
    if n_frames == 0:
        return 0, len(x)
    frames = x[: n_frames * frame].reshape(n_frames, frame).astype(np.float64)
    rms = np.sqrt(np.mean(np.square(frames), axis=1) + 1e-12)
    dbfs = 20.0 * np.log10(rms + 1e-12)
    active = np.where(dbfs >= threshold_dbfs)[0]
    if active.size == 0:
        return 0, len(x)
    return int(active[0] * frame), int((active[-1] + 1) * frame)


def build_fixture(
    clip: np.ndarray,
    active_bounds: tuple[int, int],
    condition: str,
    *,
    seed: int,
) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """Return (signal, reference speech intervals in samples)."""
    x = np.asarray(clip, dtype=np.float32).reshape(-1)
    start, end = active_bounds
    if condition == "short_gap":
        speech = x[start:end]
        lead = round(0.3 * SR)
        gap = round(SHORT_GAP_S * SR)
        trail = round(0.6 * SR)
        signal = np.concatenate(
            [
                np.zeros(lead, dtype=np.float32),
                speech,
                np.zeros(gap, dtype=np.float32),
                speech,
                np.zeros(trail, dtype=np.float32),
            ]
        )
        first = (lead, lead + len(speech))
        second_start = lead + len(speech) + gap
        second = (second_start, second_start + len(speech))
        return signal, [first, second]

    lead = round(LEAD_S * SR)
    trail = round(TRAIL_S * SR)
    base = np.concatenate(
        [
            np.zeros(lead, dtype=np.float32),
            x,
            np.zeros(trail, dtype=np.float32),
        ]
    )
    refs = [(lead + start, lead + end)]
    if condition == "quiet":
        return base, refs
    snr_db = {"white_low": 20.0, "white_mid": 10.0}[condition]
    speech = x[start:end].astype(np.float64)
    speech_rms = float(np.sqrt(np.mean(np.square(speech)) + 1e-12))
    noise_rms = speech_rms / (10.0 ** (snr_db / 20.0))
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(len(base))
    noise *= noise_rms / float(np.sqrt(np.mean(np.square(noise)) + 1e-12))
    signal = (base.astype(np.float64) + noise).astype(np.float32)
    return signal, refs


def evaluate_segments(
    result: VADResult,
    refs: list[tuple[int, int]],
    *,
    sr: int = SR,
) -> dict:
    coverages: list[float] = []
    for ref_start, ref_end in refs:
        covered = 0
        for segment in result.segments:
            overlap = min(segment.end_sample, ref_end) - max(
                segment.start_sample, ref_start
            )
            if overlap > 0:
                covered += overlap
        ref_len = max(1, ref_end - ref_start)
        coverages.append(min(1.0, covered / float(ref_len)))
    last_start, last_end = refs[-1]
    tail_latency_ms = None
    best_overlap = 0
    for segment in result.segments:
        overlap = min(segment.end_sample, last_end) - max(
            segment.start_sample, last_start
        )
        if overlap > best_overlap:
            best_overlap = overlap
            tail_latency_ms = round(
                segment.ready_at_ms - last_end / float(sr) * 1000.0, 2
            )
    return {
        "coverage": round(float(np.mean(coverages)), 4),
        "min_coverage": round(float(np.min(coverages)), 4),
        "contains_command": bool(min(coverages) >= 0.9),
        "speech_detected": bool(result.segments),
        "segment_count": len(result.segments),
        "tail_latency_ms": tail_latency_ms,
        "segments_ms": [
            [
                round(seg.start_ms, 1),
                round(seg.end_ms, 1),
                round(seg.ready_at_ms, 1),
            ]
            for seg in result.segments
        ],
    }


def _summarize_condition(rows: list[dict]) -> dict:
    if not rows:
        return {"count": 0}
    detected = sum(1 for row in rows if row["speech_detected"])
    contains = sum(1 for row in rows if row["contains_command"])
    tails = [
        row["tail_latency_ms"]
        for row in rows
        if row["contains_command"] and row["tail_latency_ms"] is not None
    ]
    return {
        "count": len(rows),
        "speech_detected_count": detected,
        "speech_detected_rate": round(detected / len(rows), 4),
        "contains_command_count": contains,
        "contains_command_rate": round(contains / len(rows), 4),
        "mean_coverage": round(
            sum(row["coverage"] for row in rows) / len(rows), 4
        ),
        "tail_latency": latency_stats(tails),
        "processing_ms": latency_stats([row["processing_ms"] for row in rows]),
        "rtf_mean": round(sum(row["rtf"] for row in rows) / len(rows), 4),
    }


def _summarize_noise(rows: list[dict]) -> dict:
    if not rows:
        return {"count": 0}
    false_positives = sum(1 for row in rows if row["false_positive"])
    return {
        "count": len(rows),
        "false_positive_clips": false_positives,
        "false_positive_rate": round(false_positives / len(rows), 4),
        "segments_total": sum(row["segment_count"] for row in rows),
        "processing_ms": latency_stats([row["processing_ms"] for row in rows]),
    }


def _noise_clips() -> list[tuple[str, str, int, np.ndarray]]:
    clips: list[tuple[str, str, int, np.ndarray]] = [
        ("silence_2s", "silence", 0, np.zeros(2 * SR, dtype=np.float32))
    ]
    for seed in (101, 202):
        for label, dbfs in (("white_low", -40.0), ("white_mid", -25.0)):
            rng = np.random.default_rng(seed)
            x = rng.standard_normal(2 * SR).astype(np.float32)
            x *= (10.0 ** (dbfs / 20.0)) / float(
                np.sqrt(np.mean(np.square(x.astype(np.float64))) + 1e-12)
            )
            clips.append((f"{label}_{seed}", label, seed, x.astype(np.float32)))
    return clips


def run_bench(
    *,
    backend: str = "both",
    limit: int | None = None,
    mic_probe: bool = False,
    mic_loopback: bool = False,
    output: Path = RESULTS_DIR / "vad_bench.json",
) -> dict:
    if not GENERATION_JSON.is_file():
        raise SystemExit(
            "generation.json missing; run tools/voice_bench/generate_audio.py"
        )
    generation = read_json(GENERATION_JSON)
    entries = [e for e in generation.get("entries", []) if e.get("engine") == "sapi"]
    if limit is not None:
        entries = entries[: max(0, limit)]
    if not entries:
        raise SystemExit("no SAPI entries in generation.json")

    silero_config = VADConfig(
        model_path=DEFAULT_VAD_MODEL_PATH,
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
    energy_config = EnergyVADConfig(
        frame_ms=20.0,
        threshold_dbfs=-42.0,
        min_speech_ms=120.0,
        min_silence_ms=250.0,
        sample_rate=SR,
    )
    vad_backends: dict[str, SileroVAD | EnergyVAD] = {}
    if backend in ("silero", "both"):
        vad_backends["silero_vad"] = SileroVAD(silero_config)
    if backend in ("energy", "both"):
        vad_backends["energy"] = EnergyVAD(energy_config)

    model_info = None
    load_info: dict = {}
    for name, vad in vad_backends.items():
        if isinstance(vad, SileroVAD):
            t0 = time.perf_counter()
            vad.load()
            load_wall = (time.perf_counter() - t0) * 1000.0
            info = vad.model_info or {}
            model_info = {
                "path": "artifacts/voice_models/silero_vad.onnx",
                "size": info.get("size", VAD_MODEL_SIZE),
                "sha256": info.get("sha256", VAD_MODEL_SHA256),
                "source": (
                    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                    "asr-models/silero_vad.onnx"
                ),
            }
            load_info = {
                "backend": name,
                "total_wall_ms": round(load_wall, 3),
                "verify_ms": round(vad.verify_ms or 0.0, 3),
                "construct_ms": round(vad.load_ms or 0.0, 3),
            }

    speech_rows: list[dict] = []
    for entry_index, entry in enumerate(entries):
        audio = load_audio(ARTIFACTS_DIR / entry["file"], target_sample_rate=SR)
        clip = audio.samples
        active_bounds = energy_active_bounds(clip)
        for cond_index, condition in enumerate(CONDITIONS):
            seed = 20260000 + cond_index * 1000 + entry_index
            signal, refs = build_fixture(
                clip, active_bounds, condition, seed=seed
            )
            for backend_name, vad in vad_backends.items():
                t0 = time.perf_counter()
                result = vad.process(signal, SR)
                processing_ms = (time.perf_counter() - t0) * 1000.0
                metrics = evaluate_segments(result, refs, sr=SR)
                audio_ms = len(signal) / float(SR) * 1000.0
                speech_rows.append(
                    {
                        "backend": backend_name,
                        "condition": condition,
                        "slug": entry["slug"],
                        "intent": entry.get("intent"),
                        "text": entry.get("text"),
                        "audio_ms": round(audio_ms, 1),
                        "processing_ms": round(processing_ms, 3),
                        "rtf": round(processing_ms / audio_ms, 5),
                        **metrics,
                    }
                )

    noise_rows: list[dict] = []
    for clip_name, noise_type, seed, signal in _noise_clips():
        for backend_name, vad in vad_backends.items():
            t0 = time.perf_counter()
            result = vad.process(signal, SR)
            processing_ms = (time.perf_counter() - t0) * 1000.0
            noise_rows.append(
                {
                    "backend": backend_name,
                    "clip": clip_name,
                    "noise_type": noise_type,
                    "seed": seed,
                    "duration_ms": round(len(signal) / float(SR) * 1000.0, 1),
                    "segment_count": len(result.segments),
                    "false_positive": bool(result.segments),
                    "processing_ms": round(processing_ms, 3),
                    "segments_ms": [
                        [round(seg.start_ms, 1), round(seg.end_ms, 1)]
                        for seg in result.segments
                    ],
                }
            )

    summary: dict = {}
    for backend_name in vad_backends:
        per_condition = {}
        for condition in CONDITIONS:
            subset = [
                row
                for row in speech_rows
                if row["backend"] == backend_name and row["condition"] == condition
            ]
            per_condition[condition] = _summarize_condition(subset)
        noise_summary = {}
        for noise_type in ("silence", "white_low", "white_mid"):
            subset = [
                row
                for row in noise_rows
                if row["backend"] == backend_name
                and row["noise_type"] == noise_type
            ]
            noise_summary[noise_type] = _summarize_noise(subset)
        summary[backend_name] = {
            "conditions": per_condition,
            "noise_only": noise_summary,
        }

    mic_result = None
    if mic_probe:
        silero = vad_backends.get("silero_vad")
        if not isinstance(silero, SileroVAD):
            silero = SileroVAD(silero_config)
            silero.load()
        mic_result = probe_microphone(silero, attempt_loopback=mic_loopback)

    payload = {
        "bench": "m3b_vad_noise_bench",
        "timestamp": now_iso(),
        "synthetic_loopback": True,
        "notice": (
            "合成 TTS 夹具 + 内存叠加白噪声/静音间隔；不等同真实麦克风、"
            "房间噪声或口音环境。"
        ),
        "environment": environment_summary(),
        "model": model_info,
        "load": load_info,
        "config": {
            "silero": {
                "threshold": silero_config.threshold,
                "min_silence_duration": silero_config.min_silence_duration,
                "min_speech_duration": silero_config.min_speech_duration,
                "max_speech_duration": silero_config.max_speech_duration,
                "window_size": silero_config.window_size,
                "sample_rate": silero_config.sample_rate,
                "num_threads": silero_config.num_threads,
                "provider": silero_config.provider,
            },
            "energy": {
                "frame_ms": energy_config.frame_ms,
                "threshold_dbfs": energy_config.threshold_dbfs,
                "min_speech_ms": energy_config.min_speech_ms,
                "min_silence_ms": energy_config.min_silence_ms,
            },
            "conditions": {
                "quiet": f"lead={LEAD_S}s trail={TRAIL_S}s digital silence",
                "white_low": f"white noise SNR=20dB, lead={LEAD_S}s trail={TRAIL_S}s",
                "white_mid": f"white noise SNR=10dB, lead={LEAD_S}s trail={TRAIL_S}s",
                "short_gap": (
                    f"active clip twice, gap={SHORT_GAP_S}s (< min_silence=0.25s)"
                ),
            },
        },
        "summary": summary,
        "speech_rows": speech_rows,
        "noise_only_rows": noise_rows,
        "mic_probe": mic_result,
    }
    write_json(Path(output), payload)

    for backend_name, info in summary.items():
        print(f"== {backend_name} ==")
        for condition in CONDITIONS:
            s = info["conditions"][condition]
            tail = s["tail_latency"]
            print(
                f"  {condition}: detected={s['speech_detected_count']}/{s['count']} "
                f"contains={s['contains_command_count']}/{s['count']} "
                f"mean_cov={s['mean_coverage']:.3f} "
                f"tail_p50={tail.get('p50_ms')}ms "
                f"rtf={s['rtf_mean']:.4f}"
            )
        for noise_type, s in info["noise_only"].items():
            print(
                f"  noise[{noise_type}]: fp={s['false_positive_clips']}/{s['count']} "
                f"segs={s['segments_total']}"
            )
    if mic_result is not None:
        print(f"mic_probe: {mic_result}")
    return payload


def probe_microphone(
    vad: SileroVAD, *, attempt_loopback: bool = False
) -> dict:
    """Optional short local capture; never writes audio to disk."""
    result: dict = {
        "available": False,
        "capture_ok": False,
        "loopback_attempted": bool(attempt_loopback),
        "acoustic_loopback_captured": False,
        "real_microphone_verified": False,
        "note": "未验证真实麦克风",
    }
    try:
        import sounddevice as sd
    except Exception as exc:  # noqa: BLE001 - optional dependency
        result["error"] = f"sounddevice unavailable: {type(exc).__name__}: {exc}"
        return result
    try:
        devices = sd.query_devices()
        inputs = [d for d in devices if d["max_input_channels"] > 0]
        default_in = sd.default.device[0]
        if not inputs or default_in is None or default_in < 0:
            result["note"] = "no input device available; 未验证真实麦克风"
            return result
        result["available"] = True
        in_info = sd.query_devices(default_in)
        capture_sr = int(in_info["default_samplerate"]) or 48000
        capture_s = 4.0 if attempt_loopback else 2.0
        frames = int(capture_s * capture_sr)
        rec = np.zeros((frames, 1), dtype=np.float32)
        playback_started = 0
        if attempt_loopback:
            clip = load_audio(
                ARTIFACTS_DIR / "sapi" / "feed_all_to_player__00.wav",
                target_sample_rate=SR,
            )
            play_audio = (
                resample(clip.samples, SR, capture_sr) * 0.8
            ).astype(np.float32)
        with sd.InputStream(
            samplerate=capture_sr,
            channels=1,
            device=default_in,
            dtype="float32",
        ) as stream:
            time.sleep(0.2)
            if attempt_loopback:
                try:
                    out_dev = sd.default.device[1]
                    sd.play(play_audio, capture_sr, device=out_dev, blocking=False)
                    playback_started = int(0.4 * capture_sr)
                except Exception as exc:  # noqa: BLE001 - report playback failure
                    result["playback_error"] = (
                        f"{type(exc).__name__}: {exc}"
                    )
            block = 4800
            for offset in range(0, frames, block):
                data, _ = stream.read(min(block, frames - offset))
                rec[offset : offset + len(data)] = data
        sd.wait()
        mono = rec[:, 0].astype(np.float32)
        mono_16k = (
            mono
            if capture_sr == SR
            else resample(mono, capture_sr, SR)
        )
        rms = float(np.sqrt(np.mean(np.square(mono_16k.astype(np.float64))) + 1e-12))
        rms_dbfs = 20.0 * float(np.log10(rms + 1e-12))
        peak = float(np.max(np.abs(mono_16k))) if mono_16k.size else 0.0
        vad_result = vad.process(mono_16k, SR)
        baseline_rms = None
        during_rms = None
        delta_db = None
        if attempt_loopback and playback_started > 0:
            baseline = mono_16k[: int(0.4 * SR)]
            win = int(0.25 * SR)
            step = int(0.1 * SR)
            start = int(0.5 * SR)
            windows = [
                float(
                    np.sqrt(
                        np.mean(
                            np.square(
                                mono_16k[i : i + win].astype(np.float64)
                            )
                        )
                        + 1e-12
                    )
                )
                for i in range(start, max(start + 1, len(mono_16k) - win), step)
            ]
            base_rms = float(
                np.sqrt(
                    np.mean(np.square(baseline.astype(np.float64))) + 1e-12
                )
            )
            max_rms = max(windows) if windows else 0.0
            baseline_rms = round(
                20.0 * float(np.log10(base_rms + 1e-12)), 2
            )
            during_rms = round(
                20.0 * float(np.log10(max_rms + 1e-12)), 2
            )
            delta_db = round(during_rms - baseline_rms, 2)
        acoustic = bool(
            attempt_loopback
            and delta_db is not None
            and delta_db >= 6.0
            and during_rms is not None
            and during_rms >= -55.0
            and len(vad_result.segments) > 0
        )
        result.update(
            {
                "capture_ok": True,
                "capture_duration_s": round(len(mono_16k) / float(SR), 2),
                "capture_rms_dbfs": round(rms_dbfs, 2),
                "capture_peak": round(peak, 5),
                "vad_segment_count": len(vad_result.segments),
                "baseline_rms_dbfs": baseline_rms,
                "during_playback_rms_dbfs": during_rms,
                "loopback_delta_db": delta_db,
                "acoustic_loopback_captured": acoustic,
                "real_microphone_verified": False,
                "note": (
                    "本地短录音仅用于诊断，音频未落盘；"
                    + (
                        "声学回环已捕获到可用电平，但仍不等同真人真实麦克风验收。"
                        if acoustic
                        else "未捕获到明确语音/回环信号，未验证真实麦克风。"
                    )
                ),
            }
        )
    except Exception as exc:  # noqa: BLE001 - optional probe must not fail bench
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["note"] = "microphone capture failed; 未验证真实麦克风"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backend", choices=("silero", "energy", "both"), default="both"
    )
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--mic-probe", action="store_true")
    parser.add_argument("--mic-loopback", action="store_true")
    parser.add_argument("--output", type=Path, default=RESULTS_DIR / "vad_bench.json")
    args = parser.parse_args(argv)
    if args.mic_loopback and not args.mic_probe:
        parser.error("--mic-loopback requires --mic-probe")
    run_bench(
        backend=args.backend,
        limit=args.limit,
        mic_probe=args.mic_probe,
        mic_loopback=args.mic_loopback,
        output=args.output,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
