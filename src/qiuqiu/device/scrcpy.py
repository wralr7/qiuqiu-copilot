"""Minimal scrcpy 3.3.4 session, video frame accounting and cleanup."""

from __future__ import annotations

import random
import re
import socket
import struct
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from .adb import AdbClient
from .contracts import (
    CleanupError,
    FrameStats,
    ScrcpyError,
    ScrcpyProtocolError,
    ScrcpyTimeoutError,
)

SCRCPY_VERSION = "3.3.4"
DEVICE_NAME_FIELD_LENGTH = 64
VIDEO_CODECS = {
    0x68323634: "h264",
    0x68323635: "h265",
    0x00617631: "av1",
}
MAX_PACKET_BYTES = 16 * 1024 * 1024
PACKET_FLAG_CONFIG = 1 << 63
PACKET_FLAG_KEY_FRAME = 1 << 62
PTS_MASK = (1 << 62) - 1


@dataclass(frozen=True)
class VideoHeader:
    device_name: str
    codec: str
    width: int
    height: int


@dataclass(frozen=True)
class VideoPacketMeta:
    pts_us: int
    size: int
    is_config: bool
    is_key_frame: bool


class VideoSession(Protocol):
    video_socket: socket.socket
    width: int
    height: int
    codec: str


def find_scrcpy_server(scrcpy_dir: str | Path) -> Path:
    """Locate the official server jar/binary in a scrcpy release directory."""

    root = Path(scrcpy_dir)
    if root.is_file():
        return root
    candidates = [
        root / "scrcpy-server",
        root / "scrcpy-server.jar",
    ]
    candidates.extend(root.glob("scrcpy-win64-*/scrcpy-server"))
    candidates.extend(root.glob("scrcpy-win64-*/scrcpy-server.jar"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ScrcpyError(f"scrcpy-server not found under {root}")


def read_scrcpy_version(scrcpy_dir: str | Path) -> str:
    """Read the official CLI's reported version, for reproducible reporting."""

    root = Path(scrcpy_dir)
    exe = root / "scrcpy.exe"
    if not exe.is_file():
        matches = list(root.glob("scrcpy-win64-*/scrcpy.exe"))
        if not matches:
            raise ScrcpyError(f"scrcpy.exe not found under {root}")
        exe = matches[0]
    completed = subprocess.run(
        [str(exe), "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10,
        check=False,
    )
    output = completed.stdout.decode("utf-8", errors="replace")
    match = re.search(r"scrcpy\s+(\d+\.\d+(?:\.\d+)?)", output)
    if completed.returncode != 0 or not match:
        raise ScrcpyError(f"could not read scrcpy version from {exe}")
    return match.group(1)


def build_server_command(
    *,
    remote_jar: str,
    version: str,
    scid_hex: str,
    video: bool,
    control: bool,
    max_fps: int = 30,
    video_bit_rate: int = 4_000_000,
    log_level: str = "info",
) -> str:
    """Build the app_process invocation for scrcpy-server 3.3.4."""

    if not video and not control:
        raise ValueError("at least one of video/control must be enabled")
    options = [
        f"log_level={log_level}",
        f"scid={scid_hex}",
        f"video={'true' if video else 'false'}",
        "audio=false",
        f"control={'true' if control else 'false'}",
        "tunnel_forward=false",
        f"send_device_meta={'true' if video else 'false'}",
        f"send_codec_meta={'true' if video else 'false'}",
        f"send_frame_meta={'true' if video else 'false'}",
        "send_dummy_byte=false",
        "cleanup=true",
        "power_on=false",
        "stay_awake=false",
    ]
    if video:
        options.extend(
            [
                f"max_fps={int(max_fps)}",
                f"video_bit_rate={int(video_bit_rate)}",
            ]
        )
    joined = " ".join(options)
    return (
        f"CLASSPATH={remote_jar} app_process / "
        f"com.genymobile.scrcpy.Server {version} {joined}"
    )


def read_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        try:
            chunk = sock.recv(remaining)
        except (socket.timeout, TimeoutError) as exc:
            raise ScrcpyTimeoutError("timed out waiting for scrcpy data") from exc
        if not chunk:
            raise ScrcpyProtocolError("scrcpy socket closed unexpectedly")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_video_header(sock: socket.socket) -> VideoHeader:
    device_raw = read_exact(sock, DEVICE_NAME_FIELD_LENGTH)
    device_name = device_raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
    codec_id, width, height = struct.unpack(">III", read_exact(sock, 12))
    codec = VIDEO_CODECS.get(codec_id)
    if codec is None:
        raise ScrcpyProtocolError(f"unsupported video codec id 0x{codec_id:08x}")
    if width == 0 or height == 0 or width > 0xFFFF or height > 0xFFFF:
        raise ScrcpyProtocolError(f"invalid video size {width}x{height}")
    return VideoHeader(
        device_name=device_name,
        codec=codec,
        width=int(width),
        height=int(height),
    )


def parse_video_packet_meta(header: bytes) -> VideoPacketMeta:
    if len(header) != 12:
        raise ScrcpyProtocolError("video packet header must be 12 bytes")
    pts_flags, size = struct.unpack(">QI", header)
    if size > MAX_PACKET_BYTES:
        raise ScrcpyProtocolError(f"video packet too large: {size} bytes")
    return VideoPacketMeta(
        pts_us=pts_flags & PTS_MASK,
        size=int(size),
        is_config=bool(pts_flags & PACKET_FLAG_CONFIG),
        is_key_frame=bool(pts_flags & PACKET_FLAG_KEY_FRAME),
    )


class ScrcpySession:
    """Own an scrcpy-server process and its reverse-tunneled sockets."""

    def __init__(
        self,
        *,
        adb: AdbClient,
        proc: subprocess.Popen[bytes],
        video_socket: socket.socket | None,
        control_socket: socket.socket | None,
        header: VideoHeader | None,
        remote_jar: str,
        reverse_remote: str,
        scid_hex: str,
        version: str,
        log_lines: deque[str],
        log_thread: threading.Thread,
    ) -> None:
        self.adb = adb
        self.proc = proc
        self.video_socket = video_socket
        self.control_socket = control_socket
        self.header = header
        self.remote_jar = remote_jar
        self.reverse_remote = reverse_remote
        self.scid_hex = scid_hex
        self.version = version
        self.log_lines = log_lines
        self.log_thread = log_thread
        self._closed = False

    @property
    def width(self) -> int:
        if self.header is None:
            raise ScrcpyError("session has no video header")
        return self.header.width

    @property
    def height(self) -> int:
        if self.header is None:
            raise ScrcpyError("session has no video header")
        return self.header.height

    @property
    def codec(self) -> str:
        if self.header is None:
            raise ScrcpyError("session has no video header")
        return self.header.codec

    def _closed_log_hint(self) -> str:
        tail = "\n".join(list(self.log_lines)[-8:])
        return f"\nserver log tail:\n{tail}" if tail else ""

    @classmethod
    def start(
        cls,
        adb: AdbClient,
        scrcpy_dir: str | Path,
        *,
        version: str = SCRCPY_VERSION,
        video: bool = True,
        control: bool = False,
        max_fps: int = 30,
        video_bit_rate: int = 4_000_000,
        connect_timeout: float = 8.0,
    ) -> ScrcpySession:
        if not video and not control:
            raise ValueError("at least one of video/control must be enabled")
        server_file = find_scrcpy_server(scrcpy_dir)
        scid_hex = f"{random.randint(1, 0x7FFFFFFF):08x}"
        reverse_remote = f"localabstract:scrcpy_{scid_hex}"
        remote_jar = f"/data/local/tmp/qiuqiu-scrcpy-{scid_hex}.jar"

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(max(2, int(video) + int(control)))
        listener.settimeout(connect_timeout)
        port = int(listener.getsockname()[1])

        video_socket: socket.socket | None = None
        control_socket: socket.socket | None = None
        proc: subprocess.Popen[bytes] | None = None
        log_lines: deque[str] = deque(maxlen=200)
        log_thread: threading.Thread | None = None
        try:
            adb.push(server_file, remote_jar)
            adb.reverse(reverse_remote, port)
            command = build_server_command(
                remote_jar=remote_jar,
                version=version,
                scid_hex=scid_hex,
                video=video,
                control=control,
                max_fps=max_fps,
                video_bit_rate=video_bit_rate,
            )
            proc = adb.start_shell_process(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

            def _drain_logs() -> None:
                stream = proc.stdout if proc is not None else None
                if stream is None:
                    return
                for raw in iter(stream.readline, b""):
                    log_lines.append(raw.decode("utf-8", errors="replace").rstrip())

            log_thread = threading.Thread(target=_drain_logs, daemon=True)
            log_thread.start()

            def _accept() -> socket.socket:
                try:
                    connection, _ = listener.accept()
                except (socket.timeout, TimeoutError) as exc:
                    raise ScrcpyTimeoutError(
                        "scrcpy-server did not connect within timeout"
                    ) from exc
                connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                connection.settimeout(connect_timeout)
                return connection

            if video:
                video_socket = _accept()
            if control:
                control_socket = _accept()
            header = read_video_header(video_socket) if video_socket else None
            if video_socket:
                video_socket.settimeout(2.0)
            if control_socket:
                control_socket.settimeout(2.0)
            listener.close()
            return cls(
                adb=adb,
                proc=proc,
                video_socket=video_socket,
                control_socket=control_socket,
                header=header,
                remote_jar=remote_jar,
                reverse_remote=reverse_remote,
                scid_hex=scid_hex,
                version=version,
                log_lines=log_lines,
                log_thread=log_thread,
            )
        except Exception:
            listener.close()
            for sock in (video_socket, control_socket):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if log_thread is not None:
                log_thread.join(timeout=1)
            adb.remove_reverse(reverse_remote)
            adb.remove_remote_file(remote_jar)
            for pid, _ in adb.find_processes(f"scid={scid_hex}"):
                adb.kill_pids([pid])
            raise

    def close(self) -> None:
        if self._closed:
            return
        issues: list[str] = []
        self._closed = True
        for sock in (self.video_socket, self.control_socket):
            if sock is not None:
                try:
                    sock.close()
                except OSError as exc:
                    issues.append(f"socket close: {exc}")
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    issues.append("adb shell process did not exit")
        if self.log_thread is not None:
            self.log_thread.join(timeout=1)
        self.adb.remove_reverse(self.reverse_remote)
        self.adb.remove_remote_file(self.remote_jar)
        time.sleep(0.25)
        for pid, _ in self.adb.find_processes(f"scid={self.scid_hex}"):
            self.adb.kill_pids([pid])
        time.sleep(0.1)
        leftovers = self.adb.find_processes(f"scid={self.scid_hex}")
        if leftovers:
            issues.append(f"scrcpy-server still running: {[pid for pid, _ in leftovers]}")
        if issues:
            raise CleanupError("; ".join(issues))

    def __enter__(self) -> ScrcpySession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.close()
        except CleanupError as cleanup_exc:
            if exc is None:
                raise
            if hasattr(exc, "add_note"):
                exc.add_note(f"session cleanup also failed: {cleanup_exc}")


def capture_frames(
    session: VideoSession,
    *,
    duration_s: float = 10.0,
    min_fps: float = 15.0,
    max_gap_s: float = 1.0,
    output_path: str | Path | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FrameStats:
    """Consume scrcpy video packets for a fixed window and report FPS."""

    if duration_s <= 0:
        raise ValueError("duration_s must be positive")
    if min_fps <= 0:
        raise ValueError("min_fps must be positive")
    sock = session.video_socket
    out_handle = None
    if output_path is not None:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        out_handle = target.open("wb")

    start = clock()
    deadline = start + duration_s
    frames = 0
    config_packets = 0
    key_frames = 0
    first_frame_wall: float | None = None
    last_frame_wall: float | None = None
    first_pts: int | None = None
    last_pts: int | None = None
    max_wall_gap = 0.0
    max_pts_gap = 0.0
    pts_regressions = 0
    disconnected = False
    disconnect_reason = ""
    try:
        while True:
            now = clock()
            remaining = deadline - now
            if remaining <= 0:
                break
            # Slight grace prevents a scheduling timer firing a few milliseconds
            # before the deadline from being misclassified as a stalled stream.
            sock.settimeout(max(0.05, remaining + 0.05))
            try:
                header = read_exact(sock, 12)
            except ScrcpyTimeoutError:
                if clock() >= deadline:
                    break
                disconnected = True
                disconnect_reason = "video stream stalled before duration_s"
                break
            except ScrcpyProtocolError as exc:
                disconnected = True
                disconnect_reason = str(exc)
                break
            meta = parse_video_packet_meta(header)
            try:
                payload = read_exact(sock, meta.size)
            except (ScrcpyTimeoutError, ScrcpyProtocolError) as exc:
                disconnected = True
                disconnect_reason = str(exc)
                break
            arrived = clock()
            if out_handle is not None:
                out_handle.write(payload)
            if meta.is_config:
                config_packets += 1
                continue
            frames += 1
            if meta.is_key_frame:
                key_frames += 1
            if first_frame_wall is None:
                first_frame_wall = arrived
            else:
                max_wall_gap = max(max_wall_gap, arrived - last_frame_wall)
            last_frame_wall = arrived
            if first_pts is None:
                first_pts = meta.pts_us
                last_pts = meta.pts_us
            else:
                if last_pts is not None and meta.pts_us >= last_pts:
                    max_pts_gap = max(max_pts_gap, (meta.pts_us - last_pts) / 1_000_000.0)
                    last_pts = meta.pts_us
                else:
                    pts_regressions += 1
    finally:
        try:
            sock.settimeout(2.0)
        except OSError:
            pass
        if out_handle is not None:
            out_handle.close()

    window_s = max(0.0, clock() - start)
    fps = frames / window_s if window_s > 0 else 0.0
    fps_pts = None
    if frames >= 2 and first_pts is not None and last_pts is not None and last_pts > first_pts:
        fps_pts = (frames - 1) / ((last_pts - first_pts) / 1_000_000.0)

    reasons: list[str] = []
    if disconnected:
        reasons.append(disconnect_reason or "video stream disconnected")
    if window_s + 1e-3 < duration_s:
        reasons.append(f"capture window {window_s:.3f}s < {duration_s:.3f}s")
    if config_packets == 0:
        reasons.append("no codec config packet")
    if frames == 0:
        reasons.append("no media frames")
    if fps < min_fps:
        reasons.append(f"fps {fps:.2f} < {min_fps:.2f}")
    if frames > 0 and max_wall_gap > max_gap_s:
        reasons.append(f"max wall gap {max_wall_gap:.3f}s > {max_gap_s:.3f}s")
    if frames > 0 and key_frames == 0:
        reasons.append("no key frame")
    if pts_regressions:
        reasons.append(f"non-monotonic PTS packets: {pts_regressions}")
    return FrameStats(
        width=session.width,
        height=session.height,
        codec=session.codec,
        frames=frames,
        config_packets=config_packets,
        key_frames=key_frames,
        window_s=window_s,
        fps=fps,
        fps_pts=fps_pts,
        max_wall_gap_s=max_wall_gap,
        max_pts_gap_s=max_pts_gap,
        passed=not reasons,
        reasons=tuple(reasons),
    )
