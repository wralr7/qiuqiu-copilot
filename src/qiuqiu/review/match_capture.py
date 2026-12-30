"""Offline H.264 + packet-timeline analyzer for E7 match observation summaries.

The analyzer is strictly offline and read-only:

* It reads an ignored raw Annex-B H.264 capture and a packet metadata JSONL
  (or explicit packet metadata objects), validates packet order, flag
  consistency, byte-size totals against the H.264 file length, and strictly
  increasing non-config PTS. Config packets never produce picture frames.
* Frames are decoded through the existing strict ``H264FrameDecoder`` (PyAV)
  with external timestamps ``pts_us / 1000.0`` from non-config packets; no
  frame rate is guessed and decoded frames must correspond 1:1 with non-config
  packets.
* Every decoded frame is classified with M6B
  ``ConservativeMatchStateClassifier`` (injectable classifier/config), then
  consecutive states are grouped into half-open segments. Optional M6D
  background translation statistics are computed only for adjacent
  high-confidence HUD frames and are explicitly *not* character displacement.
* Summary JSON contains only aggregate state/segment/confidence/motion counts;
  it never contains raw images, paths, UID, nicknames, entity coordinates or
  guessed weight/mode/identity/rank fields. Unknown fields stay unknown.
* Any malformed timeline, size mismatch, PTS duplicate/regression, decode
  failure, frame count/timestamp/index mismatch or classifier failure raises
  ``MatchCaptureError``; the CLI writes a sanitized ``status="invalid"``
  summary and exits non-zero. Empty/all-UNKNOWN but structurally valid captures
  are reported honestly.
"""

from __future__ import annotations

import itertools
import json
import math
import statistics
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from qiuqiu.vision.match_state import (
    ConservativeMatchStateClassifier,
    MatchStateConfig,
    MatchStateObservation,
    MatchUiState,
)
from qiuqiu.vision.playfield_motion import (
    MotionEstimate,
    PlayfieldMotionConfig,
    estimate_playfield_motion,
)
from qiuqiu.vision.video_decode import DecodedFrame, iter_h264_file

__all__ = [
    "SCHEMA_VERSION",
    "BodyMotionSummary",
    "CapturePacket",
    "InvalidMatchObservationSummary",
    "MatchCaptureError",
    "MatchCaptureSegment",
    "MatchObservationSummary",
    "MatchStateTransition",
    "MotionValueStats",
    "analyze_match_capture",
    "build_invalid_match_summary",
    "load_capture_packets",
    "validate_capture_packets",
]

SCHEMA_VERSION = "m6e-match-observation-v1"

_LIMITATIONS_BASE: tuple[str, ...] = (
    "仅页面级状态分段与聚合摘要；不检测实体、球体、玩家、队友/敌人、UID、昵称或坐标。",
    "不读取或推断模式、体重/分数、段位积分、死亡原因、赛季、内吐或技巧评级；这些字段保持 unknown。",
    "自动状态摘要不替代 E5 双标注、人工复核或技巧验证/授权。",
    "固定 1920×1080 / 0 旋转 clean-E0 观察；其他分辨率/皮肤/主题/版本/模式未验证。",
    "状态为空或 UNKNOWN 时如实报告，不推断屏外或隐藏信息。",
)
_UNKNOWN_ITEMS: tuple[str, ...] = (
    "mode",
    "weight_or_score",
    "entities_or_players",
    "uid_or_nickname",
    "rank_points_or_skill_rating",
    "death_cause",
    "character_displacement",
)


class MatchCaptureError(ValueError):
    """Fail-closed capture analysis error with sanitized error codes."""

    def __init__(self, errors: Sequence[str]) -> None:
        cleaned = tuple(str(item) for item in errors if str(item))
        self.errors: tuple[str, ...] = cleaned or ("match_capture_invalid",)
        super().__init__("; ".join(self.errors))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite_number(value: Any) -> float:
    if not _is_number(value):
        raise ValueError("must be a finite number")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("must be a finite number")
    return converted


