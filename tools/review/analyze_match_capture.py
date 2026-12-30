"""Offline M6E match capture analyzer CLI: H.264 + packets -> E7 summary JSON.

Example (offline only; raw media stays ignored and is never copied into the
repository)::

    python tools/review/analyze_match_capture.py \
        --h264 path/to/capture.h264 \
        --packets path/to/capture_packets.jsonl \
        --out tools/vision_bench/results/match3_e7_summary.json \
        --with-motion

The CLI never accesses a device, emulator, ADB, network, socket or subprocess,
never executes actions and never writes images/video: only explicit ``.json``
output paths are allowed. Outputs are sanitized aggregate summaries (no paths,
raw frames, UID, nickname, entity coordinates or guessed mode/identity/rank).
Invalid input produces a sanitized ``status="invalid"`` JSON and exit code 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.review import ReviewValidationError, write_json_file
from qiuqiu.review.match_capture import (
    MatchCaptureError,
    analyze_match_capture,
    build_invalid_match_summary,
)


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)


def _emit(payload: Any) -> None:
    sys.stdout.write(_dump_json(payload) + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="analyze_match_capture.py",
        description=(
            "Offline H.264 + packet-timeline analyzer producing sanitized E7 "
            "match observation summaries (no device/network access)."
        ),
    )
    parser.add_argument(
        "--h264",
        required=True,
        help="Ignored raw Annex-B H.264 capture file (read-only).",
    )
    parser.add_argument(
        "--packets",
        required=True,
        help="Packet metadata JSONL matching the H.264 capture (index/pts_us/size/flags).",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Optional .json output path (stdout when omitted).",
    )
    parser.add_argument(
        "--with-motion",
        action="store_true",
        help=(
            "Also compute optional M6D background-translation statistics for "
            "adjacent HUD frames (claim_scope=background_translation_only)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.out is not None and Path(args.out).suffix.lower() != ".json":
        _emit(
            build_invalid_match_summary(
                ("output_path_must_end_with_json",)
            ).model_dump(mode="json")
        )
        return 2
    try:
        summary = analyze_match_capture(
            args.h264,
            args.packets,
            with_motion=args.with_motion,
        )
    except MatchCaptureError as exc:
        payload = build_invalid_match_summary(exc.errors).model_dump(mode="json")
        if args.out is not None:
            try:
                write_json_file(args.out, payload)
            except ReviewValidationError:
                payload = build_invalid_match_summary(
                    ("output_write_failed",)
                ).model_dump(mode="json")
        _emit(payload)
        return 2
    payload = summary.model_dump(mode="json")
    if args.out is not None:
        try:
            write_json_file(args.out, payload)
        except ReviewValidationError:
            _emit(
                build_invalid_match_summary(
                    ("output_write_failed",)
                ).model_dump(mode="json")
            )
            return 2
    _emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
