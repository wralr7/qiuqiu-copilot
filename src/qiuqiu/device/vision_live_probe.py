"""Read-only real scrcpy video-packet probe for M3K/M3J.

No ADB/touch/control code is used here. The caller owns a video-only
``ScrcpySession`` and passes its video socket in; this module reads exact
12-byte scrcpy video headers plus exact ``meta.size`` payloads and feeds raw
packets to ``ScrcpyVisionAdapter``.

The scrcpy packet PTS and host ``time.monotonic()`` are separate clock domains.
The real scrcpy stream sends a config packet with PTS 0 and then frame packets
whose PTS starts in the encoder's own epoch (the first keyframe observed was
123352483 us). M3K already specifies that config-packet PTS is not part of the
frame timeline, so the probe anchors the local monotonic clock once, at the
arrival of the first frame (non-config) packet:

    now_ms = first_frame_pts_ms
             + (local_monotonic_seconds - first_frame_arrival_seconds) * 1000

``now_ms`` still reads the local monotonic clock at each M3J decision; only the
fixed origin is aligned to the first packet's external PTS. No PTS value is
invented, no FPS is assumed, and no frame timestamps are synthesized.
"""

from __future__ import annotations

import math
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from qiuqiu.device.contracts import ScrcpyProtocolError
from qiuqiu.device.scrcpy import parse_video_packet_meta
from qiuqiu.vision.live_state import LiveVisionConfig
from qiuqiu.vision.screen_state import (
    ScreenObservation,
    ScreenPage,
    ScreenStateProvider,
)
from qiuqiu.vision.snapshot_adapter import VisionSnapshotAdapter
from qiuqiu.world.models import GameUiState

__all__ = [
    "AlignedMonotonicClock",
    "LatestFrameAdapter",
    "LatestFrameClassifierGate",
    "VisionProbeReadError",
    "read_raw_video_packet",
    "run_vision_probe",
    "summarize_numbers",
]

_HEADER_BYTES = 12

# Reasons indicating the real stream/transport or a fail-closed technical gate
# did not match the M3K/M3J contract. Page-classifier rejections
# (unknown_state/low_confidence) are reported separately and do not mean the
# packet adapter was wrong.
BLOCKING_REASONS = frozenset(
    {
        "protocol_error",
        "missing_pts",
        "empty_payload",
        "invalid_packet_flags",
        "missing_config",
        "keyframe_required",
        "pts_duplicate",
        "pts_regression",
        "decode_error",
        "decoder_failed",
        "unexpected_frame_count",
        "no_frame_decoded",
        "geometry_mismatch",
        "rotation_mismatch",
        "future_pts",
        "clock_regression",
        "classification_error",
        "invalid_observation",
        "observation_timestamp_mismatch",
    }
)


class VisionProbeReadError(RuntimeError):
    """Typed packet-read failure with bounded bytes-read evidence."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        bytes_read: int = 0,
        header_hex: str | None = None,
    ) -> None:
        self.code = code
        self.detail = detail
        self.bytes_read = int(bytes_read)
        self.header_hex = header_hex
        super().__init__(f"{code}: {detail}")


class AlignedMonotonicClock:
    """Monotonic clock mapped to PTS domain by a forward-only min offset.

    The first frame establishes the initial offset
    ``local_header_arrival_ms - frame_pts_ms``. Each later frame may lower
    that offset when its header was read with less queueing delay; lowering
    the offset only moves ``now_ms`` forward (never backward), so M3J's clock
    monotonicity gate is preserved. The 500 ms M3J frame-age gate itself is
    untouched; this is clock-domain calibration, not a threshold change.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        if not callable(clock):
            raise TypeError("clock must be callable")
        self._clock = clock
        self._first_arrival_s: float | None = None
        self._first_pts_ms: float | None = None
        self._first_packet_index: int | None = None
        self._offset_ms: float | None = None
        self._offset_recalibrations = 0
        self._max_forward_step_ms = 0.0
        self._read_count = 0
        self._last_read_s: float | None = None

    @property
    def aligned(self) -> bool:
        return self._first_arrival_s is not None

    @property
    def first_arrival_s(self) -> float | None:
        return self._first_arrival_s

    @property
    def first_pts_ms(self) -> float | None:
        return self._first_pts_ms

    @property
    def read_count(self) -> int:
        return self._read_count

    @property
    def last_read_s(self) -> float | None:
        return self._last_read_s

    def align(
        self,
        first_pts_ms: float,
        *,
        packet_index: int | None = None,
        arrival_s: float | None = None,
    ) -> None:
        """Anchor local monotonic zero to the first frame's external PTS."""

        if self.aligned:
            return
        if isinstance(first_pts_ms, bool) or not isinstance(first_pts_ms, (int, float)):
            raise TypeError("first_pts_ms must be numeric")
        value = float(first_pts_ms)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("first_pts_ms must be finite and non-negative")
        if arrival_s is None:
            resolved_arrival_s = float(self._clock())
        else:
            if isinstance(arrival_s, bool) or not isinstance(arrival_s, (int, float)):
                raise TypeError("arrival_s must be numeric")
            resolved_arrival_s = float(arrival_s)
            if not math.isfinite(resolved_arrival_s):
                raise ValueError("arrival_s must be finite")
        self._first_arrival_s = resolved_arrival_s
        self._first_pts_ms = value
        self._first_packet_index = packet_index
        self._offset_ms = resolved_arrival_s * 1000.0 - value

    def observe_arrival(
        self,
        pts_ms: float,
        *,
        arrival_s: float,
        packet_index: int | None = None,
    ) -> None:
        """Update the forward-only lower-envelope offset from one frame arrival."""

        if isinstance(pts_ms, bool) or not isinstance(pts_ms, (int, float)):
            raise TypeError("pts_ms must be numeric")
        frame_pts_ms = float(pts_ms)
        if not math.isfinite(frame_pts_ms) or frame_pts_ms < 0.0:
            raise ValueError("pts_ms must be finite and non-negative")
        if isinstance(arrival_s, bool) or not isinstance(arrival_s, (int, float)):
            raise TypeError("arrival_s must be numeric")
        local_arrival_s = float(arrival_s)
        if not math.isfinite(local_arrival_s):
            raise ValueError("arrival_s must be finite")
        if not self.aligned:
            self.align(
                frame_pts_ms,
                packet_index=packet_index,
                arrival_s=local_arrival_s,
            )
            return
        assert self._offset_ms is not None
        candidate_offset_ms = local_arrival_s * 1000.0 - frame_pts_ms
        if candidate_offset_ms < self._offset_ms:
            step_ms = self._offset_ms - candidate_offset_ms
            self._offset_ms = candidate_offset_ms
            self._offset_recalibrations += 1
            self._max_forward_step_ms = max(self._max_forward_step_ms, step_ms)

    def __call__(self) -> float:
        if self._offset_ms is None:
            raise RuntimeError("monotonic probe clock is not aligned yet")
        now_s = float(self._clock())
        self._read_count += 1
        self._last_read_s = now_s
        return now_s * 1000.0 - self._offset_ms

    def snapshot(self) -> dict[str, Any]:
        return {
            "first_frame_packet_index": self._first_packet_index,
            "first_frame_pts_ms": self._first_pts_ms,
            "first_frame_arrival_monotonic_ms": (
                round(self._first_arrival_s * 1000.0, 3)
                if self._first_arrival_s is not None
                else None
            ),
            "formula": (
                "now_ms = local_monotonic_ms - forward_only_min_offset_ms; "
                "offset = local_header_arrival_ms - frame_pts_ms"
            ),
            "current_offset_ms": (
                round(self._offset_ms, 3) if self._offset_ms is not None else None
            ),
            "offset_recalibrations": self._offset_recalibrations,
            "max_forward_clock_step_ms": round(self._max_forward_step_ms, 3),
            "read_count": self._read_count,
            "last_read_monotonic_ms": (
                round(self._last_read_s * 1000.0, 3)
                if self._last_read_s is not None
                else None
            ),
        }


