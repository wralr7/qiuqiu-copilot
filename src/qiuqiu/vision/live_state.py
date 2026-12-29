"""Offline external-PTS H.264 → conservative live screen-state gate.

This module is the offline bridge between timestamped scrcpy-style H.264
packets and the existing conservative page classifier. It never accesses a
device, socket, subprocess or wall clock; callers inject:

* explicit external PTS (milliseconds) on every :class:`TimestampedVideoPacket`;
* a millisecond ``now_ms`` callable for frame-age decisions;
* an optional ``ScreenStateProvider`` (default: the M3C conservative
  color/layout classifier).

PTS contract
------------
Every packet MUST carry its own external PTS. The pipeline never guesses a
frame rate and never derives timestamps from an assumed FPS. Raw Annex-B
streams have no per-frame PTS; the caller is responsible for converting the
scrcpy 12-byte packet header ``pts_us`` to milliseconds (``pts_us / 1000.0``).
Each packet must contain exactly one complete H.264 access unit in Annex-B
form (including SPS/PPS for keyframes). A codec-config packet must be cached
and prepended to the following keyframe access unit before it is submitted;
config-only packets are not valid inputs to this pipeline.

Fail-closed gate
----------------
The pipeline never returns a live/known state for stale, mis-sized, mis-rotated
or low-confidence frames. Every rejected frame yields ``accepted=False``, an
``unknown`` :class:`ScreenObservation`, and a ``LiveFrameReason`` explaining
why. A decode error marks the decoder failed; subsequent packets are rejected
with ``decoder_failed`` until the caller explicitly calls :meth:`reset` and
resumes from a keyframe access unit that carries parameter sets. No raw image
is retained in results unless the caller explicitly opts in. No entities,
UIDs, coordinates, game profile claims or actions are produced.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import Enum
from types import TracebackType
from typing import Any, Self

import av
import numpy as np
from numpy.typing import NDArray

from qiuqiu.vision.screen_state import DEFAULT_MIN_CONFIDENCE as SCREEN_DEFAULT_MIN_CONFIDENCE
from qiuqiu.vision.screen_state import (
    MAX_ASPECT_RATIO,
    MIN_ASPECT_RATIO,
    MIN_FRAME_HEIGHT,
    MIN_FRAME_WIDTH,
    ConservativeScreenStateClassifier,
    ScreenObservation,
    ScreenPage,
    ScreenStateProvider,
)
from qiuqiu.world.models import GameUiState

__all__ = [
    "DEFAULT_EXPECTED_HEIGHT",
    "DEFAULT_EXPECTED_WIDTH",
    "DEFAULT_MAX_FRAME_AGE_MS",
    "DEFAULT_MIN_CONFIDENCE",
    "PIPELINE_VERSION",
    "LiveFrameReason",
    "LivePacketError",
    "LiveVisionClockError",
    "LiveVisionClosedError",
    "LiveVisionConfig",
    "LiveVisionConfigError",
    "LiveVisionError",
    "LiveVisionFrameResult",
    "LiveVisionStatePipeline",
    "TimestampedVideoPacket",
]

BgrImage = NDArray[np.uint8]

PIPELINE_VERSION = "m3j-external-pts-live-vision-v1"
DEFAULT_EXPECTED_WIDTH = 1920
DEFAULT_EXPECTED_HEIGHT = 1080
DEFAULT_MAX_FRAME_AGE_MS = 500.0
DEFAULT_MIN_CONFIDENCE = SCREEN_DEFAULT_MIN_CONFIDENCE


class LiveVisionError(ValueError):
    """Base error for live-vision packet/config/clock failures."""


class LiveVisionConfigError(LiveVisionError):
    """The pipeline configuration is invalid for the offline baseline."""


class LivePacketError(LiveVisionError):
    """A timestamped packet is missing required external PTS or data."""


class LiveVisionClockError(LiveVisionError):
    """The injected ``now_ms`` callable returned an invalid value."""


class LiveVisionClosedError(LiveVisionError):
    """The pipeline was closed and cannot process further packets."""


class LiveFrameReason(str, Enum):
    """Explicit acceptance/rejection reason for one frame decision."""

    OK = "ok"
    ROTATION_MISMATCH = "rotation_mismatch"
    CLOCK_REGRESSION = "clock_regression"
    DECODER_FAILED = "decoder_failed"
    PTS_DUPLICATE = "pts_duplicate"
    PTS_REGRESSION = "pts_regression"
    DECODE_ERROR = "decode_error"
    NO_FRAME_DECODED = "no_frame_decoded"
    UNEXPECTED_FRAME_COUNT = "unexpected_frame_count"
    GEOMETRY_MISMATCH = "geometry_mismatch"
    FUTURE_PTS = "future_pts"
    FRAME_STALE = "frame_stale"
    CLASSIFICATION_ERROR = "classification_error"
    INVALID_OBSERVATION = "invalid_observation"
    OBSERVATION_TIMESTAMP_MISMATCH = "observation_timestamp_mismatch"
    UNKNOWN_STATE = "unknown_state"
    LOW_CONFIDENCE = "low_confidence"


def _is_real_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


@dataclass(frozen=True)
class TimestampedVideoPacket:
    """One complete H.264 Annex-B access unit with an explicit external PTS.

    ``pts_ms`` is mandatory and must be a finite non-negative number; there is
    no default and no FPS fallback. ``data`` must be a non-empty bytes-like
    Annex-B access unit. ``is_key_frame`` is optional metadata from the packet
    source (informational only; the H.264 decoder still determines decoding).
    """

    pts_ms: float
    data: bytes
    is_key_frame: bool | None = None

    def __post_init__(self) -> None:
        if not _is_real_number(self.pts_ms):
            raise LivePacketError(
                "pts_ms must be an explicit finite non-negative external PTS "
                "(fps guessing is not allowed)"
            )
        pts = float(self.pts_ms)
        if not math.isfinite(pts) or pts < 0.0:
            raise LivePacketError(
                "pts_ms must be an explicit finite non-negative external PTS"
            )
        object.__setattr__(self, "pts_ms", pts)
        if not isinstance(self.data, (bytes, bytearray, memoryview)):
            raise LivePacketError("data must be bytes-like H.264 Annex-B access unit data")
        data = bytes(self.data)
        if not data:
            raise LivePacketError("data must not be empty")
        object.__setattr__(self, "data", data)
        if self.is_key_frame is not None and not isinstance(self.is_key_frame, bool):
            raise LivePacketError("is_key_frame must be bool or None")


@dataclass(frozen=True)
class LiveVisionConfig:
    """Explicit geometry/time thresholds; defaults target the clean E0 profile.

    ``expected_width``/``expected_height`` default to the verified 1920x1080
    clean E0 capture. A different geometry may be injected explicitly, but it
    must stay inside the conservative classifier's supported landscape 16:9
    family (and is still checked against every decoded frame). A non-zero
    ``rotation_quarter_turns`` is a valid config value but every frame is then
    rejected with ``rotation_mismatch`` because the classifier baseline is
    calibrated for 0 rotation only.
    """

    expected_width: int = DEFAULT_EXPECTED_WIDTH
    expected_height: int = DEFAULT_EXPECTED_HEIGHT
    rotation_quarter_turns: int = 0
    max_frame_age_ms: float = DEFAULT_MAX_FRAME_AGE_MS
    min_confidence: float = DEFAULT_MIN_CONFIDENCE

    def __post_init__(self) -> None:
        for name, value in (
            ("expected_width", self.expected_width),
            ("expected_height", self.expected_height),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise LiveVisionConfigError(f"{name} must be a positive integer")
        aspect = self.expected_width / self.expected_height
        if (
            self.expected_width < MIN_FRAME_WIDTH
            or self.expected_height < MIN_FRAME_HEIGHT
            or not MIN_ASPECT_RATIO <= aspect <= MAX_ASPECT_RATIO
        ):
            raise LiveVisionConfigError(
                "expected geometry must be inside the calibrated landscape 16:9 "
                f"family (>= {MIN_FRAME_WIDTH}x{MIN_FRAME_HEIGHT}, aspect "
                f"{MIN_ASPECT_RATIO}–{MAX_ASPECT_RATIO})"
            )
        if (
            isinstance(self.rotation_quarter_turns, bool)
            or not isinstance(self.rotation_quarter_turns, int)
            or not 0 <= self.rotation_quarter_turns <= 3
        ):
            raise LiveVisionConfigError("rotation_quarter_turns must be an integer in [0, 3]")
        if not _is_real_number(self.max_frame_age_ms):
            raise LiveVisionConfigError("max_frame_age_ms must be a finite positive number")
        max_age = float(self.max_frame_age_ms)
        if not math.isfinite(max_age) or max_age <= 0.0:
            raise LiveVisionConfigError("max_frame_age_ms must be a finite positive number")
        object.__setattr__(self, "max_frame_age_ms", max_age)
        if not _is_real_number(self.min_confidence):
            raise LiveVisionConfigError("min_confidence must be a finite number in [0, 1]")
        min_conf = float(self.min_confidence)
        if not math.isfinite(min_conf) or not 0.0 <= min_conf <= 1.0:
            raise LiveVisionConfigError("min_confidence must be a finite number in [0, 1]")
        object.__setattr__(self, "min_confidence", min_conf)


@dataclass(frozen=True)
class LiveVisionFrameResult:
    """Per-frame fail-closed decision; no image is retained by default."""

    pts_ms: float
    now_ms: float
    frame_age_ms: float
    width: int | None
    height: int | None
    observation: ScreenObservation
    accepted: bool
    reason: LiveFrameReason
    is_key_frame: bool | None = None
    frame_bgr: BgrImage | None = field(default=None, repr=False, compare=False)


def _unknown_observation(
    pts_ms: float,
    reason: LiveFrameReason,
    *,
    confidence: float = 0.0,
    extra_evidence: dict[str, Any] | None = None,
) -> ScreenObservation:
    evidence: dict[str, Any] = {
        "pipeline_version": PIPELINE_VERSION,
        "reason": reason.value,
    }
    if extra_evidence:
        evidence.update(extra_evidence)
    confidence_value = max(0.0, min(1.0, float(confidence)))
    return ScreenObservation(
        timestamp_ms=float(pts_ms),
        ui_state=GameUiState.UNKNOWN,
        page=ScreenPage.UNKNOWN,
        confidence=confidence_value,
        evidence=evidence,
    )


class LiveVisionStatePipeline:
    """Decode external-PTS H.264 access units and gate screen-state results."""

    def __init__(
        self,
        *,
        now_ms: Callable[[], float],
        config: LiveVisionConfig | None = None,
        classifier: ScreenStateProvider | None = None,
        include_frame_bgr: bool = False,
    ) -> None:
        if not callable(now_ms):
            raise TypeError("now_ms must be a callable returning milliseconds")
        if config is not None and not isinstance(config, LiveVisionConfig):
            raise TypeError("config must be a LiveVisionConfig or None")
        if not isinstance(include_frame_bgr, bool):
            raise TypeError("include_frame_bgr must be a bool")
        resolved = LiveVisionConfig() if config is None else config
        if classifier is None:
            classifier = ConservativeScreenStateClassifier(
                min_confidence=resolved.min_confidence
            )
        elif not callable(getattr(classifier, "observe", None)):
            raise TypeError(
                "classifier must implement observe(frame_bgr, timestamp_ms)"
            )
        self._config = resolved
        self._now_ms = now_ms
        self._classifier: ScreenStateProvider = classifier
        self._include_frame_bgr = include_frame_bgr
        self._ctx: Any = self._new_decoder()
        self._closed = False
        self._decoder_failed = False
        self._last_pts_ms: float | None = None
        self._last_now_ms: float | None = None

    @staticmethod
    def _new_decoder() -> Any:
        context = av.CodecContext.create("h264", "r")
        # Do not conceal bitstream damage; decode errors must be visible.
        context.options = {"err_detect": "explode"}
        return context

    @property
    def config(self) -> LiveVisionConfig:
        return self._config

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def decoder_failed(self) -> bool:
        return self._decoder_failed

    @property
    def last_pts_ms(self) -> float | None:
        return self._last_pts_ms

    @property
    def include_frame_bgr(self) -> bool:
        return self._include_frame_bgr

    def close(self) -> None:
        """Release the decoder; idempotent and safe after errors."""
        if self._closed:
            return
        self._closed = True
        self._ctx = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    def reset(self) -> None:
        """Explicit fail-closed resync: new decoder and cleared PTS state.

        Callers must resume from a keyframe access unit that includes any
        required SPS/PPS parameter sets. The pipeline never auto-recovers from
        a decode error.
        """
        if self._closed:
            raise LiveVisionClosedError("live vision pipeline is closed")
        self._ctx = self._new_decoder()
        self._decoder_failed = False
        self._last_pts_ms = None

    def _read_now(self) -> tuple[float, bool]:
        raw = self._now_ms()
        if not _is_real_number(raw):
            raise LiveVisionClockError("now_ms must return a finite non-negative number")
        value = float(raw)
        if not math.isfinite(value) or value < 0.0:
            raise LiveVisionClockError("now_ms must return a finite non-negative number")
        regressed = self._last_now_ms is not None and value < self._last_now_ms
        if not regressed:
            self._last_now_ms = value
        return value, regressed

    def _reject(
        self,
        packet: TimestampedVideoPacket,
        now_ms: float,
        reason: LiveFrameReason,
        *,
        width: int | None = None,
        height: int | None = None,
        confidence: float = 0.0,
        extra_evidence: dict[str, Any] | None = None,
        frame_bgr: BgrImage | None = None,
    ) -> LiveVisionFrameResult:
        observation = _unknown_observation(
            packet.pts_ms,
            reason,
            confidence=confidence,
            extra_evidence=extra_evidence,
        )
        return LiveVisionFrameResult(
            pts_ms=packet.pts_ms,
            now_ms=float(now_ms),
            frame_age_ms=float(now_ms) - packet.pts_ms,
            width=width,
            height=height,
            observation=observation,
            accepted=False,
            reason=reason,
            is_key_frame=packet.is_key_frame,
            frame_bgr=frame_bgr if self._include_frame_bgr else None,
        )

    def process_packet(self, packet: TimestampedVideoPacket) -> LiveVisionFrameResult:
        """Decode one access unit and return its fail-closed frame decision."""
        if self._closed:
            raise LiveVisionClosedError("live vision pipeline is closed")
        if not isinstance(packet, TimestampedVideoPacket):
            raise TypeError("packet must be a TimestampedVideoPacket")

        if self._config.rotation_quarter_turns != 0:
            now_ms, _regressed = self._read_now()
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.ROTATION_MISMATCH,
                extra_evidence={
                    "rotation_quarter_turns": self._config.rotation_quarter_turns,
                    "required_rotation_quarter_turns": 0,
                },
            )
        if self._decoder_failed:
            now_ms, _regressed = self._read_now()
            return self._reject(packet, now_ms, LiveFrameReason.DECODER_FAILED)
        if self._last_pts_ms is not None:
            if packet.pts_ms < self._last_pts_ms:
                now_ms, _regressed = self._read_now()
                return self._reject(
                    packet,
                    now_ms,
                    LiveFrameReason.PTS_REGRESSION,
                    extra_evidence={"last_pts_ms": self._last_pts_ms},
                )
            if packet.pts_ms == self._last_pts_ms:
                now_ms, _regressed = self._read_now()
                return self._reject(
                    packet,
                    now_ms,
                    LiveFrameReason.PTS_DUPLICATE,
                    extra_evidence={"last_pts_ms": self._last_pts_ms},
                )

        context = self._ctx
        assert context is not None
        try:
            frames = context.decode(av.Packet(packet.data))
        except Exception as exc:  # noqa: BLE001 - decode failures fail closed
            self._decoder_failed = True
            now_ms, _regressed = self._read_now()
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.DECODE_ERROR,
                extra_evidence={
                    "error_type": type(exc).__name__,
                    "detail": str(exc)[:200],
                },
            )

        if len(frames) != 1:
            if len(frames) > 1:
                # Multiple pictures from one PTS would desynchronise external PTS
                # mapping; refuse further decoding until an explicit reset.
                self._decoder_failed = True
            now_ms, _regressed = self._read_now()
            reason = (
                LiveFrameReason.UNEXPECTED_FRAME_COUNT
                if frames
                else LiveFrameReason.NO_FRAME_DECODED
            )
            return self._reject(
                packet,
                now_ms,
                reason,
                extra_evidence={"decoded_frames": len(frames)},
            )

        frame = frames[0]
        self._last_pts_ms = packet.pts_ms
        width = int(frame.width)
        height = int(frame.height)
        now_ms, regressed = self._read_now()
        if regressed:
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.CLOCK_REGRESSION,
                width=width,
                height=height,
                extra_evidence={"last_now_ms": self._last_now_ms},
            )
        if width != self._config.expected_width or height != self._config.expected_height:
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.GEOMETRY_MISMATCH,
                width=width,
                height=height,
                extra_evidence={
                    "expected_width": self._config.expected_width,
                    "expected_height": self._config.expected_height,
                },
            )
        frame_age_ms = float(now_ms) - packet.pts_ms
        if frame_age_ms < 0.0:
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.FUTURE_PTS,
                width=width,
                height=height,
                extra_evidence={"frame_age_ms": frame_age_ms},
            )
        if frame_age_ms > self._config.max_frame_age_ms:
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.FRAME_STALE,
                width=width,
                height=height,
                extra_evidence={
                    "frame_age_ms": frame_age_ms,
                    "max_frame_age_ms": self._config.max_frame_age_ms,
                },
            )

        try:
            frame_bgr = np.ascontiguousarray(frame.to_ndarray(format="bgr24"))
        except Exception as exc:  # noqa: BLE001 - conversion failures fail closed
            self._decoder_failed = True
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.DECODE_ERROR,
                width=width,
                height=height,
                extra_evidence={
                    "error_type": type(exc).__name__,
                    "detail": str(exc)[:200],
                },
            )
        del frame, frames
        if (
            frame_bgr.dtype != np.uint8
            or frame_bgr.ndim != 3
            or frame_bgr.shape[2] != 3
            or frame_bgr.shape[0] != height
            or frame_bgr.shape[1] != width
        ):
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.DECODE_ERROR,
                width=width,
                height=height,
                extra_evidence={
                    "detail": f"unexpected decoded frame layout {frame_bgr.shape}/{frame_bgr.dtype}"
                },
            )

        try:
            observation = self._classifier.observe(frame_bgr, packet.pts_ms)
        except Exception as exc:  # noqa: BLE001 - provider failures fail closed
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.CLASSIFICATION_ERROR,
                width=width,
                height=height,
                extra_evidence={
                    "error_type": type(exc).__name__,
                    "detail": str(exc)[:200],
                },
                frame_bgr=frame_bgr,
            )
        if not isinstance(observation, ScreenObservation):
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.INVALID_OBSERVATION,
                width=width,
                height=height,
                extra_evidence={"detail": f"unexpected observation type {type(observation).__name__}"},
                frame_bgr=frame_bgr,
            )
        if not math.isclose(
            float(observation.timestamp_ms),
            packet.pts_ms,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.OBSERVATION_TIMESTAMP_MISMATCH,
                width=width,
                height=height,
                extra_evidence={"observation_timestamp_ms": observation.timestamp_ms},
                frame_bgr=frame_bgr,
            )
        if (
            observation.is_unknown
            or observation.ui_state is GameUiState.UNKNOWN
            or observation.page is ScreenPage.UNKNOWN
        ):
            classifier_reason = (
                observation.evidence.get("reason")
                if isinstance(observation.evidence, dict)
                else None
            )
            if classifier_reason == "below_confidence_threshold":
                return self._reject(
                    packet,
                    now_ms,
                    LiveFrameReason.LOW_CONFIDENCE,
                    width=width,
                    height=height,
                    confidence=observation.confidence,
                    extra_evidence={
                        "observed_confidence": observation.confidence,
                        "min_confidence": self._config.min_confidence,
                        "classifier_reason": classifier_reason,
                    },
                    frame_bgr=frame_bgr,
                )
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.UNKNOWN_STATE,
                width=width,
                height=height,
                confidence=observation.confidence,
                extra_evidence={
                    "observed_page": observation.page.value,
                    "observed_ui_state": observation.ui_state.value,
                    "classifier_reason": classifier_reason,
                },
                frame_bgr=frame_bgr,
            )
        if observation.confidence < self._config.min_confidence:
            return self._reject(
                packet,
                now_ms,
                LiveFrameReason.LOW_CONFIDENCE,
                width=width,
                height=height,
                confidence=observation.confidence,
                extra_evidence={
                    "observed_page": observation.page.value,
                    "observed_confidence": observation.confidence,
                    "min_confidence": self._config.min_confidence,
                },
                frame_bgr=frame_bgr,
            )

        return LiveVisionFrameResult(
            pts_ms=packet.pts_ms,
            now_ms=float(now_ms),
            frame_age_ms=frame_age_ms,
            width=width,
            height=height,
            observation=observation,
            accepted=True,
            reason=LiveFrameReason.OK,
            is_key_frame=packet.is_key_frame,
            frame_bgr=frame_bgr if self._include_frame_bgr else None,
        )

    def process_packets(
        self, packets: Iterable[TimestampedVideoPacket]
    ) -> list[LiveVisionFrameResult]:
        """Process a finite offline batch; results stay in packet order."""
        results: list[LiveVisionFrameResult] = []
        for packet in packets:
            results.append(self.process_packet(packet))
        return results
