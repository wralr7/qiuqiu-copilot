"""Offline replay annotation models, event alignment and agreement checks.

This module implements the M5A tooling for the E5/E7 replay workflow in
``docs/research/validation-plan.md``. It is deliberately a **pure offline
tooling layer**:

* no device, emulator, ADB, network, socket, subprocess, game input, video
  decoder or action executor is accessed or produced;
* no raw screenshots, videos, logs, personal identifiers or local paths are
  accepted or written;
* an ``eligible`` agreement only means two independent annotations met the
  local ``<= 2 frames`` / ``>= 80%`` consistency gate. It does **not** verify a
  technique, prove E5 passed or authorize a match.

Semantics in brief:

* ``StageLabel`` covers ``PREP/S1/S2/S3/FEED/MERGE/RESULT/ABORT``.
* ``StageInterval`` uses a **half-open** frame range ``[start_frame, end_frame)``
  with ``0 <= start_frame < end_frame <= frame_count``.
* A valid annotation starts with ``PREP``, keeps non-ABORT stages in canonical
  order (each at most once), is non-overlapping and ends with exactly one of
  ``RESULT`` or ``ABORT`` (mutually exclusive). ``success=None`` means unknown;
  every unmeasured metric is ``None`` and is never inferred.
* Events align with ``bisect_right`` to the latest frame whose PTS is ``<=``
  the event timestamp. An event exactly at a frame PTS belongs to that frame;
  an event before the first PTS is ``before_first_frame``; an event strictly
  after the last PTS is ``after_last_frame`` and flagged as future. No fixed
  FPS is assumed; frame PTS must be explicitly supplied and strictly
  increasing.
* Two annotations are eligible only when they are valid, target the same
  ``source_id``, use distinct annotator aliases, have the same frame count and
  consistent timeline metadata, share the same stage set and terminal stage,
  have every shared stage start/end within ``<= 2`` frames, and reach a
  per-frame stage-sequence agreement of ``>= 0.80`` (exact integer comparison
  against 4/5). Anything else fails closed with explicit reasons.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from contextlib import suppress
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

SCHEMA_VERSION = "m5a-replay-annotation-v1"
ANNOTATION_CLAIM_SCOPE = "annotation_consistency_only"
MIN_STAGE_SEQUENCE_AGREEMENT = 0.80
MAX_BOUNDARY_FRAME_DIFF = 2
MAX_FRAME_COUNT = 1_000_000
MAX_ANNOTATION_JSON_BYTES = 4 * 1024 * 1024

REASON_INVALID_ANNOTATION_A = "invalid_annotation_a"
REASON_INVALID_ANNOTATION_B = "invalid_annotation_b"
REASON_SOURCE_MISMATCH = "source_mismatch"
REASON_SAME_ANNOTATOR = "same_annotator"
REASON_FRAME_COUNT_MISMATCH = "frame_count_mismatch"
REASON_TIMELINE_MISMATCH = "timeline_mismatch"
REASON_STAGE_MISMATCH = "stage_mismatch"
REASON_TERMINAL_MISMATCH = "terminal_mismatch"
REASON_BOUNDARY_EXCEEDS_LIMIT = "boundary_exceeds_limit"
REASON_SEQUENCE_BELOW_THRESHOLD = "sequence_agreement_below_threshold"


class StageLabel(str, Enum):
    """Unified E5 stage vocabulary (validation-plan §7.2)."""

    PREP = "PREP"
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"
    FEED = "FEED"
    MERGE = "MERGE"
    RESULT = "RESULT"
    ABORT = "ABORT"


STAGE_ORDER: tuple[StageLabel, ...] = (
    StageLabel.PREP,
    StageLabel.S1,
    StageLabel.S2,
    StageLabel.S3,
    StageLabel.FEED,
    StageLabel.MERGE,
    StageLabel.RESULT,
    StageLabel.ABORT,
)
_NON_ABORT_STAGE_ORDER: tuple[StageLabel, ...] = STAGE_ORDER[:-1]
_NON_ABORT_RANK: dict[StageLabel, int] = {
    stage: index for index, stage in enumerate(_NON_ABORT_STAGE_ORDER)
}
_TERMINAL_STAGES = frozenset({StageLabel.RESULT, StageLabel.ABORT})


class EventAlignmentStatus(str, Enum):
    """Result of aligning one external event timestamp to the frame table."""

    ALIGNED = "aligned"
    BEFORE_FIRST_FRAME = "before_first_frame"
    AFTER_LAST_FRAME = "after_last_frame"


class ReviewValidationError(ValueError):
    """Fail-closed validation error carrying sanitized error strings."""

    def __init__(self, errors: Sequence[str]) -> None:
        cleaned = tuple(str(item) for item in errors if str(item))
        self.errors: tuple[str, ...] = cleaned or ("invalid_annotation",)
        super().__init__("; ".join(self.errors))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _strict_int(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


def _strict_bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError("must be true or false")
    return value


def _strict_finite_float(value: Any) -> float:
    if not _is_number(value):
        raise ValueError("must be a finite number")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("must be a finite number")
    return converted


StrictInt = Annotated[int, BeforeValidator(_strict_int)]
StrictBool = Annotated[bool, BeforeValidator(_strict_bool)]
FiniteFloat = Annotated[float, BeforeValidator(_strict_finite_float)]

_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{2,63}$")
_ALIAS_FORBIDDEN_RE = re.compile(r"(?:uid|nickname|nick|account|serial|phone|mobile|qq)")
_EVENT_KIND_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,31}$")
_SAFE_LOC_PART_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+)$")

# Conservative heuristic scanner for free text. Aliases (source_id/annotator_id)
# are already restricted to anonymous lowercase tokens; notes/labels are
# scanned so obvious local paths or labelled identifiers are never persisted.
_SENSITIVE_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b[a-z]:[\\/]"),
    re.compile(r"\\\\[^\\\s]+\\"),
    re.compile(r"(?i)(?:^|\s)~/"),
    re.compile(r"(?i)(?:^|[\s(\[{'\"])/(?:home|users|root|tmp|var|mnt|media|opt|etc|private)/"),
    re.compile(r"(?i)\bfile://"),
    re.compile(r"(?:^|[\s(])\.\.[\\/]"),
    re.compile(r"(?i)\b(?:screenshots?|captures?|videos?)[\\/][^\s]+"),
    re.compile(r"(?<!\w)@[A-Za-z0-9_]{2,}"),
    re.compile(
        r"(?i)\b(?:uid|user_?id|account(?:_id)?|nickname|nick|device_?serial|serial)\b"
        r"\s*[:=：]\s*\S+"
    ),
    re.compile(r"(?:账号|昵称|设备序列号|玩家\s*(?:id|uid)|序列号)\s*[:=：]\s*\S+"),
    re.compile(r"\b\d{9,}\b"),
)


def _contains_sensitive_text(value: str) -> bool:
    return any(pattern.search(value) for pattern in _SENSITIVE_TEXT_PATTERNS)


def _validate_alias(value: Any, field: str) -> str:
    if not isinstance(value, str) or _ALIAS_RE.fullmatch(value) is None:
        raise ValueError(
            f"{field} must be an anonymous lowercase alias (3-64 chars: a-z, 0-9, _ or -)"
        )
    if _ALIAS_FORBIDDEN_RE.search(value):
        raise ValueError(
            f"{field} must not contain identity markers such as uid/account/nickname/serial"
        )
    return value


def _validate_free_text(
    value: Any,
    *,
    field: str,
    max_length: int,
    allow_newlines: bool,
) -> str:
    if len(value) > max_length:
        raise ValueError(f"{field} exceeds maximum length {max_length}")
    if "\x00" in value:
        raise ValueError(f"{field} contains NUL")
    for char in value:
        if ord(char) < 32 and not (allow_newlines and char in "\n\t"):
            raise ValueError(f"{field} contains control characters")
    if _contains_sensitive_text(value):
        raise ValueError(f"{field} rejected: possible local path or personal identifier")
    return value


def _sanitize_pydantic_errors(exc: ValidationError) -> tuple[str, ...]:
    """Return locations/codes/messages only; never echo rejected values."""

    messages: list[str] = []
    for error in exc.errors(include_url=False):
        error_type = str(error.get("type", "validation_error"))
        loc = error.get("loc", ())
        if error_type == "extra_forbidden" and loc:
            loc = loc[:-1]
        parts: list[str] = []
        for item in loc:
            if isinstance(item, int):
                parts.append(str(item))
            elif (
                isinstance(item, str)
                and len(item) <= 40
                and _SAFE_LOC_PART_RE.fullmatch(item)
            ):
                parts.append(item)
            else:
                parts.append("<field>")
        location = ".".join(parts) if parts else "<root>"
        if error_type == "extra_forbidden":
            detail = "extra_forbidden"
        elif error_type == "value_error":
            raw_message = str(error.get("msg", ""))
            marker = "Value error, "
            if raw_message.startswith(marker):
                detail = raw_message[len(marker) :]
            else:
                detail = raw_message
            detail = detail[:200] or "value_error"
        else:
            detail = f"{error_type}: {str(error.get('msg', ''))[:160]}"
        messages.append(f"{location}: {detail}")
    return tuple(messages) if messages else ("annotation_validation_failed",)


def _normalize_frame_pts(frame_pts_ms: Sequence[float]) -> tuple[float, ...]:
    if isinstance(frame_pts_ms, (str, bytes)) or not isinstance(frame_pts_ms, Sequence):
        raise ReviewValidationError(("frame_pts_ms must be a sequence of finite numbers",))
    if len(frame_pts_ms) == 0:
        raise ReviewValidationError(("frame_pts_ms must contain at least one frame",))
    if len(frame_pts_ms) > MAX_FRAME_COUNT:
        raise ReviewValidationError(("frame_pts_ms exceeds maximum supported frame count",))
    pts: list[float] = []
    previous: float | None = None
    for index, raw in enumerate(frame_pts_ms):
        if not _is_number(raw):
            raise ReviewValidationError((f"frame_pts_ms[{index}]: must be a finite number",))
        value = float(raw)
        if not math.isfinite(value):
            raise ReviewValidationError((f"frame_pts_ms[{index}]: must be a finite number",))
        if value < 0.0:
            raise ReviewValidationError((f"frame_pts_ms[{index}]: must be >= 0",))
        if previous is not None and value <= previous:
            raise ReviewValidationError(
                (f"frame_pts_ms[{index}]: duplicate or non-monotonic frame PTS rejected",)
            )
        previous = value
        pts.append(value)
    return tuple(pts)


class ReplayFrameRef(BaseModel):
    """One explicit frame reference (frame index + external PTS in ms)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    frame_index: StrictInt
    pts_ms: FiniteFloat

    @field_validator("frame_index")
    @classmethod
    def _check_index(cls, value: int) -> int:
        if value < 0:
            raise ValueError("frame_index must be >= 0")
        return value

    @field_validator("pts_ms")
    @classmethod
    def _check_pts(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("pts_ms must be >= 0")
        return value


class NormalizedPoint(BaseModel):
    """Normalized screen point in [0, 1] x [0, 1]."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    x: FiniteFloat
    y: FiniteFloat

    @field_validator("x", "y")
    @classmethod
    def _check_unit(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("normalized coordinate must be within [0, 1]")
        return value


class StageInterval(BaseModel):
    """Half-open stage interval ``[start_frame, end_frame)``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: StageLabel
    start_frame: StrictInt
    end_frame: StrictInt

    @model_validator(mode="after")
    def _check_interval(self) -> StageInterval:
        if self.start_frame < 0:
            raise ValueError("start_frame must be >= 0")
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must be > start_frame for half-open [start_frame, end_frame)")
        return self


class FrameTimingSummary(BaseModel):
    """Timing summary when a full per-frame PTS table is not embedded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    frame_count: StrictInt
    first_pts_ms: FiniteFloat
    last_pts_ms: FiniteFloat

    @model_validator(mode="after")
    def _check_summary(self) -> FrameTimingSummary:
        if self.frame_count < 1:
            raise ValueError("frame_count must be >= 1")
        if self.first_pts_ms < 0.0 or self.last_pts_ms < 0.0:
            raise ValueError("summary PTS values must be >= 0")
        if self.frame_count == 1:
            if self.last_pts_ms != self.first_pts_ms:
                raise ValueError("single-frame summary requires first_pts_ms == last_pts_ms")
        elif self.last_pts_ms <= self.first_pts_ms:
            raise ValueError("multi-frame summary requires last_pts_ms > first_pts_ms")
        return self

    @property
    def duration_ms(self) -> float:
        return self.last_pts_ms - self.first_pts_ms


class ReplayMetrics(BaseModel):
    """Explainable E5 metric fields; ``None`` means not measured/unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_angles_deg: tuple[FiniteFloat, ...] | None = None
    relative_distances_norm: tuple[FiniteFloat, ...] | None = None
    tap_count: StrictInt | None = None
    long_press_count: StrictInt | None = None
    press_duration_ms: FiniteFloat | None = None
    stop_to_spit_frame_gap: StrictInt | None = None
    key_input_frame_gap: StrictInt | None = None
    duration_ms: FiniteFloat | None = None
    remaining_cells: StrictInt | None = None
    target_consumed: StrictBool | None = None
    landmarks_norm: tuple[NormalizedPoint, ...] | None = None

    @model_validator(mode="after")
    def _check_ranges(self) -> ReplayMetrics:
        if self.relative_angles_deg is not None:
            for index, value in enumerate(self.relative_angles_deg):
                if value < -360.0 or value > 360.0:
                    raise ValueError(
                        f"relative_angles_deg[{index}] must be within [-360, 360]"
                    )
        if self.relative_distances_norm is not None:
            for index, value in enumerate(self.relative_distances_norm):
                if value < 0.0:
                    raise ValueError(
                        f"relative_distances_norm[{index}] must be >= 0"
                    )
        for field_name in (
            "tap_count",
            "long_press_count",
            "stop_to_spit_frame_gap",
            "key_input_frame_gap",
            "remaining_cells",
        ):
            value = getattr(self, field_name)
            if value is not None and value < 0:
                raise ValueError(f"{field_name} must be >= 0")
        for field_name in ("press_duration_ms", "duration_ms"):
            value = getattr(self, field_name)
            if value is not None and value < 0.0:
                raise ValueError(f"{field_name} must be >= 0")
        return self


class ReplayEvent(BaseModel):
    """External structured event (touch/input/observation) for frame alignment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp_ms: FiniteFloat
    kind: str
    x: FiniteFloat | None = None
    y: FiniteFloat | None = None
    pointer: StrictInt | None = None
    label: str | None = None

    @field_validator("timestamp_ms")
    @classmethod
    def _check_timestamp(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("timestamp_ms must be >= 0")
        return value

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: Any) -> str:
        if not isinstance(value, str) or _EVENT_KIND_RE.fullmatch(value) is None:
            raise ValueError("kind must be a lowercase event token (2-32 chars: a-z, 0-9, _ . -)")
        return value

    @field_validator("x", "y")
    @classmethod
    def _check_unit(cls, value: float | None) -> float | None:
        if value is not None and not 0.0 <= value <= 1.0:
            raise ValueError("normalized coordinate must be within [0, 1]")
        return value

    @field_validator("pointer")
    @classmethod
    def _check_pointer(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("pointer must be >= 0")
        return value

    @field_validator("label")
    @classmethod
    def _check_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value == "":
            raise ValueError("label must not be empty when provided")
        return _validate_free_text(
            value, field="label", max_length=128, allow_newlines=False
        )

    @model_validator(mode="after")
    def _check_coordinates(self) -> ReplayEvent:
        if (self.x is None) != (self.y is None):
            raise ValueError("x and y must both be provided or both be null")
        return self


class AlignedReplayEvent(BaseModel):
    """Deterministic alignment result for one external event."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_index: StrictInt
    event: ReplayEvent
    frame_index: StrictInt | None = None
    frame_pts_ms: FiniteFloat | None = None
    offset_ms: FiniteFloat | None = None
    status: EventAlignmentStatus
    is_future: StrictBool

    @field_validator("event_index")
    @classmethod
    def _check_event_index(cls, value: int) -> int:
        if value < 0:
            raise ValueError("event_index must be >= 0")
        return value

    @model_validator(mode="after")
    def _check_alignment(self) -> AlignedReplayEvent:
        if self.status == EventAlignmentStatus.ALIGNED:
            if self.frame_index is None or self.frame_index < 0:
                raise ValueError("aligned event requires a non-negative frame_index")
            if self.frame_pts_ms is None or self.offset_ms is None:
                raise ValueError("aligned event requires frame_pts_ms and offset_ms")
            if self.frame_pts_ms < 0.0 or self.offset_ms < 0.0:
                raise ValueError("aligned event times must be >= 0")
            if self.is_future:
                raise ValueError("aligned event cannot be future")
        else:
            if (
                self.frame_index is not None
                or self.frame_pts_ms is not None
                or self.offset_ms is not None
            ):
                raise ValueError("unassigned event must not carry a frame mapping")
            expected_future = self.status == EventAlignmentStatus.AFTER_LAST_FRAME
            if self.is_future != expected_future:
                raise ValueError("is_future must be true only for after_last_frame events")
        return self


def _align_events_records(
    frame_pts_ms: tuple[float, ...],
    events: tuple[ReplayEvent, ...],
) -> tuple[AlignedReplayEvent, ...]:
    first_pts = frame_pts_ms[0]
    last_pts = frame_pts_ms[-1]
    aligned: list[AlignedReplayEvent] = []
    for index, event in enumerate(events):
        timestamp = event.timestamp_ms
        if timestamp < first_pts:
            aligned.append(
                AlignedReplayEvent(
                    event_index=index,
                    event=event,
                    status=EventAlignmentStatus.BEFORE_FIRST_FRAME,
                    is_future=False,
                )
            )
        elif timestamp > last_pts:
            aligned.append(
                AlignedReplayEvent(
                    event_index=index,
                    event=event,
                    status=EventAlignmentStatus.AFTER_LAST_FRAME,
                    is_future=True,
                )
            )
        else:
            position = bisect_right(frame_pts_ms, timestamp) - 1
            aligned.append(
                AlignedReplayEvent(
                    event_index=index,
                    event=event,
                    frame_index=position,
                    frame_pts_ms=frame_pts_ms[position],
                    offset_ms=timestamp - frame_pts_ms[position],
                    status=EventAlignmentStatus.ALIGNED,
                    is_future=False,
                )
            )
    return tuple(aligned)


def _coerce_event(raw: ReplayEvent | Mapping[str, Any], index: int) -> ReplayEvent:
    if isinstance(raw, ReplayEvent):
        return raw
    if not isinstance(raw, Mapping):
        raise ReviewValidationError((f"events[{index}]: expected an event object",))
    try:
        return ReplayEvent.model_validate(dict(raw))
    except ValidationError as exc:
        sanitized = _sanitize_pydantic_errors(exc)
        raise ReviewValidationError(
            tuple(f"events[{index}]: {message}" for message in sanitized)
        ) from exc


def align_events_to_frames(
    frame_pts_ms: Sequence[float],
    events: Sequence[ReplayEvent | Mapping[str, Any]],
) -> tuple[AlignedReplayEvent, ...]:
    """Align external events to explicit external frame PTS (no guessed FPS).

    Frame ``i`` owns ``[pts[i], pts[i+1])`` for non-final frames; the final
    frame owns exactly its PTS (``timestamp == pts[-1]``). Events before the
    first PTS are ``before_first_frame``; events strictly after the last PTS
    are ``after_last_frame`` with ``is_future=True`` and no frame mapping.
    """

    pts = _normalize_frame_pts(frame_pts_ms)
    if isinstance(events, (str, bytes)) or not isinstance(events, Sequence):
        raise ReviewValidationError(("events must be a sequence of event objects",))
    if len(events) > MAX_FRAME_COUNT:
        raise ReviewValidationError(("events exceeds maximum supported count",))
    normalized_events: list[ReplayEvent] = []
    for index, raw in enumerate(events):
        normalized_events.append(_coerce_event(raw, index))
    return _align_events_records(pts, tuple(normalized_events))


class ReplayAnnotation(BaseModel):
    """Strict, schema-versioned offline replay annotation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["m5a-replay-annotation-v1"]
    source_id: str
    frame_count: StrictInt
    frame_pts_ms: tuple[FiniteFloat, ...] | None = None
    frame_timing_summary: FrameTimingSummary | None = None
    intervals: tuple[StageInterval, ...]
    annotator_id: str
    success: StrictBool | None = None
    metrics: ReplayMetrics = Field(default_factory=ReplayMetrics)
    notes: str | None = None
    aligned_events: tuple[AlignedReplayEvent, ...] = ()

    @field_validator("source_id")
    @classmethod
    def _check_source_id(cls, value: Any) -> str:
        return _validate_alias(value, "source_id")

    @field_validator("annotator_id")
    @classmethod
    def _check_annotator_id(cls, value: Any) -> str:
        return _validate_alias(value, "annotator_id")

    @field_validator("frame_count")
    @classmethod
    def _check_frame_count(cls, value: int) -> int:
        if value < 1 or value > MAX_FRAME_COUNT:
            raise ValueError(f"frame_count must be within [1, {MAX_FRAME_COUNT}]")
        return value

    @field_validator("notes")
    @classmethod
    def _check_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_free_text(
            value, field="notes", max_length=2000, allow_newlines=True
        )

    @model_validator(mode="after")
    def _check_annotation(self) -> ReplayAnnotation:
        if self.frame_pts_ms is not None:
            if len(self.frame_pts_ms) != self.frame_count:
                raise ValueError("frame_pts_ms length must equal frame_count")
            for index, pts in enumerate(self.frame_pts_ms):
                if pts < 0.0:
                    raise ValueError(f"frame_pts_ms[{index}] must be >= 0")
                if index > 0 and pts <= self.frame_pts_ms[index - 1]:
                    raise ValueError(
                        f"frame_pts_ms[{index}] must be strictly increasing "
                        "(duplicate/non-monotonic rejected)"
                    )
        if self.frame_timing_summary is not None:
            summary = self.frame_timing_summary
            if summary.frame_count != self.frame_count:
                raise ValueError("frame_timing_summary.frame_count must equal frame_count")
            if self.frame_pts_ms is not None and (
                summary.first_pts_ms != self.frame_pts_ms[0]
                or summary.last_pts_ms != self.frame_pts_ms[-1]
            ):
                raise ValueError("frame_timing_summary must match frame_pts_ms endpoints")

        if not self.intervals:
            raise ValueError("at least one stage interval is required")
        seen: set[StageLabel] = set()
        previous_end = 0
        previous_rank = -1
        for index, interval in enumerate(self.intervals):
            if interval.end_frame > self.frame_count:
                raise ValueError(f"intervals[{index}] exceeds frame_count")
            if index > 0 and interval.start_frame < previous_end:
                raise ValueError(f"intervals[{index}] overlaps or is out of order")
            if interval.stage in seen:
                raise ValueError(f"duplicate stage {interval.stage.value}")
            if interval.stage == StageLabel.ABORT:
                if index != len(self.intervals) - 1:
                    raise ValueError("ABORT must be the last interval")
            else:
                rank = _NON_ABORT_RANK[interval.stage]
                if rank <= previous_rank:
                    raise ValueError(
                        "stage order must follow PREP,S1,S2,S3,FEED,MERGE,RESULT"
                    )
                previous_rank = rank
            seen.add(interval.stage)
            previous_end = interval.end_frame

        if self.intervals[0].stage != StageLabel.PREP:
            raise ValueError("first interval must be PREP")
        has_result = StageLabel.RESULT in seen
        has_abort = StageLabel.ABORT in seen
        if has_result and has_abort:
            raise ValueError("RESULT and ABORT are mutually exclusive")
        if not (has_result or has_abort):
            raise ValueError("exactly one of RESULT or ABORT must be present")
        if self.intervals[-1].stage not in _TERMINAL_STAGES:
            raise ValueError("last interval must be RESULT or ABORT")
        if self.success is True and (has_abort or not has_result):
            raise ValueError("success=true requires a RESULT stage and no ABORT")

        if self.aligned_events:
            if self.frame_pts_ms is None:
                raise ValueError("aligned_events require frame_pts_ms")
            for index, aligned in enumerate(self.aligned_events):
                if aligned.event_index != index:
                    raise ValueError(
                        "aligned_events event_index values must be consecutive from 0"
                    )
            recomputed = _align_events_records(
                self.frame_pts_ms,
                tuple(item.event for item in self.aligned_events),
            )
            if recomputed != self.aligned_events:
                raise ValueError("aligned_events do not match frame_pts_ms")
        return self

    @property
    def stage_sequence(self) -> tuple[StageLabel | None, ...]:
        """Per-frame stage sequence; unlabeled frames are explicitly ``None``."""

        sequence: list[StageLabel | None] = [None] * self.frame_count
        for interval in self.intervals:
            for frame_index in range(interval.start_frame, interval.end_frame):
                sequence[frame_index] = interval.stage
        return tuple(sequence)

    @property
    def frame_refs(self) -> tuple[ReplayFrameRef, ...] | None:
        """Explicit ``ReplayFrameRef`` list when a full PTS table is present."""

        if self.frame_pts_ms is None:
            return None
        return tuple(
            ReplayFrameRef(frame_index=index, pts_ms=pts)
            for index, pts in enumerate(self.frame_pts_ms)
        )

    @property
    def terminal_stage(self) -> StageLabel:
        return self.intervals[-1].stage

    def align_events(
        self, events: Sequence[ReplayEvent | Mapping[str, Any]]
    ) -> tuple[AlignedReplayEvent, ...]:
        """Align events using this annotation's explicit frame PTS table."""

        if self.frame_pts_ms is None:
            raise ReviewValidationError(
                ("frame_pts_ms is required to align events; fixed FPS is never assumed",)
            )
        return align_events_to_frames(self.frame_pts_ms, events)


class StageBoundaryDiff(BaseModel):
    """Boundary comparison for one shared stage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: StageLabel
    start_frame_a: StrictInt
    end_frame_a: StrictInt
    start_frame_b: StrictInt
    end_frame_b: StrictInt
    start_diff: StrictInt
    end_diff: StrictInt

    @model_validator(mode="after")
    def _check_diff(self) -> StageBoundaryDiff:
        if (
            self.start_diff
            != abs(self.start_frame_a - self.start_frame_b)
            or self.end_diff != abs(self.end_frame_a - self.end_frame_b)
        ):
            raise ValueError("boundary diff fields must equal absolute frame differences")
        return self

    @property
    def max_diff(self) -> int:
        return max(self.start_diff, self.end_diff)


class AnnotationAgreement(BaseModel):
    """Structured dual-annotation agreement (tooling gate only, not E5 proof)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_scope: Literal["annotation_consistency_only"] = ANNOTATION_CLAIM_SCOPE
    eligible: bool = False
    reasons: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    source_consistent: bool = False
    annotators_distinct: bool = False
    frame_count_a: StrictInt | None = None
    frame_count_b: StrictInt | None = None
    frame_count_consistent: bool = False
    timeline_consistent: bool = False
    timeline_basis: Literal[
        "frame_pts", "timing_summary", "frame_count", "unavailable"
    ] = "unavailable"
    frames_compared: StrictInt = 0
    matching_frames: StrictInt = 0
    agreement_rate: FiniteFloat | None = None
    sequence_agreement_passed: bool = False
    boundary_max_diff: StrictInt | None = None
    boundary_passed: bool = False
    boundary_diffs: tuple[StageBoundaryDiff, ...] = ()
    shared_stages: tuple[StageLabel, ...] = ()
    only_in_a: tuple[StageLabel, ...] = ()
    only_in_b: tuple[StageLabel, ...] = ()
    mutually_exclusive_stages: tuple[StageLabel, ...] = ()
    terminal_mismatch: bool = False
    terminal_stage_a: StageLabel | None = None
    terminal_stage_b: StageLabel | None = None
    unlabeled_frames_a: StrictInt = 0
    unlabeled_frames_b: StrictInt = 0
    min_sequence_agreement: float = MIN_STAGE_SEQUENCE_AGREEMENT
    max_boundary_frame_diff_allowed: int = MAX_BOUNDARY_FRAME_DIFF


def _coerce_for_compare(value: Any) -> tuple[ReplayAnnotation | None, tuple[str, ...]]:
    if isinstance(value, ReplayAnnotation):
        return value, ()
    if isinstance(value, Mapping):
        try:
            return ReplayAnnotation.model_validate(dict(value)), ()
        except ValidationError as exc:
            return None, _sanitize_pydantic_errors(exc)
    return None, ("expected a ReplayAnnotation or annotation object",)


def _timeline_consistency(
    a: ReplayAnnotation, b: ReplayAnnotation
) -> tuple[bool, Literal["frame_pts", "timing_summary", "frame_count", "unavailable"]]:
    if a.frame_pts_ms is not None or b.frame_pts_ms is not None:
        if a.frame_pts_ms is None or b.frame_pts_ms is None:
            return False, "unavailable"
        if a.frame_pts_ms != b.frame_pts_ms:
            return False, "frame_pts"
        return True, "frame_pts"
    if a.frame_timing_summary is not None or b.frame_timing_summary is not None:
        if a.frame_timing_summary is None or b.frame_timing_summary is None:
            return False, "unavailable"
        if a.frame_timing_summary != b.frame_timing_summary:
            return False, "timing_summary"
        return True, "timing_summary"
    return True, "frame_count"


def _sequence_agreement_passes(matching_frames: int, frame_count: int) -> bool:
    # Exact rational comparison: matching / count >= 0.80 (4/5), no float drift.
    return frame_count > 0 and matching_frames * 5 >= frame_count * 4


def compare_annotations(a: Any, b: Any) -> AnnotationAgreement:
    """Compare two annotations using validation-plan §7.3 gates.

    Invalid/empty/corrupt inputs never raise and never become eligible; they
    return a structured, fail-closed ``AnnotationAgreement``.
    """

    annotation_a, errors_a = _coerce_for_compare(a)
    annotation_b, errors_b = _coerce_for_compare(b)
    errors: list[str] = []
    reasons: list[str] = []
    if annotation_a is None:
        reasons.append(REASON_INVALID_ANNOTATION_A)
        errors.extend(f"a: {message}" for message in errors_a)
    if annotation_b is None:
        reasons.append(REASON_INVALID_ANNOTATION_B)
        errors.extend(f"b: {message}" for message in errors_b)
    if annotation_a is None or annotation_b is None:
        return AnnotationAgreement(
            eligible=False,
            reasons=tuple(reasons),
            errors=tuple(errors),
            frame_count_a=None if annotation_a is None else annotation_a.frame_count,
            frame_count_b=None if annotation_b is None else annotation_b.frame_count,
            timeline_basis="unavailable",
        )

    source_consistent = annotation_a.source_id == annotation_b.source_id
    annotators_distinct = annotation_a.annotator_id != annotation_b.annotator_id
    frame_count_consistent = annotation_a.frame_count == annotation_b.frame_count

    intervals_a = {interval.stage: interval for interval in annotation_a.intervals}
    intervals_b = {interval.stage: interval for interval in annotation_b.intervals}
    shared_stages = tuple(
        stage for stage in STAGE_ORDER if stage in intervals_a and stage in intervals_b
    )
    only_in_a = tuple(
        stage for stage in STAGE_ORDER if stage in intervals_a and stage not in intervals_b
    )
    only_in_b = tuple(
        stage for stage in STAGE_ORDER if stage in intervals_b and stage not in intervals_a
    )
    terminal_a = annotation_a.terminal_stage
    terminal_b = annotation_b.terminal_stage
    terminal_mismatch = terminal_a != terminal_b
    mutually_exclusive = (
        (StageLabel.RESULT, StageLabel.ABORT)
        if {terminal_a, terminal_b} == {StageLabel.RESULT, StageLabel.ABORT}
        else ()
    )

    frames_compared = 0
    matching_frames = 0
    agreement_rate: float | None = None
    sequence_passed = False
    boundary_diffs: tuple[StageBoundaryDiff, ...] = ()
    boundary_max_diff: int | None = None
    boundary_passed = False
    timeline_consistent = False
    timeline_basis: Literal[
        "frame_pts", "timing_summary", "frame_count", "unavailable"
    ] = "unavailable"
    unlabeled_a = 0
    unlabeled_b = 0

    if frame_count_consistent:
        timeline_consistent, timeline_basis = _timeline_consistency(
            annotation_a, annotation_b
        )
        sequence_a = annotation_a.stage_sequence
        sequence_b = annotation_b.stage_sequence
        frames_compared = annotation_a.frame_count
        matching_frames = sum(
            1 for left, right in zip(sequence_a, sequence_b, strict=True) if left == right
        )
        unlabeled_a = sum(1 for item in sequence_a if item is None)
        unlabeled_b = sum(1 for item in sequence_b if item is None)
        agreement_rate = round(matching_frames / frames_compared, 6)
        sequence_passed = _sequence_agreement_passes(
            matching_frames, frames_compared
        )
        diffs: list[StageBoundaryDiff] = []
        for stage in shared_stages:
            left = intervals_a[stage]
            right = intervals_b[stage]
            diffs.append(
                StageBoundaryDiff(
                    stage=stage,
                    start_frame_a=left.start_frame,
                    end_frame_a=left.end_frame,
                    start_frame_b=right.start_frame,
                    end_frame_b=right.end_frame,
                    start_diff=abs(left.start_frame - right.start_frame),
                    end_diff=abs(left.end_frame - right.end_frame),
                )
            )
        boundary_diffs = tuple(diffs)
        if boundary_diffs:
            boundary_max_diff = max(item.max_diff for item in boundary_diffs)
            boundary_passed = boundary_max_diff <= MAX_BOUNDARY_FRAME_DIFF

    if not source_consistent:
        reasons.append(REASON_SOURCE_MISMATCH)
    if not annotators_distinct:
        reasons.append(REASON_SAME_ANNOTATOR)
    if not frame_count_consistent:
        reasons.append(REASON_FRAME_COUNT_MISMATCH)
    if frame_count_consistent and not timeline_consistent:
        reasons.append(REASON_TIMELINE_MISMATCH)
    if only_in_a or only_in_b:
        reasons.append(REASON_STAGE_MISMATCH)
    if terminal_mismatch:
        reasons.append(REASON_TERMINAL_MISMATCH)
    if frame_count_consistent and not boundary_passed:
        reasons.append(REASON_BOUNDARY_EXCEEDS_LIMIT)
    if frame_count_consistent and not sequence_passed:
        reasons.append(REASON_SEQUENCE_BELOW_THRESHOLD)

    eligible = not reasons
    return AnnotationAgreement(
        claim_scope=ANNOTATION_CLAIM_SCOPE,
        eligible=eligible,
        reasons=tuple(reasons),
        errors=(),
        source_consistent=source_consistent,
        annotators_distinct=annotators_distinct,
        frame_count_a=annotation_a.frame_count,
        frame_count_b=annotation_b.frame_count,
        frame_count_consistent=frame_count_consistent,
        timeline_consistent=timeline_consistent,
        timeline_basis=timeline_basis,
        frames_compared=frames_compared,
        matching_frames=matching_frames,
        agreement_rate=agreement_rate,
        sequence_agreement_passed=sequence_passed,
        boundary_max_diff=boundary_max_diff,
        boundary_passed=boundary_passed,
        boundary_diffs=boundary_diffs,
        shared_stages=shared_stages,
        only_in_a=only_in_a,
        only_in_b=only_in_b,
        mutually_exclusive_stages=mutually_exclusive,
        terminal_mismatch=terminal_mismatch,
        terminal_stage_a=terminal_a,
        terminal_stage_b=terminal_b,
        unlabeled_frames_a=unlabeled_a,
        unlabeled_frames_b=unlabeled_b,
        min_sequence_agreement=MIN_STAGE_SEQUENCE_AGREEMENT,
        max_boundary_frame_diff_allowed=MAX_BOUNDARY_FRAME_DIFF,
    )


def build_annotation_template(
    source_id: str,
    *,
    frame_pts_ms: Sequence[float] | None = None,
    frame_count: int | None = None,
    annotator_id: str | None = None,
    events: Sequence[ReplayEvent | Mapping[str, Any]] | None = None,
    include_e5_metrics: bool = True,
) -> dict[str, Any]:
    """Build an offline annotation template JSON object (no files are written).

    The template contains the full annotation schema, empty stage slots
    (``start_frame``/``end_frame`` = ``None``), reserved fields, and optionally
    aligned events and the E5 metric key template. It intentionally does not
    validate as a final ``ReplayAnnotation`` until the annotator fills the
    slots and removes unused ones; ``validate`` reports missing fields fail
    closed. Only explicit frame PTS are used; no fixed FPS is assumed and no
    original images are needed.
    """

    if type(include_e5_metrics) is not bool:
        raise ReviewValidationError(("include_e5_metrics must be a boolean",))
    try:
        resolved_source = _validate_alias(source_id, "source_id")
        resolved_annotator = (
            None if annotator_id is None else _validate_alias(annotator_id, "annotator_id")
        )
    except ValueError as exc:
        raise ReviewValidationError((str(exc),)) from exc

    pts: tuple[float, ...] | None
    if frame_pts_ms is not None:
        pts = _normalize_frame_pts(frame_pts_ms)
    else:
        pts = None
    if frame_count is not None:
        if type(frame_count) is not int:
            raise ReviewValidationError(("frame_count must be an integer",))
        if frame_count < 1 or frame_count > MAX_FRAME_COUNT:
            raise ReviewValidationError(
                (f"frame_count must be within [1, {MAX_FRAME_COUNT}]",)
            )
    if pts is not None:
        if frame_count is not None and frame_count != len(pts):
            raise ReviewValidationError(("frame_count must equal len(frame_pts_ms)",))
        resolved_count = len(pts)
    else:
        if frame_count is None:
            raise ReviewValidationError(("frame_count or frame_pts_ms is required",))
        resolved_count = frame_count

    aligned_records: tuple[AlignedReplayEvent, ...] = ()
    if events is not None:
        if isinstance(events, (str, bytes)) or not isinstance(events, Sequence):
            raise ReviewValidationError(("events must be a sequence of event objects",))
        if events:
            if pts is None:
                raise ReviewValidationError(
                    ("frame_pts_ms is required to align events; fixed FPS is never assumed",)
                )
            aligned_records = align_events_to_frames(pts, events)

    summary: dict[str, Any] | None
    if pts is not None:
        summary = {
            "frame_count": resolved_count,
            "first_pts_ms": pts[0],
            "last_pts_ms": pts[-1],
        }
    else:
        summary = None

    metrics_template: dict[str, Any]
    if include_e5_metrics:
        metrics_template = ReplayMetrics().model_dump(mode="json")
    else:
        metrics_template = {}

    return {
        "schema_version": SCHEMA_VERSION,
        "source_id": resolved_source,
        "frame_count": resolved_count,
        "frame_pts_ms": list(pts) if pts is not None else None,
        "frame_timing_summary": summary,
        "annotator_id": resolved_annotator,
        "success": None,
        "metrics": metrics_template,
        "notes": None,
        "intervals": [
            {"stage": stage.value, "start_frame": None, "end_frame": None}
            for stage in STAGE_ORDER
        ],
        "aligned_events": [
            record.model_dump(mode="json") for record in aligned_records
        ],
    }


def _strict_json_loads(text: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_token: str) -> Any:
        raise ValueError("non_finite_json_constant")

    def parse_finite_float(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non_finite_json_number")
        return value

    try:
        return json.loads(
            text,
            object_pairs_hook=reject_duplicates,
            parse_constant=reject_constant,
            parse_float=parse_finite_float,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise ReviewValidationError(("invalid_json",)) from exc


def load_strict_json_file(
    path: str | os.PathLike[str],
    *,
    max_bytes: int = MAX_ANNOTATION_JSON_BYTES,
) -> Any:
    """Read a bounded UTF-8 JSON file, rejecting duplicates and non-finite numbers."""

    if type(max_bytes) is not int or max_bytes <= 0:
        raise ReviewValidationError(("max_bytes must be a positive integer",))
    file_path = Path(path)
    try:
        with file_path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        raise ReviewValidationError(("file_unreadable_or_missing",)) from exc
    if len(raw) > max_bytes:
        raise ReviewValidationError(("file_too_large",))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReviewValidationError(("invalid_utf8",)) from exc
    return _strict_json_loads(text)


def write_json_file(
    path: str | os.PathLike[str],
    payload: Any,
    *,
    max_bytes: int = MAX_ANNOTATION_JSON_BYTES,
) -> None:
    """Atomically write a JSON-only artifact to the caller-specified path."""

    if type(max_bytes) is not int or max_bytes <= 0:
        raise ReviewValidationError(("max_bytes must be a positive integer",))
    file_path = Path(path)
    if file_path.suffix.lower() != ".json":
        raise ReviewValidationError(("output path must use the .json suffix",))
    try:
        text = (
            json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
            )
            + "\n"
        )
    except (TypeError, ValueError) as exc:
        raise ReviewValidationError(("payload_not_json_serializable",)) from exc
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        raise ReviewValidationError(("output_too_large",))

    temp_path: Path | None = None
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".replay-annotation-", suffix=".tmp", dir=str(file_path.parent)
        )
        temp_path = Path(temp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_path, file_path)
        temp_path = None
    except OSError as exc:
        raise ReviewValidationError(("failed_to_write_json",)) from exc
    finally:
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)