class CapturePacket(BaseModel):
    """One capture packet metadata row (scrcpy video packet timeline)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    index: int
    pts_us: int
    size: int
    is_config: bool
    is_key_frame: bool
    header_elapsed_ms: float | None = None
    payload_done_elapsed_ms: float | None = None

    @field_validator("index", "pts_us", "size", mode="before")
    @classmethod
    def _strict_ints(cls, value: Any) -> int:
        if type(value) is not int:
            raise ValueError("must be an integer")
        return value

    @field_validator("is_config", "is_key_frame", mode="before")
    @classmethod
    def _strict_bools(cls, value: Any) -> bool:
        if type(value) is not bool:
            raise ValueError("must be a boolean")
        return value

    @field_validator("header_elapsed_ms", "payload_done_elapsed_ms", mode="before")
    @classmethod
    def _optional_numbers(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _finite_number(value)

    @model_validator(mode="after")
    def _validate_packet(self) -> CapturePacket:
        if self.index < 0:
            raise ValueError("index must be >= 0")
        if self.pts_us < 0:
            raise ValueError("pts_us must be >= 0")
        if self.size <= 0:
            raise ValueError("size must be > 0")
        if self.is_config and self.is_key_frame:
            raise ValueError("config packet cannot also be a key frame")
        if self.header_elapsed_ms is not None and self.header_elapsed_ms < 0.0:
            raise ValueError("header_elapsed_ms must be >= 0")
        if (
            self.payload_done_elapsed_ms is not None
            and self.payload_done_elapsed_ms < 0.0
        ):
            raise ValueError("payload_done_elapsed_ms must be >= 0")
        return self


def _strict_json_loads(line: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_token: str) -> Any:
        raise ValueError("non_finite_json_constant")

    def parse_finite(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non_finite_json_number")
        return value

    try:
        return json.loads(
            line,
            object_pairs_hook=reject_duplicates,
            parse_constant=reject_constant,
            parse_float=parse_finite,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise MatchCaptureError(("packets_invalid_json",)) from exc


def load_capture_packets(path: str | Path) -> tuple[CapturePacket, ...]:
    """Read strict packet JSONL (blank lines ignored; duplicates/nonfinite rejected)."""

    packet_path = Path(path)
    try:
        text = packet_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise MatchCaptureError(("packets_invalid_utf8",)) from exc
    except OSError as exc:
        raise MatchCaptureError(("packets_unreadable",)) from exc
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise MatchCaptureError(("packets_empty",))
    packets: list[CapturePacket] = []
    for line_number, line in enumerate(lines, start=1):
        data = _strict_json_loads(line)
        if not isinstance(data, dict):
            raise MatchCaptureError((f"packet_not_object_line_{line_number}",))
        try:
            packets.append(CapturePacket.model_validate(data))
        except ValidationError as exc:
            raise MatchCaptureError(
                (f"packet_metadata_invalid_line_{line_number}",)
            ) from exc
    return tuple(packets)


def _coerce_packets(
    packets: str | Path | Sequence[CapturePacket | Mapping[str, Any]],
) -> tuple[CapturePacket, ...]:
    if isinstance(packets, (str, Path)):
        return load_capture_packets(packets)
    if isinstance(packets, (bytes, bytearray)) or not isinstance(packets, Sequence):
        raise MatchCaptureError(("packets_invalid_input",))
    converted: list[CapturePacket] = []
    for position, item in enumerate(packets):
        if isinstance(item, CapturePacket):
            converted.append(item)
        elif isinstance(item, Mapping):
            try:
                converted.append(CapturePacket.model_validate(dict(item)))
            except ValidationError as exc:
                raise MatchCaptureError(
                    (f"packet_metadata_invalid_item_{position}",)
                ) from exc
        else:
            raise MatchCaptureError((f"packet_metadata_invalid_item_{position}",))
    if not converted:
        raise MatchCaptureError(("packets_empty",))
    return tuple(converted)


def validate_capture_packets(
    packets: Sequence[CapturePacket],
    h264_size: int,
) -> tuple[tuple[CapturePacket, ...], tuple[CapturePacket, ...]]:
    """Validate order/flags/size/PTS and return (all_packets, frame_packets)."""

    if not packets:
        raise MatchCaptureError(("packets_empty",))
    if type(h264_size) is not int or h264_size <= 0:
        raise MatchCaptureError(("h264_empty_or_unreadable",))
    if packets[0].index < 0:
        raise MatchCaptureError(("packet_index_invalid",))
    expected_index = packets[0].index
    for position, packet in enumerate(packets):
        if packet.index != expected_index:
            raise MatchCaptureError((f"packet_index_not_sequential_at_{position}",))
        expected_index += 1
        if packet.is_config and packet.is_key_frame:
            raise MatchCaptureError(("packet_config_keyframe_conflict",))
    total_size = sum(packet.size for packet in packets)
    if total_size != h264_size:
        raise MatchCaptureError(("packet_size_total_mismatch",))
    frame_packets = tuple(packet for packet in packets if not packet.is_config)
    if not frame_packets:
        raise MatchCaptureError(("no_frame_packets",))
    previous_pts: int | None = None
    for packet in frame_packets:
        if previous_pts is not None:
            if packet.pts_us == previous_pts:
                raise MatchCaptureError(("duplicate_frame_pts",))
            if packet.pts_us < previous_pts:
                raise MatchCaptureError(("regressed_frame_pts",))
        previous_pts = packet.pts_us
    return tuple(packets), frame_packets


class MatchCaptureSegment(BaseModel):
    """Maximal consecutive same-state segment; frame range is half-open."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    state: MatchUiState
    start_frame: int = Field(ge=0)
    end_frame: int = Field(ge=1)
    frame_count: int = Field(ge=1)
    start_pts_ms: float = Field(ge=0.0)
    end_pts_ms: float = Field(ge=0.0)
    start_elapsed_ms: float = Field(ge=0.0)
    end_elapsed_ms: float = Field(ge=0.0)
    duration_ms: float = Field(ge=0.0)
    confidence_min: float = Field(ge=0.0, le=1.0)
    confidence_mean: float = Field(ge=0.0, le=1.0)
    confidence_max: float = Field(ge=0.0, le=1.0)
    reasons: tuple[str, ...]
    unresolved: bool

    @model_validator(mode="after")
    def _check_segment(self) -> MatchCaptureSegment:
        if self.start_frame < 0 or self.end_frame <= self.start_frame:
            raise ValueError("segment requires non-empty half-open frame range")
        if self.frame_count != self.end_frame - self.start_frame:
            raise ValueError("frame_count must equal end_frame - start_frame")
        if self.end_pts_ms < self.start_pts_ms:
            raise ValueError("end_pts_ms must be >= start_pts_ms")
        return self


