"""Offline Annex-B H.264 decoding into timestamped BGR frames.

The decoder uses PyAV (FFmpeg bindings) and is intentionally strict:

* Raw Annex-B streams carry no container PTS. When a stream has no PTS, the
  caller must supply explicit ``timestamps_ms`` (for example converted from
  scrcpy video packet PTS fields) or an explicit ``fps``; the decoder never
  guesses a framerate. ``DecodedFrame.timestamp_source`` records which source
  was used.
* Truncated/corrupt streams raise explicit ``TruncatedVideoError`` /
  ``CorruptVideoError`` instead of silently returning concealed frames.
* ``H264FrameDecoder`` owns the PyAV container, is a context manager, and
  closes the container on exhaustion, early generator close, or explicit
  ``close()``. Calls after close/consumption fail explicitly.
"""

from __future__ import annotations

import contextlib
import io
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import av
import numpy as np
from numpy.typing import NDArray

__all__ = [
    "BgrImage",
    "CorruptVideoError",
    "DecodedFrame",
    "DecoderClosedError",
    "DecoderConsumedError",
    "EmptyVideoInputError",
    "H264FrameDecoder",
    "TimestampCountError",
    "TimestampError",
    "TimestampOrderError",
    "TimestampSource",
    "TimestampUnavailableError",
    "TimestampValueError",
    "TruncatedVideoError",
    "VideoDecodeError",
    "decode_h264_bytes",
    "decode_h264_file",
    "iter_h264_bytes",
    "iter_h264_file",
]

BgrImage = NDArray[np.uint8]


class VideoDecodeError(ValueError):
    """Base error for H.264 decode failures."""


class EmptyVideoInputError(VideoDecodeError):
    """Raised when the input byte sequence or file is empty."""


class CorruptVideoError(VideoDecodeError):
    """Raised when the input is not decodable H.264."""


class TruncatedVideoError(CorruptVideoError):
    """Raised when decoding fails after some frames (corrupt/truncated tail)."""


class DecoderClosedError(VideoDecodeError):
    """Raised when iterating a closed decoder."""


class DecoderConsumedError(VideoDecodeError):
    """Raised when a single-pass decoder stream is iterated twice."""


class TimestampError(VideoDecodeError):
    """Base error for invalid or unavailable frame timestamps."""


class TimestampUnavailableError(TimestampError):
    """Raised when the stream has no PTS and neither timestamps nor fps is given."""


class TimestampCountError(TimestampError):
    """Raised when external timestamp count does not match decoded frames."""


class TimestampValueError(TimestampError):
    """Raised for non-finite, negative or otherwise invalid timestamps."""


class TimestampOrderError(TimestampError):
    """Raised when timestamps are not monotonically non-decreasing."""


class TimestampSource(str, Enum):
    PTS = "pts"
    EXTERNAL = "external"
    FPS = "fps"


@dataclass(frozen=True)
class DecodedFrame:
    """One decoded video frame.

    ``bgr`` is a C-contiguous ``uint8`` array shaped ``(height, width, 3)`` in
    BGR channel order. ``timestamp_ms`` is relative to the stream start unless
    ``timestamp_offset_ms`` was supplied.
    """

    index: int
    timestamp_ms: float
    bgr: BgrImage
    timestamp_source: TimestampSource
    width: int
    height: int


def _validated_fps(fps: float | None) -> float | None:
    if fps is None:
        return None
    if isinstance(fps, bool) or not isinstance(fps, (int, float)):
        raise TimestampValueError("fps must be a finite positive number")
    value = float(fps)
    if not math.isfinite(value) or value <= 0.0:
        raise TimestampValueError("fps must be a finite positive number")
    return value


def _validated_offset(offset_ms: float) -> float:
    if isinstance(offset_ms, bool) or not isinstance(offset_ms, (int, float)):
        raise TimestampValueError("timestamp_offset_ms must be a finite number")
    value = float(offset_ms)
    if not math.isfinite(value):
        raise TimestampValueError("timestamp_offset_ms must be a finite number")
    return value


def _validated_external_timestamps(
    timestamps_ms: Sequence[float] | None,
    offset_ms: float,
) -> tuple[float, ...] | None:
    if timestamps_ms is None:
        return None
    if isinstance(timestamps_ms, (str, bytes, bytearray)):
        raise TimestampValueError("timestamps_ms must be a sequence of numbers")
    values: list[float] = []
    previous: float | None = None
    for index, raw in enumerate(timestamps_ms):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise TimestampValueError(
                f"timestamps_ms[{index}] must be a real number, got {type(raw).__name__}"
            )
        value = float(raw)
        if not math.isfinite(value):
            raise TimestampValueError(f"timestamps_ms[{index}] must be finite")
        final = value + offset_ms
        if final < 0.0:
            raise TimestampValueError(
                f"timestamps_ms[{index}] + offset must be non-negative, got {final}"
            )
        if previous is not None and final < previous:
            raise TimestampOrderError(
                f"timestamps_ms must be non-decreasing at index {index}: "
                f"{final} < {previous}"
            )
        previous = final
        values.append(value)
    return tuple(values)


