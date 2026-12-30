import ast
import importlib.util
import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

import qiuqiu.review.match_capture as match_capture_module
from qiuqiu.review import ReviewValidationError
from qiuqiu.review.match_capture import (
    SCHEMA_VERSION,
    BodyMotionSummary,
    CapturePacket,
    InvalidMatchObservationSummary,
    MatchCaptureError,
    MatchCaptureSegment,
    MatchObservationSummary,
    MatchStateTransition,
    MotionValueStats,
    analyze_match_capture,
    build_invalid_match_summary,
    load_capture_packets,
    validate_capture_packets,
)
from qiuqiu.vision.match_state import (
    MatchStateObservation,
    MatchStateReason,
    MatchUiState,
)
from qiuqiu.vision.playfield_motion import MotionEstimate, MotionReason
from qiuqiu.vision.video_decode import DecodedFrame, TimestampSource

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_MODULE = REPO_ROOT / "src" / "qiuqiu" / "review" / "match_capture.py"
CLI_PATH = REPO_ROOT / "tools" / "review" / "analyze_match_capture.py"
E7_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "match3_e7_summary.json"
)
M6B_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "match_state_bench.json"
)
M6D_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "playfield_motion_bench.json"
)
IGNORED_RUN3 = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3")
H264_NAME = "match3_capture.h264"
PACKETS_NAME = "match3_capture_packets.jsonl"

EXPECTED_SUMMARY_KEYS = {
    "schema_version",
    "status",
    "h264_bytes",
    "packet_count",
    "config_packet_count",
    "frame_packet_count",
    "keyframe_packet_count",
    "decoded_frames",
    "first_pts_ms",
    "last_pts_ms",
    "total_span_ms",
    "segments",
    "transitions",
    "state_counts",
    "hud_segment_count",
    "hud_frames",
    "hud_total_duration_ms",
    "hud_frame_ratio",
    "hud_confidence_min",
    "hud_confidence_mean",
    "hud_confidence_max",
    "result_segment_count",
    "result_frames",
    "result_start_frame",
    "result_start_pts_ms",
    "result_start_elapsed_ms",
    "result_end_frame",
    "result_end_pts_ms",
    "result_end_elapsed_ms",
    "loading_or_menu_frames",
    "unknown_frames",
    "other_frames",
    "known_state_frames",
    "known_state_ratio",
    "unknown_items",
    "limitations",
    "motion_enabled",
    "body_motion",
}


def make_bgr() -> np.ndarray:
    return np.zeros((4, 4, 3), dtype=np.uint8)


def default_reason(state: MatchUiState) -> MatchStateReason:
    if state is MatchUiState.IN_MATCH_HUD:
        return MatchStateReason.HUD_LAYOUT_MATCHED
    if state is MatchUiState.RESULT_OR_OVERLAY:
        return MatchStateReason.RESULT_PANEL_MATCHED
    if state is MatchUiState.LOADING_OR_MENU:
        return MatchStateReason.QUEUE_OR_MENU_MATCHED
    return MatchStateReason.NO_RULE_MATCHED


def default_confidence(state: MatchUiState) -> float:
    return 0.0 if state is MatchUiState.UNKNOWN else 0.8


def packet_row(
    index: int,
    pts_ms: float,
    size: int = 100,
    *,
    is_config: bool = False,
    is_key_frame: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "index": index,
        "pts_us": round(pts_ms * 1000),
        "size": size,
        "is_config": is_config,
        "is_key_frame": is_key_frame,
    }
    row.update(extra)
    return row


def make_packet(
    index: int,
    pts_ms: float,
    size: int = 10,
    **kwargs: Any,
) -> CapturePacket:
    return CapturePacket.model_validate(packet_row(index, pts_ms, size, **kwargs))


class FakeClassifier:
    def __init__(self, observations: list[Any]) -> None:
        self.observations = list(observations)
        self.calls: list[tuple[float, tuple[int, ...]]] = []

    def observe(self, frame_bgr: np.ndarray, timestamp_ms: float) -> Any:
        index = len(self.calls)
        self.calls.append((float(timestamp_ms), tuple(frame_bgr.shape)))
        if index >= len(self.observations):
            raise AssertionError("unexpected extra classifier call")
        spec = self.observations[index]
        if isinstance(spec, Exception):
            raise spec
        if callable(spec):
            return spec(frame_bgr, timestamp_ms)
        if isinstance(spec, MatchStateObservation):
            return spec
        state, confidence, reason = spec
        return MatchStateObservation(
            timestamp_ms=timestamp_ms,
            state=state,
            confidence=confidence,
            reason=reason,
            evidence={"marker": "SECRET_EVIDENCE_MARKER"},
        )


def make_classifier(
    states: list[MatchUiState],
    confidences: list[float] | None = None,
    reasons: list[MatchStateReason] | None = None,
) -> FakeClassifier:
    observations: list[Any] = []
    for index, state in enumerate(states):
        confidence = (
            confidences[index]
            if confidences is not None
            else default_confidence(state)
        )
        reason = reasons[index] if reasons is not None else default_reason(state)
        observations.append((state, confidence, reason))
    return FakeClassifier(observations)


def make_decoder(
    *,
    count: int | None = None,
    index_offset: int = 0,
    timestamp_offset: float = 0.0,
    bgr_factory: Any | None = None,
    close_tracker: dict[str, bool] | None = None,
    raise_at: int | None = None,
) -> Any:
    def decoder(_path: Path, timestamps: Any) -> Any:
        total = len(timestamps) if count is None else count

        def generate() -> Any:
            try:
                for index in range(total):
                    if raise_at is not None and index == raise_at:
                        raise RuntimeError("synthetic decode failure")
                    ts = (
                        float(timestamps[index]) if index < len(timestamps) else 0.0
                    )
                    ts += timestamp_offset
                    bgr = (
                        bgr_factory(index) if bgr_factory is not None else make_bgr()
                    )
                    yield DecodedFrame(
                        index=index + index_offset,
                        timestamp_ms=ts,
                        bgr=bgr,
                        timestamp_source=TimestampSource.EXTERNAL,
                        width=4,
                        height=4,
                    )
            finally:
                if close_tracker is not None:
                    close_tracker["closed"] = True

        return generate()

    return decoder


def build_fixture(
    tmp_path: Path,
    states: list[MatchUiState],
    pts_ms: list[float],
    *,
    confidences: list[float] | None = None,
    reasons: list[MatchStateReason] | None = None,
    with_config: bool = True,
    bgr_factory: Any | None = None,
    name: str = "capture",
) -> tuple[Path, Path, list[dict[str, Any]], FakeClassifier, Any]:
    assert len(states) == len(pts_ms)
    packets: list[dict[str, Any]] = []
    next_index = 1
    if with_config:
        packets.append(
            packet_row(
                1,
                0.0,
                34,
                is_config=True,
                header_elapsed_ms=1.5,
                payload_done_elapsed_ms=1.6,
            )
        )
        next_index = 2
    for offset in range(len(states)):
        packets.append(
            packet_row(
                next_index + offset,
                pts_ms[offset],
                100,
                is_key_frame=offset == 0,
            )
        )
    total = sum(int(row["size"]) for row in packets)
    h264 = tmp_path / f"{name}.h264"
    h264.write_bytes(b"\x00" * total)
    jsonl = tmp_path / f"{name}_packets.jsonl"
    jsonl.write_text(
        "\n".join(json.dumps(row) for row in packets) + "\n",
        encoding="utf-8",
    )
    classifier = make_classifier(states, confidences, reasons)
    decoder = make_decoder(bgr_factory=bgr_factory)
    return h264, jsonl, packets, classifier, decoder


