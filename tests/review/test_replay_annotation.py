import ast
import importlib.util
import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from qiuqiu.review import (
    ANNOTATION_CLAIM_SCOPE,
    MAX_ANNOTATION_JSON_BYTES,
    MAX_BOUNDARY_FRAME_DIFF,
    MAX_FRAME_COUNT,
    MIN_STAGE_SEQUENCE_AGREEMENT,
    REASON_BOUNDARY_EXCEEDS_LIMIT,
    REASON_FRAME_COUNT_MISMATCH,
    REASON_INVALID_ANNOTATION_A,
    REASON_INVALID_ANNOTATION_B,
    REASON_SAME_ANNOTATOR,
    REASON_SEQUENCE_BELOW_THRESHOLD,
    REASON_SOURCE_MISMATCH,
    REASON_STAGE_MISMATCH,
    REASON_TERMINAL_MISMATCH,
    REASON_TIMELINE_MISMATCH,
    SCHEMA_VERSION,
    STAGE_ORDER,
    AlignedReplayEvent,
    AnnotationAgreement,
    AnnotationStore,
    EventAlignmentStatus,
    FrameTimingSummary,
    NormalizedPoint,
    ReplayAnnotation,
    ReplayEvent,
    ReplayFrameRef,
    ReplayMetrics,
    ReviewValidationError,
    StageBoundaryDiff,
    StageInterval,
    StageLabel,
    align_events_to_frames,
    build_annotation_template,
    compare_annotations,
    load_strict_json_file,
    write_json_file,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = REPO_ROOT / "tools" / "review" / "replay_annotate.py"
REVIEW_MODULE = REPO_ROOT / "src" / "qiuqiu" / "review" / "replay_annotation.py"
REVIEW_INIT = REPO_ROOT / "src" / "qiuqiu" / "review" / "__init__.py"
_AUTO = object()


def iv(stage: str, start_frame: int, end_frame: int) -> dict[str, Any]:
    return {"stage": stage, "start_frame": start_frame, "end_frame": end_frame}


def annotation_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "source_id": "clip-001",
        "frame_count": 10,
        "frame_pts_ms": [float(index * 100) for index in range(10)],
        "frame_timing_summary": None,
        "intervals": [
            iv("PREP", 0, 2),
            iv("S1", 2, 4),
            iv("RESULT", 4, 10),
        ],
        "annotator_id": "annotator-a",
        "success": True,
        "metrics": {},
        "notes": None,
        "aligned_events": [],
    }
    data.update(overrides)
    return data


def make_annotation(**overrides: Any) -> ReplayAnnotation:
    return ReplayAnnotation.model_validate(annotation_dict(**overrides))


def make_ann(
    frame_count: int,
    intervals: list[dict[str, Any]],
    *,
    annotator: str = "annotator-a",
    source: str = "clip-001",
    frame_pts_ms: Any = _AUTO,
    frame_timing_summary: dict[str, Any] | None = None,
    success: bool | None = None,
) -> ReplayAnnotation:
    if frame_pts_ms is _AUTO:
        pts: Any = [float(index * 100) for index in range(frame_count)]
    else:
        pts = frame_pts_ms
    return ReplayAnnotation.model_validate(
        annotation_dict(
            source_id=source,
            frame_count=frame_count,
            frame_pts_ms=pts,
            frame_timing_summary=frame_timing_summary,
            intervals=intervals,
            annotator_id=annotator,
            success=success,
        )
    )


