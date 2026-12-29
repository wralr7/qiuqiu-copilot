"""Run the M2C local Chinese ASR benchmark over synthetic command WAVs."""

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
        SYNTHETIC_NOTICE,
        char_cer,
        environment_summary,
        latency_stats,
        load_alias_index,
        match_intent_exact_one,
        normalize_zh,
        now_iso,
        peak_memory_mb,
        read_json,
        write_json,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (  # type: ignore
        ARTIFACTS_DIR,
        MODEL_DIR,
        RESULTS_DIR,
        SYNTHETIC_NOTICE,
        char_cer,
        environment_summary,
        latency_stats,
        load_alias_index,
        match_intent_exact_one,
        normalize_zh,
        now_iso,
        peak_memory_mb,
        read_json,
        write_json,
    )

from qiuqiu.speech.asr_engine import ASRConfig, LocalASREngine  # noqa: E402


def summarize(rows: list[dict]) -> dict:
    if not rows:
        return {"count": 0}
    n = len(rows)
    return {
        "count": n,
        "exact_accuracy": round(sum(1 for r in rows if r["exact"]) / n, 4),
        "intent_accuracy": round(sum(1 for r in rows if r["intent_match"]) / n, 4),
        "cer_mean": round(sum(r["cer"] for r in rows) / n, 4),
        "decode_latency": latency_stats([r["latency_ms"] for r in rows]),
        "wall_latency": latency_stats([r["wall_ms"] for r in rows]),
        "rtf_mean": round(sum(r["rtf"] for r in rows) / n, 4),
        "audio_duration_s": latency_stats([r["audio_duration_s"] for r in rows]),
    }


def run(
    *,
    model_dir: Path = MODEL_DIR,
    threads: int = 4,
    provider: str = "cpu",
    passes: int = 2,
    sources: tuple[str, ...] = ("sapi", "edge-tts"),
    output: Path = RESULTS_DIR / "asr_bench.json",
    generation: Path = ARTIFACTS_DIR / "generation.json",
) -> dict:
    if not generation.is_file():
        raise SystemExit(
            "generation.json missing; run: .venv\\Scripts\\python.exe "
            "tools\\voice_bench\\generate_audio.py --force"
        )
    gen = read_json(generation)
    entries = [e for e in gen.get("entries", []) if e.get("engine") in sources]
    if not entries:
        raise SystemExit(f"no generated audio for sources={sources}")

    alias_map, _ = load_alias_index()
    peak_before = peak_memory_mb()
    config = ASRConfig(
        model_dir=Path(model_dir),
        num_threads=int(threads),
        provider=provider,
        language="zh",
        use_itn=True,
        verify_hash=True,
    )
    engine = LocalASREngine(config)
    t0 = time.perf_counter()
    engine.load()
    load_total_wall_ms = (time.perf_counter() - t0) * 1000.0
    model_info = {
        "name": "sherpa-onnx SenseVoiceSmall int8 (zh/en/ja/ko/yue, 2024-07-17)",
        "dir": "artifacts/voice_models/" + Path(model_dir).name,
        "files": {
            name: {"size": info.get("size"), "sha256": info.get("sha256")}
            for name, info in (engine.model_info or {}).items()
        },
    }

    # Warm up internal buffers once; measured separately from the passes.
    first_path = ARTIFACTS_DIR / entries[0]["file"]
    warm = engine.recognize_file(first_path)
    warmup = {
        "decode_ms": round(warm.latency_ms, 3),
        "wall_ms": round(warm.wall_ms, 3),
        "first_pass1_text": warm.text,
    }

    rows: list[dict] = []
    for pass_no in range(1, max(1, passes) + 1):
        for entry in entries:
            wav_path = ARTIFACTS_DIR / entry["file"]
            res = engine.recognize_file(wav_path)
            expected = entry["text"]
            hypothesis = res.text
            exact = normalize_zh(hypothesis) == normalize_zh(expected)
            intent_match = match_intent_exact_one(
                hypothesis, alias_map, entry["intent"]
            )
            rows.append(
                {
                    "pass": pass_no,
                    "source": entry["engine"],
                    "voice": entry.get("voice"),
                    "intent": entry["intent"],
                    "expected": expected,
                    "hypothesis": hypothesis,
                    "normalized_hypothesis": normalize_zh(hypothesis),
                    "exact": bool(exact),
                    "intent_match": bool(intent_match),
                    "cer": round(char_cer(expected, hypothesis), 4),
                    "audio_duration_s": round(res.audio_duration_s, 4),
                    "latency_ms": round(res.latency_ms, 3),
                    "wall_ms": round(res.wall_ms, 3),
                    "rtf": round(res.rtf, 4),
                }
            )

    peak_after = peak_memory_mb()
    summary: dict = {}
    for source in sources:
        for pass_no in range(1, max(1, passes) + 1):
            subset = [
                r for r in rows if r["source"] == source and r["pass"] == pass_no
            ]
            summary[f"{source}_pass{pass_no}"] = summarize(subset)
    for pass_no in range(1, max(1, passes) + 1):
        summary[f"all_pass{pass_no}"] = summarize(
            [r for r in rows if r["pass"] == pass_no]
        )

    payload = {
        "bench": "m2c_asr_bench",
        "timestamp": now_iso(),
        "synthetic_loopback": True,
        "notice": SYNTHETIC_NOTICE,
        "environment": environment_summary(),
        "config": {
            "provider": provider,
            "num_threads": int(threads),
            "language": "zh",
            "use_itn": True,
            "passes": int(passes),
            "sources": list(sources),
        },
        "model": model_info,
        "load": {
            "total_wall_ms": round(load_total_wall_ms, 3),
            "verify_ms": round(engine.verify_ms or 0.0, 3),
            "construct_ms": round(engine.load_ms or 0.0, 3),
        },
        "memory": {
            "peak_working_set_before_load_mb": peak_before,
            "peak_working_set_after_bench_mb": peak_after,
        },
        "warmup": warmup,
        "summary": summary,
        "rows": rows,
    }
    write_json(Path(output), payload)

    print(f"ASR bench: model_load={load_total_wall_ms:.1f}ms "
          f"(verify={engine.verify_ms:.1f}, construct={engine.load_ms:.1f}), "
          f"peak_mem={peak_after}MB")
    for key in summary:
        s = summary[key]
        if not s.get("count"):
            continue
        print(
            f"  {key}: n={s['count']} exact={s['exact_accuracy']:.1%} "
            f"intent={s['intent_accuracy']:.1%} cer={s['cer_mean']:.3f} "
            f"decode_p50={s['decode_latency']['p50_ms']:.1f}ms "
            f"decode_p95={s['decode_latency']['p95_ms']:.1f}ms "
            f"wall_p50={s['wall_latency']['p50_ms']:.1f}ms "
            f"rtf_mean={s['rtf_mean']:.3f}"
        )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--provider", default="cpu")
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument(
        "--sources", default="sapi,edge-tts", help="comma-separated: sapi,edge-tts"
    )
    parser.add_argument("--output", type=Path, default=RESULTS_DIR / "asr_bench.json")
    args = parser.parse_args(argv)
    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip())
    run(
        model_dir=args.model_dir,
        threads=args.threads,
        provider=args.provider,
        passes=args.passes,
        sources=sources,
        output=args.output,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
