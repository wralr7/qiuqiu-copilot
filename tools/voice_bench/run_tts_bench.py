"""Measure SAPI live synthesis, edge-tts cache generation, and CachedPhraseBank.

Runtime playback is measured with a NullPlayer: file lookup, full WAV decode
into memory, and the non-blocking ``play`` call are timed, but no audible
speaker output is required or verified.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

try:
    from .common import (
        ARTIFACTS_DIR,
        RESULTS_DIR,
        SYNTHETIC_NOTICE,
        build_cases,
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
        SYNTHETIC_NOTICE,
        build_cases,
        environment_summary,
        latency_stats,
        now_iso,
        read_json,
        write_json,
    )

from qiuqiu.speech.tts_engine import (  # noqa: E402
    VOICE_EDGE_ZH,
    VOICE_SAPI_ZH,
    CachedPhraseBank,
    NullPlayer,
    TTSError,
    synthesize_edge_tts,
    synthesize_sapi,
)


def _fresh_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _measure_bank(
    bank_dir: Path,
    phrases: list[str],
    synthesizer,
    *,
    label: str,
) -> dict:
    _fresh_dir(bank_dir)
    bank = CachedPhraseBank(bank_dir)
    build = bank.prepare(phrases, synthesizer)
    assert build.misses == len(phrases), (build.misses, len(phrases))

    t0 = time.perf_counter()
    reloaded = CachedPhraseBank(bank_dir, player=NullPlayer())
    reload_ms = (time.perf_counter() - t0) * 1000.0

    def _forbidden(text, out):
        raise AssertionError(f"warm path attempted synthesis for {text!r}")

    warm_build = reloaded.prepare(phrases, _forbidden)
    assert warm_build.hits == len(phrases) and warm_build.misses == 0

    rows = []
    for phrase in phrases:
        cold = reloaded.prepare_playback(phrase)
        warm = reloaded.prepare_playback(phrase)
        play = reloaded.play_phrase(phrase)
        rows.append(
            {
                "phrase": phrase,
                "duration_s": round(cold.duration_s, 4),
                "cold_prepare_ms": round(cold.prepare_ms, 4),
                "warm_prepare_ms": round(warm.prepare_ms, 4),
                "play_call_ms": round(play.play_call_ms, 4),
                "play_total_ms": round(play.total_ms, 4),
                "decoded_hit_on_play": play.decoded_hit,
            }
        )

    player = reloaded.player
    stop_ms = reloaded.stop()
    stop_calls = getattr(player, "stop_calls", None)

    # Fail-closed check: a missing phrase must not synthesize or play.
    missing_error = None
    try:
        reloaded.play_phrase("不存在的短语__probe_missing__")
    except TTSError as exc:
        missing_error = str(exc)

    return {
        "label": label,
        "phrases": len(phrases),
        "build": {
            "hits": build.hits,
            "misses": build.misses,
            "wall_ms": build.wall_ms,
            "synth_latency_ms": build.synth_latency_ms,
        },
        "reload_manifest_ms": round(reload_ms, 4),
        "warm_prepare_all_hits_ms": warm_build.wall_ms,
        "warm_prepare_hits": warm_build.hits,
        "warm_prepare_misses": warm_build.misses,
        "bank_bytes": _dir_size(bank_dir),
        "cold_prepare": latency_stats([r["cold_prepare_ms"] for r in rows]),
        "warm_prepare": latency_stats([r["warm_prepare_ms"] for r in rows]),
        "play_call": latency_stats([r["play_call_ms"] for r in rows]),
        "play_total": latency_stats([r["play_total_ms"] for r in rows]),
        "stop": {"stop_call_ms": stop_ms, "player_stop_calls": stop_calls},
        "missing_phrase_fail_closed": bool(missing_error),
        "missing_phrase_error": missing_error,
        "rows": rows,
    }


def run(
    *,
    cache_root: Path = ARTIFACTS_DIR.parent / "voice_cache",
    output: Path = RESULTS_DIR / "tts_bench.json",
    generation: Path = ARTIFACTS_DIR / "generation.json",
    live_sapi: bool = True,
) -> dict:
    cases = build_cases()
    phrases = [c.text for c in cases]

    live_rows = []
    if live_sapi:
        live_dir = ARTIFACTS_DIR / "tts_live_sapi"
        _fresh_dir(live_dir)
        for idx, case in enumerate(cases):
            result = synthesize_sapi(
                case.text,
                live_dir / f"{idx:03d}_{case.slug}.wav",
                voice=VOICE_SAPI_ZH,
                rate=0,
            )
            live_rows.append(
                {
                    "intent": case.intent,
                    "text": case.text,
                    "latency_ms": round(result.latency_ms, 3),
                    "duration_s": result.duration_s,
                    "size_bytes": result.size_bytes,
                }
            )
    live_sapi_stats = latency_stats([r["latency_ms"] for r in live_rows])

    edge_rows = []
    if generation.is_file():
        gen = read_json(generation)
        for entry in gen.get("entries", []):
            if entry.get("engine") == "edge-tts":
                edge_rows.append(
                    {
                        "intent": entry["intent"],
                        "text": entry["text"],
                        "latency_ms": entry.get("synth_latency_ms"),
                        "duration_s": entry.get("duration_s"),
                        "size_bytes": entry.get("size_bytes"),
                    }
                )
    edge_latencies = [r["latency_ms"] for r in edge_rows if r["latency_ms"] is not None]
    live_edge_stats = latency_stats(edge_latencies)

    # SAPI-backed phrase bank (all 38 aliases).
    sapi_bank = _measure_bank(
        cache_root / "sapi_bank",
        phrases,
        lambda text, out: synthesize_sapi(text, out, voice=VOICE_SAPI_ZH, rate=0),
        label="sapi_bank",
    )

    # edge-tts-backed phrase bank (first + last alias per intent from generation).
    edge_phrases = [r["text"] for r in edge_rows]
    edge_bank = None
    if edge_phrases:
        edge_bank = _measure_bank(
            cache_root / "edge_bank",
            edge_phrases,
            lambda text, out: synthesize_edge_tts(
                text, out, voice=VOICE_EDGE_ZH, rate="+0%", timeout_s=60.0
            ),
            label="edge_bank",
        )

    payload = {
        "bench": "m2c_tts_bench",
        "timestamp": now_iso(),
        "synthetic_loopback": True,
        "notice": SYNTHETIC_NOTICE,
        "playback_note": (
            "Playback measured with NullPlayer (lookup + WAV decode + play call); "
            "audible speaker output not verified."
        ),
        "environment": environment_summary(),
        "synthesis": {
            "sapi_live": {
                "voice": VOICE_SAPI_ZH,
                "stats": live_sapi_stats,
                "rows": live_rows,
            },
            "edge_tts_generation": {
                "voice": VOICE_EDGE_ZH,
                "note": "Cloud synthesis used only for pre-generating test/cache audio.",
                "stats": live_edge_stats,
                "rows": edge_rows,
            },
        },
        "banks": [sapi_bank] + ([edge_bank] if edge_bank else []),
    }
    write_json(Path(output), payload)

    print(
        f"SAPI live synthesis: n={live_sapi_stats['count']} "
        f"p50={live_sapi_stats.get('p50_ms')}ms p95={live_sapi_stats.get('p95_ms')}ms"
    )
    print(
        f"edge-tts generation: n={live_edge_stats['count']} "
        f"p50={live_edge_stats.get('p50_ms')}ms p95={live_edge_stats.get('p95_ms')}ms"
    )
    for bank in payload["banks"]:
        print(
            f"{bank['label']}: phrases={bank['phrases']} build={bank['build']['wall_ms']}ms "
            f"warm_prepare_all={bank['warm_prepare_all_hits_ms']}ms "
            f"cold_prepare_p50={bank['cold_prepare']['p50_ms']}ms "
            f"warm_prepare_p50={bank['warm_prepare']['p50_ms']}ms "
            f"play_call_p50={bank['play_call']['p50_ms']}ms "
            f"stop={bank['stop']['stop_call_ms']}ms fail_closed={bank['missing_phrase_fail_closed']}"
        )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cache-root", type=Path, default=ARTIFACTS_DIR.parent / "voice_cache"
    )
    parser.add_argument("--output", type=Path, default=RESULTS_DIR / "tts_bench.json")
    parser.add_argument("--skip-live-sapi", action="store_true")
    args = parser.parse_args(argv)
    run(
        cache_root=args.cache_root,
        output=args.output,
        live_sapi=not args.skip_live_sapi,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