@pytest.fixture(scope="module")
def cli_module() -> Any:
    spec = importlib.util.spec_from_file_location("m5a_replay_annotate_cli", CLI_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage_label_vocabulary_and_order() -> None:
    assert [stage.value for stage in STAGE_ORDER] == [
        "PREP",
        "S1",
        "S2",
        "S3",
        "FEED",
        "MERGE",
        "RESULT",
        "ABORT",
    ]
    assert {stage.value for stage in StageLabel} == {
        "PREP",
        "S1",
        "S2",
        "S3",
        "FEED",
        "MERGE",
        "RESULT",
        "ABORT",
    }


def test_valid_annotation_fields_and_json_roundtrip(tmp_path: Path) -> None:
    annotation = make_annotation(
        success=True,
        metrics={
            "relative_angles_deg": [0.0, 45.5, -30.0, 360.0],
            "relative_distances_norm": [0.0, 0.25],
            "tap_count": 3,
            "long_press_count": 1,
            "press_duration_ms": 240.0,
            "stop_to_spit_frame_gap": 4,
            "key_input_frame_gap": 12,
            "duration_ms": 900.0,
            "remaining_cells": 1,
            "target_consumed": True,
            "landmarks_norm": [{"x": 0.25, "y": 0.75}, {"x": 0.0, "y": 1.0}],
        },
        notes="匿名的离线标注示例：检查阶段边界。",
        frame_timing_summary={
            "frame_count": 10,
            "first_pts_ms": 0.0,
            "last_pts_ms": 900.0,
        },
    )
    assert annotation.stage_sequence[:4] == (
        StageLabel.PREP,
        StageLabel.PREP,
        StageLabel.S1,
        StageLabel.S1,
    )
    assert annotation.terminal_stage is StageLabel.RESULT
    assert annotation.frame_refs is not None
    assert annotation.frame_refs[9] == ReplayFrameRef(frame_index=9, pts_ms=900.0)
    assert annotation.frame_timing_summary is not None
    assert annotation.frame_timing_summary.duration_ms == 900.0
    assert annotation.metrics.target_consumed is True

    dumped_json = annotation.model_dump_json()
    assert ReplayAnnotation.model_validate_json(dumped_json) == annotation
    dumped = annotation.model_dump(mode="json")
    assert dumped["schema_version"] == SCHEMA_VERSION
    assert dumped["intervals"][0]["stage"] == "PREP"
    assert dumped["metrics"]["tap_count"] == 3

    store = AnnotationStore()
    target = tmp_path / "annotation.json"
    store.save(annotation, target)
    loaded = store.load(target)
    assert loaded == annotation
    saved_text = target.read_text(encoding="utf-8")
    assert str(tmp_path) not in saved_text
    assert "source_id" in saved_text


def test_half_open_interval_semantics_and_stage_sequence() -> None:
    annotation = make_annotation()
    sequence = annotation.stage_sequence
    assert len(sequence) == annotation.frame_count
    assert sequence == (
        StageLabel.PREP,
        StageLabel.PREP,
        StageLabel.S1,
        StageLabel.S1,
        StageLabel.RESULT,
        StageLabel.RESULT,
        StageLabel.RESULT,
        StageLabel.RESULT,
        StageLabel.RESULT,
        StageLabel.RESULT,
    )
    # end_frame is exclusive: frame 2 belongs to S1, not PREP.
    interval = StageInterval(stage=StageLabel.S1, start_frame=2, end_frame=4)
    assert list(range(interval.start_frame, interval.end_frame)) == [2, 3]


@pytest.mark.parametrize(
    "interval",
    [
        {"stage": "PREP", "start_frame": 2, "end_frame": 2},
        {"stage": "PREP", "start_frame": 3, "end_frame": 2},
        {"stage": "PREP", "start_frame": -1, "end_frame": 2},
        {"stage": "PREP", "start_frame": "0", "end_frame": 2},
        {"stage": "PREP", "start_frame": True, "end_frame": 2},
        {"stage": "prep", "start_frame": 0, "end_frame": 2},
        {"stage": "UNKNOWN", "start_frame": 0, "end_frame": 2},
    ],
)
def test_stage_interval_rejects_invalid_values(interval: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StageInterval.model_validate(interval)


@pytest.mark.parametrize(
    ("intervals", "match"),
    [
        ([], "at least one stage interval is required"),
        ([iv("S1", 0, 2), iv("RESULT", 2, 10)], "first interval must be PREP"),
        (
            [iv("PREP", 0, 2), iv("S2", 2, 3), iv("S1", 3, 4), iv("RESULT", 4, 10)],
            "stage order must follow",
        ),
        (
            [iv("PREP", 0, 2), iv("S1", 2, 3), iv("S1", 3, 4), iv("RESULT", 4, 10)],
            "duplicate stage S1",
        ),
        (
            [iv("PREP", 0, 3), iv("S1", 2, 4), iv("RESULT", 4, 10)],
            "overlaps or is out of order",
        ),
        (
            [iv("S1", 2, 4), iv("PREP", 0, 2), iv("RESULT", 4, 10)],
            "overlaps or is out of order",
        ),
        (
            [iv("PREP", 0, 2), iv("S1", 2, 4), iv("RESULT", 4, 11)],
            "exceeds frame_count",
        ),
        (
            [iv("PREP", 0, 2), iv("RESULT", 2, 5), iv("ABORT", 5, 10)],
            "RESULT and ABORT are mutually exclusive",
        ),
        (
            [iv("PREP", 0, 2), iv("ABORT", 2, 5), iv("RESULT", 5, 10)],
            "ABORT must be the last interval",
        ),
        (
            [iv("PREP", 0, 2), iv("S1", 2, 4)],
            "exactly one of RESULT or ABORT must be present",
        ),
        (
            [iv("PREP", 0, 2), iv("ABORT", 2, 10)],
            "success=true requires a RESULT stage and no ABORT",
        ),
    ],
)
def test_annotation_rejects_illegal_stage_layouts(
    intervals: list[dict[str, Any]], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        make_annotation(intervals=intervals)
    # The same illegal ABORT+RESULT layout passes unless a RESULT/ABORT
    # requirement is intentionally triggered by success=True.
    if match == "success=true requires a RESULT stage and no ABORT":
        valid_abort = make_annotation(intervals=intervals, success=None)
        assert valid_abort.terminal_stage is StageLabel.ABORT


def test_abort_and_result_are_mutually_exclusive_and_terminals_required() -> None:
    abort_annotation = make_annotation(
        intervals=[iv("PREP", 0, 3), iv("S1", 3, 6), iv("ABORT", 6, 10)],
        success=None,
    )
    assert abort_annotation.terminal_stage is StageLabel.ABORT
    assert abort_annotation.success is None
    assert StageLabel.RESULT not in {item.stage for item in abort_annotation.intervals}

    failed_abort = make_annotation(
        intervals=[iv("PREP", 0, 3), iv("ABORT", 3, 10)],
        success=False,
    )
    assert failed_abort.success is False

    with pytest.raises(ValidationError, match="mutually exclusive"):
        make_annotation(
            intervals=[
                iv("PREP", 0, 2),
                iv("RESULT", 2, 4),
                iv("ABORT", 4, 10),
            ]
        )
    with pytest.raises(ValidationError, match="exactly one of RESULT or ABORT"):
        make_annotation(intervals=[iv("PREP", 0, 5), iv("S1", 5, 10)])


@pytest.mark.parametrize("success_value", [True, False, None])
def test_success_tristate_with_result(success_value: bool | None) -> None:
    annotation = make_annotation(success=success_value)
    assert annotation.success is success_value
    if success_value is None:
        assert annotation.model_dump(mode="json")["success"] is None


@pytest.mark.parametrize("bad_value", ["true", 1, 0, "yes", [], {}])
def test_success_rejects_non_boolean_values(bad_value: Any) -> None:
    with pytest.raises(ValidationError):
        make_annotation(success=bad_value)


def test_metrics_default_to_unknown_and_are_never_inferred() -> None:
    metrics = ReplayMetrics()
    dumped = metrics.model_dump(mode="json")
    assert set(dumped) == {
        "relative_angles_deg",
        "relative_distances_norm",
        "tap_count",
        "long_press_count",
        "press_duration_ms",
        "stop_to_spit_frame_gap",
        "key_input_frame_gap",
        "duration_ms",
        "remaining_cells",
        "target_consumed",
        "landmarks_norm",
    }
    assert all(value is None for value in dumped.values())
    annotation = make_annotation(metrics={})
    assert annotation.metrics == metrics
    assert annotation.metrics.duration_ms is None
    assert annotation.metrics.target_consumed is None


@pytest.mark.parametrize(
    "metrics",
    [
        {"tap_count": -1},
        {"tap_count": True},
        {"long_press_count": -1},
        {"press_duration_ms": -0.1},
        {"stop_to_spit_frame_gap": -1},
        {"key_input_frame_gap": -2},
        {"duration_ms": -0.5},
        {"remaining_cells": -1},
        {"relative_angles_deg": [361.0]},
        {"relative_angles_deg": [-361.0]},
        {"relative_distances_norm": [-0.1]},
        {"landmarks_norm": [{"x": 1.01, "y": 0.5}]},
        {"landmarks_norm": [{"x": 0.5, "y": -0.01}]},
        {"target_consumed": "yes"},
        {"unknown_metric": 1},
    ],
)
def test_metrics_reject_invalid_or_extra_values(metrics: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_annotation(metrics=metrics)


def test_normalized_point_replay_frame_ref_and_event_validation() -> None:
    ref = ReplayFrameRef(frame_index=2, pts_ms=66.6)
    assert ReplayFrameRef.model_validate_json(ref.model_dump_json()) == ref
    with pytest.raises(ValidationError):
        ReplayFrameRef.model_validate({"frame_index": -1, "pts_ms": 0.0})
    with pytest.raises(ValidationError):
        ReplayFrameRef.model_validate({"frame_index": 0, "pts_ms": -0.1})
    with pytest.raises(ValidationError):
        ReplayFrameRef.model_validate({"frame_index": 0, "pts_ms": 0.0, "extra": 1})

    point = NormalizedPoint(x=0.0, y=1.0)
    assert NormalizedPoint.model_validate_json(point.model_dump_json()) == point
    with pytest.raises(ValidationError):
        NormalizedPoint.model_validate({"x": 1.01, "y": 0.0})
    with pytest.raises(ValidationError):
        NormalizedPoint.model_validate({"x": 0.0, "y": 0.0, "nickname": "x"})

    event = ReplayEvent.model_validate(
        {
            "timestamp_ms": 10,
            "kind": "touch_down",
            "x": 0.25,
            "y": 0.5,
            "pointer": 1,
            "label": "第一次点击",
        }
    )
    assert event.timestamp_ms == 10.0
    assert ReplayEvent.model_validate_json(event.model_dump_json()) == event
    minimal = ReplayEvent.model_validate({"timestamp_ms": 10.0, "kind": "stop"})
    assert minimal.x is None and minimal.y is None and minimal.pointer is None
    with pytest.raises(ValidationError):
        ReplayEvent.model_validate(
            {"timestamp_ms": 10.0, "kind": "touch_down", "x": 0.5}
        )
    with pytest.raises(ValidationError):
        ReplayEvent.model_validate(
            {"timestamp_ms": 10.0, "kind": "touch_down", "uid": "123456789"}
        )
    with pytest.raises(ValidationError):
        ReplayEvent.model_validate(
            {"timestamp_ms": 10.0, "kind": "touch_down", "label": "C:\\Users\\alice\\a.png"}
        )


def test_extra_and_sensitive_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        StageInterval.model_validate(
            {"stage": "PREP", "start_frame": 0, "end_frame": 1, "uid": "123"}
        )
    with pytest.raises(ValidationError):
        FrameTimingSummary.model_validate(
            {
                "frame_count": 2,
                "first_pts_ms": 0.0,
                "last_pts_ms": 1.0,
                "local_path": "C:\\Users\\alice\\a.mp4",
            }
        )
    with pytest.raises(ValidationError):
        ReplayMetrics.model_validate({"tap_count": 1, "player_name": "alice"})

    for extra_key in (
        "uid",
        "nickname",
        "local_path",
        "path",
        "device_serial",
        "player_name",
        "openid",
        "anything_else",
    ):
        data = annotation_dict()
        data[extra_key] = "19900101001"
        with pytest.raises(ValidationError):
            ReplayAnnotation.model_validate(data)


@pytest.mark.parametrize(
    "bad_alias",
    [
        "123456789",
        "C:\\Users\\alice",
        "/home/alice/clip",
        "小明",
        "annotator a",
        "annotator.a",
        "Annotator-A",
        "uid-123",
        "nickname_ann",
        "a",
        "x" * 65,
    ],
)
@pytest.mark.parametrize("field_name", ["source_id", "annotator_id"])
def test_aliases_reject_paths_identity_markers_and_non_anonymous_ids(
    bad_alias: str, field_name: str
) -> None:
    data = annotation_dict()
    data[field_name] = bad_alias
    with pytest.raises(ValidationError):
        ReplayAnnotation.model_validate(data)


@pytest.mark.parametrize(
    "sensitive_note",
    [
        "C:\\Users\\alice\\capture.png",
        "D:/clips/run.mp4",
        "/home/alice/clip.mp4",
        "/tmp/secret.txt",
        "~/secret",
        "\\\\server\\share",
        "file:///tmp/x",
        "../secret",
        "screenshots/a.png",
        "uid=12345678",
        "用户 uid: 12345678",
        "昵称：小明",
        "账号=abc123",
        "设备序列号: S123456",
        "contact @alice",
        "123456789012",
    ],
)
def test_notes_reject_local_paths_and_personal_identifiers(
    sensitive_note: str,
) -> None:
    with pytest.raises(ValidationError):
        make_annotation(notes=sensitive_note)


def test_notes_and_labels_allow_anonymous_replay_text() -> None:
    annotation = make_annotation(
        notes="第一次尝试；边界不确定处留 None。\n阶段 S1/S2 之间有明显延迟。"
    )
    assert annotation.notes is not None
    event = ReplayEvent.model_validate(
        {"timestamp_ms": 10.0, "kind": "touch_down", "label": "第一次分身"}
    )
    assert event.label == "第一次分身"


def test_store_errors_are_sanitized_and_do_not_echo_values() -> None:
    store = AnnotationStore()
    secrets = [
        "C:\\Users\\alice\\private\\clip.mp4",
        "998877665",
        "昵称：小明",
        "/home/alice/.ssh/id_rsa",
    ]
    for secret in secrets:
        with pytest.raises(ReviewValidationError) as excinfo:
            store.validate_data(annotation_dict(notes=secret))
        assert secret not in str(excinfo.value)
        assert all(secret not in item for item in excinfo.value.errors)

    sensitive_key = "C:\\Users\\alice\\uid.txt"
    bad = annotation_dict()
    bad[sensitive_key] = "UID 123456789"
    with pytest.raises(ReviewValidationError) as excinfo:
        store.validate_data(bad)
    assert "alice" not in str(excinfo.value)
    assert "123456789" not in str(excinfo.value)
    assert any("extra_forbidden" in item for item in excinfo.value.errors)

    secret_alias = "C:\\Users\\alice\\nickname"
    with pytest.raises(ReviewValidationError) as excinfo:
        store.validate_data(annotation_dict(source_id=secret_alias))
    assert "alice" not in str(excinfo.value)


def test_strict_json_rejects_duplicates_non_finite_and_bad_roots(
    tmp_path: Path,
) -> None:
    store = AnnotationStore()
    base_text = json.dumps(annotation_dict())
    duplicate = base_text.replace(
        '"source_id": "clip-001"',
        '"source_id": "clip-001", "source_id": "clip-002"',
        1,
    )
    assert duplicate != base_text
    duplicate_path = tmp_path / "duplicate.json"
    duplicate_path.write_text(duplicate, encoding="utf-8")
    with pytest.raises(ReviewValidationError) as excinfo:
        store.load(duplicate_path)
    assert "invalid_json" in excinfo.value.errors

    for token in ("NaN", "Infinity", "-Infinity"):
        non_finite = base_text.replace("100.0", token, 1)
        path = tmp_path / f"nonfinite_{token}.json"
        path.write_text(non_finite, encoding="utf-8")
        with pytest.raises(ReviewValidationError) as excinfo:
            store.load(path)
        assert "invalid_json" in excinfo.value.errors

    broken = tmp_path / "broken.json"
    broken.write_text("{broken", encoding="utf-8")
    with pytest.raises(ReviewValidationError) as excinfo:
        store.load(broken)
    assert "invalid_json" in excinfo.value.errors

    list_root = tmp_path / "list.json"
    list_root.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ReviewValidationError) as excinfo:
        store.load(list_root)
    assert "annotation JSON root must be an object" in excinfo.value.errors

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ReviewValidationError) as excinfo:
        store.load(bad_utf8)
    assert "invalid_utf8" in excinfo.value.errors

    missing = tmp_path / "missing.json"
    with pytest.raises(ReviewValidationError) as excinfo:
        store.load(missing)
    assert "file_unreadable_or_missing" in excinfo.value.errors

    valid = tmp_path / "valid.json"
    store.save(make_annotation(), valid)
    loaded = load_strict_json_file(valid)
    assert isinstance(loaded, dict)
    assert loaded["source_id"] == "clip-001"
    with pytest.raises(ReviewValidationError) as excinfo:
        AnnotationStore(max_bytes=10).load(valid)
    assert "file_too_large" in excinfo.value.errors
    with pytest.raises(ReviewValidationError):
        AnnotationStore(max_bytes=0)


def test_store_save_load_guards_and_roundtrip(tmp_path: Path) -> None:
    store = AnnotationStore()
    annotation = make_annotation(notes="离线回放标注")
    target = tmp_path / "nested" / "annotation.json"
    store.save(annotation, target)
    assert store.load(target) == annotation

    with pytest.raises(ReviewValidationError) as excinfo:
        store.save(annotation, tmp_path / "annotation.txt")
    assert "output path must use the .json suffix" in excinfo.value.errors
    with pytest.raises(ReviewValidationError):
        store.save({"not": "annotation"}, tmp_path / "bad.json")  # type: ignore[arg-type]
    with pytest.raises(ReviewValidationError) as excinfo:
        write_json_file(tmp_path / "x.json", {"bad": object()})
    assert "payload_not_json_serializable" in excinfo.value.errors
    with pytest.raises(ReviewValidationError) as excinfo:
        AnnotationStore(max_bytes=128).save(annotation, tmp_path / "small.json")
    assert "output_too_large" in excinfo.value.errors
    with pytest.raises(ReviewValidationError):
        store.validate_data([1, 2, 3])


@pytest.mark.parametrize(
    "bad_pts",
    [
        [0.0, 0.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 900.0],
        [0.0, 200.0, 100.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 900.0],
        [-1.0, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 900.0],
        [0.0, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0],
        [0.0, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, float("nan")],
        [0.0, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, float("inf")],
        ["0", "100", "200", "300", "400", "500", "600", "700", "800", "900"],
        [True, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 900.0],
    ],
)
def test_annotation_frame_pts_must_be_strictly_increasing_and_finite(
    bad_pts: list[Any],
) -> None:
    with pytest.raises(ValidationError):
        make_annotation(frame_pts_ms=bad_pts)


def test_frame_timing_summary_consistency_and_bounds() -> None:
    single = FrameTimingSummary(frame_count=1, first_pts_ms=5.0, last_pts_ms=5.0)
    assert single.duration_ms == 0.0
    for bad in (
        {"frame_count": 1, "first_pts_ms": 5.0, "last_pts_ms": 6.0},
        {"frame_count": 10, "first_pts_ms": 5.0, "last_pts_ms": 5.0},
        {"frame_count": 10, "first_pts_ms": 5.0, "last_pts_ms": 4.0},
        {"frame_count": 10, "first_pts_ms": -1.0, "last_pts_ms": 5.0},
        {"frame_count": 0, "first_pts_ms": 0.0, "last_pts_ms": 0.0},
    ):
        with pytest.raises(ValidationError):
            FrameTimingSummary.model_validate(bad)

    with pytest.raises(ValidationError, match="must match frame_pts_ms endpoints"):
        make_annotation(
            frame_timing_summary={
                "frame_count": 10,
                "first_pts_ms": 0.0,
                "last_pts_ms": 901.0,
            }
        )
    with pytest.raises(ValidationError, match="frame_timing_summary.frame_count"):
        make_annotation(
            frame_timing_summary={
                "frame_count": 9,
                "first_pts_ms": 0.0,
                "last_pts_ms": 900.0,
            }
        )
    matching = make_annotation(
        frame_timing_summary={
            "frame_count": 10,
            "first_pts_ms": 0.0,
            "last_pts_ms": 900.0,
        }
    )
    assert matching.frame_timing_summary is not None
    assert matching.frame_timing_summary.duration_ms == 900.0
    summary_only = make_annotation(
        frame_pts_ms=None,
        frame_timing_summary={
            "frame_count": 10,
            "first_pts_ms": 0.0,
            "last_pts_ms": 900.0,
        },
    )
    assert summary_only.frame_pts_ms is None
    assert summary_only.frame_refs is None
    count_only = make_annotation(frame_pts_ms=None, frame_timing_summary=None)
    assert count_only.frame_pts_ms is None
    assert count_only.frame_timing_summary is None
    with pytest.raises(ReviewValidationError, match="frame_pts_ms is required"):
        count_only.align_events([])


def test_align_events_to_frames_exact_boundaries_and_future_events() -> None:
    pts = [100.0, 133.3, 250.5, 251.0, 400.0]
    events = [
        {"timestamp_ms": 0.0, "kind": "observation"},
        {"timestamp_ms": 99.999, "kind": "observation"},
        {
            "timestamp_ms": 100.0,
            "kind": "touch_down",
            "x": 0.5,
            "y": 0.25,
            "pointer": 0,
            "label": "开始",
        },
        {"timestamp_ms": 133.3, "kind": "input"},
        {"timestamp_ms": 133.31, "kind": "input"},
        {
            "timestamp_ms": 200.0,
            "kind": "touch_move",
            "x": 0.6,
            "y": 0.4,
            "pointer": 1,
        },
        {"timestamp_ms": 250.5, "kind": "touch_up"},
        {"timestamp_ms": 251.0, "kind": "touch_down"},
        {"timestamp_ms": 399.999, "kind": "observation"},
        {"timestamp_ms": 400.0, "kind": "observation"},
        {"timestamp_ms": 400.001, "kind": "observation"},
        {"timestamp_ms": 99999.0, "kind": "stop"},
    ]
    aligned = align_events_to_frames(pts, events)
    assert [record.event_index for record in aligned] == list(range(len(events)))

    for record in aligned[:2]:
        assert record.status is EventAlignmentStatus.BEFORE_FIRST_FRAME
        assert record.frame_index is None
        assert record.frame_pts_ms is None
        assert record.offset_ms is None
        assert record.is_future is False

    first = aligned[2]
    assert first.status is EventAlignmentStatus.ALIGNED
    assert first.frame_index == 0
    assert first.frame_pts_ms == 100.0
    assert first.offset_ms == 0.0
    assert first.is_future is False
    assert first.event.pointer == 0
    assert first.event.x == 0.5
    assert first.event.y == 0.25
    assert first.event.label == "开始"

    assert aligned[3].status is EventAlignmentStatus.ALIGNED
    assert aligned[3].frame_index == 1
    assert aligned[3].offset_ms == 0.0

    just_after = aligned[4]
    assert just_after.frame_index == 1
    assert just_after.frame_pts_ms == 133.3
    assert just_after.offset_ms == pytest.approx(0.01, abs=1e-9)

    between = aligned[5]
    assert between.frame_index == 1
    assert between.frame_pts_ms == 133.3
    assert between.offset_ms == pytest.approx(66.7)
    assert between.event.x == 0.6
    assert between.event.y == 0.4
    assert between.event.pointer == 1

    assert aligned[6].frame_index == 2
    assert aligned[6].offset_ms == 0.0
    assert aligned[7].frame_index == 3
    assert aligned[7].offset_ms == 0.0

    near_last = aligned[8]
    assert near_last.frame_index == 3
    assert near_last.offset_ms == pytest.approx(148.999)

    at_last = aligned[9]
    assert at_last.status is EventAlignmentStatus.ALIGNED
    assert at_last.frame_index == 4
    assert at_last.frame_pts_ms == 400.0
    assert at_last.offset_ms == 0.0
    assert at_last.is_future is False

    for record in aligned[10:]:
        assert record.status is EventAlignmentStatus.AFTER_LAST_FRAME
        assert record.frame_index is None
        assert record.frame_pts_ms is None
        assert record.offset_ms is None
        assert record.is_future is True


def test_align_events_preserves_input_order_and_needs_no_fixed_fps() -> None:
    pts = [0.0, 30.0, 95.0]
    events = [
        {"timestamp_ms": 90.0, "kind": "input"},
        {"timestamp_ms": 10.0, "kind": "input"},
        {"timestamp_ms": 94.999, "kind": "input"},
        {"timestamp_ms": 95.0, "kind": "input"},
    ]
    aligned = align_events_to_frames(pts, events)
    assert [record.event_index for record in aligned] == [0, 1, 2, 3]
    assert [record.frame_index for record in aligned] == [1, 0, 1, 2]
    assert aligned[0].offset_ms == pytest.approx(60.0)
    assert aligned[1].offset_ms == pytest.approx(10.0)
    assert aligned[2].offset_ms == pytest.approx(64.999)
    assert aligned[3].offset_ms == 0.0
    assert align_events_to_frames(pts, []) == ()


@pytest.mark.parametrize(
    "bad_pts",
    [
        [],
        [100.0, 100.0],
        [100.0, 99.999],
        [0.0, float("nan")],
        [0.0, float("inf")],
        [-1.0, 0.0],
        ["0", "1"],
        [False, 1.0],
        "0,1",
        5,
    ],
)
def test_align_events_rejects_bad_frame_pts(bad_pts: Any) -> None:
    with pytest.raises(ReviewValidationError):
        align_events_to_frames(bad_pts, [])


@pytest.mark.parametrize(
    "bad_event",
    [
        {"kind": "touch_down"},
        {"timestamp_ms": 10.0},
        {"timestamp_ms": -1.0, "kind": "touch_down"},
        {"timestamp_ms": "10", "kind": "touch_down"},
        {"timestamp_ms": True, "kind": "touch_down"},
        {"timestamp_ms": 10.0, "kind": "Touch Down"},
        {"timestamp_ms": 10.0, "kind": "touch_down", "x": 0.5},
        {"timestamp_ms": 10.0, "kind": "touch_down", "x": 1.2, "y": 0.1},
        {"timestamp_ms": 10.0, "kind": "touch_down", "pointer": -1},
        {"timestamp_ms": 10.0, "kind": "touch_down", "uid": "123456789"},
        {
            "timestamp_ms": 10.0,
            "kind": "touch_down",
            "label": "C:\\Users\\alice\\secret.png",
        },
    ],
)
def test_align_events_rejects_invalid_events(bad_event: dict[str, Any]) -> None:
    with pytest.raises(ReviewValidationError) as excinfo:
        align_events_to_frames([0.0, 100.0], [bad_event])
    assert all("events[0]" in item for item in excinfo.value.errors)
    assert "alice" not in str(excinfo.value)
    assert "123456789" not in str(excinfo.value)


def test_replay_event_and_aligned_event_roundtrip_and_tamper_rejection() -> None:
    event = ReplayEvent.model_validate(
        {"timestamp_ms": 150.0, "kind": "touch_down", "x": 0.5, "y": 0.5, "pointer": 2}
    )
    assert ReplayEvent.model_validate_json(event.model_dump_json()) == event
    aligned = AlignedReplayEvent(
        event_index=0,
        event=event,
        frame_index=1,
        frame_pts_ms=100.0,
        offset_ms=50.0,
        status=EventAlignmentStatus.ALIGNED,
        is_future=False,
    )
    assert AlignedReplayEvent.model_validate_json(aligned.model_dump_json()) == aligned

    with pytest.raises(ValidationError):
        AlignedReplayEvent(
            event_index=0,
            event=event,
            frame_index=1,
            frame_pts_ms=100.0,
            offset_ms=-1.0,
            status=EventAlignmentStatus.ALIGNED,
            is_future=False,
        )
    with pytest.raises(ValidationError):
        AlignedReplayEvent(
            event_index=0,
            event=event,
            frame_index=0,
            frame_pts_ms=100.0,
            offset_ms=0.0,
            status=EventAlignmentStatus.BEFORE_FIRST_FRAME,
            is_future=False,
        )
    with pytest.raises(ValidationError):
        AlignedReplayEvent(
            event_index=0,
            event=event,
            frame_index=None,
            frame_pts_ms=None,
            offset_ms=None,
            status=EventAlignmentStatus.AFTER_LAST_FRAME,
            is_future=False,
        )


def test_annotation_aligned_events_are_validated_against_frame_pts() -> None:
    pts = [0.0, 100.0, 200.0, 300.0]
    events = [
        {"timestamp_ms": 0.0, "kind": "touch_down"},
        {"timestamp_ms": 150.0, "kind": "input"},
    ]
    aligned = align_events_to_frames(pts, events)
    data = annotation_dict(
        frame_count=4,
        frame_pts_ms=pts,
        intervals=[iv("PREP", 0, 2), iv("RESULT", 2, 4)],
        aligned_events=[record.model_dump(mode="json") for record in aligned],
    )
    annotation = ReplayAnnotation.model_validate(data)
    assert annotation.aligned_events == aligned
    assert annotation.align_events(events) == aligned
    assert ReplayAnnotation.model_validate_json(annotation.model_dump_json()) == annotation

    tampered = json.loads(json.dumps(data))
    tampered["aligned_events"][1]["frame_index"] = 0
    with pytest.raises(ValidationError, match="aligned_events do not match frame_pts_ms"):
        ReplayAnnotation.model_validate(tampered)

    tampered_offset = json.loads(json.dumps(data))
    tampered_offset["aligned_events"][1]["offset_ms"] = 999.0
    with pytest.raises(ValidationError, match="aligned_events do not match frame_pts_ms"):
        ReplayAnnotation.model_validate(tampered_offset)

    bad_index = json.loads(json.dumps(data))
    bad_index["aligned_events"] = [data["aligned_events"][1]]
    with pytest.raises(ValidationError, match="event_index values must be consecutive"):
        ReplayAnnotation.model_validate(bad_index)

    no_pts = annotation_dict(
        frame_count=4,
        frame_pts_ms=None,
        intervals=[iv("PREP", 0, 2), iv("RESULT", 2, 4)],
        aligned_events=[record.model_dump(mode="json") for record in aligned],
    )
    with pytest.raises(ValidationError, match="aligned_events require frame_pts_ms"):
        ReplayAnnotation.model_validate(no_pts)


def test_template_from_pts_events_no_images_and_fill_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    pts = [0.0, 40.5, 120.0, 121.0]
    events = [
        {
            "timestamp_ms": 10.0,
            "kind": "touch_down",
            "x": 0.5,
            "y": 0.5,
            "pointer": 0,
        },
        {"timestamp_ms": 500.0, "kind": "stop"},
    ]
    template = build_annotation_template(
        "clip-001",
        frame_pts_ms=pts,
        annotator_id="annotator-a",
        events=events,
    )
    assert template["schema_version"] == SCHEMA_VERSION
    assert template["source_id"] == "clip-001"
    assert template["frame_count"] == 4
    assert template["frame_pts_ms"] == pts
    assert template["frame_timing_summary"] == {
        "frame_count": 4,
        "first_pts_ms": 0.0,
        "last_pts_ms": 121.0,
    }
    assert template["annotator_id"] == "annotator-a"
    assert template["success"] is None
    assert template["notes"] is None
    assert [slot["stage"] for slot in template["intervals"]] == [
        stage.value for stage in STAGE_ORDER
    ]
    assert all(
        slot["start_frame"] is None and slot["end_frame"] is None
        for slot in template["intervals"]
    )
    assert set(template["metrics"]) == set(ReplayMetrics().model_dump(mode="json"))
    assert all(value is None for value in template["metrics"].values())
    assert len(template["aligned_events"]) == 2
    assert template["aligned_events"][0]["status"] == "aligned"
    assert template["aligned_events"][1]["status"] == "after_last_frame"
    assert template["aligned_events"][1]["is_future"] is True
    assert list(tmp_path.iterdir()) == []

    with pytest.raises(ReviewValidationError):
        AnnotationStore().validate_data(template)

    filled = json.loads(json.dumps(template))
    filled["intervals"] = [iv("PREP", 0, 2), iv("S1", 2, 3), iv("RESULT", 3, 4)]
    annotation = AnnotationStore().validate_data(filled)
    assert annotation.aligned_events == align_events_to_frames(pts, events)
    assert annotation.frame_timing_summary is not None
    assert annotation.success is None


def test_template_from_frame_count_only_and_without_e5_metrics() -> None:
    template = build_annotation_template(
        "clip-002",
        frame_count=300,
        include_e5_metrics=False,
    )
    assert template["frame_count"] == 300
    assert template["frame_pts_ms"] is None
    assert template["frame_timing_summary"] is None
    assert template["annotator_id"] is None
    assert template["metrics"] == {}
    assert template["aligned_events"] == []
    assert len(template["intervals"]) == 8

    filled = json.loads(json.dumps(template))
    filled["annotator_id"] = "annotator-b"
    filled["intervals"] = [iv("PREP", 0, 10), iv("RESULT", 10, 300)]
    annotation = AnnotationStore().validate_data(filled)
    assert annotation.frame_pts_ms is None
    assert annotation.metrics == ReplayMetrics()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source_id": "C:\\Users\\alice"},
        {"source_id": "clip-001", "frame_count": 0},
        {"source_id": "clip-001", "frame_count": True},
        {"source_id": "clip-001", "frame_count": 4, "frame_pts_ms": [0.0, 1.0, 2.0]},
        {"source_id": "clip-001", "annotator_id": "uid-1"},
        {"source_id": "clip-001", "frame_pts_ms": [0.0, 0.0]},
        {
            "source_id": "clip-001",
            "frame_count": 3,
            "events": [{"timestamp_ms": 0.0, "kind": "touch_down"}],
        },
        {"source_id": "clip-001"},
        {
            "source_id": "clip-001",
            "frame_pts_ms": [0.0, 1.0],
            "include_e5_metrics": "yes",
        },
    ],
)
def test_template_rejects_invalid_inputs(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ReviewValidationError) as excinfo:
        build_annotation_template(**kwargs)
    assert "alice" not in str(excinfo.value)