class LatestFrameClassifierGate:
    """Classifier wrapper that can reject an older frame before real work.

    A skipped frame still returns a valid unknown ``ScreenObservation`` at the
    exact packet timestamp, so the existing M3J pipeline rejects it through
    the normal unknown-state gate (never accepted). The real classifier
    (``ConservativeScreenStateClassifier``) is not called for skipped frames.
    """

    def __init__(self, inner: ScreenStateProvider) -> None:
        if not callable(getattr(inner, "observe", None)):
            raise TypeError("inner classifier must implement observe(frame_bgr, timestamp_ms)")
        self._inner = inner
        self._allow_classify = True
        self._skip_reason: str | None = None
        self.real_calls = 0
        self.skipped_calls = 0
        self.last_action = "classify"
        self.last_skip_reason: str | None = None

    def set_next_frame_classify(
        self,
        allow_classify: bool,
        skip_reason: str | None = None,
    ) -> None:
        if not isinstance(allow_classify, bool):
            raise TypeError("allow_classify must be a bool")
        if not allow_classify and not skip_reason:
            raise ValueError("skip_reason is required when skipping classification")
        self._allow_classify = allow_classify
        self._skip_reason = None if allow_classify else str(skip_reason)

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> ScreenObservation:
        if not self._allow_classify:
            self.skipped_calls += 1
            self.last_action = "skipped"
            self.last_skip_reason = self._skip_reason
            return ScreenObservation(
                timestamp_ms=float(timestamp_ms),
                ui_state=GameUiState.UNKNOWN,
                page=ScreenPage.UNKNOWN,
                confidence=0.0,
                evidence={
                    "reason": "latest-frame-skipped",
                    "scheduler_reason": self._skip_reason,
                },
            )
        self.real_calls += 1
        self.last_action = "classify"
        self.last_skip_reason = None
        return self._inner.observe(frame_bgr, timestamp_ms)

    def stats(self) -> dict[str, Any]:
        return {
            "real_calls": self.real_calls,
            "skipped_calls": self.skipped_calls,
            "last_action": self.last_action,
            "last_skip_reason": self.last_skip_reason,
        }


