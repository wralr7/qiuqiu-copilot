"""Offline M5A replay annotation CLI: template / validate / compare.

Examples (offline only; write JSON to a caller-chosen temp/ignored directory)::

    python tools/review/replay_annotate.py template --source-id clip-001 \
        --annotator-id annotator-a --frame-pts frames.json --events events.json \
        --output /tmp/replay/template.json
    python tools/review/replay_annotate.py validate --input /tmp/replay/filled.json
    python tools/review/replay_annotate.py compare --a /tmp/replay/a.json \
        --b /tmp/replay/b.json

The CLI never accesses a device, emulator, ADB, network, socket or subprocess,
never executes actions and never writes images/video: only explicit ``.json``
output paths are allowed. Outputs are sanitized summaries (no notes, raw
metrics values, local paths or rejected input values).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.review import (
    REASON_INVALID_ANNOTATION_A,
    REASON_INVALID_ANNOTATION_B,
    AnnotationStore,
    ReviewValidationError,
    build_annotation_template,
    load_strict_json_file,
    write_json_file,
)


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)


def _emit(payload: Any) -> None:
    sys.stdout.write(_dump_json(payload) + "\n")


def _load_frame_pts(path: str) -> Any:
    data = load_strict_json_file(path)
    if isinstance(data, Mapping) and "frame_pts_ms" in data:
        return data["frame_pts_ms"]
    return data


def _load_events(path: str) -> Any:
    data = load_strict_json_file(path)
    if isinstance(data, Mapping) and "events" in data:
        data = data["events"]
    if isinstance(data, (str, bytes)) or not isinstance(data, Sequence):
        raise ReviewValidationError(("events file must contain a JSON array",))
    return data


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="replay_annotate.py",
        description="Offline E5/E7 replay annotation toolkit (no device/network access).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    template_parser = subparsers.add_parser(
        "template", help="Build a replay annotation template JSON."
    )
    template_parser.add_argument("--source-id", required=True, help="Anonymous source alias.")
    template_parser.add_argument(
        "--annotator-id", default=None, help="Optional anonymous annotator alias."
    )
    template_parser.add_argument(
        "--frame-pts",
        default=None,
        help="JSON file with external frame PTS ms (array or {frame_pts_ms: [...]}).",
    )
    template_parser.add_argument(
        "--frame-count", type=int, default=None, help="Frame count when PTS are not given."
    )
    template_parser.add_argument(
        "--events",
        default=None,
        help="Optional JSON file with external events (array or {events: [...]}).",
    )
    template_parser.add_argument(
        "--no-e5-metrics",
        action="store_true",
        help="Leave the E5 metrics template empty instead of listing all fields as null.",
    )
    template_parser.add_argument(
        "--output", default=None, help="Optional .json output path (stdout when omitted)."
    )

    validate_parser = subparsers.add_parser(
        "validate", help="Strictly validate one annotation JSON file."
    )
    validate_parser.add_argument("--input", required=True, help="Annotation JSON file.")

    compare_parser = subparsers.add_parser(
        "compare", help="Compare two independent annotations (<=2 frames / >=80%%)."
    )
    compare_parser.add_argument("--a", required=True, help="First annotation JSON file.")
    compare_parser.add_argument("--b", required=True, help="Second annotation JSON file.")
    compare_parser.add_argument(
        "--output", default=None, help="Optional .json output path for the agreement JSON."
    )
    return parser


def _cmd_template(args: argparse.Namespace) -> int:
    try:
        frame_pts = _load_frame_pts(args.frame_pts) if args.frame_pts else None
        events = _load_events(args.events) if args.events else None
        template = build_annotation_template(
            args.source_id,
            frame_pts_ms=frame_pts,
            frame_count=args.frame_count,
            annotator_id=args.annotator_id,
            events=events,
            include_e5_metrics=not args.no_e5_metrics,
        )
        if args.output:
            write_json_file(args.output, template)
            _emit(
                {
                    "command": "template",
                    "ok": True,
                    "output_written": True,
                    "source_id": template["source_id"],
                    "frame_count": template["frame_count"],
                    "stage_slots": len(template["intervals"]),
                    "aligned_events": len(template["aligned_events"]),
                    "e5_metrics_template": bool(template["metrics"]),
                }
            )
        else:
            _emit(template)
        return 0
    except ReviewValidationError as exc:
        _emit({"command": "template", "ok": False, "errors": list(exc.errors)})
        return 2


def _cmd_validate(args: argparse.Namespace) -> int:
    try:
        annotation = AnnotationStore().load(args.input)
    except ReviewValidationError as exc:
        _emit({"command": "validate", "valid": False, "errors": list(exc.errors)})
        return 2
    summary = {
        "command": "validate",
        "valid": True,
        "schema_version": annotation.schema_version,
        "source_id": annotation.source_id,
        "annotator_id": annotation.annotator_id,
        "frame_count": annotation.frame_count,
        "has_frame_pts": annotation.frame_pts_ms is not None,
        "has_timing_summary": annotation.frame_timing_summary is not None,
        "interval_count": len(annotation.intervals),
        "stage_sequence": [interval.stage.value for interval in annotation.intervals],
        "terminal_stage": annotation.terminal_stage.value,
        "success": annotation.success,
        "aligned_event_count": len(annotation.aligned_events),
    }
    _emit(summary)
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    agreement = AnnotationStore().compare_files(args.a, args.b)
    payload: dict[str, Any] = {
        "command": "compare",
        **agreement.model_dump(mode="json"),
    }
    if args.output:
        try:
            write_json_file(args.output, payload)
        except ReviewValidationError as exc:
            _emit(
                {
                    "command": "compare",
                    "eligible": False,
                    "reasons": list(agreement.reasons),
                    "errors": list(exc.errors),
                }
            )
            return 2
    _emit(payload)
    invalid_input = (
        REASON_INVALID_ANNOTATION_A in agreement.reasons
        or REASON_INVALID_ANNOTATION_B in agreement.reasons
        or bool(agreement.errors)
    )
    if invalid_input:
        return 2
    return 0 if agreement.eligible else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "template":
        return _cmd_template(args)
    if args.command == "validate":
        return _cmd_validate(args)
    if args.command == "compare":
        return _cmd_compare(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