def test_compare_identical_annotations_eligible_with_independent_annotators() -> None:
    intervals = [iv("PREP", 0, 2), iv("S1", 2, 4), iv("RESULT", 4, 10)]
    a = make_ann(10, intervals, annotator="annotator-a")
    b = make_ann(10, intervals, annotator="annotator-b")
    agreement = compare_annotations(a, b)
    assert isinstance(agreement, AnnotationAgreement)
    assert agreement.claim_scope == ANNOTATION_CLAIM_SCOPE
    assert agreement.claim_scope == "annotation_consistency_only"
    assert agreement.eligible is True
    assert agreement.reasons == ()
    assert agreement.errors == ()
    assert agreement.agreement_rate == 1.0
    assert agreement.matching_frames == 10
    assert agreement.frames_compared == 10
    assert agreement.boundary_max_diff == 0
    assert agreement.boundary_passed is True
    assert agreement.sequence_agreement_passed is True
    assert agreement.source_consistent is True
    assert agreement.annotators_distinct is True
    assert agreement.frame_count_consistent is True
    assert agreement.timeline_consistent is True
    assert agreement.timeline_basis == "frame_pts"
    assert agreement.shared_stages == (
        StageLabel.PREP,
        StageLabel.S1,
        StageLabel.RESULT,
    )
    assert agreement.only_in_a == ()
    assert agreement.only_in_b == ()
    assert agreement.mutually_exclusive_stages == ()
    assert agreement.terminal_mismatch is False
    assert agreement.terminal_stage_a is StageLabel.RESULT
    assert agreement.terminal_stage_b is StageLabel.RESULT
    assert agreement.min_sequence_agreement == MIN_STAGE_SEQUENCE_AGREEMENT
    assert agreement.max_boundary_frame_diff_allowed == MAX_BOUNDARY_FRAME_DIFF
    dumped = agreement.model_dump(mode="json")
    assert dumped["claim_scope"] == "annotation_consistency_only"
    assert "e5_passed" not in dumped
    assert json.loads(agreement.model_dump_json()) == dumped