class LatestFrameAdapter:
    """Adapter wrapper: decode every packet; classify only the newest frame.

    Before delegating a frame packet to the M3K adapter, it asks
    ``ready_check`` whether more unread bytes are already queued in the video
    socket. If so, this frame is older than a packet already waiting, and the
    injected classifier gate is told not to call the real classifier for this
    frame. All packets (including configs and keyframes) still go through the
    M3K/M3J adapter in exact arrival order, so decoder reference state,
    config-SPS/PPS grouping, awaiting-keyframe semantics and strict PTS checks
    remain unchanged.
    """

    def __init__(
        self,
        inner: Any,
        *,
        classifier_gate: LatestFrameClassifierGate,
        ready_check: Callable[[], bool],
        policy: str = "decode-all/classify-when-no-queued-newer-frame",
    ) -> None:
        if not callable(getattr(inner, "process_raw_packet", None)):
            raise TypeError("inner adapter must implement process_raw_packet(raw)")
        if not callable(getattr(inner, "close", None)):
            raise TypeError("inner adapter must implement close()")
        if not isinstance(classifier_gate, LatestFrameClassifierGate):
            raise TypeError("classifier_gate must be a LatestFrameClassifierGate")
        if not callable(ready_check):
            raise TypeError("ready_check must be callable")
        self._inner = inner
        self._gate = classifier_gate
        self._ready_check = ready_check
        self.scheduler_policy = policy
        self.latest_only_enabled = True
        self.last_scheduler_decision: dict[str, Any] | None = None

    def process_raw_packet(self, raw: bytes) -> Any:
        meta = None
        if len(raw) >= _HEADER_BYTES:
            try:
                meta = parse_video_packet_meta(bytes(raw[:_HEADER_BYTES]))
            except Exception:  # noqa: BLE001 - inner adapter reports protocol_error
                meta = None
        if meta is not None and not meta.is_config:
            newer_waiting = bool(self._ready_check())
            if newer_waiting:
                reason = "drained-older"
                self._gate.set_next_frame_classify(False, reason)
                decision = {"skipped": True, "reason": reason}
            else:
                self._gate.set_next_frame_classify(True)
                decision = {"skipped": False, "reason": None}
        else:
            self._gate.set_next_frame_classify(True)
            decision = {"skipped": False, "reason": "non-frame"}
        self.last_scheduler_decision = decision
        return self._inner.process_raw_packet(raw)

    def close(self) -> None:
        self._inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _read_exact_bounded(
    sock: Any,
    size: int,
    *,
    overall_deadline_s: float,
    idle_timeout_s: float,
    poll_s: float,
    clock: Callable[[], float],
    boundary: str,
    header_hex: str | None = None,
) -> bytes:
    if size == 0:
        return b""
    chunks: list[bytes] = []
    got = 0
    last_progress = clock()
    while got < size:
        now = clock()
        if now >= overall_deadline_s:
            if got == 0 and boundary == "header":
                raise VisionProbeReadError(
                    "deadline",
                    "overall observation deadline reached at packet boundary",
                    bytes_read=0,
                    header_hex=header_hex,
                )
            raise VisionProbeReadError(
                "partial_timeout",
                f"overall deadline reached after {got}/{size} bytes",
                bytes_read=got,
                header_hex=header_hex,
            )
        idle_left = last_progress + idle_timeout_s - now
        if idle_left <= 0.0:
            code = (
                "idle_timeout"
                if got == 0 and boundary == "header"
                else "partial_timeout"
            )
            raise VisionProbeReadError(
                code,
                f"no progress for {idle_timeout_s:.3f}s after {got}/{size} bytes",
                bytes_read=got,
                header_hex=header_hex,
            )
        wait_s = min(poll_s, overall_deadline_s - now, idle_left)
        if wait_s <= 0.0:
            continue
        try:
            sock.settimeout(max(0.001, wait_s))
        except OSError as exc:
            raise VisionProbeReadError(
                "socket_error",
                f"settimeout failed: {type(exc).__name__}: {exc}",
                bytes_read=got,
                header_hex=header_hex,
            ) from exc
        try:
            chunk = sock.recv(size - got)
        except TimeoutError:
            continue
        except OSError as exc:
            raise VisionProbeReadError(
                "socket_error",
                f"recv failed: {type(exc).__name__}: {exc}",
                bytes_read=got,
                header_hex=header_hex,
            ) from exc
        if not chunk:
            code = "eof" if got == 0 and boundary == "header" else "truncated"
            raise VisionProbeReadError(
                code,
                f"EOF after {got}/{size} bytes",
                bytes_read=got,
                header_hex=header_hex,
            )
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise VisionProbeReadError(
                "socket_error",
                f"recv returned non-bytes type {type(chunk).__name__}",
                bytes_read=got,
                header_hex=header_hex,
            )
        data = bytes(chunk)
        chunks.append(data)
        got += len(data)
        last_progress = clock()
    return b"".join(chunks)


def read_raw_video_packet(
    sock: Any,
    *,
    overall_deadline_s: float,
    idle_timeout_s: float,
    clock: Callable[[], float] = time.monotonic,
    poll_s: float = 0.25,
) -> tuple[bytes, Any, bytes, float]:
    """Read exactly one scrcpy 12-byte header + exact payload.

    Returns ``(raw_packet, meta, header_bytes, header_arrival_local_s)``.
    ``header_arrival_local_s`` is taken when the 12-byte header is complete,
    not after the possibly-large H.264 payload; this keeps the monotonic/PTS
    clock anchor independent of keyframe payload transfer time. Payload bytes
    are never logged or returned in the probe JSON.
    """

    header = _read_exact_bounded(
        sock,
        _HEADER_BYTES,
        overall_deadline_s=overall_deadline_s,
        idle_timeout_s=idle_timeout_s,
        poll_s=poll_s,
        clock=clock,
        boundary="header",
    )
    header_arrival_s = clock()
    header_hex = header.hex()
    try:
        meta = parse_video_packet_meta(header)
    except ScrcpyProtocolError as exc:
        raise VisionProbeReadError(
            "protocol_error",
            str(exc),
            bytes_read=_HEADER_BYTES,
            header_hex=header_hex,
        ) from exc
    payload = _read_exact_bounded(
        sock,
        int(meta.size),
        overall_deadline_s=overall_deadline_s,
        idle_timeout_s=idle_timeout_s,
        poll_s=poll_s,
        clock=clock,
        boundary="payload",
        header_hex=header_hex,
    )
    return header + payload, meta, header, header_arrival_s


def summarize_numbers(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "min": None, "p50": None, "p95": None, "max": None}
    ordered = sorted(float(value) for value in values)
    count = len(ordered)

    def percentile(fraction: float) -> float:
        index = (count - 1) * fraction
        lower = math.floor(index)
        upper = math.ceil(index)
        if lower == upper:
            return ordered[lower]
        weight = index - lower
        return ordered[lower] * (1.0 - weight) + ordered[upper] * weight

    return {
        "count": count,
        "min": round(ordered[0], 3),
        "p50": round(percentile(0.50), 3),
        "p95": round(percentile(0.95), 3),
        "max": round(ordered[-1], 3),
    }


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


def _observation_summary(observation: Any) -> dict[str, Any] | None:
    if observation is None:
        return None
    evidence = getattr(observation, "evidence", None)
    evidence_reason = None
    classifier_reason = None
    if isinstance(evidence, dict):
        evidence_reason = evidence.get("reason")
        classifier_reason = evidence.get("classifier_reason")
    return {
        "page": _enum_value(getattr(observation, "page", "unknown")),
        "ui_state": _enum_value(getattr(observation, "ui_state", "unknown")),
        "confidence": round(float(getattr(observation, "confidence", 0.0)), 4),
        "is_unknown": bool(getattr(observation, "is_unknown", False)),
        "evidence_reason": evidence_reason,
        "classifier_reason": classifier_reason,
    }


def _config_dict(config: Any) -> dict[str, Any] | None:
    if config is None:
        return None
    if isinstance(config, LiveVisionConfig):
        return asdict(config)
    fields = (
        "expected_width",
        "expected_height",
        "rotation_quarter_turns",
        "max_frame_age_ms",
        "min_confidence",
    )
    if all(hasattr(config, field) for field in fields):
        return {field: getattr(config, field) for field in fields}
    return None