class MatchStateTransition(BaseModel):
    """One state-change boundary between adjacent maximal segments."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    from_state: MatchUiState
    to_state: MatchUiState
    from_frame: int = Field(ge=0)
    to_frame: int = Field(ge=0)
    from_pts_ms: float = Field(ge=0.0)
    to_pts_ms: float = Field(ge=0.0)
    from_elapsed_ms: float = Field(ge=0.0)
    to_elapsed_ms: float = Field(ge=0.0)
    gap_ms: float = Field(ge=0.0)


class MotionValueStats(BaseModel):
    """Descriptive statistics for one motion component over valid HUD pairs."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    count: int = Field(ge=0)
    min: float
    p50: float
    mean: float
    p95: float
    max: float


class BodyMotionSummary(BaseModel):
    """Optional M6D background-translation statistics on HUD-adjacent pairs."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    claim_scope: Literal["background_translation_only"] = (
        "background_translation_only"
    )
    evaluated_pairs: int = Field(ge=0)
    valid_pairs: int = Field(ge=0)
    invalid_pairs: int = Field(ge=0)
    valid_rate: float = Field(ge=0.0, le=1.0)
    zero_motion_pairs: int = Field(ge=0)
    nonzero_motion_pairs: int = Field(ge=0)
    reason_counts: dict[str, int]
    dx_px: MotionValueStats | None = None
    dy_px: MotionValueStats | None = None
    magnitude_px: MotionValueStats | None = None
    direction_counts: dict[str, int]


class MatchObservationSummary(BaseModel):
    """Immutable sanitized aggregate E7 observation summary for one capture."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["m6e-match-observation-v1"] = SCHEMA_VERSION
    status: Literal["ok"] = "ok"
    h264_bytes: int = Field(gt=0)
    packet_count: int = Field(ge=0)
    config_packet_count: int = Field(ge=0)
    frame_packet_count: int = Field(ge=0)
    keyframe_packet_count: int = Field(ge=0)
    decoded_frames: int = Field(gt=0)
    first_pts_ms: float = Field(ge=0.0)
    last_pts_ms: float = Field(ge=0.0)
    total_span_ms: float = Field(ge=0.0)
    segments: tuple[MatchCaptureSegment, ...]
    transitions: tuple[MatchStateTransition, ...]
    state_counts: dict[str, int]
    hud_segment_count: int = Field(ge=0)
    hud_frames: int = Field(ge=0)
    hud_total_duration_ms: float = Field(ge=0.0)
    hud_frame_ratio: float = Field(ge=0.0, le=1.0)
    hud_confidence_min: float | None
    hud_confidence_mean: float | None
    hud_confidence_max: float | None
    result_segment_count: int = Field(ge=0)
    result_frames: int = Field(ge=0)
    result_start_frame: int | None
    result_start_pts_ms: float | None
    result_start_elapsed_ms: float | None
    result_end_frame: int | None
    result_end_pts_ms: float | None
    result_end_elapsed_ms: float | None
    loading_or_menu_frames: int = Field(ge=0)
    unknown_frames: int = Field(ge=0)
    other_frames: int = Field(ge=0)
    known_state_frames: int = Field(ge=0)
    known_state_ratio: float = Field(ge=0.0, le=1.0)
    unknown_items: tuple[str, ...]
    limitations: tuple[str, ...]
    motion_enabled: bool
    body_motion: BodyMotionSummary | None = None