def test_compare_agreement_exact_080_passes_and_below_fails() -> None:
    exact = compare_annotations(
        make_ann(5, [iv("PREP", 0, 2), iv("RESULT", 2, 5)]),
        make_ann(
            5,
            [iv("PREP", 0, 3), iv("RESULT", 3, 5)],
            annotator="annotator-b",
        ),
    )
    assert exact.matching_frames == 4
    assert exact.frames_compared == 5
    assert exact.agreement_rate == 0.8
    assert exact.sequence_agreement_passed is True
    assert exact.boundary_max_diff == 1
    assert exact.boundary_passed is True
    assert exact.eligible is True
    assert exact.reasons == ()

    below = compare_annotations(
        make_ann(6, [iv("PREP", 0, 3), iv("RESULT", 3, 6)]),
        make_ann(
            6,
            [iv("PREP", 0, 5), iv("RESULT", 5, 6)],
            annotator="annotator-b",
        ),
    )
    assert below.matching_frames == 4
    assert below.frames_compared == 6
    assert below.agreement_rate == round(4 / 6, 6)
    assert below.sequence_agreement_passed is False
    assert below.boundary_max_diff == 2
    assert below.boundary_passed is True
    assert below.reasons == (REASON_SEQUENCE_BELOW_THRESHOLD,)
    assert below.eligible is False