def _bool_label(value: bool) -> str:
    return "true" if value else "false"


def _snapshot_summary(
    result: Any,
    *,
    now_ms: int,
    generation_ms: float,
    max_age_ms: int,
) -> dict[str, Any]:
    snapshot = result.snapshot
    return {
        "accepted": bool(result.accepted),
        "reason": _enum_value(result.reason),
        "detail": getattr(result, "detail", ""),
        "timestamp_ms": int(snapshot.timestamp_ms),
        "ui_state": _enum_value(snapshot.ui_state),
        "mode": str(snapshot.mode),
        "game_profile_present": snapshot.game_profile is not None,
        "entity_count": len(snapshot.entities),
        "entities_empty": len(snapshot.entities) == 0,
        "confidence": round(float(snapshot.confidence), 4),
        "provider": _enum_value(snapshot.provider),
        "provider_verified": bool(snapshot.provider_verified),
        "stale": bool(snapshot.stale),
        "is_stale_at_max_age": bool(snapshot.is_stale(now_ms, max_age_ms)),
        "is_fresh_at_max_age": bool(snapshot.is_fresh(now_ms, max_age_ms)),
        "now_ms": int(now_ms),
        "snapshot_generation_ms": round(float(generation_ms), 3),
    }


def run_vision_probe(
    video_socket: Any,
    *,
    adapter: Any,
    aligned_clock: AlignedMonotonicClock,
    duration_s: float = 10.0,
    hard_timeout_s: float = 20.0,
    min_packets: int = 150,
    min_frames: int = 30,
    max_packets: int = 2000,
    idle_timeout_s: float = 2.0,
    poll_s: float = 0.25,
    clock: Callable[[], float] = time.monotonic,
    config: Any = None,
    video_header: dict[str, Any] | None = None,
    snapshot_adapter: VisionSnapshotAdapter | None = None,
) -> dict[str, Any]:
    """Read packets for a bounded window and summarize sanitized evidence."""

    if not callable(getattr(adapter, "process_raw_packet", None)):
        raise TypeError("adapter must implement process_raw_packet(raw)")
    if not callable(getattr(adapter, "close", None)):
        raise TypeError("adapter must implement close()")
    if not callable(clock):
        raise TypeError("clock must be callable")
    if duration_s <= 0 or hard_timeout_s < duration_s:
        raise ValueError("require 0 < duration_s <= hard_timeout_s")
    if min_packets < 1 or min_frames < 1 or max_packets < min_packets:
        raise ValueError("invalid packet/frame targets")
    if idle_timeout_s <= 0 or poll_s <= 0:
        raise ValueError("idle_timeout_s and poll_s must be positive")
    if snapshot_adapter is not None and not callable(
        getattr(snapshot_adapter, "observe", None)
    ):
        raise TypeError("snapshot_adapter must implement observe(source, now_ms=...)")

    start_s = float(clock())
    hard_deadline_s = start_s + float(hard_timeout_s)
    packets: list[dict[str, Any]] = []
    config_sequence: list[dict[str, Any]] = []
    keyframe_sequence: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    frame_ages: list[float] = []
    accepted_frame_ages: list[float] = []
    frame_process_ms: list[float] = []
    accepted_frame_process_ms: list[float] = []
    post_decode_ms: list[float] = []
    packet_process_ms: list[float] = []
    decode_to_now_ms: list[float] = []
    frame_pts_ms: list[float] = []
    reason_counts: Counter[str] = Counter()
    frame_reason_counts: Counter[str] = Counter()
    page_counts: Counter[str] = Counter()
    ui_state_counts: Counter[str] = Counter()
    kind_counts: Counter[str] = Counter()
    scheduler_skip_reason_counts: Counter[str] = Counter()
    scheduler_skipped_outcome_reasons: Counter[str] = Counter()
    snapshot_reason_counts: Counter[str] = Counter()
    snapshot_ui_state_counts: Counter[str] = Counter()
    snapshot_accepted_ui_state_counts: Counter[str] = Counter()
    snapshot_provider_counts: Counter[str] = Counter()
    snapshot_provider_verified_counts: Counter[str] = Counter()
    snapshot_stale_counts: Counter[str] = Counter()
    snapshot_mode_counts: Counter[str] = Counter()
    snapshot_timestamps_ms: list[int] = []
    snapshot_accepted_timestamps_ms: list[int] = []
    snapshot_ages_ms: list[int] = []
    snapshot_accepted_ages_ms: list[int] = []
    snapshot_generation_ms: list[float] = []
    last_frame: dict[str, Any] | None = None
    last_accepted: dict[str, Any] | None = None
    last_snapshot: dict[str, Any] | None = None
    last_accepted_snapshot: dict[str, Any] | None = None
    had_accepted_snapshot = False
    stop_reason = "not_started"
    packets_total = 0
    config_packets = 0
    keyframe_packets = 0
    frame_packets = 0
    decoded_frames = 0
    accepted_frames = 0
    rejected_frames = 0
    adapter_rejected_packets = 0
    scheduler_skipped_frames = 0
    snapshot_total = 0
    snapshot_accepted = 0
    snapshot_rejected = 0
    snapshot_missing_frames = 0
    snapshot_violations = 0
    snapshot_scheduler_skipped_accepted = 0
    snapshot_live_accepted_but_rejected = 0
    snapshot_rejected_after_accepted = 0
    snapshot_rejected_after_accepted_fail_closed = 0
    snapshot_entities_nonempty_count = 0
    snapshot_entities_max = 0
    snapshot_profile_present_count = 0
    snapshot_error_count = 0
    adapter_closed = False
    close_error: str | None = None
    snapshot_max_age_ms = (
        int(getattr(snapshot_adapter, "max_age_ms", 500))
        if snapshot_adapter is not None
        else 500
    )
    snapshot_min_confidence = (
        float(getattr(snapshot_adapter, "min_confidence", 0.60))
        if snapshot_adapter is not None
        else 0.60
    )

    try:
        while True:
            elapsed = float(clock()) - start_s
            if (
                elapsed >= duration_s
                and packets_total >= min_packets
                and decoded_frames >= min_frames
            ):
                stop_reason = "duration_and_targets_reached"
                break
            if elapsed >= hard_timeout_s:
                stop_reason = "hard_timeout"
                break
            if packets_total >= max_packets:
                stop_reason = "max_packets_reached"
                break

            try:
                raw, meta, header, arrival_s = read_raw_video_packet(
                    video_socket,
                    overall_deadline_s=hard_deadline_s,
                    idle_timeout_s=idle_timeout_s,
                    clock=clock,
                    poll_s=poll_s,
                )
            except VisionProbeReadError as exc:
                if exc.code == "deadline":
                    stop_reason = "hard_timeout"
                else:
                    stop_reason = exc.code
                    errors.append(
                        {
                            "index": packets_total + 1,
                            "at_elapsed_ms": round((float(clock()) - start_s) * 1000.0, 3),
                            "code": exc.code,
                            "detail": exc.detail,
                            "bytes_read": exc.bytes_read,
                            "header_hex": exc.header_hex,
                        }
                    )
                break

            packets_total += 1
            packet_index = packets_total
            if meta.is_config:
                config_packets += 1
            if meta.is_key_frame:
                keyframe_packets += 1
            if not meta.is_config:
                frame_packets += 1
                frame_pts_ms.append(meta.pts_us / 1000.0)

            newly_aligned = False
            if not meta.is_config:
                was_aligned = aligned_clock.aligned
                aligned_clock.observe_arrival(
                    meta.pts_us / 1000.0,
                    arrival_s=arrival_s,
                    packet_index=packet_index,
                )
                newly_aligned = not was_aligned

            pre_read_count = aligned_clock.read_count
            process_start_s = float(clock())
            outcome: Any = None
            adapter_exception: BaseException | None = None
            try:
                outcome = adapter.process_raw_packet(raw)
            except Exception as exc:  # noqa: BLE001 - record fail-closed evidence
                adapter_exception = exc
            process_end_s = float(clock())
            process_ms = max(0.0, (process_end_s - process_start_s) * 1000.0)
            packet_process_ms.append(process_ms)
            scheduler_decision = getattr(adapter, "last_scheduler_decision", None)
            scheduler_skipped = bool(
                isinstance(scheduler_decision, dict)
                and scheduler_decision.get("skipped")
            )
            scheduler_skip_reason = (
                str(scheduler_decision.get("reason"))
                if scheduler_skipped and isinstance(scheduler_decision, dict)
                else None
            )
            if scheduler_skipped:
                scheduler_skipped_frames += 1
                scheduler_skip_reason_counts[scheduler_skip_reason or "unknown"] += 1

            kind = "exception"
            accepted = False
            reason = "adapter_exception"
            config_size = None
            error_text = None
            live_result = None
            observation = None
            live_summary: dict[str, Any] | None = None
            decode_to_now_call_ms: float | None = None
            if adapter_exception is not None:
                error_text = f"{type(adapter_exception).__name__}: {adapter_exception}"
                errors.append(
                    {
                        "index": packet_index,
                        "at_elapsed_ms": round((process_end_s - start_s) * 1000.0, 3),
                        "code": "adapter_exception",
                        "detail": error_text,
                        "header_hex": header.hex(),
                    }
                )
                stop_reason = "adapter_exception"
            else:
                kind = _enum_value(getattr(outcome, "kind", "unknown"))
                accepted = bool(getattr(outcome, "accepted", False))
                reason = str(getattr(outcome, "reason", "unknown"))
                config_size = getattr(outcome, "config_size", None)
                error_text = getattr(outcome, "error", None)
                live_result = getattr(outcome, "live_result", None)
                observation = getattr(outcome, "observation", None)
                if aligned_clock.read_count > pre_read_count:
                    read_s = aligned_clock.last_read_s
                    if read_s is not None:
                        decode_to_now_call_ms = max(
                            0.0,
                            (read_s - arrival_s) * 1000.0,
                        )
                        decode_to_now_ms.append(decode_to_now_call_ms)
                if live_result is not None:
                    frame_age = getattr(live_result, "frame_age_ms", None)
                    if isinstance(frame_age, (int, float)) and not isinstance(
                        frame_age, bool
                    ):
                        frame_ages.append(float(frame_age))
                        if accepted:
                            accepted_frame_ages.append(float(frame_age))
                    if (
                        kind == "frame"
                        and decode_to_now_call_ms is not None
                    ):
                        post_decode_ms.append(
                            max(0.0, process_ms - decode_to_now_call_ms)
                        )
                    width = getattr(live_result, "width", None)
                    height = getattr(live_result, "height", None)
                    if width is not None and height is not None:
                        decoded_frames += 1
                    lr_observation = getattr(live_result, "observation", None)
                    live_summary = {
                        "pts_ms": round(float(getattr(live_result, "pts_ms", 0.0)), 3),
                        "now_ms": round(float(getattr(live_result, "now_ms", 0.0)), 3),
                        "frame_age_ms": (
                            round(float(frame_age), 3)
                            if isinstance(frame_age, (int, float))
                            else None
                        ),
                        "width": width,
                        "height": height,
                        "accepted": bool(getattr(live_result, "accepted", False)),
                        "reason": _enum_value(
                            getattr(live_result, "reason", "unknown")
                        ),
                        "observation": _observation_summary(lr_observation),
                    }
                    if not meta.is_config:
                        frame_reason_counts[
                            _enum_value(getattr(live_result, "reason", "unknown"))
                        ] += 1
                    obs = lr_observation if lr_observation is not None else observation
                    if accepted:
                        accepted_frames += 1
                        accepted_frame_process_ms.append(process_ms)
                        if obs is not None:
                            page_counts[_enum_value(getattr(obs, "page", "unknown"))] += 1
                            ui_state_counts[
                                _enum_value(getattr(obs, "ui_state", "unknown"))
                            ] += 1
                    elif kind == "frame":
                        rejected_frames += 1
                    obs_summary = _observation_summary(obs)
                    last_frame = {
                        "index": packet_index,
                        "pts_us": meta.pts_us,
                        "pts_ms": round(meta.pts_us / 1000.0, 3),
                        "accepted": accepted,
                        "reason": reason,
                        "observation": obs_summary,
                    }
                    if accepted:
                        last_accepted = dict(last_frame)
                elif kind == "rejected":
                    adapter_rejected_packets += 1
                if kind == "frame":
                    frame_process_ms.append(process_ms)
                reason_counts[reason] += 1
                kind_counts[kind] += 1
            if scheduler_skipped:
                scheduler_skipped_outcome_reasons[reason] += 1

            snapshot_summary: dict[str, Any] | None = None
            if snapshot_adapter is not None and not meta.is_config:
                snapshot_total += 1
                snapshot_now_ms: int | None = None
                try:
                    raw_now = float(aligned_clock())
                    if math.isfinite(raw_now) and raw_now >= 0.0:
                        snapshot_now_ms = math.ceil(raw_now)
                except Exception:  # noqa: BLE001 - fallback evidence below
                    snapshot_now_ms = None
                if snapshot_now_ms is None and live_result is not None:
                    raw_now = getattr(live_result, "now_ms", None)
                    if (
                        isinstance(raw_now, (int, float))
                        and not isinstance(raw_now, bool)
                        and math.isfinite(float(raw_now))
                        and float(raw_now) >= 0.0
                    ):
                        snapshot_now_ms = math.ceil(float(raw_now))
                if snapshot_now_ms is None:
                    snapshot_now_ms = 0

                if live_result is not None:
                    snapshot_source: Any = live_result
                elif (
                    isinstance(observation, ScreenObservation)
                    and accepted
                    and not scheduler_skipped
                ):
                    snapshot_source = observation
                else:
                    snapshot_source = ScreenObservation(
                        timestamp_ms=meta.pts_us / 1000.0,
                        ui_state=GameUiState.UNKNOWN,
                        page=ScreenPage.UNKNOWN,
                        confidence=0.0,
                        evidence={
                            "reason": "adapter_rejected",
                            "outcome_reason": reason,
                            "scheduler_skipped": scheduler_skipped,
                        },
                    )
                snapshot_start_s = float(clock())
                try:
                    snapshot_result = snapshot_adapter.observe(
                        snapshot_source, now_ms=snapshot_now_ms
                    )
                    snapshot_gen_ms = max(
                        0.0, (float(clock()) - snapshot_start_s) * 1000.0
                    )
                    snapshot_summary = _snapshot_summary(
                        snapshot_result,
                        now_ms=snapshot_now_ms,
                        generation_ms=snapshot_gen_ms,
                        max_age_ms=snapshot_max_age_ms,
                    )
                    snapshot_summary.update(
                        {
                            "index": packet_index,
                            "scheduler_skipped": scheduler_skipped,
                            "scheduler_skip_reason": scheduler_skip_reason,
                            "live_accepted": (
                                bool(getattr(live_result, "accepted", False))
                                if live_result is not None
                                else None
                            ),
                            "outcome_reason": reason,
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - fail-closed evidence
                    snapshot_error_count += 1
                    snapshot_violations += 1
                    errors.append(
                        {
                            "index": packet_index,
                            "at_elapsed_ms": round((process_end_s - start_s) * 1000.0, 3),
                            "code": "snapshot_adapter_exception",
                            "detail": f"{type(exc).__name__}: {exc}",
                        }
                    )
                else:
                    snap = snapshot_summary
                    snap_ts = int(snap["timestamp_ms"])
                    snap_age = int(snapshot_now_ms) - snap_ts
                    snapshot_timestamps_ms.append(snap_ts)
                    snapshot_ages_ms.append(snap_age)
                    snapshot_generation_ms.append(snapshot_gen_ms)
                    snapshot_reason_counts[snap["reason"]] += 1
                    snapshot_ui_state_counts[snap["ui_state"]] += 1
                    snapshot_provider_counts[snap["provider"]] += 1
                    snapshot_provider_verified_counts[
                        _bool_label(snap["provider_verified"])
                    ] += 1
                    snapshot_stale_counts[_bool_label(snap["stale"])] += 1
                    snapshot_mode_counts[snap["mode"]] += 1
                    if snap["entity_count"] > 0:
                        snapshot_entities_nonempty_count += 1
                    snapshot_entities_max = max(
                        snapshot_entities_max, int(snap["entity_count"])
                    )
                    if snap["game_profile_present"]:
                        snapshot_profile_present_count += 1

                    common_ok = (
                        snap["provider"] == "vision"
                        and snap["provider_verified"] is False
                        and snap["entity_count"] == 0
                        and snap["entities_empty"] is True
                        and snap["mode"] == "unknown"
                        and snap["game_profile_present"] is False
                    )
                    if snap["accepted"]:
                        snapshot_accepted += 1
                        snapshot_accepted_ui_state_counts[snap["ui_state"]] += 1
                        snapshot_accepted_timestamps_ms.append(snap_ts)
                        snapshot_accepted_ages_ms.append(snap_age)
                        accepted_ok = (
                            common_ok
                            and snap["ui_state"] != "unknown"
                            and snap["stale"] is False
                            and snap["is_stale_at_max_age"] is False
                            and snap["is_fresh_at_max_age"] is True
                            and float(snap["confidence"]) >= snapshot_min_confidence
                        )
                        if not accepted_ok:
                            snapshot_violations += 1
                        if scheduler_skipped:
                            snapshot_scheduler_skipped_accepted += 1
                            snapshot_violations += 1
                        last_accepted_snapshot = dict(snap)
                        had_accepted_snapshot = True
                    else:
                        snapshot_rejected += 1
                        snapshot_fail_closed = (
                            common_ok
                            and snap["ui_state"] == "unknown"
                            and snap["stale"] is True
                            and snap["is_stale_at_max_age"] is True
                            and snap["is_fresh_at_max_age"] is False
                            and float(snap["confidence"]) == 0.0
                        )
                        if not snapshot_fail_closed:
                            snapshot_violations += 1
                        if (
                            live_result is not None
                            and getattr(live_result, "accepted", False)
                        ):
                            snapshot_live_accepted_but_rejected += 1
                        if had_accepted_snapshot:
                            snapshot_rejected_after_accepted += 1
                            if snapshot_fail_closed:
                                snapshot_rejected_after_accepted_fail_closed += 1
                    last_snapshot = dict(snap)

            record: dict[str, Any] = {
                "index": packet_index,
                "arrival_elapsed_ms": round((arrival_s - start_s) * 1000.0, 3),
                "header_hex": header.hex(),
                "pts_us": meta.pts_us,
                "pts_ms": round(meta.pts_us / 1000.0, 3),
                "size": meta.size,
                "is_config": meta.is_config,
                "is_key_frame": meta.is_key_frame,
                "kind": kind,
                "accepted": accepted,
                "reason": reason,
                "config_size": config_size,
                "error": error_text,
                "process_ms": round(process_ms, 3),
                "decode_to_now_call_ms": (
                    round(decode_to_now_call_ms, 3)
                    if decode_to_now_call_ms is not None
                    else None
                ),
                "live_result": live_summary,
                "observation": _observation_summary(observation),
                "clock_newly_aligned": newly_aligned,
                "scheduler_skipped": scheduler_skipped,
                "scheduler_skip_reason": scheduler_skip_reason,
                "snapshot": snapshot_summary,
            }
            packets.append(record)
            if meta.is_config:
                config_sequence.append(
                    {
                        "index": packet_index,
                        "pts_us": meta.pts_us,
                        "pts_ms": round(meta.pts_us / 1000.0, 3),
                        "size": meta.size,
                        "config_size_after": config_size,
                        "reason": reason,
                    }
                )
            if meta.is_key_frame:
                keyframe_sequence.append(
                    {
                        "index": packet_index,
                        "pts_us": meta.pts_us,
                        "pts_ms": round(meta.pts_us / 1000.0, 3),
                        "size": meta.size,
                        "kind": kind,
                        "accepted": accepted,
                        "reason": reason,
                        "decoded_size": (
                            [
                                getattr(live_result, "width", None),
                                getattr(live_result, "height", None),
                            ]
                            if live_result is not None
                            else None
                        ),
                    }
                )
            if adapter_exception is not None:
                break
    finally:
        try:
            adapter.close()
            adapter_closed = True
        except Exception as exc:  # noqa: BLE001 - cleanup evidence
            close_error = f"{type(exc).__name__}: {exc}"
            errors.append(
                {
                    "index": None,
                    "at_elapsed_ms": round((float(clock()) - start_s) * 1000.0, 3),
                    "code": "adapter_close_error",
                    "detail": close_error,
                }
            )

    elapsed_s = max(0.0, float(clock()) - start_s)
    duration_ok = elapsed_s >= duration_s - 0.25
    counts_ok = packets_total >= min_packets and decoded_frames >= min_frames
    sample_sufficient = duration_ok or counts_ok
    if snapshot_adapter is not None:
        snapshot_missing_frames = max(
            snapshot_missing_frames, frame_packets - snapshot_total
        )
    structural_reasons = sorted(
        reason
        for reason in reason_counts
        if reason in BLOCKING_REASONS
    )
    blocked_reasons: list[str] = list(structural_reasons)
    if any(
        item.get("code") in {"protocol_error", "socket_error", "adapter_exception"}
        for item in errors
    ):
        blocked_reasons.append("stream_or_adapter_error")
    if not sample_sufficient:
        blocked_reasons.append("sample_targets_not_met")
    if decoded_frames == 0:
        blocked_reasons.append("no_decoded_frames")
    if close_error is not None:
        blocked_reasons.append("adapter_close_error")
    if snapshot_adapter is not None and (
        snapshot_violations > 0
        or snapshot_missing_frames > 0
        or snapshot_error_count > 0
    ):
        blocked_reasons.append("snapshot_integration_failure")
    if blocked_reasons:
        status = "blocked"
    elif accepted_frames == 0:
        status = "page_unknown"
    else:
        status = "ok"

    pts_pairs: list[float] = []
    if frame_pts_ms:
        pts_pairs = [
            frame_pts_ms[index] - frame_pts_ms[index - 1]
            for index in range(1, len(frame_pts_ms))
        ]
    duplicate_pts = sum(1 for value in pts_pairs if value == 0.0)
    regression_pts = sum(1 for value in pts_pairs if value < 0.0)
    state_refresh_rate_hz = (
        round(accepted_frames / elapsed_s, 3) if elapsed_s > 0 else None
    )
    if snapshot_adapter is None:
        snapshot_report: dict[str, Any] = {"enabled": False}
    else:
        snapshot_report = {
            "enabled": True,
            "config": {
                "max_age_ms": snapshot_max_age_ms,
                "min_confidence": snapshot_min_confidence,
                "profile": None,
                "require_profile": bool(
                    getattr(snapshot_adapter, "require_profile", False)
                ),
            },
            "counts": {
                "frames_expected": frame_packets,
                "snapshots_total": snapshot_total,
                "accepted": snapshot_accepted,
                "rejected": snapshot_rejected,
                "missing": snapshot_missing_frames,
                "live_accepted_but_snapshot_rejected": (
                    snapshot_live_accepted_but_rejected
                ),
                "scheduler_skipped": scheduler_skipped_frames,
                "scheduler_skipped_snapshot_accepted": (
                    snapshot_scheduler_skipped_accepted
                ),
                "rejected_after_accepted": snapshot_rejected_after_accepted,
                "rejected_after_accepted_fail_closed": (
                    snapshot_rejected_after_accepted_fail_closed
                ),
                "fail_closed_violations": snapshot_violations,
                "error_count": snapshot_error_count,
            },
            "reason_counts": dict(sorted(snapshot_reason_counts.items())),
            "ui_state_counts": dict(sorted(snapshot_ui_state_counts.items())),
            "accepted_ui_state_counts": dict(
                sorted(snapshot_accepted_ui_state_counts.items())
            ),
            "provider_counts": dict(sorted(snapshot_provider_counts.items())),
            "provider_verified_counts": dict(
                sorted(snapshot_provider_verified_counts.items())
            ),
            "stale_counts": dict(sorted(snapshot_stale_counts.items())),
            "mode_counts": dict(sorted(snapshot_mode_counts.items())),
            "entities_nonempty_count": snapshot_entities_nonempty_count,
            "entities_max": snapshot_entities_max,
            "game_profile_present_count": snapshot_profile_present_count,
            "timestamp_ms": summarize_numbers(
                [float(value) for value in snapshot_timestamps_ms]
            ),
            "accepted_timestamp_ms": summarize_numbers(
                [float(value) for value in snapshot_accepted_timestamps_ms]
            ),
            "snapshot_age_ms": summarize_numbers(
                [float(value) for value in snapshot_ages_ms]
            ),
            "accepted_snapshot_age_ms": summarize_numbers(
                [float(value) for value in snapshot_accepted_ages_ms]
            ),
            "generation_ms": summarize_numbers(snapshot_generation_ms),
            "last_snapshot": last_snapshot,
            "last_accepted_snapshot": last_accepted_snapshot,
        }

    return {
        "phase": "M3L",
        "status": status,
        "blocked_reasons": sorted(set(blocked_reasons)),
        "video_header": video_header,
        "config": _config_dict(config),
        "observation": {
            "target_duration_s": duration_s,
            "hard_timeout_s": hard_timeout_s,
            "min_packets": min_packets,
            "min_frames": min_frames,
            "elapsed_s": round(elapsed_s, 3),
            "stop_reason": stop_reason,
            "duration_ok": duration_ok,
            "counts_ok": counts_ok,
            "sample_sufficient": sample_sufficient,
            "accepted_frame_ratio": (
                round(accepted_frames / frame_packets, 4)
                if frame_packets
                else None
            ),
            "state_refresh_rate_hz": state_refresh_rate_hz,
        },
        "clock_alignment": aligned_clock.snapshot(),
        "counts": {
            "packets_total": packets_total,
            "config_packets": config_packets,
            "keyframe_packets": keyframe_packets,
            "frame_packets": frame_packets,
            "decoded_frames": decoded_frames,
            "accepted_frames": accepted_frames,
            "rejected_frames": rejected_frames,
            "adapter_rejected_packets": adapter_rejected_packets,
            "scheduler_skipped_frames": scheduler_skipped_frames,
            "error_records": len(errors),
        },
        "scheduler": {
            "enabled": bool(getattr(adapter, "latest_only_enabled", False)),
            "policy": getattr(adapter, "scheduler_policy", None),
            "skipped_frames": scheduler_skipped_frames,
            "skip_reason_counts": dict(sorted(scheduler_skip_reason_counts.items())),
            "skipped_outcome_reason_counts": dict(
                sorted(scheduler_skipped_outcome_reasons.items())
            ),
            "note": (
                "latest-frame scheduler still decodes every H.264 frame to preserve "
                "reference state, but older frames are not sent to the real "
                "classifier; M3J rejects them fail-closed (not accepted)."
                if getattr(adapter, "latest_only_enabled", False)
                else "scheduler disabled; every frame is offered to the real classifier"
            ),
        },
        "kind_counts": dict(sorted(kind_counts.items())),
        "reason_counts": dict(sorted(reason_counts.items())),
        "frame_reason_counts": dict(sorted(frame_reason_counts.items())),
        "gate_rejection_counts": {
            reason: count
            for reason, count in sorted(frame_reason_counts.items())
            if reason != "ok"
        },
        "page_distribution": dict(sorted(page_counts.items())),
        "ui_state_distribution": dict(sorted(ui_state_counts.items())),
        "config_sequence": config_sequence,
        "keyframe_sequence": keyframe_sequence,
        "pts_analysis": {
            "frame_pts_count": len(frame_pts_ms),
            "first_pts_ms": frame_pts_ms[0] if frame_pts_ms else None,
            "last_pts_ms": frame_pts_ms[-1] if frame_pts_ms else None,
            "duplicate_count": duplicate_pts,
            "regression_count": regression_pts,
            "strictly_increasing": not duplicate_pts and not regression_pts,
            "delta_ms": summarize_numbers(pts_pairs),
        },
        "latency_ms": {
            "frame_age": summarize_numbers(frame_ages),
            "frame_age_decoded": summarize_numbers(frame_ages),
            "frame_age_accepted": summarize_numbers(accepted_frame_ages),
            "decode_plus_gate_process": summarize_numbers(frame_process_ms),
            "accepted_frame_process": summarize_numbers(accepted_frame_process_ms),
            "post_decode_process": summarize_numbers(post_decode_ms),
            "decode_to_now_call": summarize_numbers(decode_to_now_ms),
            "packet_process": summarize_numbers(packet_process_ms),
        },
        "final_classifier": last_frame,
        "last_accepted": last_accepted,
        "snapshot": snapshot_report,
        "adapter_closed": adapter_closed,
        "adapter_close_error": close_error,
        "errors": errors,
        "packets": packets,
    }


def set_probe_runtime_metadata(
    report: dict[str, Any],
    *,
    adb_serial: str | None,
    scrcpy_version: str,
    foreground_package: str | None,
    foreground_activity: str | None,
    session_cleanup_error: str | None,
    control_socket_present: bool,
    touch_input_sent: int = 0,
) -> None:
    """Attach sanitized environment/cleanup metadata to a probe report."""

    report["environment"] = {
        "adb_serial": adb_serial,
        "scrcpy_version": scrcpy_version,
        "foreground_package": foreground_package,
        "foreground_activity": foreground_activity,
        "control_socket_present": bool(control_socket_present),
        "touch_input_sent": int(touch_input_sent),
        "read_only_video": not control_socket_present and int(touch_input_sent) == 0,
    }
    report["session_cleanup"] = {
        "closed": session_cleanup_error is None,
        "error": session_cleanup_error,
    }
    if session_cleanup_error is not None:
        report["status"] = "blocked"
        report.setdefault("blocked_reasons", []).append("session_cleanup_error")
