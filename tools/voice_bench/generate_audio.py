"""Generate synthetic command WAVs for the M2C ASR/TTS probe.

SAPI synthesizes every required alias locally. edge-tts synthesizes a subset
(first + last alias per required intent) purely for test/cache fixtures and
voice diversity. Output stays in the gitignored ``artifacts/`` directory.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

try:
    from .common import (
        ARTIFACTS_DIR,
        PhraseCase,
        build_cases,
        load_required_intents,
        now_iso,
        read_json,
        rel_to_artifacts,
        select_edge_cases,
        write_json,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (  # type: ignore
        ARTIFACTS_DIR,
        PhraseCase,
        build_cases,
        load_required_intents,
        now_iso,
        read_json,
        rel_to_artifacts,
        select_edge_cases,
        write_json,
    )

from qiuqiu.speech.tts_engine import (
    VOICE_EDGE_ZH,
    VOICE_SAPI_ZH,
    synthesize_edge_tts,
    synthesize_sapi,
)

GENERATION_JSON = ARTIFACTS_DIR / "generation.json"


def _existing_entry(
    previous: dict, engine: str, text: str, path: Path
) -> dict | None:
    if not path.is_file() or path.stat().st_size == 0:
        return None
    for row in previous.get("entries", []):
        if (
            row.get("engine") == engine
            and row.get("text") == text
            and row.get("size_bytes") == path.stat().st_size
        ):
            return row
    return None


def generate(source: str = "all", *, force: bool = False, edge_all: bool = False) -> dict:
    cases = build_cases()
    edge_cases = cases if edge_all else select_edge_cases(cases)
    previous = read_json(GENERATION_JSON) if GENERATION_JSON.is_file() else {}
    entries: list[dict] = []
    errors: list[dict] = []

    def record(case: PhraseCase, engine: str, voice: str, out_path: Path,
               synth_fn) -> None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        prev = None if force else _existing_entry(previous, engine, case.text, out_path)
        if prev is not None and not force:
            entry = dict(prev)
            entry["cached_reuse"] = True
            entries.append(entry)
            return
        try:
            result = synth_fn(case.text, out_path)
        except Exception as exc:  # noqa: BLE001 - collect per-phrase synth errors
            errors.append({
                "intent": case.intent,
                "text": case.text,
                "engine": engine,
                "error": str(exc)[:500],
            })
            return
        entry = {
            "intent": case.intent,
            "text": case.text,
            "primary": case.primary,
            "engine": engine,
            "voice": voice,
            "slug": case.slug,
            "file": rel_to_artifacts(out_path),
            "sample_rate": result.sample_rate,
            "duration_s": result.duration_s,
            "size_bytes": result.size_bytes,
            "synth_latency_ms": result.latency_ms,
            "raw_file": rel_to_artifacts(Path(result.raw_path)) if result.raw_path else None,
            "cached_reuse": False,
        }
        entries.append(entry)

    if source in ("all", "sapi"):
        for case in cases:
            out_path = ARTIFACTS_DIR / "sapi" / f"{case.slug}.wav"
            record(
                case,
                "sapi",
                VOICE_SAPI_ZH,
                out_path,
                lambda text, out: synthesize_sapi(text, out, voice=VOICE_SAPI_ZH, rate=0),
            )
    if source in ("all", "edge"):
        for case in edge_cases:
            out_path = ARTIFACTS_DIR / "edge" / f"{case.slug}.wav"
            record(
                case,
                "edge-tts",
                VOICE_EDGE_ZH,
                out_path,
                lambda text, out: synthesize_edge_tts(
                    text, out, voice=VOICE_EDGE_ZH, rate="+0%", timeout_s=60.0
                ),
            )

    payload = {
        "stage": "generate",
        "timestamp": now_iso(),
        "notice": "Synthetic TTS fixtures for offline ASR loopback only; not microphone recordings.",
        "required_intents": [i["id"] for i in load_required_intents()],
        "alias_cases_total": len(cases),
        "entries": entries,
        "errors": errors,
    }
    write_json(GENERATION_JSON, payload)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("all", "sapi", "edge"), default="all")
    parser.add_argument("--force", action="store_true", help="re-synthesize existing files")
    parser.add_argument("--edge-all", action="store_true", help="edge-tts for all aliases")
    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    payload = generate(args.source, force=args.force, edge_all=args.edge_all)
    sapi = [e for e in payload["entries"] if e["engine"] == "sapi"]
    edge = [e for e in payload["entries"] if e["engine"] == "edge-tts"]
    print(
        f"generated/reused: sapi={len(sapi)} edge={len(edge)} "
        f"errors={len(payload['errors'])} in {time.perf_counter() - t0:.1f}s"
    )
    if payload["errors"]:
        print("errors:")
        for err in payload["errors"][:5]:
            print(" ", err)
    return 0 if not payload["errors"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
