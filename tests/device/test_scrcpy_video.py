from __future__ import annotations

import socket
import struct
from types import SimpleNamespace

import pytest

from qiuqiu.device import ScrcpyProtocolError
from qiuqiu.device.scrcpy import (
    PACKET_FLAG_CONFIG,
    PACKET_FLAG_KEY_FRAME,
    build_server_command,
    capture_frames,
    parse_video_packet_meta,
    read_video_header,
)


class MemorySocket:
    def __init__(self, data: bytes):
        self.data = bytearray(data)
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def recv(self, size: int) -> bytes:
        if not self.data:
            return b""
        take = min(size, len(self.data), 7)
        chunk = bytes(self.data[:take])
        del self.data[:take]
        return chunk


class TimeoutAfterDataSocket(MemorySocket):
    def recv(self, size: int) -> bytes:
        if not self.data:
            raise socket.timeout("no more frames")
        return super().recv(size)


def packet(pts_us: int, payload: bytes, *, config=False, key=False) -> bytes:
    pts_flags = pts_us & ((1 << 62) - 1)
    if config:
        pts_flags |= PACKET_FLAG_CONFIG
    if key:
        pts_flags |= PACKET_FLAG_KEY_FRAME
    return struct.pack(">QI", pts_flags, len(payload)) + payload


def make_stream(
    *,
    frames: int = 180,
    fps: int = 30,
    config: bool = True,
    key: bool = True,
) -> bytes:
    data = b""
    if config:
        data += packet(0, b"cfg", config=True)
    if key:
        data += packet(0, b"key", key=True)
    start = 1 if key else 0
    for index in range(start, frames):
        pts = int(index * 1_000_000 / fps)
        data += packet(pts, b"f")
    return data


class StepClock:
    """Advance by a fixed amount on each read (two reads per frame)."""

    def __init__(self, step: float):
        self.step = step
        self.current = 0.0

    def __call__(self):
        value = self.current
        self.current += self.step
        return value


def test_video_header_and_packet_meta_parse_exactly():
    raw = (
        b"TestPhone\0".ljust(64, b"\0")
        + struct.pack(">III", 0x68323634, 1220, 2712)
    )
    header = read_video_header(MemorySocket(raw))
    assert header.device_name == "TestPhone"
    assert header.codec == "h264"
    assert (header.width, header.height) == (1220, 2712)

    meta = parse_video_packet_meta(
        struct.pack(">QI", PACKET_FLAG_CONFIG | PACKET_FLAG_KEY_FRAME, 4)
    )
    assert meta.is_config and meta.is_key_frame and meta.size == 4
    with pytest.raises(ScrcpyProtocolError):
        read_video_header(MemorySocket(b"\0" * 76))
    with pytest.raises(ScrcpyProtocolError):
        parse_video_packet_meta(b"too short")


def test_capture_frames_ten_second_pass_at_30_fps(tmp_path):
    # Two clock reads per frame; 1/60 s per read -> 30 fps over 10 s.
    stream = make_stream(frames=300, fps=30)
    sock = MemorySocket(stream)
    session = SimpleNamespace(
        video_socket=sock,
        width=1220,
        height=2712,
        codec="h264",
    )
    clock = StepClock(1.0 / 60.0)
    out = tmp_path / "video.h264"
    stats = capture_frames(
        session,
        duration_s=10.0,
        min_fps=15.0,
        output_path=out,
        clock=clock,
    )
    # One extra timestamped config packet consumes a small fraction of the window.
    assert stats.frames in {299, 300}
    assert stats.config_packets == 1
    assert stats.key_frames == 1
    assert stats.fps >= 15.0
    assert stats.passed, stats.reasons
    assert out.stat().st_size > 0


def test_capture_frames_below_threshold_fails():
    stream = make_stream(frames=20, fps=2)
    sock = MemorySocket(stream)
    session = SimpleNamespace(
        video_socket=sock,
        width=1220,
        height=2712,
        codec="h264",
    )
    clock = StepClock(0.5)  # 1 s per 2 fps frame
    stats = capture_frames(
        session,
        duration_s=10.0,
        min_fps=15.0,
        clock=clock,
    )
    assert not stats.passed
    assert any("fps" in reason for reason in stats.reasons)


def test_capture_frames_reports_early_disconnect():
    stream = make_stream(frames=10, fps=30)
    sock = MemorySocket(stream)
    session = SimpleNamespace(
        video_socket=sock,
        width=1220,
        height=2712,
        codec="h264",
    )
    clock = StepClock(0.01)
    stats = capture_frames(
        session,
        duration_s=10.0,
        min_fps=15.0,
        clock=clock,
    )
    assert not stats.passed
    assert any("closed unexpectedly" in reason for reason in stats.reasons)


def test_capture_frames_timeout_at_deadline_is_normal_completion():
    stream = packet(0, b"cfg", config=True) + packet(0, b"key", key=True)
    sock = TimeoutAfterDataSocket(stream)
    session = SimpleNamespace(
        video_socket=sock,
        width=1220,
        height=2712,
        codec="h264",
    )
    clock = StepClock(3.0)
    stats = capture_frames(
        session,
        duration_s=10.0,
        min_fps=0.01,
        clock=clock,
    )
    assert stats.passed, stats.reasons
    assert not any("stalled" in reason for reason in stats.reasons)


def test_server_command_control_only_disables_stream_metadata():
    command = build_server_command(
        remote_jar="/data/local/tmp/s.jar",
        version="3.3.4",
        scid_hex="00000001",
        video=False,
        control=True,
    )
    assert "com.genymobile.scrcpy.Server 3.3.4" in command
    assert "video=false" in command
    assert "control=true" in command
    assert "audio=false" in command
    assert "send_device_meta=false" in command
    assert "send_codec_meta=false" in command
    assert "send_frame_meta=false" in command
    assert "tunnel_forward=false" in command
    assert "max_fps=" not in command

    video_command = build_server_command(
        remote_jar="/data/local/tmp/s.jar",
        version="3.3.4",
        scid_hex="00000002",
        video=True,
        control=False,
        max_fps=30,
    )
    assert "video=true" in video_command
    assert "control=false" in video_command
    assert "max_fps=30" in video_command
    assert "send_frame_meta=true" in video_command


def test_capture_frames_requires_positive_arguments():
    session = SimpleNamespace(
        video_socket=MemorySocket(b""),
        width=1,
        height=1,
        codec="h264",
    )
    with pytest.raises(ValueError):
        capture_frames(session, duration_s=0)
    with pytest.raises(ValueError):
        capture_frames(session, duration_s=1, min_fps=0)