def test_compare_boundary_difference_2_passes_and_3_fails() -> None:
    a = make_ann(
        100,
        [iv("PREP", 0, 10), iv("S1", 10, 90), iv("RESULT", 90, 100)],
    )
    diff_two = make_ann(
        100,
        [iv("PREP", 0, 10), iv("S1", 10, 92), iv("RESULT", 92, 100)],
        annotator="annotator-b",
    )
    agreement_two = compare_annotations(a, diff_two)
    assert agreement_two.matching_frames == 98
    assert agreement_two.agreement_rate == 0.98
    assert agreement_two.boundary_max_diff == 2
    assert agreement_two.boundary_passed is True
    assert agreement_two.eligible is True
    assert agreement_two.reasons == ()

    diff_three = make_ann(
        100,
        [iv("PREP", 0, 10), iv("S1", 10, 93), iv("RESULT", 93, 100)],
        annotator="annotator-b",
    )
    agreement_three = compare_annotations(a, diff_three)
    assert agreement_three.matching_frames == 97
    assert agreement_three.agreement_rate == 0.97
    assert agreement_three.sequence_agreement_passed is True
    assert agreement_three.boundary_max_diff == 3
    assert agreement_three.boundary_passed is False
    assert agreement_three.reasons == (REASON_BOUNDARY_EXCEEDS_LIMIT,)
    assert agreement_three.eligible is False
    diffs = {item.stage: item for item in agreement_three.boundary_diffs}
    assert diffs[StageLabel.PREP].max_diff == 0
    assert diffs[StageLabel.S1].start_diff == 0
    assert diffs[StageLabel.S1].end_diff == 3
    assert diffs[StageLabel.RESULT].start_diff == 3
    assert diffs[StageLabel.RESULT].end_diff == 0
    assert all(isinstance(item, StageBoundaryDiff) for item in agreement_three.boundary_diffs)


