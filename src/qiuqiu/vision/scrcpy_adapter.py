"""Offline scrcpy video-packet → M3J live-vision pipeline adapter.

This module wraps scrcpy 3.3.4 video packets (the 12-byte ``pts_flags + size``
header plus H.264 Annex-B payload) into the external-PTS M3J
:class:`~qiuqiu.vision.live_state.LiveVisionStatePipeline`. It never opens a
socket, starts a process, touches ADB, or reads a device: callers inject a
sequence/iterable of parsed packets or raw packet bytes, and inject the
millisecond ``now_ms`` clock plus optional config/classifier used by the
pipeline.

Protocol/cache contract
-----------------------
* Reuses :func:`qiuqiu.device.scrcpy.parse_video_packet_meta` (and its
  ``PTS_MASK``/flags constants) for raw 12-byte headers. ``pts_us`` is
  converted exactly as ``pts_ms = pts_us / 1000.0`` and passed as the explicit
  external PTS; no FPS is guessed and no timestamp is synthesised.
* Config packets (``is_config``) do not produce frames. Consecutive config
  packets are concatenated in arrival order into the current config segment.
  A frame packet closes the config group; the next config packet starts a new
  group (replacing the previous segment) and requires a keyframe before any
  further frame is accepted.
* Every keyframe packet is prefixed with the current cached config segment
  (``config + payload``), even when the keyframe payload already carries its
  own SPS/PPS. Non-keyframes forward only their payload. Before any config is
  cached, frames fail closed with ``missing_config`` and are never passed to
  the decoder. A frame after a config change/reset must be a keyframe
  (``keyframe_required`` otherwise).
* Malformed raw packets raise/produce explicit ``protocol_error``; missing PTS,
  empty payload and conflicting config+keyframe flags produce fail-closed
  outcomes without updating cached config/decoder state. Frame-level PTS
  duplicate/regression, decode errors, geometry/rotation, frame age,
  confidence/unknown and observation-timestamp gates are delegated to the M3J
  pipeline and preserved unchanged. A decode error marks the pipeline failed;
  frames stay ``decoder_failed`` until an explicit :meth:`reset` and a valid
  keyframe with parameter sets.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from types import TracebackType
from typing import Any, Self

from qiuqiu.device.contracts import ScrcpyProtocolError
from qiuqiu.device.scrcpy import PTS_MASK, parse_video_packet_meta
from qiuqiu.vision.live_state import (
    LiveVisionClosedError,
    LiveVisionConfig,
    LiveVisionFrameResult,
    LiveVisionStatePipeline,
    TimestampedVideoPacket,
)
from qiuqiu.vision.screen_state import (
    ScreenObservation,
    ScreenPage,
    ScreenStateProvider,
)
from qiuqiu.world.models import GameUiState

__all__ = [
    "SCRCPY_ADAPTER_VERSION",
    "ScrcpyAdapterError",
    "ScrcpyAdapterReason",
    "ScrcpyOutcomeKind",
    "ScrcpyVideoPacket",
    "ScrcpyVisionAdapter",
    "ScrcpyVisionOutcome",
    "parse_scrcpy_video_packet",
]

SCRCPY_ADAPTER_VERSION = "m3k-scrcpy-vision-adapter-v1"
_VIDEO_HEADER_BYTES = 12


class ScrcpyAdapterError(ValueError):
    """Invalid parsed-packet fields or adapter configuration."""


class ScrcpyAdapterReason(str, Enum):
    """Adapter-level outcomes/rejections (frame rejections come from M3J)."""

    CONFIG_CACHED = "config_cached"
    PROTOCOL_ERROR = "protocol_error"
    MISSING_PTS = "missing_pts"
    EMPTY_PAYLOAD = "empty_payload"
    INVALID_PACKET_FLAGS = "invalid_packet_flags"
    MISSING_CONFIG = "missing_config"
    KEYFRAME_REQUIRED = "keyframe_required"


class ScrcpyOutcomeKind(str, Enum):
    CONFIG = "config"
    FRAME = "frame"
    REJECTED = "rejected"


@dataclass(frozen=True)
class ScrcpyVideoPacket:
    """Parsed scrcpy video packet (header fields + H.264 payload).

    ``pts_us`` is optional only so callers can represent a missing-timestamp
    packet; the adapter rejects such packets fail-closed with ``missing_pts``.
    ``payload`` may be empty only so the adapter can report ``empty_payload``.
    """

    pts_us: int | None
    payload: bytes
    is_config: bool = False
    is_key_frame: bool = False

    def __post_init__(self) -> None:
        if self.pts_us is not None and (
            isinstance(self.pts_us, bool)
            or not isinstance(self.pts_us, int)
            or not 0 <= self.pts_us <= PTS_MASK
        ):
            raise ScrcpyAdapterError(
                "pts_us must be None or a non-negative integer within PTS_MASK"
            )
        if not isinstance(self.payload, (bytes, bytearray, memoryview)):
            raise ScrcpyAdapterError("payload must be bytes-like H.264 data")
        object.__setattr__(self, "payload", bytes(self.payload))
        if not isinstance(self.is_config, bool):
            raise ScrcpyAdapterError("is_config must be a bool")
        if not isinstance(self.is_key_frame, bool):
            raise ScrcpyAdapterError("is_key_frame must be a bool")


@dataclass(frozen=True)
class ScrcpyVisionOutcome:
    """Result of one adapter packet; frame gates live in ``live_result``."""

    kind: ScrcpyOutcomeKind
    pts_us: int | None
    pts_ms: float | None
    is_config: bool
    is_key_frame: bool
    accepted: bool
    reason: str
    live_result: LiveVisionFrameResult | None = None
    observation: ScreenObservation | None = None
    error: str | None = None
    config_size: int = 0


def parse_scrcpy_video_packet(raw: bytes | bytearray | memoryview) -> ScrcpyVideoPacket:
    """Parse one complete raw scrcpy video packet via the existing protocol parser."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise TypeError("raw packet must be bytes-like")
    data = bytes(raw)
    if len(data) < _VIDEO_HEADER_BYTES:
        raise ScrcpyProtocolError(
            f"scrcpy video packet shorter than {_VIDEO_HEADER_BYTES}-byte header"
        )
    meta = parse_video_packet_meta(data[:_VIDEO_HEADER_BYTES])
    payload = data[_VIDEO_HEADER_BYTES:]
    if len(payload) < meta.size:
        raise ScrcpyProtocolError(
            f"truncated scrcpy video packet payload: expected {meta.size}, got {len(payload)}"
        )
    if len(payload) > meta.size:
        raise ScrcpyProtocolError(
            f"trailing bytes after scrcpy video packet payload: expected "
            f"{meta.size}, got {len(payload)}"
        )
    return ScrcpyVideoPacket(
        pts_us=meta.pts_us,
        payload=payload,
        is_config=meta.is_config,
        is_key_frame=meta.is_key_frame,
    )


