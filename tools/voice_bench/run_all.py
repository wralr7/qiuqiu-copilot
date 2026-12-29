"""Run the full M2C PC voice probe (generate -> ASR bench -> TTS bench)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from . import generate_audio, run_asr_bench, run_tts_bench
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import generate_audio  # type: ignore
    import run_asr_bench  # type: ignore
    import run_tts_bench  # type: ignore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force-generate", action="store_true")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument("--skip-tts", action="store_true")
    parser.add_argument("--skip-edge", action="store_true")
    args = parser.parse_args(argv)

    source = "sapi" if args.skip_edge else "all"
    gen = generate_audio.generate(source, force=args.force_generate)
    print(f"generate: entries={len(gen['entries'])} errors={len(gen['errors'])}")
    sources = ("sapi",) if args.skip_edge else ("sapi", "edge-tts")
    run_asr_bench.run(
        threads=args.threads, passes=args.passes, sources=sources
    )
    if not args.skip_tts:
        run_tts_bench.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