def test_compare_missing_or_extra_stage_is_ineligible_even_with_high_agreement() -> None:
    with_feed = make_ann(
        100,
        [iv("PREP", 0, 10), iv("FEED", 10, 12), iv("RESULT", 12, 100)],
    )
    without_feed = make_ann(
        100,
        [iv("PREP", 0, 10), iv("RESULT", 10, 100)],
        annotator="annotator-b",
    )
    agreement = compare_annotations(with_feed, without_feed)
    assert agreement.only_in_a == (StageLabel.FEED,)
    assert agreement.only_in_b == ()
    assert agreement.shared_stages == (StageLabel.PREP, StageLabel.RESULT)
    assert agreement.matching_frames == 98
    assert agreement.agreement_rate == 0.98
    assert agreement.boundary_max_diff == 2
    assert agreement.boundary_passed is True
    assert agreement.sequence_agreement_passed is True
    assert agreement.reasons == (REASON_STAGE_MISMATCH,)
    assert agreement.eligible is False

    reversed_agreement = compare_annotations(without_feed, with_feed)
    assert reversed_agreement.only_in_a == ()
    assert reversed_agreement.only_in_b == (StageLabel.FEED,)
    assert reversed_agreement.reasons == (REASON_STAGE_MISMATCH,)
    assert reversed_agreement.eligible is False


def test_compare_result_vs_abort_is_mutually_exclusive_and_ineligible() -> None:
    a = make_ann(100, [iv("PREP", 0, 99), iv("RESULT", 99, 100)])
    b = make_ann(
        100,
        [iv("PREP", 0, 99), iv("ABORT", 99, 100)],
        annotator="annotator-b",
    )
    agreement = compare_annotations(a, b)
    assert agreement.terminal_stage_a is StageLabel.RESULT
    assert agreement.terminal_stage_b is StageLabel.ABORT
    assert agreement.terminal_mismatch is True
    assert agreement.mutually_exclusive_stages == (
        StageLabel.RESULT,
        StageLabel.ABORT,
    )
    assert agreement.only_in_a == (StageLabel.RESULT,)
    assert agreement.only_in_b == (StageLabel.ABORT,)
    assert agreement.matching_frames == 99
    assert agreement.agreement_rate == 0.99
    assert agreement.boundary_passed is True
    assert agreement.sequence_agreement_passed is True
    assert set(agreement.reasons) == {
        REASON_STAGE_MISMATCH,
        REASON_TERMINAL_MISMATCH,
    }
    assert agreement.eligible is False


def test_compare_frame_count_mismatch_fails_closed() -> None:
    a = make_ann(10, [iv("PREP", 0, 2), iv("RESULT", 2, 10)])
    b = make_ann(
        11,
        [iv("PREP", 0, 2), iv("RESULT", 2, 11)],
        annotator="annotator-b",
    )
    agreement = compare_annotations(a, b)
    assert agreement.frame_count_consistent is False
    assert agreement.frame_count_a == 10
    assert agreement.frame_count_b == 11
    assert agreement.frames_compared == 0
    assert agreement.matching_frames == 0
    assert agreement.agreement_rate is None
    assert agreement.sequence_agreement_passed is False
    assert agreement.boundary_passed is False
    assert agreement.boundary_max_diff is None
    assert REASON_FRAME_COUNT_MISMATCH in agreement.reasons
    assert agreement.eligible is False