class InvalidMatchObservationSummary(BaseModel):
    """Sanitized fail-closed summary written when analysis cannot proceed."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["m6e-match-observation-v1"] = SCHEMA_VERSION
    status: Literal["invalid"] = "invalid"
    errors: tuple[str, ...] = Field(min_length=1)
    limitations: tuple[str, ...] = _LIMITATIONS_BASE


def build_invalid_match_summary(
    errors: Sequence[str],
) -> InvalidMatchObservationSummary:
    cleaned = tuple(str(item) for item in errors if str(item)) or (
        "match_capture_invalid",
    )
    return InvalidMatchObservationSummary(errors=cleaned)


def _stats(values: list[float]) -> MotionValueStats | None:
    if not values:
        return None
    ordered = sorted(values)
    position = 0.95 * (len(ordered) - 1)
    lower = int(position)
    upper = min(len(ordered) - 1, lower + 1)
    weight = position - lower
    p95 = (
        ordered[lower]
        if lower == upper
        else ordered[lower] * (1.0 - weight) + ordered[upper] * weight
    )
    return MotionValueStats(
        count=len(ordered),
        min=round(ordered[0], 3),
        p50=round(float(statistics.median(ordered)), 3),
        mean=round(float(statistics.mean(ordered)), 3),
        p95=round(p95, 3),
        max=round(ordered[-1], 3),
    )


def _summarize_motion(estimates: list[MotionEstimate]) -> BodyMotionSummary:
    valid = [item for item in estimates if item.valid]
    zero = [
        item
        for item in valid
        if item.magnitude_px is not None and item.magnitude_px == 0.0
    ]
    nonzero = [
        item
        for item in valid
        if item.magnitude_px is not None and item.magnitude_px > 0.0
    ]
    reason_counts = Counter(
        item.reason.value for item in estimates if not item.valid
    )
    direction_counts = Counter(
        item.direction_label for item in valid if item.direction_label is not None
    )
    return BodyMotionSummary(
        evaluated_pairs=len(estimates),
        valid_pairs=len(valid),
        invalid_pairs=len(estimates) - len(valid),
        valid_rate=(
            round(len(valid) / len(estimates), 6) if estimates else 0.0
        ),
        zero_motion_pairs=len(zero),
        nonzero_motion_pairs=len(nonzero),
        reason_counts=dict(sorted(reason_counts.items())),
        dx_px=_stats(
            [float(item.dx_px) for item in valid if item.dx_px is not None]
        ),
        dy_px=_stats(
            [float(item.dy_px) for item in valid if item.dy_px is not None]
        ),
        magnitude_px=_stats(
            [
                float(item.magnitude_px)
                for item in valid
                if item.magnitude_px is not None
            ]
        ),
        direction_counts=dict(sorted(direction_counts.items())),
    )


def _build_segments(
    records: list[tuple[MatchUiState, float, str, float]],
    first_pts_ms: float,
) -> tuple[tuple[MatchCaptureSegment, ...], tuple[MatchStateTransition, ...]]:
    segments: list[MatchCaptureSegment] = []
    start = 0
    while start < len(records):
        state = records[start][0]
        end = start + 1
        while end < len(records) and records[end][0] is state:
            end += 1
        slice_records = records[start:end]
        confidences = [item[1] for item in slice_records]
        start_pts = slice_records[0][3]
        end_pts = slice_records[-1][3]
        segments.append(
            MatchCaptureSegment(
                state=state,
                start_frame=start,
                end_frame=end,
                frame_count=end - start,
                start_pts_ms=round(start_pts, 3),
                end_pts_ms=round(end_pts, 3),
                start_elapsed_ms=round(start_pts - first_pts_ms, 3),
                end_elapsed_ms=round(end_pts - first_pts_ms, 3),
                duration_ms=round(end_pts - start_pts, 3),
                confidence_min=round(min(confidences), 4),
                confidence_mean=round(float(statistics.mean(confidences)), 4),
                confidence_max=round(max(confidences), 4),
                reasons=tuple(sorted({item[2] for item in slice_records})),
                unresolved=state is MatchUiState.UNKNOWN,
            )
        )
        start = end
    transitions = tuple(
        MatchStateTransition(
            from_state=previous.state,
            to_state=following.state,
            from_frame=previous.end_frame - 1,
            to_frame=following.start_frame,
            from_pts_ms=previous.end_pts_ms,
            to_pts_ms=following.start_pts_ms,
            from_elapsed_ms=previous.end_elapsed_ms,
            to_elapsed_ms=following.start_elapsed_ms,
            gap_ms=round(
                following.start_pts_ms - previous.end_pts_ms, 3
            ),
        )
        for previous, following in itertools.pairwise(segments)
    )
    return tuple(segments), transitions


def _default_frame_decoder(
    h264_path: Path, timestamps_ms: Sequence[float]
) -> Iterable[DecodedFrame]:
    return iter_h264_file(h264_path, timestamps_ms=timestamps_ms, strict=True)


def analyze_match_capture(
    h264_path: str | Path,
    packets: str | Path | Sequence[CapturePacket | Mapping[str, Any]],
    *,
    classifier: Any | None = None,
    match_config: MatchStateConfig | None = None,
    with_motion: bool = False,
    motion_config: PlayfieldMotionConfig | None = None,
    frame_decoder: Callable[
        [Path, Sequence[float]], Iterable[DecodedFrame]
    ]
    | None = None,
) -> MatchObservationSummary:
    """Decode/segment one capture and return a sanitized E7 summary.

    All structural failures raise ``MatchCaptureError``; no partial summary is
    returned. Decoder frames are expected 1:1 with non-config packets and their
    timestamps must equal ``pts_us / 1000.0``. ``frame_decoder`` is injectable
    for offline tests (default: strict ``H264FrameDecoder``).
    """

    if type(with_motion) is not bool:
        raise TypeError("with_motion must be a bool")
    if classifier is None:
        if match_config is not None and not isinstance(
            match_config, MatchStateConfig
        ):
            raise TypeError("match_config must be a MatchStateConfig or None")
        resolved_classifier: Any = ConservativeMatchStateClassifier(match_config)
    else:
        if not callable(getattr(classifier, "observe", None)):
            raise TypeError(
                "classifier must implement observe(frame_bgr, timestamp_ms)"
            )
        resolved_classifier = classifier
    if motion_config is None:
        resolved_motion = PlayfieldMotionConfig()
    elif isinstance(motion_config, PlayfieldMotionConfig):
        resolved_motion = motion_config
    else:
        raise TypeError("motion_config must be a PlayfieldMotionConfig or None")
    if frame_decoder is None:
        decoder: Callable[[Path, Sequence[float]], Iterable[DecodedFrame]] = (
            _default_frame_decoder
        )
    elif callable(frame_decoder):
        decoder = frame_decoder
    else:
        raise TypeError("frame_decoder must be callable or None")

    h264 = Path(h264_path)
    try:
        h264_stat = h264.stat()
    except OSError as exc:
        raise MatchCaptureError(("h264_unreadable_or_missing",)) from exc
    if not h264.is_file():
        raise MatchCaptureError(("h264_unreadable_or_missing",))
    h264_size = int(h264_stat.st_size)
    all_packets = _coerce_packets(packets)
    validated_packets, frame_packets = validate_capture_packets(
        all_packets, h264_size
    )
    timestamps = tuple(packet.pts_us / 1000.0 for packet in frame_packets)
    first_pts_ms = timestamps[0]

    records: list[tuple[MatchUiState, float, str, float]] = []
    motion_estimates: list[MotionEstimate] = []
    previous_bgr: np.ndarray | None = None
    previous_state: MatchUiState | None = None
    decoded_count = 0

    try:
        try:
            iterator = iter(decoder(h264, timestamps))
        except Exception as exc:
            raise MatchCaptureError(("decode_error",)) from exc
        try:
            for frame in iterator:
                if decoded_count >= len(frame_packets):
                    raise MatchCaptureError(("decoded_frame_count_exceeded",))
                if not isinstance(frame, DecodedFrame):
                    raise MatchCaptureError(("invalid_decoded_frame",))
                expected_pts = timestamps[decoded_count]
                if frame.index != decoded_count:
                    raise MatchCaptureError(("frame_index_mismatch",))
                if not math.isclose(
                    float(frame.timestamp_ms),
                    expected_pts,
                    rel_tol=0.0,
                    abs_tol=1e-6,
                ):
                    raise MatchCaptureError(("frame_timestamp_mismatch",))
                if (
                    not isinstance(frame.bgr, np.ndarray)
                    or frame.bgr.dtype != np.uint8
                    or frame.bgr.ndim != 3
                    or frame.bgr.shape[2] != 3
                ):
                    raise MatchCaptureError(("invalid_decoded_frame",))
                try:
                    observation = resolved_classifier.observe(
                        frame.bgr, expected_pts
                    )
                except Exception as exc:
                    raise MatchCaptureError(("classifier_error",)) from exc
                if not isinstance(observation, MatchStateObservation):
                    raise MatchCaptureError(("invalid_observation",))
                if not math.isclose(
                    float(observation.timestamp_ms),
                    expected_pts,
                    rel_tol=0.0,
                    abs_tol=1e-6,
                ):
                    raise MatchCaptureError(("observation_timestamp_mismatch",))
                records.append(
                    (
                        observation.state,
                        float(observation.confidence),
                        observation.reason.value,
                        expected_pts,
                    )
                )
                if (
                    with_motion
                    and previous_bgr is not None
                    and previous_state is MatchUiState.IN_MATCH_HUD
                    and observation.state is MatchUiState.IN_MATCH_HUD
                ):
                    motion_estimates.append(
                        estimate_playfield_motion(
                            previous_bgr,
                            frame.bgr,
                            round(expected_pts),
                            resolved_motion,
                        )
                    )
                previous_bgr = frame.bgr if with_motion else None
                previous_state = observation.state
                decoded_count += 1
        except MatchCaptureError:
            raise
        except Exception as exc:
            raise MatchCaptureError(("decode_error",)) from exc
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                close()
    finally:
        previous_bgr = None

    if decoded_count != len(frame_packets):
        raise MatchCaptureError(("decoded_frame_count_mismatch",))
    if decoded_count == 0 or not records:
        raise MatchCaptureError(("no_decoded_frames",))

    segments, transitions = _build_segments(records, first_pts_ms)
    counts = Counter(record[0] for record in records)
    state_counts = {
        state.value: int(counts.get(state, 0)) for state in MatchUiState
    }
    hud_frames = state_counts[MatchUiState.IN_MATCH_HUD.value]
    result_frames = state_counts[MatchUiState.RESULT_OR_OVERLAY.value]
    loading_frames = state_counts[MatchUiState.LOADING_OR_MENU.value]
    unknown_frames = state_counts[MatchUiState.UNKNOWN.value]
    other_frames = loading_frames + unknown_frames
    known_state_frames = decoded_count - unknown_frames
    total_span_ms = round(timestamps[-1] - first_pts_ms, 3)

    hud_segments = [
        segment
        for segment in segments
        if segment.state is MatchUiState.IN_MATCH_HUD
    ]
    result_segments = [
        segment
        for segment in segments
        if segment.state is MatchUiState.RESULT_OR_OVERLAY
    ]
    hud_confidences = [
        record[1]
        for record in records
        if record[0] is MatchUiState.IN_MATCH_HUD
    ]
    hud_confidence_min = (
        round(min(hud_confidences), 4) if hud_confidences else None
    )
    hud_confidence_mean = (
        round(float(statistics.mean(hud_confidences)), 4)
        if hud_confidences
        else None
    )
    hud_confidence_max = (
        round(max(hud_confidences), 4) if hud_confidences else None
    )
    result_start_frame: int | None = None
    result_start_pts_ms: float | None = None
    result_start_elapsed_ms: float | None = None
    result_end_frame: int | None = None
    result_end_pts_ms: float | None = None
    result_end_elapsed_ms: float | None = None
    if result_segments:
        first_result = result_segments[0]
        last_result = result_segments[-1]
        result_start_frame = first_result.start_frame
        result_start_pts_ms = first_result.start_pts_ms
        result_start_elapsed_ms = first_result.start_elapsed_ms
        result_end_frame = last_result.end_frame
        result_end_pts_ms = last_result.end_pts_ms
        result_end_elapsed_ms = last_result.end_elapsed_ms

    limitations = list(_LIMITATIONS_BASE)
    if with_motion:
        limitations.append(
            "body_motion 仅为背景像素平移统计，不是角色/相机绝对位移或移动成功证据。"
        )
    body_motion = (
        _summarize_motion(motion_estimates) if with_motion else None
    )
    return MatchObservationSummary(
        h264_bytes=h264_size,
        packet_count=len(validated_packets),
        config_packet_count=sum(
            1 for packet in validated_packets if packet.is_config
        ),
        frame_packet_count=len(frame_packets),
        keyframe_packet_count=sum(
            1 for packet in frame_packets if packet.is_key_frame
        ),
        decoded_frames=decoded_count,
        first_pts_ms=round(first_pts_ms, 3),
        last_pts_ms=round(timestamps[-1], 3),
        total_span_ms=total_span_ms,
        segments=segments,
        transitions=transitions,
        state_counts=state_counts,
        hud_segment_count=len(hud_segments),
        hud_frames=hud_frames,
        hud_total_duration_ms=round(
            sum(segment.duration_ms for segment in hud_segments), 3
        ),
        hud_frame_ratio=round(hud_frames / decoded_count, 6),
        hud_confidence_min=hud_confidence_min,
        hud_confidence_mean=hud_confidence_mean,
        hud_confidence_max=hud_confidence_max,
        result_segment_count=len(result_segments),
        result_frames=result_frames,
        result_start_frame=result_start_frame,
        result_start_pts_ms=result_start_pts_ms,
        result_start_elapsed_ms=result_start_elapsed_ms,
        result_end_frame=result_end_frame,
        result_end_pts_ms=result_end_pts_ms,
        result_end_elapsed_ms=result_end_elapsed_ms,
        loading_or_menu_frames=loading_frames,
        unknown_frames=unknown_frames,
        other_frames=other_frames,
        known_state_frames=known_state_frames,
        known_state_ratio=round(known_state_frames / decoded_count, 6),
        unknown_items=_UNKNOWN_ITEMS,
        limitations=tuple(limitations),
        motion_enabled=with_motion,
        body_motion=body_motion,
    )