class AnnotationStore:
    """Read/write/validate/compare offline replay annotation JSON files."""

    def __init__(self, *, max_bytes: int = MAX_ANNOTATION_JSON_BYTES) -> None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ReviewValidationError(("max_bytes must be a positive integer",))
        self._max_bytes = max_bytes

    def validate_data(self, data: Any) -> ReplayAnnotation:
        if not isinstance(data, Mapping):
            raise ReviewValidationError(("annotation JSON root must be an object",))
        try:
            return ReplayAnnotation.model_validate(dict(data))
        except ValidationError as exc:
            raise ReviewValidationError(_sanitize_pydantic_errors(exc)) from exc

    def load(self, path: str | os.PathLike[str]) -> ReplayAnnotation:
        data = load_strict_json_file(path, max_bytes=self._max_bytes)
        return self.validate_data(data)

    def save(
        self, annotation: ReplayAnnotation, path: str | os.PathLike[str]
    ) -> None:
        if not isinstance(annotation, ReplayAnnotation):
            raise ReviewValidationError(("annotation must be a ReplayAnnotation",))
        write_json_file(
            path,
            annotation.model_dump(mode="json"),
            max_bytes=self._max_bytes,
        )

    def compare_files(
        self, a_path: str | os.PathLike[str], b_path: str | os.PathLike[str]
    ) -> AnnotationAgreement:
        errors: list[str] = []
        reasons: list[str] = []
        annotation_a: ReplayAnnotation | None
        annotation_b: ReplayAnnotation | None
        try:
            annotation_a = self.load(a_path)
        except ReviewValidationError as exc:
            annotation_a = None
            reasons.append(REASON_INVALID_ANNOTATION_A)
            errors.extend(f"a: {message}" for message in exc.errors)
        try:
            annotation_b = self.load(b_path)
        except ReviewValidationError as exc:
            annotation_b = None
            reasons.append(REASON_INVALID_ANNOTATION_B)
            errors.extend(f"b: {message}" for message in exc.errors)
        if annotation_a is None or annotation_b is None:
            return AnnotationAgreement(
                eligible=False,
                reasons=tuple(reasons),
                errors=tuple(errors),
                frame_count_a=None if annotation_a is None else annotation_a.frame_count,
                frame_count_b=None if annotation_b is None else annotation_b.frame_count,
                timeline_basis="unavailable",
            )
        return compare_annotations(annotation_a, annotation_b)