def test_compare_timeline_mismatches_and_fallback_bases() -> None:
    intervals = [iv("PREP", 0, 5), iv("RESULT", 5, 10)]
    with_pts = make_ann(10, intervals)
    shifted_pts = make_ann(
        10,
        intervals,
        annotator="annotator-b",
        frame_pts_ms=[float(index * 100 + 1) for index in range(10)],
    )
    mismatch = compare_annotations(with_pts, shifted_pts)
    assert mismatch.timeline_consistent is False
    assert mismatch.timeline_basis == "frame_pts"
    assert REASON_TIMELINE_MISMATCH in mismatch.reasons
    assert mismatch.eligible is False
    assert mismatch.agreement_rate == 1.0

    missing_pts = make_ann(
        10,
        intervals,
        annotator="annotator-b",
        frame_pts_ms=None,
        frame_timing_summary=None,
    )
    absent = compare_annotations(with_pts, missing_pts)
    assert absent.timeline_consistent is False
    assert absent.timeline_basis == "unavailable"
    assert REASON_TIMELINE_MISMATCH in absent.reasons
    assert absent.eligible is False

    summary_a = make_ann(
        10,
        intervals,
        frame_pts_ms=None,
        frame_timing_summary={
            "frame_count": 10,
            "first_pts_ms": 0.0,
            "last_pts_ms": 900.0,
        },
    )
    summary_b = make_ann(
        10,
        intervals,
        annotator="annotator-b",
        frame_pts_ms=None,
        frame_timing_summary={
            "frame_count": 10,
            "first_pts_ms": 0.0,
            "last_pts_ms": 901.0,
        },
    )
    summary_mismatch = compare_annotations(summary_a, summary_b)
    assert summary_mismatch.timeline_consistent is False
    assert summary_mismatch.timeline_basis == "timing_summary"
    assert REASON_TIMELINE_MISMATCH in summary_mismatch.reasons
    assert summary_mismatch.eligible is False

    summary_b_same = make_ann(
        10,
        intervals,
        annotator="annotator-b",
        frame_pts_ms=None,
        frame_timing_summary={
            "frame_count": 10,
            "first_pts_ms": 0.0,
            "last_pts_ms": 900.0,
        },
    )
    summary_match = compare_annotations(summary_a, summary_b_same)
    assert summary_match.timeline_consistent is True
    assert summary_match.timeline_basis == "timing_summary"
    assert summary_match.eligible is True

    count_a = make_ann(10, intervals, frame_pts_ms=None, frame_timing_summary=None)
    count_b = make_ann(
        10,
        intervals,
        annotator="annotator-b",
        frame_pts_ms=None,
        frame_timing_summary=None,
    )
    count_match = compare_annotations(count_a, count_b)
    assert count_match.timeline_consistent is True
    assert count_match.timeline_basis == "frame_count"
    assert count_match.eligible is True


def test_compare_source_mismatch_and_same_annotator_are_ineligible() -> None:
    intervals = [iv("PREP", 0, 5), iv("RESULT", 5, 10)]
    a = make_ann(10, intervals)
    other_source = make_ann(
        10,
        intervals,
        annotator="annotator-b",
        source="clip-999",
    )
    source_agreement = compare_annotations(a, other_source)
    assert source_agreement.source_consistent is False
    assert source_agreement.reasons == (REASON_SOURCE_MISMATCH,)
    assert source_agreement.eligible is False
    assert source_agreement.agreement_rate == 1.0

    same_annotator = make_ann(10, intervals, annotator="annotator-a")
    annotator_agreement = compare_annotations(a, same_annotator)
    assert annotator_agreement.annotators_distinct is False
    assert annotator_agreement.reasons == (REASON_SAME_ANNOTATOR,)
    assert annotator_agreement.eligible is False
    assert annotator_agreement.source_consistent is True


def test_compare_invalid_empty_corrupt_inputs_fail_closed_and_sanitized() -> None:
    empty = compare_annotations({}, {})
    assert empty.eligible is False
    assert empty.reasons == (
        REASON_INVALID_ANNOTATION_A,
        REASON_INVALID_ANNOTATION_B,
    )
    assert empty.errors
    assert empty.agreement_rate is None
    assert empty.frames_compared == 0
    assert empty.claim_scope == "annotation_consistency_only"

    valid = make_annotation()
    one_invalid = compare_annotations(valid, {})
    assert one_invalid.eligible is False
    assert one_invalid.reasons == (REASON_INVALID_ANNOTATION_B,)
    assert one_invalid.frame_count_a == 10
    assert one_invalid.frame_count_b is None
    assert one_invalid.errors

    weird = compare_annotations(None, "not an annotation")
    assert weird.eligible is False
    assert set(weird.reasons) == {
        REASON_INVALID_ANNOTATION_A,
        REASON_INVALID_ANNOTATION_B,
    }

    bad = annotation_dict()
    bad["uid"] = "998877665"
    bad["notes"] = "C:\\Users\\alice\\secret.mp4"
    sanitized = compare_annotations(bad, valid)
    assert sanitized.eligible is False
    assert REASON_INVALID_ANNOTATION_A in sanitized.reasons
    text = json.dumps(sanitized.model_dump(mode="json"), ensure_ascii=False)
    assert "998877665" not in text
    assert "alice" not in text
    assert "secret.mp4" not in text


def test_store_compare_files_with_corrupt_and_missing_files(tmp_path: Path) -> None:
    store = AnnotationStore()
    good = tmp_path / "good.json"
    store.save(make_annotation(), good)
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    missing = tmp_path / "missing.json"

    agreement = store.compare_files(bad, good)
    assert agreement.eligible is False
    assert agreement.reasons == (REASON_INVALID_ANNOTATION_A,)
    assert any("invalid_json" in item for item in agreement.errors)
    dumped = json.dumps(agreement.model_dump(mode="json"))
    assert str(tmp_path) not in dumped
    assert "bad.json" not in dumped

    missing_agreement = store.compare_files(good, missing)
    assert missing_agreement.reasons == (REASON_INVALID_ANNOTATION_B,)
    assert any("file_unreadable_or_missing" in item for item in missing_agreement.errors)

    both_bad = store.compare_files(bad, missing)
    assert set(both_bad.reasons) == {
        REASON_INVALID_ANNOTATION_A,
        REASON_INVALID_ANNOTATION_B,
    }
    assert both_bad.eligible is False