class ScrcpyVisionAdapter:
    """Offline adapter from scrcpy video packets to the M3J vision pipeline."""

    def __init__(
        self,
        *,
        now_ms: Callable[[], float],
        config: LiveVisionConfig | None = None,
        classifier: ScreenStateProvider | None = None,
        include_frame_bgr: bool = False,
    ) -> None:
        self._pipeline = LiveVisionStatePipeline(
            now_ms=now_ms,
            config=config,
            classifier=classifier,
            include_frame_bgr=include_frame_bgr,
        )
        self._config_chunks: list[bytes] = []
        self._config_closed = False
        self._awaiting_keyframe = True

    @property
    def pipeline(self) -> LiveVisionStatePipeline:
        return self._pipeline

    @property
    def config(self) -> LiveVisionConfig:
        return self._pipeline.config

    @property
    def closed(self) -> bool:
        return self._pipeline.closed

    @property
    def decoder_failed(self) -> bool:
        return self._pipeline.decoder_failed

    @property
    def last_pts_ms(self) -> float | None:
        return self._pipeline.last_pts_ms

    @property
    def cached_config(self) -> bytes:
        return b"".join(self._config_chunks)

    @property
    def config_size(self) -> int:
        return sum(len(chunk) for chunk in self._config_chunks)

    @property
    def awaiting_keyframe(self) -> bool:
        return self._awaiting_keyframe

    def _ensure_open(self) -> None:
        if self._pipeline.closed:
            raise LiveVisionClosedError("scrcpy vision adapter is closed")

    def close(self) -> None:
        self._pipeline.close()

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

    def reset(self, *, clear_config: bool = False) -> None:
        """Reset M3J decoder/PTS state and require a new keyframe.

        By default the cached config is kept so the next keyframe can be
        prefixed with the last known SPS/PPS. With ``clear_config=True`` the
        config cache is also dropped and a new config packet must arrive before
        any frame can be processed.
        """
        self._ensure_open()
        self._pipeline.reset()
        self._awaiting_keyframe = True
        if clear_config:
            self._config_chunks = []
            self._config_closed = False
        else:
            self._config_closed = True

    def _unknown_observation(
        self,
        pts_ms: float,
        reason: ScrcpyAdapterReason,
        *,
        error: str | None = None,
    ) -> ScreenObservation:
        evidence: dict[str, Any] = {
            "adapter_version": SCRCPY_ADAPTER_VERSION,
            "reason": reason.value,
        }
        if error:
            evidence["detail"] = error
        return ScreenObservation(
            timestamp_ms=float(pts_ms),
            ui_state=GameUiState.UNKNOWN,
            page=ScreenPage.UNKNOWN,
            confidence=0.0,
            evidence=evidence,
        )

    def _reject(
        self,
        packet: ScrcpyVideoPacket,
        reason: ScrcpyAdapterReason,
        *,
        pts_ms: float | None,
        error: str | None = None,
    ) -> ScrcpyVisionOutcome:
        observation = (
            self._unknown_observation(pts_ms, reason, error=error)
            if pts_ms is not None
            else None
        )
        return ScrcpyVisionOutcome(
            kind=ScrcpyOutcomeKind.REJECTED,
            pts_us=packet.pts_us,
            pts_ms=pts_ms,
            is_config=packet.is_config,
            is_key_frame=packet.is_key_frame,
            accepted=False,
            reason=reason.value,
            live_result=None,
            observation=observation,
            error=error,
            config_size=self.config_size,
        )

    def _protocol_error(self, error: str) -> ScrcpyVisionOutcome:
        return ScrcpyVisionOutcome(
            kind=ScrcpyOutcomeKind.REJECTED,
            pts_us=None,
            pts_ms=None,
            is_config=False,
            is_key_frame=False,
            accepted=False,
            reason=ScrcpyAdapterReason.PROTOCOL_ERROR.value,
            live_result=None,
            observation=None,
            error=error,
            config_size=self.config_size,
        )

    def _frame_outcome(
        self,
        packet: ScrcpyVideoPacket,
        pts_ms: float,
        live_result: LiveVisionFrameResult,
    ) -> ScrcpyVisionOutcome:
        return ScrcpyVisionOutcome(
            kind=ScrcpyOutcomeKind.FRAME,
            pts_us=packet.pts_us,
            pts_ms=pts_ms,
            is_config=False,
            is_key_frame=packet.is_key_frame,
            accepted=live_result.accepted,
            reason=live_result.reason.value,
            live_result=live_result,
            observation=live_result.observation,
            error=None,
            config_size=self.config_size,
        )

    def process_packet(self, packet: ScrcpyVideoPacket) -> ScrcpyVisionOutcome:
        """Process one parsed scrcpy video packet fail-closed."""
        self._ensure_open()
        if not isinstance(packet, ScrcpyVideoPacket):
            raise TypeError("packet must be a ScrcpyVideoPacket")
        if packet.pts_us is None:
            return self._reject(
                packet,
                ScrcpyAdapterReason.MISSING_PTS,
                pts_ms=None,
                error="pts_us is required for every scrcpy video packet",
            )
        pts_ms = packet.pts_us / 1000.0

        if packet.is_config:
            if packet.is_key_frame:
                return self._reject(
                    packet,
                    ScrcpyAdapterReason.INVALID_PACKET_FLAGS,
                    pts_ms=pts_ms,
                    error="config packet must not carry the key-frame flag",
                )
            if not packet.payload:
                return self._reject(
                    packet,
                    ScrcpyAdapterReason.EMPTY_PAYLOAD,
                    pts_ms=pts_ms,
                    error="config packet payload is empty",
                )
            if self._config_closed:
                self._config_chunks = [packet.payload]
                self._config_closed = False
            else:
                self._config_chunks.append(packet.payload)
            self._awaiting_keyframe = True
            return ScrcpyVisionOutcome(
                kind=ScrcpyOutcomeKind.CONFIG,
                pts_us=packet.pts_us,
                pts_ms=pts_ms,
                is_config=True,
                is_key_frame=False,
                accepted=False,
                reason=ScrcpyAdapterReason.CONFIG_CACHED.value,
                live_result=None,
                observation=None,
                error=None,
                config_size=self.config_size,
            )

        # Any frame packet closes the current config group so the next config
        # packet starts a fresh segment.
        self._config_closed = True
        if not packet.payload:
            return self._reject(
                packet,
                ScrcpyAdapterReason.EMPTY_PAYLOAD,
                pts_ms=pts_ms,
                error="frame packet payload is empty",
            )
        if self._pipeline.decoder_failed:
            live_result = self._pipeline.process_packet(
                TimestampedVideoPacket(
                    pts_ms=pts_ms,
                    data=packet.payload,
                    is_key_frame=packet.is_key_frame,
                )
            )
            return self._frame_outcome(packet, pts_ms, live_result)
        if not self._config_chunks:
            return self._reject(
                packet,
                ScrcpyAdapterReason.MISSING_CONFIG,
                pts_ms=pts_ms,
                error="no SPS/PPS config packet has been cached yet",
            )
        if self._awaiting_keyframe and not packet.is_key_frame:
            return self._reject(
                packet,
                ScrcpyAdapterReason.KEYFRAME_REQUIRED,
                pts_ms=pts_ms,
                error="config or reset requires a keyframe packet before frames",
            )

        if packet.is_key_frame:
            data = self.cached_config + packet.payload
        else:
            data = packet.payload
        live_result = self._pipeline.process_packet(
            TimestampedVideoPacket(
                pts_ms=pts_ms,
                data=data,
                is_key_frame=packet.is_key_frame,
            )
        )
        if (
            packet.is_key_frame
            and live_result.width is not None
            and live_result.height is not None
        ):
            # Only clear the keyframe requirement when the decoder actually
            # produced a frame (PTS duplicate/regression, decoder_failed,
            # rotation mismatch and decode errors return width/height None).
            self._awaiting_keyframe = False
        return self._frame_outcome(packet, pts_ms, live_result)

    def process_raw_packet(
        self, raw: bytes | bytearray | memoryview
    ) -> ScrcpyVisionOutcome:
        """Parse a raw 12-byte-header packet and process it fail-closed."""
        self._ensure_open()
        try:
            packet = parse_scrcpy_video_packet(raw)
        except ScrcpyProtocolError as exc:
            return self._protocol_error(str(exc))
        return self.process_packet(packet)

    def process_packets(
        self,
        packets: Iterable[ScrcpyVideoPacket | bytes | bytearray | memoryview],
    ) -> list[ScrcpyVisionOutcome]:
        """Process a finite packet sequence/iterable in order.

        Iterator exceptions propagate as explicit errors after the outcomes of
        already-processed packets remain reflected in adapter state; source
        exhaustion simply ends the batch. No packet is fabricated or retried.
        """
        self._ensure_open()
        outcomes: list[ScrcpyVisionOutcome] = []
        for item in packets:
            if isinstance(item, ScrcpyVideoPacket):
                outcomes.append(self.process_packet(item))
            elif isinstance(item, (bytes, bytearray, memoryview)):
                outcomes.append(self.process_raw_packet(item))
            else:
                raise TypeError(
                    "packets must contain ScrcpyVideoPacket or bytes-like raw packets"
                )
        return outcomes