def _validated_max_frames(max_frames: int | None) -> int | None:
    if max_frames is None:
        return None
    if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1:
        raise ValueError("max_frames must be a positive integer")
    return max_frames


class H264FrameDecoder:
    """Single-pass PyAV decoder over an Annex-B file or byte sequence."""

    def __init__(
        self,
        source: bytes | bytearray | memoryview | str | Path,
        *,
        input_format: str | None = "h264",
        timestamps_ms: Sequence[float] | None = None,
        fps: float | None = None,
        timestamp_offset_ms: float = 0.0,
        strict: bool = True,
        max_frames: int | None = None,
    ) -> None:
        self._fps = _validated_fps(fps)
        self._offset_ms = _validated_offset(timestamp_offset_ms)
        self._timestamps = _validated_external_timestamps(timestamps_ms, self._offset_ms)
        self._max_frames = _validated_max_frames(max_frames)
        self._closed = False
        self._consumed = False
        self._container: Any = None
        self._stream: Any = None

        opened = self._open_container(source, input_format)
        self._container = opened
        try:
            video_streams = opened.streams.video
            if not video_streams:
                raise CorruptVideoError("input contains no video stream")
            self._stream = video_streams[0]
            if strict:
                # libavcodec returns an error instead of concealing bitstream damage.
                self._stream.codec_context.options = {"err_detect": "explode"}
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _open_container(
        source: bytes | bytearray | memoryview | str | Path,
        input_format: str | None,
    ) -> Any:
        try:
            if isinstance(source, (bytes, bytearray, memoryview)):
                data = bytes(source)
                if not data:
                    raise EmptyVideoInputError("empty H.264 input")
                if input_format == "h264" and b"\x00\x00\x01" not in data:
                    raise CorruptVideoError(
                        "Annex-B H.264 input has no start code (00 00 01)"
                    )
                return av.open(io.BytesIO(data), format=input_format, mode="r")
            if isinstance(source, (str, Path)):
                path = Path(source)
                if not path.exists():
                    raise FileNotFoundError(f"H.264 input not found: {path}")
                if path.is_file() and path.stat().st_size == 0:
                    raise EmptyVideoInputError(f"empty H.264 input: {path}")
                return av.open(str(path), format=input_format, mode="r")
            raise TypeError(
                "source must be bytes-like, str, or pathlib.Path, "
                f"got {type(source).__name__}"
            )
        except VideoDecodeError:
            raise
        except av.error.FFmpegError as exc:
            raise CorruptVideoError(f"could not open H.264 input: {exc}") from exc
        except ValueError as exc:
            raise CorruptVideoError(f"could not open H.264 input: {exc}") from exc

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def consumed(self) -> bool:
        return self._consumed

    def close(self) -> None:
        """Close the underlying container; idempotent and safe after errors."""
        if self._closed:
            return
        self._closed = True
        container = self._container
        self._container = None
        self._stream = None
        if container is not None:
            with contextlib.suppress(Exception):
                container.close()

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

    def __iter__(self) -> Iterator[DecodedFrame]:
        if self._closed or self._container is None or self._stream is None:
            raise DecoderClosedError("decoder is closed")
        if self._consumed:
            raise DecoderConsumedError(
                "decoder stream has already been consumed; create a new decoder"
            )
        self._consumed = True
        return self._iter_frames()

    def decode_all(self) -> list[DecodedFrame]:
        """Decode every frame (up to ``max_frames``) and release resources."""
        return list(self)

    def _timestamp_for_frame(
        self,
        *,
        av_frame: Any,
        index: int,
        count: int,
    ) -> tuple[float, TimestampSource]:
        if self._timestamps is not None:
            if index >= len(self._timestamps):
                raise TimestampCountError(
                    f"fewer external timestamps ({len(self._timestamps)}) than "
                    f"decoded frames (>={index + 1})"
                )
            return self._timestamps[index] + self._offset_ms, TimestampSource.EXTERNAL

        pts = av_frame.pts
        time_base = av_frame.time_base
        if pts is not None and time_base is not None:
            return float(pts * time_base) * 1000.0 + self._offset_ms, TimestampSource.PTS

        if self._fps is not None:
            timestamp_ms = (count * 1000.0 / self._fps) + self._offset_ms
            return timestamp_ms, TimestampSource.FPS

        raise TimestampUnavailableError(
            "H.264 stream has no frame PTS (raw Annex-B); pass timestamps_ms "
            "(for example from scrcpy packet PTS) or an explicit fps"
        )

    def _iter_frames(self) -> Iterator[DecodedFrame]:
        container = self._container
        assert container is not None
        count = 0
        previous_timestamp: float | None = None
        stopped_early = False
        try:
            try:
                for av_frame in container.decode(video=0):
                    if self._max_frames is not None and count >= self._max_frames:
                        stopped_early = True
                        break
                    timestamp_ms, source = self._timestamp_for_frame(
                        av_frame=av_frame,
                        index=count,
                        count=count,
                    )
                    if not math.isfinite(timestamp_ms) or timestamp_ms < 0.0:
                        raise TimestampValueError(
                            f"invalid timestamp at frame {count}: {timestamp_ms!r}"
                        )
                    if previous_timestamp is not None and timestamp_ms < previous_timestamp:
                        raise TimestampOrderError(
                            f"non-monotonic timestamp at frame {count}: "
                            f"{timestamp_ms} < {previous_timestamp}"
                        )
                    bgr = np.ascontiguousarray(av_frame.to_ndarray(format="bgr24"))
                    if bgr.dtype != np.uint8 or bgr.ndim != 3 or bgr.shape[2] != 3:
                        raise VideoDecodeError(
                            f"unexpected decoded frame layout: {bgr.shape}/{bgr.dtype}"
                        )
                    frame = DecodedFrame(
                        index=count,
                        timestamp_ms=float(timestamp_ms),
                        bgr=bgr,
                        timestamp_source=source,
                        width=int(bgr.shape[1]),
                        height=int(bgr.shape[0]),
                    )
                    count += 1
                    previous_timestamp = float(timestamp_ms)
                    yield frame
            except TimestampError:
                raise
            except VideoDecodeError:
                raise
            except av.error.InvalidDataError as exc:
                if count > 0:
                    raise TruncatedVideoError(
                        f"corrupt or truncated H.264 stream after {count} frames: {exc}"
                    ) from exc
                raise CorruptVideoError(f"invalid or corrupt H.264 input: {exc}") from exc
            except av.error.FFmpegError as exc:
                if count > 0:
                    raise TruncatedVideoError(
                        f"corrupt or truncated H.264 stream after {count} frames: {exc}"
                    ) from exc
                raise CorruptVideoError(f"invalid or corrupt H.264 input: {exc}") from exc

            if count == 0:
                raise CorruptVideoError("no decodable video frames in input")
            if (
                not stopped_early
                and self._timestamps is not None
                and len(self._timestamps) != count
            ):
                raise TimestampCountError(
                    f"external timestamp count {len(self._timestamps)} does not "
                    f"match decoded frame count {count}"
                )
        finally:
            self.close()