def test_cli_template_validate_compare_roundtrip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cli_module: Any,
) -> None:
    frames_file = tmp_path / "frames.json"
    frames_file.write_text(
        json.dumps([float(index * 40) for index in range(10)]),
        encoding="utf-8",
    )
    events_file = tmp_path / "events.json"
    events_file.write_text(
        json.dumps(
            [
                {
                    "timestamp_ms": 10.0,
                    "kind": "touch_down",
                    "x": 0.5,
                    "y": 0.5,
                    "pointer": 0,
                },
                {"timestamp_ms": 1000.0, "kind": "stop"},
            ]
        ),
        encoding="utf-8",
    )
    template_file = tmp_path / "template.json"
    exit_code = cli_module.main(
        [
            "template",
            "--source-id",
            "clip-007",
            "--annotator-id",
            "annotator-a",
            "--frame-pts",
            str(frames_file),
            "--events",
            str(events_file),
            "--output",
            str(template_file),
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr().out
    summary = json.loads(captured)
    assert summary["command"] == "template"
    assert summary["ok"] is True
    assert summary["output_written"] is True
    assert summary["frame_count"] == 10
    assert summary["stage_slots"] == 8
    assert summary["aligned_events"] == 2
    assert str(tmp_path) not in captured

    template = json.loads(template_file.read_text(encoding="utf-8"))
    assert template["source_id"] == "clip-007"
    assert [slot["stage"] for slot in template["intervals"]] == [
        stage.value for stage in STAGE_ORDER
    ]
    assert template["aligned_events"][1]["is_future"] is True

    exit_code = cli_module.main(["validate", "--input", str(template_file)])
    assert exit_code == 2
    invalid_summary = json.loads(capsys.readouterr().out)
    assert invalid_summary["command"] == "validate"
    assert invalid_summary["valid"] is False
    assert invalid_summary["errors"]

    annotation_a = json.loads(json.dumps(template))
    annotation_a["intervals"] = [
        iv("PREP", 0, 2),
        iv("S1", 2, 5),
        iv("RESULT", 5, 10),
    ]
    file_a = tmp_path / "a.json"
    file_a.write_text(json.dumps(annotation_a), encoding="utf-8")
    exit_code = cli_module.main(["validate", "--input", str(file_a)])
    assert exit_code == 0
    valid_summary = json.loads(capsys.readouterr().out)
    assert valid_summary["valid"] is True
    assert valid_summary["stage_sequence"] == ["PREP", "S1", "RESULT"]
    assert valid_summary["terminal_stage"] == "RESULT"
    assert valid_summary["frame_count"] == 10
    assert valid_summary["success"] is None
    assert str(tmp_path) not in json.dumps(valid_summary)

    annotation_b = json.loads(json.dumps(template))
    annotation_b["annotator_id"] = "annotator-b"
    annotation_b["intervals"] = [
        iv("PREP", 0, 3),
        iv("S1", 3, 5),
        iv("RESULT", 5, 10),
    ]
    file_b = tmp_path / "b.json"
    file_b.write_text(json.dumps(annotation_b), encoding="utf-8")
    agreement_file = tmp_path / "agreement.json"
    exit_code = cli_module.main(
        [
            "compare",
            "--a",
            str(file_a),
            "--b",
            str(file_b),
            "--output",
            str(agreement_file),
        ]
    )
    assert exit_code == 0
    agreement_output = json.loads(capsys.readouterr().out)
    assert agreement_output["command"] == "compare"
    assert agreement_output["eligible"] is True
    assert agreement_output["reasons"] == []
    assert agreement_output["agreement_rate"] == 0.9
    assert agreement_output["claim_scope"] == "annotation_consistency_only"
    assert str(tmp_path) not in json.dumps(agreement_output)
    assert json.loads(agreement_file.read_text(encoding="utf-8")) == agreement_output

    corrupt_file = tmp_path / "corrupt.json"
    corrupt_file.write_text("{oops", encoding="utf-8")
    exit_code = cli_module.main(
        ["compare", "--a", str(corrupt_file), "--b", str(file_b)]
    )
    assert exit_code == 2
    corrupt_output = json.loads(capsys.readouterr().out)
    assert corrupt_output["eligible"] is False
    assert REASON_INVALID_ANNOTATION_A in corrupt_output["reasons"]

    exit_code = cli_module.main(["compare", "--a", str(file_a), "--b", str(file_a)])
    assert exit_code == 1
    same_annotator = json.loads(capsys.readouterr().out)
    assert same_annotator["eligible"] is False
    assert REASON_SAME_ANNOTATOR in same_annotator["reasons"]


def test_cli_template_stdout_frame_count_only_and_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cli_module: Any,
) -> None:
    exit_code = cli_module.main(
        [
            "template",
            "--source-id",
            "clip-009",
            "--frame-count",
            "300",
            "--no-e5-metrics",
        ]
    )
    assert exit_code == 0
    template = json.loads(capsys.readouterr().out)
    assert template["frame_count"] == 300
    assert template["frame_pts_ms"] is None
    assert template["frame_timing_summary"] is None
    assert template["metrics"] == {}
    assert template["annotator_id"] is None
    assert template["aligned_events"] == []

    exit_code = cli_module.main(
        ["template", "--source-id", "C:\\Users\\alice", "--frame-count", "10"]
    )
    assert exit_code == 2
    error_output = json.loads(capsys.readouterr().out)
    assert error_output["ok"] is False
    assert "alice" not in json.dumps(error_output)

    exit_code = cli_module.main(["template", "--source-id", "clip-001"])
    assert exit_code == 2
    missing_shape = json.loads(capsys.readouterr().out)
    assert missing_shape["ok"] is False

    events_file = tmp_path / "events.json"
    events_file.write_text(
        json.dumps([{"timestamp_ms": 0.0, "kind": "touch_down"}]),
        encoding="utf-8",
    )
    exit_code = cli_module.main(
        [
            "template",
            "--source-id",
            "clip-001",
            "--frame-count",
            "3",
            "--events",
            str(events_file),
        ]
    )
    assert exit_code == 2
    no_pts_error = json.loads(capsys.readouterr().out)
    assert no_pts_error["ok"] is False
    assert any("frame_pts_ms is required" in item for item in no_pts_error["errors"])

    csv_file = tmp_path / "frames.json"
    csv_file.write_text("0,1,2", encoding="utf-8")
    exit_code = cli_module.main(
        ["template", "--source-id", "clip-001", "--frame-pts", str(csv_file)]
    )
    assert exit_code == 2
    bad_pts_error = json.loads(capsys.readouterr().out)
    assert bad_pts_error["ok"] is False


def test_cli_validate_rejects_extra_and_sensitive_input_without_echo(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cli_module: Any,
) -> None:
    data = annotation_dict()
    data["uid"] = "998877665"
    data["notes"] = "C:\\Users\\alice\\private\\clip.mp4"
    path = tmp_path / "sensitive.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    exit_code = cli_module.main(["validate", "--input", str(path)])
    assert exit_code == 2
    output = capsys.readouterr().out
    assert "998877665" not in output
    assert "alice" not in output
    assert "private" not in output
    payload = json.loads(output)
    assert payload["valid"] is False
    assert any("extra_forbidden" in item for item in payload["errors"])


def test_review_tools_do_not_use_device_network_subprocess_or_sleep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_module: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network/subprocess/sleep/device access is forbidden")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(time, "sleep", blocked)

    store = AnnotationStore()
    annotation = make_annotation()
    path = tmp_path / "offline.json"
    store.save(annotation, path)
    assert store.load(path) == annotation
    independent = make_annotation(annotator_id="annotator-b")
    assert compare_annotations(annotation, independent).eligible is True
    aligned = align_events_to_frames(
        annotation.frame_pts_ms or [],
        [{"timestamp_ms": 0.0, "kind": "touch_down"}],
    )
    assert aligned[0].frame_index == 0
    template = build_annotation_template(
        "clip-001",
        frame_pts_ms=annotation.frame_pts_ms,
        annotator_id="annotator-a",
    )
    assert template["frame_count"] == 10
    exit_code = cli_module.main(["validate", "--input", str(path)])
    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True


def test_review_modules_import_no_device_network_or_action_packages() -> None:
    forbidden_prefixes = (
        "socket",
        "subprocess",
        "urllib",
        "http",
        "requests",
        "adb",
        "qiuqiu.device",
        "qiuqiu.vision",
        "qiuqiu.skills",
        "qiuqiu.speech",
        "qiuqiu.runtime",
    )
    for path in (REVIEW_MODULE, REVIEW_INIT, CLI_PATH):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        for module_name in imported:
            assert not module_name.startswith(forbidden_prefixes), (
                f"{path.name} imports forbidden module {module_name}"
            )


def test_threshold_constants_and_max_frame_count_are_fail_closed() -> None:
    assert MIN_STAGE_SEQUENCE_AGREEMENT == 0.8
    assert MAX_BOUNDARY_FRAME_DIFF == 2
    assert MAX_ANNOTATION_JSON_BYTES == 4 * 1024 * 1024
    assert SCHEMA_VERSION == "m5a-replay-annotation-v1"
    with pytest.raises(ValidationError):
        make_annotation(frame_count=MAX_FRAME_COUNT + 1, frame_pts_ms=None)
    with pytest.raises(ValidationError, match="schema_version"):
        data = annotation_dict()
        data["schema_version"] = "m5a-replay-annotation-v2"
        ReplayAnnotation.model_validate(data)
    with pytest.raises(ValidationError, match="schema_version"):
        data = annotation_dict()
        del data["schema_version"]
        ReplayAnnotation.model_validate(data)


def test_aligned_event_extra_and_annotation_extra_fields_forbidden() -> None:
    pts = [0.0, 100.0]
    aligned = align_events_to_frames(pts, [{"timestamp_ms": 10.0, "kind": "input"}])
    data = annotation_dict(
        frame_count=2,
        frame_pts_ms=pts,
        intervals=[iv("PREP", 0, 1), iv("RESULT", 1, 2)],
        aligned_events=[aligned[0].model_dump(mode="json")],
    )
    tampered = json.loads(json.dumps(data))
    tampered["aligned_events"][0]["uid"] = "123456789"
    with pytest.raises(ValidationError):
        ReplayAnnotation.model_validate(tampered)

    extra = annotation_dict()
    extra["notes_extra"] = "hello"
    with pytest.raises(ValidationError):
        ReplayAnnotation.model_validate(extra)