def make_texture_frame(seed: int = 11) -> np.ndarray:
    rng = np.random.default_rng(seed)
    height, width = 1080, 1920
    fy = np.fft.fftfreq(height)[:, None]
    fx = np.fft.rfftfreq(width)[None, :]
    radius = np.sqrt(fy**2 + fx**2)
    amplitude = np.exp(-(((radius - 0.02) / 0.025) ** 2)) + 0.2 * np.exp(
        -(((radius - 0.07) / 0.02) ** 2)
    )
    noise = rng.normal(0.0, 1.0, (height, width // 2 + 1)) + 1j * rng.normal(
        0.0, 1.0, (height, width // 2 + 1)
    )
    field = np.fft.irfft2(noise * amplitude, s=(height, width)).astype(np.float32)
    field = (field - field.mean()) / field.std() * 35.0 + 128.0
    gray = np.clip(field, 0.0, 255.0).astype(np.uint8)
    return np.stack([gray, gray, gray], axis=2)


def assert_match_error(
    exc_info: pytest.ExceptionInfo[MatchCaptureError],
    code: str,
) -> None:
    assert code in exc_info.value.errors


def load_strict_json(path: Path) -> Any:
    def reject_constant(token: str) -> Any:
        raise AssertionError(f"non-finite JSON constant: {token}")

    return json.loads(
        path.read_text(encoding="utf-8"),
        parse_constant=reject_constant,
    )


def all_json_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(str(key))
            keys |= all_json_keys(child)
    elif isinstance(value, list):
        for child in value:
            keys |= all_json_keys(child)
    return keys


def load_cli_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "m6e_analyze_match_capture_cli",
        CLI_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_load_capture_packets_parses_strict_jsonl(tmp_path: Path) -> None:
    packets = [
        packet_row(
            1,
            0.0,
            34,
            is_config=True,
            header_elapsed_ms=1.5,
            payload_done_elapsed_ms=1.6,
        ),
        packet_row(2, 100.25, 120, is_key_frame=True),
    ]
    path = tmp_path / "packets.jsonl"
    path.write_text(
        "\n" + json.dumps(packets[0]) + "\n\n" + json.dumps(packets[1]) + "\n",
        encoding="utf-8",
    )
    loaded = load_capture_packets(path)
    assert len(loaded) == 2
    assert loaded[0] == CapturePacket.model_validate(packets[0])
    assert loaded[0].is_config is True
    assert loaded[0].is_key_frame is False
    assert loaded[0].header_elapsed_ms == 1.5
    assert loaded[0].payload_done_elapsed_ms == 1.6
    assert loaded[1].pts_us == 100250
    assert loaded[1].size == 120
    assert loaded[1].is_key_frame is True
    assert loaded[1].header_elapsed_ms is None


def test_load_capture_packets_rejects_corrupt_inputs(tmp_path: Path) -> None:
    base = packet_row(1, 0.0, 34, is_config=True)
    cases: list[tuple[str, str | bytes | None, str]] = [
        ("missing.jsonl", None, "packets_unreadable"),
        ("bad_utf8.jsonl", b"\xff\xfe\x00", "packets_invalid_utf8"),
        ("empty.jsonl", "  \n\n", "packets_empty"),
        ("array.jsonl", "[]\n", "packet_not_object_line_1"),
        ("number.jsonl", "123\n", "packet_not_object_line_1"),
        (
            "dupkey.jsonl",
            (
                '{"index":1,"index":2,"pts_us":0,"size":1,'
                '"is_config":true,"is_key_frame":false}\n'
            ),
            "packets_invalid_json",
        ),
        (
            "nan.jsonl",
            json.dumps(base).replace(
                "}",
                ',"header_elapsed_ms":NaN}',
            )
            + "\n",
            "packets_invalid_json",
        ),
        (
            "inf.jsonl",
            json.dumps(base).replace(
                "}",
                ',"header_elapsed_ms":Infinity}',
            )
            + "\n",
            "packets_invalid_json",
        ),
        (
            "extra.jsonl",
            json.dumps({**base, "extra": 1}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
        (
            "string_size.jsonl",
            json.dumps({**base, "size": "34"}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
        (
            "float_size.jsonl",
            json.dumps({**base, "size": 34.5}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
        (
            "bool_flag.jsonl",
            json.dumps({**base, "is_config": 1}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
        (
            "bool_index.jsonl",
            json.dumps({**base, "index": True}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
        (
            "negative_pts.jsonl",
            json.dumps({**base, "pts_us": -1}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
        (
            "config_key.jsonl",
            json.dumps({**base, "is_key_frame": True}) + "\n",
            "packet_metadata_invalid_line_1",
        ),
    ]
    for name, content, code in cases:
        if content is None:
            path = tmp_path / name
        else:
            path = tmp_path / name
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        with pytest.raises(MatchCaptureError) as exc_info:
            load_capture_packets(path)
        assert_match_error(exc_info, code)


def test_capture_packet_model_is_strict_and_immutable() -> None:
    valid = CapturePacket.model_validate(
        packet_row(1, 10.0, 20, is_key_frame=True)
    )
    assert valid.index == 1
    assert valid.pts_us == 10000
    with pytest.raises(ValidationError):
        valid.index = 2  # type: ignore[misc]
    with pytest.raises(ValidationError):
        CapturePacket.model_validate(
            {**packet_row(1, 10.0, 20), "extra": 1}
        )
    bad_overrides: list[dict[str, Any]] = [
        {"index": -1},
        {"pts_us": -1},
        {"size": 0},
        {"is_key_frame": True, "is_config": True},
        {"header_elapsed_ms": -1.0},
        {"header_elapsed_ms": float("nan")},
        {"header_elapsed_ms": float("inf")},
        {"header_elapsed_ms": "1.0"},
        {"payload_done_elapsed_ms": True},
        {"size": True},
        {"pts_us": 1.5},
        {"is_config": "true"},
    ]
    for override in bad_overrides:
        payload = {**packet_row(1, 10.0, 20), **override}
        with pytest.raises(ValidationError):
            CapturePacket.model_validate(payload)


def test_validate_capture_packets_accepts_sequence_and_config_pts() -> None:
    config = make_packet(1, 0.0, 34, is_config=True)
    frames = [
        make_packet(2, 100.0, 10, is_key_frame=True),
        make_packet(3, 100.1, 20),
        make_packet(4, 100.2, 30),
    ]
    all_packets, frame_packets = validate_capture_packets(
        (config, *frames),
        94,
    )
    assert len(all_packets) == 4
    assert frame_packets == tuple(frames)
    assert [packet.index for packet in frame_packets] == [2, 3, 4]
    config_same_pts = make_packet(1, 100.1, 34, is_config=True)
    _, frames_again = validate_capture_packets(
        (config_same_pts, *frames),
        94,
    )
    assert frames_again == tuple(frames)


def test_validate_capture_packets_fails_closed() -> None:
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets((), 10)
    assert_match_error(exc_info, "packets_empty")
    for bad_size in (0, -1, True, 1.5):
        with pytest.raises(MatchCaptureError) as exc_info:
            validate_capture_packets(
                (make_packet(1, 10.0, 10),),
                bad_size,  # type: ignore[arg-type]
            )
        assert_match_error(exc_info, "h264_empty_or_unreadable")
    gap = (make_packet(1, 10.0, 10), make_packet(3, 20.0, 10))
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(gap, 20)
    assert_match_error(exc_info, "packet_index_not_sequential_at_1")
    duplicate_index = (make_packet(1, 10.0, 10), make_packet(1, 20.0, 10))
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(duplicate_index, 20)
    assert_match_error(exc_info, "packet_index_not_sequential_at_1")
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(
            (make_packet(1, 10.0, 10), make_packet(2, 20.0, 10)),
            19,
        )
    assert_match_error(exc_info, "packet_size_total_mismatch")
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(
            (make_packet(1, 0.0, 10, is_config=True),),
            10,
        )
    assert_match_error(exc_info, "no_frame_packets")
    duplicate_pts = (make_packet(1, 10.0, 10), make_packet(2, 10.0, 10))
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(duplicate_pts, 20)
    assert_match_error(exc_info, "duplicate_frame_pts")
    regressed_pts = (make_packet(1, 20.0, 10), make_packet(2, 10.0, 10))
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(regressed_pts, 20)
    assert_match_error(exc_info, "regressed_frame_pts")
    conflicted = CapturePacket.model_construct(
        index=1,
        pts_us=0,
        size=10,
        is_config=True,
        is_key_frame=True,
        header_elapsed_ms=None,
        payload_done_elapsed_ms=None,
    )
    with pytest.raises(MatchCaptureError) as exc_info:
        validate_capture_packets(
            (conflicted, make_packet(2, 10.0, 10)),
            20,
        )
    assert_match_error(exc_info, "packet_config_keyframe_conflict")


def test_analyze_match_capture_segments_boundaries_and_summary(
    tmp_path: Path,
) -> None:
    states = [
        MatchUiState.UNKNOWN,
        MatchUiState.UNKNOWN,
        MatchUiState.LOADING_OR_MENU,
        MatchUiState.LOADING_OR_MENU,
        MatchUiState.UNKNOWN,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.RESULT_OR_OVERLAY,
        MatchUiState.RESULT_OR_OVERLAY,
    ]
    pts_ms = [
        1000.0,
        1016.0,
        1050.0,
        1080.0,
        1120.0,
        1200.0,
        1233.0,
        1270.0,
        1400.0,
        1500.0,
    ]
    confidences = [0.0, 0.0, 0.5, 0.7, 0.0, 0.66, 0.67, 0.68, 0.63, 0.65]
    h264, jsonl, _packets, classifier, decoder = build_fixture(
        tmp_path,
        states,
        pts_ms,
        confidences=confidences,
    )
    summary = analyze_match_capture(
        h264,
        jsonl,
        classifier=classifier,
        frame_decoder=decoder,
    )
    assert summary.status == "ok"
    assert summary.schema_version == SCHEMA_VERSION
    assert summary.h264_bytes == 1034
    assert summary.packet_count == 11
    assert summary.config_packet_count == 1
    assert summary.frame_packet_count == 10
    assert summary.keyframe_packet_count == 1
    assert summary.decoded_frames == 10
    assert summary.first_pts_ms == 1000.0
    assert summary.last_pts_ms == 1500.0
    assert summary.total_span_ms == 500.0
    assert summary.state_counts == {
        "in_match_hud": 3,
        "result_or_overlay": 2,
        "loading_or_menu": 2,
        "unknown": 3,
    }
    assert len(classifier.calls) == 10
    assert [call[0] for call in classifier.calls] == pts_ms
    assert all(call[1] == (4, 4, 3) for call in classifier.calls)
    segments = summary.segments
    assert [segment.state for segment in segments] == [
        MatchUiState.UNKNOWN,
        MatchUiState.LOADING_OR_MENU,
        MatchUiState.UNKNOWN,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.RESULT_OR_OVERLAY,
    ]
    assert [
        (segment.start_frame, segment.end_frame, segment.frame_count)
        for segment in segments
    ] == [(0, 2, 2), (2, 4, 2), (4, 5, 1), (5, 8, 3), (8, 10, 2)]
    first = segments[0]
    assert first.start_pts_ms == 1000.0
    assert first.end_pts_ms == 1016.0
    assert first.start_elapsed_ms == 0.0
    assert first.end_elapsed_ms == 16.0
    assert first.duration_ms == 16.0
    assert first.confidence_min == 0.0
    assert first.confidence_mean == 0.0
    assert first.confidence_max == 0.0
    assert first.reasons == ("no_rule_matched",)
    assert first.unresolved is True
    second = segments[1]
    assert second.start_elapsed_ms == 50.0
    assert second.end_elapsed_ms == 80.0
    assert second.duration_ms == 30.0
    assert second.confidence_min == 0.5
    assert second.confidence_mean == 0.6
    assert second.confidence_max == 0.7
    assert second.reasons == ("queue_or_menu_matched",)
    assert second.unresolved is False
    third = segments[2]
    assert third.start_elapsed_ms == 120.0
    assert third.end_elapsed_ms == 120.0
    assert third.duration_ms == 0.0
    assert third.unresolved is True
    hud = segments[3]
    assert hud.start_pts_ms == 1200.0
    assert hud.end_pts_ms == 1270.0
    assert hud.start_elapsed_ms == 200.0
    assert hud.end_elapsed_ms == 270.0
    assert hud.duration_ms == 70.0
    assert hud.confidence_min == 0.66
    assert hud.confidence_mean == 0.67
    assert hud.confidence_max == 0.68
    assert hud.reasons == ("hud_layout_matched",)
    assert hud.unresolved is False
    result = segments[4]
    assert result.start_pts_ms == 1400.0
    assert result.end_pts_ms == 1500.0
    assert result.start_elapsed_ms == 400.0
    assert result.end_elapsed_ms == 500.0
    assert result.duration_ms == 100.0
    assert result.confidence_min == 0.63
    assert result.confidence_mean == 0.64
    assert result.confidence_max == 0.65
    assert result.reasons == ("result_panel_matched",)
    assert result.unresolved is False
    transitions = summary.transitions
    assert len(transitions) == 4
    assert [
        (
            transition.from_state,
            transition.to_state,
            transition.from_frame,
            transition.to_frame,
        )
        for transition in transitions
    ] == [
        (MatchUiState.UNKNOWN, MatchUiState.LOADING_OR_MENU, 1, 2),
        (MatchUiState.LOADING_OR_MENU, MatchUiState.UNKNOWN, 3, 4),
        (MatchUiState.UNKNOWN, MatchUiState.IN_MATCH_HUD, 4, 5),
        (MatchUiState.IN_MATCH_HUD, MatchUiState.RESULT_OR_OVERLAY, 7, 8),
    ]
    assert [transition.from_elapsed_ms for transition in transitions] == [
        16.0,
        80.0,
        120.0,
        270.0,
    ]
    assert [transition.to_elapsed_ms for transition in transitions] == [
        50.0,
        120.0,
        200.0,
        400.0,
    ]
    assert [transition.gap_ms for transition in transitions] == [
        34.0,
        40.0,
        80.0,
        130.0,
    ]
    assert summary.hud_segment_count == 1
    assert summary.hud_frames == 3
    assert summary.hud_total_duration_ms == 70.0
    assert summary.hud_frame_ratio == 0.3
    assert summary.hud_confidence_min == 0.66
    assert summary.hud_confidence_mean == 0.67
    assert summary.hud_confidence_max == 0.68
    assert summary.result_segment_count == 1
    assert summary.result_frames == 2
    assert summary.result_start_frame == 8
    assert summary.result_start_pts_ms == 1400.0
    assert summary.result_start_elapsed_ms == 400.0
    assert summary.result_end_frame == 10
    assert summary.result_end_pts_ms == 1500.0
    assert summary.result_end_elapsed_ms == 500.0
    assert summary.loading_or_menu_frames == 2
    assert summary.unknown_frames == 3
    assert summary.other_frames == 5
    assert summary.known_state_frames == 7
    assert summary.known_state_ratio == 0.7
    assert "mode" in summary.unknown_items
    assert "character_displacement" in summary.unknown_items
    assert len(summary.limitations) == 5
    assert any("自动状态摘要不替代" in item for item in summary.limitations)
    assert summary.motion_enabled is False
    assert summary.body_motion is None
    payload = summary.model_dump(mode="json")
    assert set(payload) == EXPECTED_SUMMARY_KEYS
    dumped = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    assert str(tmp_path) not in dumped
    assert "SECRET_EVIDENCE_MARKER" not in dumped
    assert "frame_bgr" not in dumped
    with pytest.raises(ValidationError):
        summary.decoded_frames = 1  # type: ignore[misc]
    payload_with_extra = {**payload, "extra_field": 1}
    with pytest.raises(ValidationError):
        MatchObservationSummary.model_validate(payload_with_extra)
    payload_bad_ratio = {**payload, "known_state_ratio": 1.5}
    with pytest.raises(ValidationError):
        MatchObservationSummary.model_validate(payload_bad_ratio)


def test_analyze_accepts_explicit_packet_lists_without_jsonl(
    tmp_path: Path,
) -> None:
    states = [MatchUiState.LOADING_OR_MENU, MatchUiState.IN_MATCH_HUD]
    pts = [500.0, 600.0]
    h264, _jsonl, packets, classifier, decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    summary = analyze_match_capture(
        h264,
        [dict(row) for row in packets],
        classifier=classifier,
        frame_decoder=decoder,
    )
    assert summary.decoded_frames == 2
    assert summary.config_packet_count == 1
    assert summary.frame_packet_count == 2
    assert summary.keyframe_packet_count == 1
    assert summary.hud_frames == 1
    assert summary.loading_or_menu_frames == 1
    models = [CapturePacket.model_validate(row) for row in packets]
    summary_models = analyze_match_capture(
        h264,
        models,
        classifier=make_classifier(states),
        frame_decoder=make_decoder(),
    )
    assert summary_models.state_counts == summary.state_counts
    out_of_order = [packets[0], packets[2], packets[1]]
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            out_of_order,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "packet_index_not_sequential_at_1")


def test_empty_or_all_unknown_capture_is_reported_honestly(
    tmp_path: Path,
) -> None:
    states = [MatchUiState.UNKNOWN] * 4
    pts = [0.0, 10.0, 20.0, 30.0]
    h264, jsonl, _packets, classifier, decoder = build_fixture(
        tmp_path,
        states,
        pts,
        confidences=[0.0, 0.0, 0.0, 0.0],
    )
    summary = analyze_match_capture(
        h264,
        jsonl,
        classifier=classifier,
        frame_decoder=decoder,
    )
    assert summary.status == "ok"
    assert summary.decoded_frames == 4
    assert summary.state_counts == {
        "in_match_hud": 0,
        "result_or_overlay": 0,
        "loading_or_menu": 0,
        "unknown": 4,
    }
    assert summary.hud_segment_count == 0
    assert summary.hud_frames == 0
    assert summary.hud_total_duration_ms == 0.0
    assert summary.hud_frame_ratio == 0.0
    assert summary.hud_confidence_min is None
    assert summary.hud_confidence_mean is None
    assert summary.hud_confidence_max is None
    assert summary.result_segment_count == 0
    assert summary.result_frames == 0
    assert summary.result_start_frame is None
    assert summary.result_start_pts_ms is None
    assert summary.result_start_elapsed_ms is None
    assert summary.result_end_frame is None
    assert summary.result_end_pts_ms is None
    assert summary.result_end_elapsed_ms is None
    assert summary.loading_or_menu_frames == 0
    assert summary.unknown_frames == 4
    assert summary.other_frames == 4
    assert summary.known_state_frames == 0
    assert summary.known_state_ratio == 0.0
    assert len(summary.segments) == 1
    only = summary.segments[0]
    assert only.state is MatchUiState.UNKNOWN
    assert (only.start_frame, only.end_frame) == (0, 4)
    assert only.duration_ms == 30.0
    assert only.unresolved is True
    assert summary.transitions == ()
    loading_dir = tmp_path / "loading"
    loading_dir.mkdir()
    loading_states = [MatchUiState.LOADING_OR_MENU] * 2
    loading_h264, loading_jsonl, _p, loading_clf, loading_dec = build_fixture(
        loading_dir,
        loading_states,
        [100.0, 200.0],
        name="loading",
    )
    loading_summary = analyze_match_capture(
        loading_h264,
        loading_jsonl,
        classifier=loading_clf,
        frame_decoder=loading_dec,
    )
    assert loading_summary.hud_frames == 0
    assert loading_summary.hud_confidence_min is None
    assert loading_summary.result_start_frame is None
    assert loading_summary.known_state_ratio == 1.0
    assert loading_summary.segments[0].unresolved is False
    config_only_dir = tmp_path / "config_only"
    config_only_dir.mkdir()
    config_only_packets = [
        packet_row(1, 0.0, 34, is_config=True),
    ]
    config_only_h264 = config_only_dir / "config_only.h264"
    config_only_h264.write_bytes(b"\x00" * 34)
    config_only_jsonl = config_only_dir / "config_only.jsonl"
    config_only_jsonl.write_text(
        json.dumps(config_only_packets[0]) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            config_only_h264,
            config_only_jsonl,
            classifier=FakeClassifier([]),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "no_frame_packets")


def test_analyze_match_capture_fails_closed_on_capture_errors(
    tmp_path: Path,
) -> None:
    states = [MatchUiState.IN_MATCH_HUD, MatchUiState.IN_MATCH_HUD]
    pts = [100.0, 150.0]
    h264, jsonl, packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            tmp_path / "missing.h264",
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "h264_unreadable_or_missing")
    directory = tmp_path / "dir.h264"
    directory.mkdir()
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            directory,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "h264_unreadable_or_missing")
    empty_h264 = tmp_path / "empty.h264"
    empty_h264.write_bytes(b"")
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            empty_h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "h264_empty_or_unreadable")
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            tmp_path / "missing.jsonl",
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "packets_unreadable")
    bad_jsonl = tmp_path / "bad.jsonl"
    bad_jsonl.write_text("{bad\n", encoding="utf-8")
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            bad_jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "packets_invalid_json")
    short_h264 = tmp_path / "short.h264"
    short_h264.write_bytes(h264.read_bytes()[:-1])
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            short_h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "packet_size_total_mismatch")
    invalid_meta = tmp_path / "invalid_meta.jsonl"
    invalid_meta.write_text(
        json.dumps({**packets[0], "extra": True}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            invalid_meta,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "packet_metadata_invalid_line_1")
    for name, custom_pts, code in [
        ("dup", [100.0, 100.0], "duplicate_frame_pts"),
        ("regress", [200.0, 100.0], "regressed_frame_pts"),
    ]:
        sub = tmp_path / name
        sub.mkdir()
        sub_h264, sub_jsonl, _packets_sub, _clf, _dec = build_fixture(
            sub,
            states,
            custom_pts,
            name=name,
        )
        with pytest.raises(MatchCaptureError) as exc_info:
            analyze_match_capture(
                sub_h264,
                sub_jsonl,
                classifier=make_classifier(states),
                frame_decoder=make_decoder(),
            )
        assert_match_error(exc_info, code)
    gap_packets = [dict(packets[0]), dict(packets[1]), dict(packets[2])]
    gap_packets[2]["index"] = 9
    gap_jsonl = tmp_path / "gap.jsonl"
    gap_jsonl.write_text(
        "\n".join(json.dumps(row) for row in gap_packets) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            gap_jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    assert any(
        code.startswith("packet_index_not_sequential_at_")
        for code in exc_info.value.errors
    )
    for bad_packets in (123, b"{}", []):
        with pytest.raises(MatchCaptureError) as exc_info:
            analyze_match_capture(
                h264,
                bad_packets,  # type: ignore[arg-type]
                classifier=make_classifier(states),
                frame_decoder=make_decoder(),
            )
        expected = "packets_empty" if bad_packets == [] else "packets_invalid_input"
        assert_match_error(exc_info, expected)


def test_analyze_match_capture_fails_closed_on_frame_mismatches(
    tmp_path: Path,
) -> None:
    states = [
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
    ]
    pts = [100.0, 140.0, 180.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )

    def broken_decoder(_path: Path, _timestamps: Any) -> Any:
        raise RuntimeError("synthetic decoder open failure")

    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=broken_decoder,
        )
    assert_match_error(exc_info, "decode_error")
    tracker: dict[str, bool] = {"closed": False}
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(
                close_tracker=tracker,
                raise_at=1,
            ),
        )
    assert_match_error(exc_info, "decode_error")
    assert tracker["closed"] is True
    tracker_few: dict[str, bool] = {"closed": False}
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(count=2, close_tracker=tracker_few),
        )
    assert_match_error(exc_info, "decoded_frame_count_mismatch")
    assert tracker_few["closed"] is True
    tracker_many: dict[str, bool] = {"closed": False}
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(count=4, close_tracker=tracker_many),
        )
    assert_match_error(exc_info, "decoded_frame_count_exceeded")
    assert tracker_many["closed"] is True
    tracker_index: dict[str, bool] = {"closed": False}
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(
                index_offset=1,
                close_tracker=tracker_index,
            ),
        )
    assert_match_error(exc_info, "frame_index_mismatch")
    assert tracker_index["closed"] is True
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(timestamp_offset=1.0),
        )
    assert_match_error(exc_info, "frame_timestamp_mismatch")

    def object_decoder(_path: Path, _timestamps: Any) -> Any:
        return iter([{"not": "a frame"}])

    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=object_decoder,
        )
    assert_match_error(exc_info, "invalid_decoded_frame")
    bad_bgrs: list[Any] = [
        np.zeros((4, 4, 3), dtype=np.float32),
        np.zeros((4, 4), dtype=np.uint8),
        np.zeros((4, 4, 4), dtype=np.uint8),
        [[0, 0, 0]],
        "not-an-array",
    ]
    for bad_bgr in bad_bgrs:
        with pytest.raises(MatchCaptureError) as exc_info:
            analyze_match_capture(
                h264,
                jsonl,
                classifier=make_classifier(states),
                frame_decoder=make_decoder(
                    bgr_factory=lambda _index, value=bad_bgr: value
                ),
            )
        assert_match_error(exc_info, "invalid_decoded_frame")


def test_analyze_match_capture_fails_closed_on_classifier_and_options(
    tmp_path: Path,
) -> None:
    states = [MatchUiState.IN_MATCH_HUD, MatchUiState.IN_MATCH_HUD]
    pts = [100.0, 140.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    with pytest.raises(TypeError):
        analyze_match_capture(
            h264,
            jsonl,
            classifier=object(),
            frame_decoder=make_decoder(),
        )
    tracker: dict[str, bool] = {"closed": False}
    raising = FakeClassifier([RuntimeError("synthetic classifier failure")])
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=raising,
            frame_decoder=make_decoder(close_tracker=tracker),
        )
    assert_match_error(exc_info, "classifier_error")
    assert tracker["closed"] is True
    wrong_return = FakeClassifier([lambda _frame, _ts: {"bad": True}])
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=wrong_return,
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "invalid_observation")
    wrong_ts = FakeClassifier(
        [
            MatchStateObservation(
                timestamp_ms=999.0,
                state=MatchUiState.IN_MATCH_HUD,
                confidence=0.7,
                reason=MatchStateReason.HUD_LAYOUT_MATCHED,
            )
        ]
    )
    with pytest.raises(MatchCaptureError) as exc_info:
        analyze_match_capture(
            h264,
            jsonl,
            classifier=wrong_ts,
            frame_decoder=make_decoder(),
        )
    assert_match_error(exc_info, "observation_timestamp_mismatch")
    with pytest.raises(TypeError):
        analyze_match_capture(
            h264,
            jsonl,
            match_config={"min_confidence": 0.6},  # type: ignore[arg-type]
            frame_decoder=make_decoder(),
        )
    with pytest.raises(TypeError):
        analyze_match_capture(
            h264,
            jsonl,
            with_motion="yes",  # type: ignore[arg-type]
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    with pytest.raises(TypeError):
        analyze_match_capture(
            h264,
            jsonl,
            motion_config={"safe_crop": (0.1, 0.2, 0.3, 0.4)},  # type: ignore[arg-type]
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
    with pytest.raises(TypeError):
        analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=123,  # type: ignore[arg-type]
        )


def test_body_motion_statistics_only_adjacent_hud_pairs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = [
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.UNKNOWN,
        MatchUiState.IN_MATCH_HUD,
        MatchUiState.IN_MATCH_HUD,
    ]
    pts = [0.0, 40.0, 80.0, 120.0, 160.0, 200.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    calls: list[tuple[int | None, tuple[int, ...], tuple[int, ...]]] = []
    estimates = [
        MotionEstimate(
            valid=True,
            reason=MotionReason.OK,
            dx_px=0.0,
            dy_px=0.0,
            magnitude_px=0.0,
            direction_deg=None,
            direction_label="静止",
            confidence=0.9,
            elapsed_ms=1.0,
        ),
        MotionEstimate(
            valid=True,
            reason=MotionReason.OK,
            dx_px=3.0,
            dy_px=4.0,
            magnitude_px=5.0,
            direction_deg=53.13,
            direction_label="右下",
            confidence=0.8,
            elapsed_ms=1.0,
        ),
        MotionEstimate(
            valid=False,
            reason=MotionReason.LOW_CORRELATION,
            confidence=0.0,
            elapsed_ms=1.0,
        ),
    ]

    def fake_estimate(
        prev_bgr: np.ndarray,
        curr_bgr: np.ndarray,
        timestamp_ms: int | None = None,
        config: Any | None = None,
    ) -> MotionEstimate:
        calls.append((timestamp_ms, prev_bgr.shape, curr_bgr.shape))
        return estimates[len(calls) - 1]

    monkeypatch.setattr(
        match_capture_module,
        "estimate_playfield_motion",
        fake_estimate,
    )
    summary = analyze_match_capture(
        h264,
        jsonl,
        classifier=make_classifier(states),
        frame_decoder=make_decoder(),
        with_motion=True,
    )
    assert [call[0] for call in calls] == [40, 80, 200]
    assert all(
        call[1] == (4, 4, 3) and call[2] == (4, 4, 3) for call in calls
    )
    assert summary.motion_enabled is True
    assert len(summary.limitations) == 6
    assert any("body_motion" in item for item in summary.limitations)
    motion = summary.body_motion
    assert motion is not None
    assert motion.claim_scope == "background_translation_only"
    assert motion.evaluated_pairs == 3
    assert motion.valid_pairs == 2
    assert motion.invalid_pairs == 1
    assert motion.valid_rate == 0.666667
    assert motion.zero_motion_pairs == 1
    assert motion.nonzero_motion_pairs == 1
    assert motion.reason_counts == {"low_correlation": 1}
    assert motion.direction_counts == {"右下": 1, "静止": 1}
    assert motion.dx_px == MotionValueStats(
        count=2,
        min=0.0,
        p50=1.5,
        mean=1.5,
        p95=2.85,
        max=3.0,
    )
    assert motion.dy_px == MotionValueStats(
        count=2,
        min=0.0,
        p50=2.0,
        mean=2.0,
        p95=3.8,
        max=4.0,
    )
    assert motion.magnitude_px == MotionValueStats(
        count=2,
        min=0.0,
        p50=2.5,
        mean=2.5,
        p95=4.75,
        max=5.0,
    )
    calls.clear()
    no_motion = analyze_match_capture(
        h264,
        jsonl,
        classifier=make_classifier(states),
        frame_decoder=make_decoder(),
        with_motion=False,
    )
    assert calls == []
    assert no_motion.body_motion is None
    assert no_motion.motion_enabled is False
    assert len(no_motion.limitations) == 5


def test_body_motion_zero_pairs_when_no_adjacent_hud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = [
        MatchUiState.UNKNOWN,
        MatchUiState.LOADING_OR_MENU,
        MatchUiState.RESULT_OR_OVERLAY,
        MatchUiState.IN_MATCH_HUD,
    ]
    pts = [0.0, 10.0, 20.0, 30.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )

    def fail_estimate(*_args: Any, **_kwargs: Any) -> MotionEstimate:
        raise AssertionError("motion estimator must not be called")

    monkeypatch.setattr(
        match_capture_module,
        "estimate_playfield_motion",
        fail_estimate,
    )
    summary = analyze_match_capture(
        h264,
        jsonl,
        classifier=make_classifier(states),
        frame_decoder=make_decoder(),
        with_motion=True,
    )
    motion = summary.body_motion
    assert motion is not None
    assert motion.evaluated_pairs == 0
    assert motion.valid_pairs == 0
    assert motion.invalid_pairs == 0
    assert motion.valid_rate == 0.0
    assert motion.zero_motion_pairs == 0
    assert motion.nonzero_motion_pairs == 0
    assert motion.reason_counts == {}
    assert motion.direction_counts == {}
    assert motion.dx_px is None
    assert motion.dy_px is None
    assert motion.magnitude_px is None


def test_body_motion_real_estimator_on_synthetic_texture(
    tmp_path: Path,
) -> None:
    states = [MatchUiState.IN_MATCH_HUD] * 3
    pts = [0.0, 40.0, 80.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
        confidences=[0.9, 0.9, 0.9],
        bgr_factory=lambda _index: make_texture_frame(),
    )
    summary = analyze_match_capture(
        h264,
        jsonl,
        classifier=make_classifier(states, confidences=[0.9, 0.9, 0.9]),
        frame_decoder=make_decoder(bgr_factory=lambda _index: make_texture_frame()),
        with_motion=True,
    )
    motion = summary.body_motion
    assert motion is not None
    assert motion.evaluated_pairs == 2
    assert motion.valid_pairs == 2
    assert motion.invalid_pairs == 0
    assert motion.valid_rate == 1.0
    assert motion.zero_motion_pairs == 2
    assert motion.nonzero_motion_pairs == 0
    assert motion.reason_counts == {}
    assert motion.direction_counts == {"静止": 2}
    assert motion.dx_px is not None
    assert motion.dx_px.count == 2
    assert motion.dx_px.max == 0.0
    assert motion.dy_px is not None
    assert motion.dy_px.max == 0.0
    assert motion.magnitude_px is not None
    assert motion.magnitude_px.max == 0.0


def test_cli_success_and_motion_flag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = load_cli_module()
    states = [MatchUiState.LOADING_OR_MENU, MatchUiState.IN_MATCH_HUD]
    pts = [500.0, 600.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    captured: list[tuple[Path, Path, bool]] = []

    def fake_core(
        h264_arg: Any,
        packets_arg: Any,
        *,
        with_motion: bool = False,
    ) -> MatchObservationSummary:
        captured.append((Path(h264_arg), Path(packets_arg), with_motion))
        return analyze_match_capture(
            h264_arg,
            packets_arg,
            with_motion=with_motion,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )

    monkeypatch.setattr(cli, "analyze_match_capture", fake_core)
    out = tmp_path / "summary.json"
    rc = cli.main(
        ["--h264", str(h264), "--packets", str(jsonl), "--out", str(out)]
    )
    assert rc == 0
    stdout_payload = json.loads(capsys.readouterr().out)
    out_payload = json.loads(out.read_text(encoding="utf-8"))
    assert stdout_payload == out_payload
    assert out_payload["status"] == "ok"
    assert out_payload["decoded_frames"] == 2
    assert out_payload["state_counts"]["in_match_hud"] == 1
    assert captured[-1][2] is False
    out_text = out.read_text(encoding="utf-8")
    assert str(tmp_path) not in out_text
    out_motion = tmp_path / "summary_motion.json"
    rc_motion = cli.main(
        [
            "--h264",
            str(h264),
            "--packets",
            str(jsonl),
            "--out",
            str(out_motion),
            "--with-motion",
        ]
    )
    assert rc_motion == 0
    motion_payload = json.loads(out_motion.read_text(encoding="utf-8"))
    assert captured[-1][2] is True
    assert motion_payload["motion_enabled"] is True
    assert motion_payload["body_motion"]["evaluated_pairs"] == 0
    capsys.readouterr()
    rc_stdout = cli.main(["--h264", str(h264), "--packets", str(jsonl)])
    assert rc_stdout == 0
    stdout_only = json.loads(capsys.readouterr().out)
    assert stdout_only["status"] == "ok"
    assert stdout_only["decoded_frames"] == 2


def test_cli_invalid_inputs_return_2_and_write_sanitized_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = load_cli_module()
    states = [MatchUiState.IN_MATCH_HUD]
    pts = [100.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    out = tmp_path / "invalid.json"
    rc = cli.main(
        [
            "--h264",
            str(tmp_path / "missing.h264"),
            "--packets",
            str(jsonl),
            "--out",
            str(out),
        ]
    )
    assert rc == 2
    stdout_payload = json.loads(capsys.readouterr().out)
    out_payload = json.loads(out.read_text(encoding="utf-8"))
    assert stdout_payload == out_payload
    assert out_payload["status"] == "invalid"
    assert out_payload["errors"] == ["h264_unreadable_or_missing"]
    assert out_payload["limitations"]
    assert str(tmp_path) not in out.read_text(encoding="utf-8")
    short_h264 = tmp_path / "short.h264"
    short_h264.write_bytes(h264.read_bytes()[:-1])
    out_mismatch = tmp_path / "mismatch.json"
    rc_mismatch = cli.main(
        [
            "--h264",
            str(short_h264),
            "--packets",
            str(jsonl),
            "--out",
            str(out_mismatch),
        ]
    )
    assert rc_mismatch == 2
    mismatch_payload = json.loads(out_mismatch.read_text(encoding="utf-8"))
    assert mismatch_payload["status"] == "invalid"
    assert mismatch_payload["errors"] == ["packet_size_total_mismatch"]
    capsys.readouterr()
    bad_suffix = tmp_path / "summary.txt"
    rc_suffix = cli.main(
        [
            "--h264",
            str(h264),
            "--packets",
            str(jsonl),
            "--out",
            str(bad_suffix),
        ]
    )
    assert rc_suffix == 2
    suffix_payload = json.loads(capsys.readouterr().out)
    assert suffix_payload["status"] == "invalid"
    assert suffix_payload["errors"] == ["output_path_must_end_with_json"]
    assert not bad_suffix.exists()
    garbage = tmp_path / "garbage.h264"
    garbage.write_bytes(b"\x00" * h264.stat().st_size)
    capsys.readouterr()
    rc_garbage = cli.main(
        ["--h264", str(garbage), "--packets", str(jsonl)]
    )
    assert rc_garbage == 2
    garbage_payload = json.loads(capsys.readouterr().out)
    assert garbage_payload["status"] == "invalid"
    assert garbage_payload["errors"][0] in {
        "decode_error",
        "decoded_frame_count_mismatch",
        "no_decoded_frames",
    }
    capsys.readouterr()
    cli_writer = load_cli_module()

    def fake_core(
        h264_arg: Any,
        packets_arg: Any,
        *,
        with_motion: bool = False,
    ) -> MatchObservationSummary:
        return analyze_match_capture(
            h264_arg,
            packets_arg,
            with_motion=with_motion,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )

    def failing_writer(*_args: Any, **_kwargs: Any) -> None:
        raise ReviewValidationError(("forced_write_failure",))

    monkeypatch.setattr(cli_writer, "analyze_match_capture", fake_core)
    monkeypatch.setattr(cli_writer, "write_json_file", failing_writer)
    fail_out = tmp_path / "fail.json"
    rc_fail = cli_writer.main(
        [
            "--h264",
            str(h264),
            "--packets",
            str(jsonl),
            "--out",
            str(fail_out),
        ]
    )
    assert rc_fail == 2
    fail_payload = json.loads(capsys.readouterr().out)
    assert fail_payload["status"] == "invalid"
    assert fail_payload["errors"] == ["output_write_failed"]
    assert not fail_out.exists()


def test_segment_transition_and_invalid_summary_models_validate_contracts() -> (
    None
):
    segment_data: dict[str, Any] = {
        "state": "in_match_hud",
        "start_frame": 0,
        "end_frame": 2,
        "frame_count": 2,
        "start_pts_ms": 100.0,
        "end_pts_ms": 140.0,
        "start_elapsed_ms": 0.0,
        "end_elapsed_ms": 40.0,
        "duration_ms": 40.0,
        "confidence_min": 0.6,
        "confidence_mean": 0.7,
        "confidence_max": 0.8,
        "reasons": ("hud_layout_matched",),
        "unresolved": False,
    }
    segment = MatchCaptureSegment.model_validate(segment_data)
    assert segment.state is MatchUiState.IN_MATCH_HUD
    for override in [
        {"end_frame": 0},
        {"frame_count": 1},
        {"end_pts_ms": 50.0},
        {"confidence_min": -0.1},
        {"confidence_max": 1.1},
        {"start_elapsed_ms": -1.0},
        {"duration_ms": -0.1},
        {"extra": 1},
    ]:
        with pytest.raises(ValidationError):
            MatchCaptureSegment.model_validate(
                {**segment_data, **override}
            )
    with pytest.raises(ValidationError):
        segment.frame_count = 9  # type: ignore[misc]
    transition_data: dict[str, Any] = {
        "from_state": "unknown",
        "to_state": "in_match_hud",
        "from_frame": 0,
        "to_frame": 1,
        "from_pts_ms": 0.0,
        "to_pts_ms": 10.0,
        "from_elapsed_ms": 0.0,
        "to_elapsed_ms": 10.0,
        "gap_ms": 10.0,
    }
    transition = MatchStateTransition.model_validate(transition_data)
    assert transition.to_state is MatchUiState.IN_MATCH_HUD
    for override in [{"gap_ms": -1.0}, {"from_frame": -1}, {"extra": 1}]:
        with pytest.raises(ValidationError):
            MatchStateTransition.model_validate(
                {**transition_data, **override}
            )
    with pytest.raises(ValidationError):
        MotionValueStats(
            count=-1,
            min=0.0,
            p50=0.0,
            mean=0.0,
            p95=0.0,
            max=0.0,
        )
    with pytest.raises(ValidationError):
        BodyMotionSummary(
            evaluated_pairs=0,
            valid_pairs=0,
            invalid_pairs=0,
            valid_rate=1.5,
            zero_motion_pairs=0,
            nonzero_motion_pairs=0,
            reason_counts={},
            direction_counts={},
        )
    invalid = build_invalid_match_summary([])
    assert invalid.status == "invalid"
    assert invalid.errors == ("match_capture_invalid",)
    assert invalid.schema_version == SCHEMA_VERSION
    assert invalid.limitations
    assert set(invalid.model_dump(mode="json")) == {
        "schema_version",
        "status",
        "errors",
        "limitations",
    }
    with pytest.raises(ValidationError):
        InvalidMatchObservationSummary(errors=())
    with pytest.raises(ValidationError):
        invalid.errors = ("changed",)  # type: ignore[misc]
    assert MatchCaptureError([]).errors == ("match_capture_invalid",)
    assert MatchCaptureError(["a", "", "b"]).errors == ("a", "b")


def test_committed_summary_matches_m6b_and_m6d_benchmarks() -> None:
    e7 = load_strict_json(E7_JSON)
    m6b = load_strict_json(M6B_JSON)
    m6d = load_strict_json(M6D_JSON)
    assert set(e7) == EXPECTED_SUMMARY_KEYS
    assert e7["schema_version"] == SCHEMA_VERSION
    assert e7["status"] == "ok"
    assert e7["h264_bytes"] == 20511005
    assert (
        e7["packet_count"],
        e7["config_packet_count"],
        e7["frame_packet_count"],
        e7["keyframe_packet_count"],
        e7["decoded_frames"],
    ) == (1775, 1, 1774, 2, 1774)
    assert e7["first_pts_ms"] == 546870.549
    assert e7["last_pts_ms"] == 607712.622
    assert e7["total_span_ms"] == 60842.073
    assert e7["state_counts"] == {
        "in_match_hud": 607,
        "result_or_overlay": 821,
        "loading_or_menu": 130,
        "unknown": 216,
    }
    segments = e7["segments"]
    assert [segment["state"] for segment in segments] == [
        "unknown",
        "loading_or_menu",
        "unknown",
        "in_match_hud",
        "result_or_overlay",
    ]
    assert [
        (segment["start_frame"], segment["end_frame"], segment["frame_count"])
        for segment in segments
    ] == [
        (0, 197, 197),
        (197, 327, 130),
        (327, 346, 19),
        (346, 953, 607),
        (953, 1774, 821),
    ]
    assert [segment["unresolved"] for segment in segments] == [
        True,
        False,
        True,
        False,
        False,
    ]
    hud = segments[3]
    assert hud["start_elapsed_ms"] == 12844.965
    assert hud["end_elapsed_ms"] == 33402.579
    assert hud["duration_ms"] == 20557.614
    assert (
        hud["confidence_min"],
        hud["confidence_mean"],
        hud["confidence_max"],
    ) == (0.6602, 0.6681, 0.6733)
    result = segments[4]
    assert (
        result["confidence_min"],
        result["confidence_mean"],
        result["confidence_max"],
    ) == (0.6282, 0.6365, 0.649)
    transitions = e7["transitions"]
    assert [
        (
            transition["from_state"],
            transition["to_state"],
            transition["from_frame"],
            transition["to_frame"],
        )
        for transition in transitions
    ] == [
        ("unknown", "loading_or_menu", 196, 197),
        ("loading_or_menu", "unknown", 326, 327),
        ("unknown", "in_match_hud", 345, 346),
        ("in_match_hud", "result_or_overlay", 952, 953),
    ]
    assert [transition["to_elapsed_ms"] for transition in transitions] == [
        7243.548,
        11711.348,
        12844.965,
        33435.083,
    ]
    assert e7["hud_segment_count"] == 1
    assert e7["hud_frames"] == 607
    assert e7["hud_total_duration_ms"] == 20557.614
    assert e7["hud_frame_ratio"] == 0.342165
    assert (
        e7["hud_confidence_min"],
        e7["hud_confidence_mean"],
        e7["hud_confidence_max"],
    ) == (0.6602, 0.6681, 0.6733)
    assert e7["result_segment_count"] == 1
    assert e7["result_frames"] == 821
    assert (
        e7["result_start_frame"],
        e7["result_start_pts_ms"],
        e7["result_start_elapsed_ms"],
    ) == (953, 580305.632, 33435.083)
    assert (
        e7["result_end_frame"],
        e7["result_end_pts_ms"],
        e7["result_end_elapsed_ms"],
    ) == (1774, 607712.622, 60842.073)
    assert (
        e7["loading_or_menu_frames"],
        e7["unknown_frames"],
        e7["other_frames"],
    ) == (130, 216, 346)
    assert (e7["known_state_frames"], e7["known_state_ratio"]) == (
        1558,
        0.878241,
    )
    metrics = m6b["metrics"]
    assert e7["hud_frames"] == metrics["hud_visual_frames"] == 607
    assert e7["hud_frames"] == metrics["hud_accepted"] == 607
    assert metrics["hud_core_606_accepted"] == 606
    assert metrics["false_hud_on_result"] == 0
    assert metrics["false_hud_on_other"] == 0
    assert e7["result_frames"] == metrics["result_frames"] == 821
    assert e7["result_frames"] == metrics["result_detected_as_result"] == 821
    assert e7["other_frames"] == metrics["other_frames"] == 346
    for key in ("min", "mean", "max"):
        assert e7[f"hud_confidence_{key}"] == metrics["hud_confidence"][key]
        assert result[f"confidence_{key}"] == metrics["result_confidence"][key]
    motion = e7["body_motion"]
    assert e7["motion_enabled"] is True
    assert motion["claim_scope"] == "background_translation_only"
    assert motion["evaluated_pairs"] == 606
    assert motion["valid_pairs"] == 583
    assert motion["invalid_pairs"] == 23
    assert motion["valid_rate"] == 0.962046
    assert motion["zero_motion_pairs"] == 569
    assert motion["nonzero_motion_pairs"] == 14
    hud_bench = m6d["segments"]["hud_hud"]
    assert motion["evaluated_pairs"] == hud_bench["pairs"]
    assert motion["valid_pairs"] == hud_bench["valid"]
    assert motion["invalid_pairs"] == hud_bench["invalid"]
    assert motion["valid_rate"] == hud_bench["valid_rate"]
    assert motion["zero_motion_pairs"] == hud_bench["valid_zero_motion_pairs"]
    assert (
        motion["nonzero_motion_pairs"]
        == hud_bench["valid_nonzero_motion_pairs"]
    )
    assert motion["direction_counts"] == hud_bench["valid_direction_counts"]
    bench_reasons = {
        key: value
        for key, value in hud_bench["reason_counts"].items()
        if key != "ok"
    }
    assert motion["reason_counts"] == bench_reasons == {
        "low_correlation": 17,
        "scene_change_or_low_similarity": 6,
    }
    for component in ("dx_px", "dy_px", "magnitude_px"):
        assert motion[component]["count"] == hud_bench[component]["count"]
        for stat in ("min", "p50", "mean", "p95", "max"):
            assert motion[component][stat] == hud_bench[component][stat]
    raw = E7_JSON.read_text(encoding="utf-8")
    assert "match3_capture.h264" not in raw
    assert "match3_capture_packets" not in raw
    assert "D:\\" not in raw
    assert "C:\\" not in raw
    assert "SECRET" not in raw
    forbidden_keys = {
        "frame_bgr",
        "raw",
        "raw_bytes",
        "image",
        "images",
        "uid",
        "nickname",
        "path",
        "h264_path",
        "packets_path",
        "coordinates",
        "entities",
    }
    for key in all_json_keys(e7):
        assert key not in forbidden_keys


def test_real_run3_conditional_smoke_against_m6b_benchmark() -> None:
    h264 = IGNORED_RUN3 / H264_NAME
    packets = IGNORED_RUN3 / PACKETS_NAME
    if not (h264.is_file() and packets.is_file()):
        pytest.skip("ignored M6A run3 capture not available")
    summary = analyze_match_capture(h264, packets)
    e7 = load_strict_json(E7_JSON)
    assert summary.status == "ok"
    assert summary.decoded_frames == e7["decoded_frames"] == 1774
    assert summary.state_counts == e7["state_counts"]
    assert [(s.start_frame, s.end_frame) for s in summary.segments] == [
        (0, 197),
        (197, 327),
        (327, 346),
        (346, 953),
        (953, 1774),
    ]
    assert [transition.to_frame for transition in summary.transitions] == [
        197,
        327,
        346,
        953,
    ]
    assert summary.hud_total_duration_ms == e7["hud_total_duration_ms"]
    assert summary.hud_total_duration_ms == 20557.614
    assert (
        summary.hud_confidence_min,
        summary.hud_confidence_mean,
        summary.hud_confidence_max,
    ) == (0.6602, 0.6681, 0.6733)
    assert (
        summary.result_start_frame,
        summary.result_start_pts_ms,
        summary.result_start_elapsed_ms,
    ) == (953, 580305.632, 33435.083)
    assert (
        summary.result_end_frame,
        summary.result_end_pts_ms,
        summary.result_end_elapsed_ms,
    ) == (1774, 607712.622, 60842.073)
    assert summary.other_frames == 346
    assert summary.known_state_ratio == 0.878241
    assert summary.motion_enabled is False
    assert summary.body_motion is None
    dumped = summary.model_dump(mode="json")
    for key in EXPECTED_SUMMARY_KEYS - {
        "motion_enabled",
        "body_motion",
        "limitations",
    }:
        assert dumped[key] == e7[key]


def test_analyzer_and_cli_have_no_device_network_action_or_llm_imports() -> None:
    forbidden_prefixes = (
        "qiuqiu.device",
        "qiuqiu.control",
        "qiuqiu.voice",
        "qiuqiu.llm",
        "qiuqiu.world",
        "socket",
        "subprocess",
        "requests",
        "httpx",
        "urllib",
        "http",
        "adb",
        "scrcpy",
        "openai",
        "anthropic",
        "av",
        "cv2",
    )
    forbidden_calls = {
        "system",
        "popen",
        "Popen",
        "urlopen",
        "eval",
        "exec",
        "compile",
    }
    for path in (CORE_MODULE, CLI_PATH):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        calls: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    calls.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    calls.add(node.func.attr)
        for module_name in imported:
            assert not module_name.startswith(forbidden_prefixes), (
                f"{path.name} imports forbidden module {module_name}"
            )
        assert not (calls & forbidden_calls), (
            f"{path.name} calls forbidden helpers {calls & forbidden_calls}"
        )


def test_analysis_runs_with_network_and_subprocess_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    states = [MatchUiState.LOADING_OR_MENU, MatchUiState.IN_MATCH_HUD]
    pts = [500.0, 600.0]
    h264, jsonl, _packets, _classifier, _decoder = build_fixture(
        tmp_path,
        states,
        pts,
    )
    cli = load_cli_module()

    def fake_core(
        h264_arg: Any,
        packets_arg: Any,
        *,
        with_motion: bool = False,
    ) -> MatchObservationSummary:
        return analyze_match_capture(
            h264_arg,
            packets_arg,
            with_motion=with_motion,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )

    monkeypatch.setattr(cli, "analyze_match_capture", fake_core)
    original_socket = socket.socket
    original_popen = subprocess.Popen
    original_run = subprocess.run
    original_sleep = time.sleep

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network/subprocess/sleep must not be used")

    try:
        socket.socket = forbidden  # type: ignore[misc, assignment]
        subprocess.Popen = forbidden  # type: ignore[misc, assignment]
        subprocess.run = forbidden  # type: ignore[misc, assignment]
        time.sleep = forbidden  # type: ignore[misc, assignment]
        summary = analyze_match_capture(
            h264,
            jsonl,
            classifier=make_classifier(states),
            frame_decoder=make_decoder(),
        )
        assert summary.decoded_frames == 2
        rc = cli.main(
            [
                "--h264",
                str(h264),
                "--packets",
                str(jsonl),
                "--out",
                str(tmp_path / "blocked.json"),
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "ok"
        assert payload["decoded_frames"] == 2
    finally:
        socket.socket = original_socket  # type: ignore[misc]
        subprocess.Popen = original_popen  # type: ignore[misc]
        subprocess.run = original_run  # type: ignore[misc]
        time.sleep = original_sleep  # type: ignore[misc]