def iter_h264_bytes(
    data: bytes | bytearray | memoryview,
    *,
    timestamps_ms: Sequence[float] | None = None,
    fps: float | None = None,
    input_format: str | None = "h264",
    timestamp_offset_ms: float = 0.0,
    strict: bool = True,
    max_frames: int | None = None,
) -> Iterator[DecodedFrame]:
    """Lazily decode an in-memory Annex-B H.264 byte sequence."""
    decoder = H264FrameDecoder(
        data,
        input_format=input_format,
        timestamps_ms=timestamps_ms,
        fps=fps,
        timestamp_offset_ms=timestamp_offset_ms,
        strict=strict,
        max_frames=max_frames,
    )
    try:
        yield from decoder
    finally:
        decoder.close()


def decode_h264_bytes(
    data: bytes | bytearray | memoryview,
    *,
    timestamps_ms: Sequence[float] | None = None,
    fps: float | None = None,
    input_format: str | None = "h264",
    timestamp_offset_ms: float = 0.0,
    strict: bool = True,
    max_frames: int | None = None,
) -> list[DecodedFrame]:
    """Decode an in-memory Annex-B H.264 byte sequence into a list of frames."""
    return list(
        iter_h264_bytes(
            data,
            timestamps_ms=timestamps_ms,
            fps=fps,
            input_format=input_format,
            timestamp_offset_ms=timestamp_offset_ms,
            strict=strict,
            max_frames=max_frames,
        )
    )


def iter_h264_file(
    path: str | Path,
    *,
    timestamps_ms: Sequence[float] | None = None,
    fps: float | None = None,
    input_format: str | None = "h264",
    timestamp_offset_ms: float = 0.0,
    strict: bool = True,
    max_frames: int | None = None,
) -> Iterator[DecodedFrame]:
    """Lazily decode an Annex-B H.264 file."""
    decoder = H264FrameDecoder(
        path,
        input_format=input_format,
        timestamps_ms=timestamps_ms,
        fps=fps,
        timestamp_offset_ms=timestamp_offset_ms,
        strict=strict,
        max_frames=max_frames,
    )
    try:
        yield from decoder
    finally:
        decoder.close()


def decode_h264_file(
    path: str | Path,
    *,
    timestamps_ms: Sequence[float] | None = None,
    fps: float | None = None,
    input_format: str | None = "h264",
    timestamp_offset_ms: float = 0.0,
    strict: bool = True,
    max_frames: int | None = None,
) -> list[DecodedFrame]:
    """Decode an Annex-B H.264 file into a list of timestamped BGR frames."""
    return list(
        iter_h264_file(
            path,
            timestamps_ms=timestamps_ms,
            fps=fps,
            input_format=input_format,
            timestamp_offset_ms=timestamp_offset_ms,
            strict=strict,
            max_frames=max_frames,
        )
    )
