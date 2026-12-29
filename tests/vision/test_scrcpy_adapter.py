import re
import shutil
import socket
import struct
import subprocess
import time
from pathlib import Path

import pytest

av = pytest.importorskip("av")
np = pytest.importorskip("numpy")

from qiuqiu.device.contracts import ScrcpyProtocolError
from qiuqiu.device.scrcpy import (
    MAX_PACKET_BYTES,
    PACKET_FLAG_CONFIG,
    PACKET_FLAG_KEY_FRAME,
    PTS_MASK,
)
from qiuqiu.vision.live_state import (
    LiveFrameReason,
    LiveVisionClosedError,
    LiveVisionConfig,
    LiveVisionStatePipeline,
    TimestampedVideoPacket,
)
from qiuqiu.vision.scrcpy_adapter import (
    SCRCPY_ADAPTER_VERSION,
    ScrcpyAdapterError,
    ScrcpyAdapterReason,
    ScrcpyOutcomeKind,
    ScrcpyVideoPacket,
    ScrcpyVisionAdapter,
    parse_scrcpy_video_packet,
)
from qiuqiu.vision.screen_state import (
    ScreenObservation,
    ScreenPage,
    ScreenStateProvider,
)
from qiuqiu.world.models import GameUiState

WIDTH = 640
HEIGHT = 360


def _split_nals(data: bytes) -> list[tuple[int, bytes]]:
    matches = list(re.finditer(b"\x00\x00\x01", data))
    nals: list[tuple[int, bytes]] = []
    for index, match in enumerate(matches):
        start = match.start()
        if start > 0 and data[start - 1] == 0:
            start -= 1
        if index + 1 < len(matches):
            next_start = matches[index + 1].start()
            end = next_start - (1 if next_start > 0 and data[next_start - 1] == 0 else 0)
        else:
            end = len(data)
        nals.append((data[match.end()] & 0x1F, data[start:end]))
    return nals


def _split_annexb_access_units(data: bytes) -> list[bytes]:
    nals = _split_nals(data)
    units: list[bytes] = []
    pending = bytearray()
    has_vcl = False
    for nal_type, raw in nals:
        if nal_type in (7, 8, 6, 9, 10, 11, 12):
            if nal_type == 9 and has_vcl:
                units.append(bytes(pending))
                pending = bytearray()
                has_vcl = False
            pending.extend(raw)
        elif nal_type in (1, 5):
            if has_vcl:
                units.append(bytes(pending))
                pending = bytearray()
            pending.extend(raw)
            has_vcl = True
        else:
            pending.extend(raw)
    if pending:
        units.append(bytes(pending))
    return units


def _strip_parameter_sets(access_unit: bytes) -> bytes:
    return b"".join(
        raw
        for nal_type, raw in _split_nals(access_unit)
        if nal_type not in (7, 8)
    )


def _generate_video(ffmpeg: str, output: Path, source: str, *, frames: int = 8) -> bool:
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        source,
        "-frames:v",
        str(frames),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        "-x264-params",
        "keyint=4:min-keyint=4:scenecut=0:bframes=0:repeat-headers=1",
        "-f",
        "h264",
        str(output),
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return completed.returncode == 0 and output.is_file() and output.stat().st_size > 0


@pytest.fixture(scope="module")
def ffmpeg_binary() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg not available; synthetic H.264 fixtures skipped")
    return ffmpeg


@pytest.fixture(scope="module")
def lobby_aus(ffmpeg_binary: str, tmp_path_factory: pytest.TempPathFactory) -> list[bytes]:
    output = tmp_path_factory.mktemp("scrcpy_vision") / "lobby_640x360.h264"
    ok = _generate_video(
        ffmpeg_binary,
        output,
        "color=c=0xCC6633:s=640x360:r=12:d=1",
        frames=8,
    )
    if not ok:
        pytest.skip("ffmpeg could not generate the synthetic lobby H.264 fixture")
    units = _split_annexb_access_units(output.read_bytes())
    assert len(units) == 8
    return units


@pytest.fixture(scope="module")
def config_parts(lobby_aus: list[bytes]) -> tuple[bytes, bytes]:
    nals = _split_nals(lobby_aus[0])
    sps = b"".join(raw for nal_type, raw in nals if nal_type == 7)
    pps = b"".join(raw for nal_type, raw in nals if nal_type == 8)
    assert sps and pps
    return sps, pps


@pytest.fixture(scope="module")
def stripped_keyframe(lobby_aus: list[bytes]) -> bytes:
    stripped = _strip_parameter_sets(lobby_aus[0])
    assert stripped
    return stripped


def _pack_raw(
    pts_us: int,
    payload: bytes,
    *,
    is_config: bool = False,
    is_key_frame: bool = False,
) -> bytes:
    flags = 0
    if is_config:
        flags |= PACKET_FLAG_CONFIG
    if is_key_frame:
        flags |= PACKET_FLAG_KEY_FRAME
    header = struct.pack(">QI", (pts_us & PTS_MASK) | flags, len(payload))
    return header + payload


class FakeClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = float(value)
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return self.value


def known_observation(
    timestamp_ms: float,
    *,
    confidence: float = 0.90,
) -> ScreenObservation:
    return ScreenObservation(
        timestamp_ms=float(timestamp_ms),
        ui_state=GameUiState.LOBBY,
        page=ScreenPage.LOBBY,
        confidence=confidence,
        evidence={"reason": "fixture", "baseline_version": "fixture"},
    )


class FakeProvider:
    def __init__(self, result_factory) -> None:
        self.result_factory = result_factory
        self.calls: list[float] = []

    def observe(self, frame_bgr, timestamp_ms: float):
        self.calls.append(float(timestamp_ms))
        if isinstance(self.result_factory, BaseException):
            raise self.result_factory
        if callable(self.result_factory):
            return self.result_factory(timestamp_ms)
        return self.result_factory


def fixture_config(**overrides) -> LiveVisionConfig:
    params = {"expected_width": WIDTH, "expected_height": HEIGHT}
    params.update(overrides)
    return LiveVisionConfig(**params)


def make_adapter(
    clock: FakeClock,
    *,
    config: LiveVisionConfig | None = None,
    provider=None,
    include_frame_bgr: bool = False,
) -> ScrcpyVisionAdapter:
    if provider is None:
        provider = FakeProvider(lambda ts: known_observation(ts))
    return ScrcpyVisionAdapter(
        now_ms=clock,
        config=fixture_config() if config is None else config,
        classifier=provider,
        include_frame_bgr=include_frame_bgr,
    )


def _frame_pts_us_list() -> list[int]:
    return [1_000_000, 1_000_500, 1_020_250, 1_075_000, 1_400_000, 1_400_100, 2_000_000, 2_500_500]


# ---------------------------------------------------------------------------
# Packet parsing and validation
# ---------------------------------------------------------------------------


def test_parse_raw_scrcpy_video_packet_uses_existing_header_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import qiuqiu.vision.scrcpy_adapter as adapter_module

    payload = b"\x00\x00\x00\x01\x65payload"
    raw = _pack_raw(1_234_567, payload, is_key_frame=True)
    calls: list[bytes] = []
    original = adapter_module.parse_video_packet_meta

    def spy(header: bytes):
        calls.append(header)
        return original(header)

    monkeypatch.setattr(adapter_module, "parse_video_packet_meta", spy)
    packet = parse_scrcpy_video_packet(raw)
    assert calls == [raw[:12]]
    assert packet.pts_us == 1_234_567
    assert packet.payload == payload
    assert packet.is_config is False
    assert packet.is_key_frame is True

    config_packet = parse_scrcpy_video_packet(
        _pack_raw(0, b"\x00\x00\x01\x67cfg", is_config=True)
    )
    assert config_packet.pts_us == 0
    assert config_packet.is_config is True
    assert config_packet.is_key_frame is False
    assert len(calls) == 2


def test_parse_raw_packet_rejects_malformed_headers_and_lengths() -> None:
    with pytest.raises(ScrcpyProtocolError):
        parse_scrcpy_video_packet(b"short")
    with pytest.raises(TypeError):
        parse_scrcpy_video_packet("not-bytes")  # type: ignore[arg-type]

    # Declared size larger than available payload -> truncated.
    truncated = struct.pack(">QI", 1_000_000, 10) + b"1234"
    with pytest.raises(ScrcpyProtocolError, match="truncated"):
        parse_scrcpy_video_packet(truncated)

    # Extra bytes beyond declared size -> trailing garbage.
    trailing = struct.pack(">QI", 1_000_000, 4) + b"12345"
    with pytest.raises(ScrcpyProtocolError, match="trailing"):
        parse_scrcpy_video_packet(trailing)

    # Header size exceeds scrcpy MAX_PACKET_BYTES -> parse_video_packet_meta error.
    oversized = struct.pack(">QI", 1_000_000, MAX_PACKET_BYTES + 1)
    with pytest.raises(ScrcpyProtocolError, match="too large"):
        parse_scrcpy_video_packet(oversized)


def test_scrcpy_video_packet_field_validation() -> None:
    packet = ScrcpyVideoPacket(
        pts_us=1_000_000,
        payload=bytearray(b"\x00\x00\x01\x65"),
        is_key_frame=True,
    )
    assert isinstance(packet.payload, bytes)
    assert packet.is_key_frame is True
    none_pts = ScrcpyVideoPacket(pts_us=None, payload=b"\x00\x00\x01\x65")
    assert none_pts.pts_us is None

    for bad_pts in (True, -1, 1.5, "1000", PTS_MASK + 1):
        with pytest.raises(ScrcpyAdapterError):
            ScrcpyVideoPacket(pts_us=bad_pts, payload=b"x")
    with pytest.raises(ScrcpyAdapterError):
        ScrcpyVideoPacket(pts_us=1, payload="not-bytes")  # type: ignore[arg-type]
    with pytest.raises(ScrcpyAdapterError):
        ScrcpyVideoPacket(pts_us=1, payload=b"x", is_config=1)
    with pytest.raises(ScrcpyAdapterError):
        ScrcpyVideoPacket(pts_us=1, payload=b"x", is_key_frame=1)
    with pytest.raises(TypeError):
        ScrcpyVideoPacket(payload=b"x")  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# End-to-end config → keyframe → P-frames with raw scrcpy packets
# ---------------------------------------------------------------------------


def test_adapter_processes_raw_scrcpy_packets_with_config_and_keyframe(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    pts_list = _frame_pts_us_list()
    raw_packets = [
        _pack_raw(0, sps, is_config=True),
        _pack_raw(0, pps, is_config=True),
    ]
    raw_packets.append(
        _pack_raw(pts_list[0], stripped_keyframe, is_key_frame=True)
    )
    raw_packets.extend(
        _pack_raw(pts, lobby_aus[index])
        for index, pts in enumerate(pts_list[1:], start=1)
    )
    clock = FakeClock(3000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(
        clock,
        config=fixture_config(max_frame_age_ms=100_000.0),
        provider=provider,
    )
    outcomes = adapter.process_packets(raw_packets)
    assert len(outcomes) == 2 + 8

    config_outcomes = outcomes[:2]
    assert [o.kind for o in config_outcomes] == [ScrcpyOutcomeKind.CONFIG] * 2
    assert [o.reason for o in config_outcomes] == [
        ScrcpyAdapterReason.CONFIG_CACHED.value
    ] * 2
    assert [o.accepted for o in config_outcomes] == [False, False]
    assert all(o.live_result is None and o.observation is None for o in config_outcomes)
    assert config_outcomes[0].config_size == len(sps)
    assert config_outcomes[1].config_size == len(config)
    assert adapter.cached_config == config
    assert adapter.config_size == len(config)

    frame_outcomes = outcomes[2:]
    assert all(o.kind is ScrcpyOutcomeKind.FRAME for o in frame_outcomes)
    assert all(o.accepted for o in frame_outcomes)
    assert [o.reason for o in frame_outcomes] == ["ok"] * 8
    assert [o.pts_us for o in frame_outcomes] == pts_list
    assert [o.pts_ms for o in frame_outcomes] == [pts / 1000.0 for pts in pts_list]
    assert all(o.live_result is not None for o in frame_outcomes)
    assert [o.live_result.pts_ms for o in frame_outcomes] == [
        pts / 1000.0 for pts in pts_list
    ]
    assert all(o.live_result.accepted for o in frame_outcomes)
    assert all((o.live_result.width, o.live_result.height) == (WIDTH, HEIGHT) for o in frame_outcomes)
    assert all(o.observation is not None and o.observation.timestamp_ms == o.pts_ms for o in frame_outcomes)
    assert provider.calls == [pts / 1000.0 for pts in pts_list]
    assert adapter.last_pts_ms == pts_list[-1] / 1000.0
    assert adapter.decoder_failed is False
    assert adapter.awaiting_keyframe is False
    assert adapter.config == fixture_config(max_frame_age_ms=100_000.0)
    assert adapter.config.expected_width == WIDTH
    assert adapter.config.expected_height == HEIGHT


def test_irregular_external_pts_us_conversion_is_exact_and_not_fps_guessed(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    pts_list = _frame_pts_us_list()
    clock = FakeClock(0.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    outcomes = []
    for index, pts_us in enumerate(pts_list):
        clock.value = pts_us / 1000.0 + 10.0
        if index == 0:
            outcomes.append(
                adapter.process_raw_packet(_pack_raw(0, sps, is_config=True))
            )
            outcomes.append(
                adapter.process_raw_packet(_pack_raw(0, pps, is_config=True))
            )
            payload = stripped_keyframe
            outcomes.append(
                adapter.process_raw_packet(
                    _pack_raw(pts_us, payload, is_key_frame=True)
                )
            )
        else:
            outcomes.append(
                adapter.process_raw_packet(_pack_raw(pts_us, lobby_aus[index]))
            )
    frame_outcomes = [o for o in outcomes if o.kind is ScrcpyOutcomeKind.FRAME]
    assert len(frame_outcomes) == 8
    assert [o.pts_ms for o in frame_outcomes] == [pts / 1000.0 for pts in pts_list]
    assert [o.live_result.frame_age_ms for o in frame_outcomes] == [10.0] * 8
    assert all(o.accepted for o in frame_outcomes)
    assert provider.calls == [pts / 1000.0 for pts in pts_list]
    assert adapter.cached_config == config


def test_missing_config_rejects_keyframe_and_non_keyframe_without_touching_decoder(
    lobby_aus: list[bytes],
    stripped_keyframe: bytes,
) -> None:
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)

    keyframe_outcome = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert keyframe_outcome.kind is ScrcpyOutcomeKind.REJECTED
    assert keyframe_outcome.accepted is False
    assert keyframe_outcome.reason == "missing_config"
    assert keyframe_outcome.live_result is None
    assert keyframe_outcome.observation is not None
    assert keyframe_outcome.observation.is_unknown
    assert keyframe_outcome.observation.evidence["reason"] == "missing_config"
    assert adapter.last_pts_ms is None
    assert adapter.decoder_failed is False
    assert provider.calls == []

    pframe_outcome = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    )
    assert pframe_outcome.kind is ScrcpyOutcomeKind.REJECTED
    assert pframe_outcome.reason == "missing_config"
    assert adapter.last_pts_ms is None
    assert provider.calls == []


def test_keyframe_prepend_and_non_keyframe_payload_rule(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    captured: list[TimestampedVideoPacket] = []
    original = LiveVisionStatePipeline.process_packet

    def spy(self, packet: TimestampedVideoPacket):
        captured.append(packet)
        return original(self, packet)

    monkeypatch.setattr(LiveVisionStatePipeline, "process_packet", spy)
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    assert adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    ).kind is ScrcpyOutcomeKind.CONFIG
    key = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert key.accepted is True
    assert captured[0].data == config + stripped_keyframe
    assert captured[0].pts_ms == 1000.0
    assert captured[0].is_key_frame is True

    clock.value = 1001.0
    pframe = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    )
    assert pframe.accepted is True
    assert captured[1].data == lobby_aus[1]
    assert captured[1].data != config + lobby_aus[1]


def test_keyframe_with_own_parameter_sets_still_gets_config_prefixed(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    captured: list[TimestampedVideoPacket] = []
    original = LiveVisionStatePipeline.process_packet

    def spy(self, packet: TimestampedVideoPacket):
        captured.append(packet)
        return original(self, packet)

    monkeypatch.setattr(LiveVisionStatePipeline, "process_packet", spy)
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    outcome = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=lobby_aus[0],  # already contains SPS/PPS + SEI + IDR
            is_key_frame=True,
        )
    )
    assert outcome.accepted is True
    assert captured[0].data == config + lobby_aus[0]


# ---------------------------------------------------------------------------
# Config cache grouping / update / keyframe requirement
# ---------------------------------------------------------------------------


def test_config_group_order_update_and_keyframe_requirement(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    captured: list[TimestampedVideoPacket] = []
    original = LiveVisionStatePipeline.process_packet

    def spy(self, packet: TimestampedVideoPacket):
        captured.append(packet)
        return original(self, packet)

    monkeypatch.setattr(LiveVisionStatePipeline, "process_packet", spy)
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)

    first = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=sps, is_config=True)
    )
    second = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=pps, is_config=True)
    )
    assert first.kind is ScrcpyOutcomeKind.CONFIG
    assert second.kind is ScrcpyOutcomeKind.CONFIG
    assert adapter.cached_config == config
    assert adapter.awaiting_keyframe is True

    key1 = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert key1.accepted is True
    assert captured[0].data == config + stripped_keyframe
    assert adapter.awaiting_keyframe is False

    clock.value = 1001.0
    p1 = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    )
    assert p1.accepted is True

    # New config packet after frames replaces the previous segment.
    clock.value = 1002.0
    updated = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    assert updated.kind is ScrcpyOutcomeKind.CONFIG
    assert adapter.cached_config == config
    assert adapter.awaiting_keyframe is True
    assert updated.config_size == len(config)

    provider_calls_before = len(provider.calls)
    p2 = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_002_000, payload=lobby_aus[2])
    )
    assert p2.kind is ScrcpyOutcomeKind.REJECTED
    assert p2.reason == "keyframe_required"
    assert p2.live_result is None
    assert p2.observation is not None and p2.observation.is_unknown
    assert len(provider.calls) == provider_calls_before
    assert adapter.last_pts_ms == 1001.0

    clock.value = 1003.0
    key2 = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_003_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert key2.accepted is True
    assert captured[-1].data == config + stripped_keyframe
    assert adapter.awaiting_keyframe is False
    assert provider.calls == [1000.0, 1001.0, 1003.0]


# ---------------------------------------------------------------------------
# PTS errors and decode errors / reset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_pts_us", "expected_reason"),
    [
        (1_000_000, LiveFrameReason.PTS_DUPLICATE),
        (999_999, LiveFrameReason.PTS_REGRESSION),
    ],
)
def test_pts_duplicate_and_regression_are_forwarded_fail_closed(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
    bad_pts_us: int,
    expected_reason: LiveFrameReason,
) -> None:
    sps, pps = config_parts
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=sps + pps, is_config=True)
    )
    first = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert first.accepted is True
    calls_before = list(provider.calls)
    last_pts_before = adapter.last_pts_ms

    clock.value = 1100.0
    bad = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=bad_pts_us, payload=lobby_aus[1])
    )
    assert bad.kind is ScrcpyOutcomeKind.FRAME
    assert bad.accepted is False
    assert bad.reason == expected_reason.value
    assert bad.live_result is not None
    assert bad.live_result.reason is expected_reason
    assert bad.live_result.width is None
    assert bad.live_result.height is None
    assert bad.observation is not None and bad.observation.is_unknown
    assert provider.calls == calls_before
    assert adapter.last_pts_ms == last_pts_before

    clock.value = 1101.0
    good = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_001, payload=lobby_aus[1])
    )
    assert good.accepted is True
    assert good.reason == "ok"
    assert len(provider.calls) == len(calls_before) + 1


def test_truncated_keyframe_decode_error_then_decoder_failed_and_reset(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    truncated = stripped_keyframe[: max(1, len(stripped_keyframe) // 2)]
    bad = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=truncated,
            is_key_frame=True,
        )
    )
    assert bad.kind is ScrcpyOutcomeKind.FRAME
    assert bad.accepted is False
    assert bad.reason == LiveFrameReason.DECODE_ERROR.value
    assert bad.live_result is not None
    assert bad.live_result.reason is LiveFrameReason.DECODE_ERROR
    assert bad.observation is not None and bad.observation.is_unknown
    assert adapter.decoder_failed is True
    assert adapter.awaiting_keyframe is True
    assert provider.calls == []

    clock.value = 1001.0
    after = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    )
    assert after.kind is ScrcpyOutcomeKind.FRAME
    assert after.accepted is False
    assert after.reason == LiveFrameReason.DECODER_FAILED.value
    assert after.live_result is not None
    assert after.live_result.reason is LiveFrameReason.DECODER_FAILED
    assert provider.calls == []
    assert adapter.cached_config == config

    adapter.reset()
    assert adapter.decoder_failed is False
    assert adapter.last_pts_ms is None
    assert adapter.awaiting_keyframe is True
    assert adapter.cached_config == config

    clock.value = 1002.0
    recovered = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_002_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert recovered.accepted is True
    assert provider.calls == [1002.0]
    assert adapter.awaiting_keyframe is False

    adapter.reset(clear_config=True)
    assert adapter.cached_config == b""
    assert adapter.config_size == 0
    assert adapter.awaiting_keyframe is True
    clock.value = 1003.0
    no_config = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_003_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert no_config.kind is ScrcpyOutcomeKind.REJECTED
    assert no_config.reason == "missing_config"
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    clock.value = 1004.0
    again = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_004_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert again.accepted is True


def test_duplicate_pts_keyframe_does_not_clear_keyframe_requirement(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    key = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert key.accepted is True
    assert adapter.awaiting_keyframe is False

    # New config requires a keyframe; the duplicate-PTS keyframe is rejected
    # before decoding, so the keyframe requirement must remain in force.
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    assert adapter.awaiting_keyframe is True
    duplicate_key = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert duplicate_key.kind is ScrcpyOutcomeKind.FRAME
    assert duplicate_key.accepted is False
    assert duplicate_key.reason == LiveFrameReason.PTS_DUPLICATE.value
    assert adapter.awaiting_keyframe is True
    assert adapter.last_pts_ms == 1000.0

    clock.value = 1001.0
    pframe = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    )
    assert pframe.kind is ScrcpyOutcomeKind.REJECTED
    assert pframe.reason == "keyframe_required"
    assert provider.calls == [1000.0]

    clock.value = 1002.0
    key2 = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_002_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert key2.accepted is True
    assert adapter.awaiting_keyframe is False


def test_reset_after_success_requires_keyframe(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    assert adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_000, payload=stripped_keyframe, is_key_frame=True)
    ).accepted
    clock.value = 1001.0
    assert adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    ).accepted
    assert adapter.awaiting_keyframe is False

    adapter.reset()
    assert adapter.awaiting_keyframe is True
    assert adapter.last_pts_ms is None
    assert adapter.cached_config == config
    clock.value = 1002.0
    rejected = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_002_000, payload=lobby_aus[2])
    )
    assert rejected.kind is ScrcpyOutcomeKind.REJECTED
    assert rejected.reason == "keyframe_required"
    clock.value = 1003.0
    key = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_003_000, payload=stripped_keyframe, is_key_frame=True)
    )
    assert key.accepted is True
    assert adapter.awaiting_keyframe is False


# ---------------------------------------------------------------------------
# Adapter-level malformed packet outcomes
# ---------------------------------------------------------------------------


def test_missing_pts_empty_payload_and_conflicting_flags_fail_closed(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)

    missing_pts_config = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=None, payload=sps + pps, is_config=True)
    )
    assert missing_pts_config.kind is ScrcpyOutcomeKind.REJECTED
    assert missing_pts_config.reason == "missing_pts"
    assert missing_pts_config.accepted is False
    assert missing_pts_config.pts_us is None
    assert missing_pts_config.pts_ms is None
    assert missing_pts_config.observation is None
    assert missing_pts_config.live_result is None
    assert adapter.cached_config == b""

    missing_pts_frame = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=None, payload=stripped_keyframe, is_key_frame=True)
    )
    assert missing_pts_frame.reason == "missing_pts"
    assert adapter.last_pts_ms is None

    empty_config = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=b"", is_config=True)
    )
    assert empty_config.kind is ScrcpyOutcomeKind.REJECTED
    assert empty_config.reason == "empty_payload"
    assert empty_config.observation is not None and empty_config.observation.is_unknown
    assert adapter.cached_config == b""

    empty_frame = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_000, payload=b"", is_key_frame=True)
    )
    assert empty_frame.kind is ScrcpyOutcomeKind.REJECTED
    assert empty_frame.reason == "empty_payload"
    assert provider.calls == []
    assert adapter.last_pts_ms is None

    conflict = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=0,
            payload=sps + pps,
            is_config=True,
            is_key_frame=True,
        )
    )
    assert conflict.kind is ScrcpyOutcomeKind.REJECTED
    assert conflict.reason == "invalid_packet_flags"
    assert adapter.cached_config == b""
    assert adapter.decoder_failed is False

    # State is still clean and can start normally after failures.
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=sps + pps, is_config=True)
    )
    good = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert good.accepted is True


def test_protocol_errors_do_not_change_adapter_state(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    last_pts = adapter.last_pts_ms
    calls_before = list(provider.calls)

    raw_bad_packets = [
        b"short",
        struct.pack(">QI", 1_001_000, 10) + b"1234",
        struct.pack(">QI", 1_001_000, 4) + b"12345",
        struct.pack(">QI", 1_001_000, MAX_PACKET_BYTES + 1),
    ]
    for raw in raw_bad_packets:
        outcome = adapter.process_raw_packet(raw)
        assert outcome.kind is ScrcpyOutcomeKind.REJECTED
        assert outcome.reason == "protocol_error"
        assert outcome.accepted is False
        assert outcome.pts_us is None
        assert outcome.pts_ms is None
        assert outcome.observation is None
        assert outcome.error
        assert adapter.cached_config == config
        assert adapter.last_pts_ms == last_pts
        assert provider.calls == calls_before

    # State intact: next valid P frame continues the decoder sequence.
    clock.value = 1001.0
    good = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
    )
    assert good.accepted is True


def test_adapter_rejects_wrong_packet_types(lobby_aus: list[bytes]) -> None:
    clock = FakeClock(1000.0)
    adapter = make_adapter(clock)
    with pytest.raises(TypeError):
        adapter.process_packet(b"raw")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        adapter.process_packets([b"ok?", object()])  # type: ignore[list-item]


# ---------------------------------------------------------------------------
# Packet source exhaustion / exceptions
# ---------------------------------------------------------------------------


def test_packet_source_exhaustion_and_iteration_exception(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    clock = FakeClock(2000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))

    def finite_source():
        yield _pack_raw(0, config, is_config=True)
        yield _pack_raw(1_000_000, stripped_keyframe, is_key_frame=True)
        yield ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])

    adapter = make_adapter(
        clock,
        config=fixture_config(max_frame_age_ms=100_000.0),
        provider=provider,
    )
    outcomes = adapter.process_packets(finite_source())
    assert len(outcomes) == 3
    assert outcomes[0].kind is ScrcpyOutcomeKind.CONFIG
    assert [o.accepted for o in outcomes[1:]] == [True, True]
    assert adapter.last_pts_ms == 1001.0
    assert adapter.decoder_failed is False

    class SourceFailure(RuntimeError):
        pass

    clock2 = FakeClock(2000.0)
    adapter2 = make_adapter(
        clock2,
        config=fixture_config(max_frame_age_ms=100_000.0),
        provider=FakeProvider(lambda ts: known_observation(ts)),
    )

    def failing_source():
        yield ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
        yield ScrcpyVideoPacket(
            pts_us=2_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
        raise SourceFailure("packet source failed")

    with pytest.raises(SourceFailure, match="packet source failed"):
        adapter2.process_packets(failing_source())
    assert adapter2.last_pts_ms == 2000.0
    assert adapter2.cached_config == config
    assert adapter2.decoder_failed is False
    assert adapter2.awaiting_keyframe is False

    clock2.value = 2001.0
    after = adapter2.process_packet(
        ScrcpyVideoPacket(pts_us=2_001_000, payload=lobby_aus[1])
    )
    assert after.accepted is True


# ---------------------------------------------------------------------------
# M3J gates are preserved through the adapter
# ---------------------------------------------------------------------------


def test_m3j_geometry_gate_preserved(
    config_parts: tuple[bytes, bytes], stripped_keyframe: bytes
) -> None:
    sps, pps = config_parts
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = ScrcpyVisionAdapter(
        now_ms=clock,
        config=LiveVisionConfig(),  # default 1920x1080 vs 640x360 synthetic frame
        classifier=provider,
    )
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=sps + pps, is_config=True)
    )
    outcome = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert outcome.kind is ScrcpyOutcomeKind.FRAME
    assert outcome.accepted is False
    assert outcome.reason == LiveFrameReason.GEOMETRY_MISMATCH.value
    assert outcome.live_result is not None
    assert outcome.live_result.reason is LiveFrameReason.GEOMETRY_MISMATCH
    assert (outcome.live_result.width, outcome.live_result.height) == (WIDTH, HEIGHT)
    assert outcome.observation is not None and outcome.observation.is_unknown
    assert provider.calls == []


def test_m3j_frame_age_gate_preserved(
    config_parts: tuple[bytes, bytes], stripped_keyframe: bytes
) -> None:
    sps, pps = config_parts
    clock = FakeClock(1100.1)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(
        clock,
        config=fixture_config(max_frame_age_ms=100.0),
        provider=provider,
    )
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=sps + pps, is_config=True)
    )
    outcome = adapter.process_packet(
        ScrcpyVideoPacket(
            pts_us=1_000_000,
            payload=stripped_keyframe,
            is_key_frame=True,
        )
    )
    assert outcome.accepted is False
    assert outcome.reason == LiveFrameReason.FRAME_STALE.value
    assert outcome.live_result.frame_age_ms == pytest.approx(100.1)
    assert outcome.observation.is_unknown
    assert provider.calls == []


def test_m3j_low_confidence_unknown_and_rotation_gates_preserved(
    config_parts: tuple[bytes, bytes], stripped_keyframe: bytes
) -> None:
    sps, pps = config_parts
    config = sps + pps

    low_provider = FakeProvider(lambda ts: known_observation(ts, confidence=0.2))
    clock = FakeClock(1000.0)
    low_adapter = make_adapter(clock, provider=low_provider)
    low_adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    low = low_adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_000, payload=stripped_keyframe, is_key_frame=True)
    )
    assert low.accepted is False
    assert low.reason == LiveFrameReason.LOW_CONFIDENCE.value
    assert low.observation.is_unknown
    assert low_provider.calls == [1000.0]

    unknown_provider = FakeProvider(
        lambda ts: ScreenObservation(
            timestamp_ms=ts,
            ui_state=GameUiState.UNKNOWN,
            page=ScreenPage.UNKNOWN,
            confidence=0.99,
            evidence={"reason": "no_rule_matched"},
        )
    )
    unknown_adapter = make_adapter(FakeClock(1000.0), provider=unknown_provider)
    unknown_adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    unknown = unknown_adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_000, payload=stripped_keyframe, is_key_frame=True)
    )
    assert unknown.accepted is False
    assert unknown.reason == LiveFrameReason.UNKNOWN_STATE.value
    assert unknown.observation.is_unknown

    rotated_provider = FakeProvider(lambda ts: known_observation(ts))
    rotated_adapter = make_adapter(
        FakeClock(1000.0),
        config=fixture_config(rotation_quarter_turns=1),
        provider=rotated_provider,
    )
    rotated_adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
    )
    rotated = rotated_adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_000, payload=stripped_keyframe, is_key_frame=True)
    )
    assert rotated.accepted is False
    assert rotated.reason == LiveFrameReason.ROTATION_MISMATCH.value
    assert rotated.observation.is_unknown
    assert rotated_provider.calls == []


def test_m3j_real_classifier_accepts_lobby_via_adapter(
    config_parts: tuple[bytes, bytes], stripped_keyframe: bytes
) -> None:
    sps, pps = config_parts
    clock = FakeClock(1250.0)
    adapter = ScrcpyVisionAdapter(
        now_ms=clock,
        config=fixture_config(),
        classifier=None,  # default M3C conservative classifier
    )
    adapter.process_packet(
        ScrcpyVideoPacket(pts_us=0, payload=sps + pps, is_config=True)
    )
    outcome = adapter.process_packet(
        ScrcpyVideoPacket(pts_us=1_000_000, payload=stripped_keyframe, is_key_frame=True)
    )
    assert outcome.accepted is True
    assert outcome.reason == "ok"
    assert outcome.live_result is not None
    assert outcome.live_result.frame_age_ms == 250.0
    assert outcome.observation.page is ScreenPage.LOBBY
    assert outcome.observation.ui_state is GameUiState.LOBBY
    assert outcome.observation.confidence >= 0.60
    assert outcome.observation.timestamp_ms == 1000.0


# ---------------------------------------------------------------------------
# Closing and no device/network/process access
# ---------------------------------------------------------------------------


def test_closed_adapter_rejects_packets_and_reset(
    lobby_aus: list[bytes],
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
) -> None:
    sps, pps = config_parts
    config = sps + pps
    with make_adapter(FakeClock(1000.0)) as adapter:
        adapter.process_packet(
            ScrcpyVideoPacket(pts_us=0, payload=config, is_config=True)
        )
        outcome = adapter.process_packet(
            ScrcpyVideoPacket(
                pts_us=1_000_000,
                payload=stripped_keyframe,
                is_key_frame=True,
            )
        )
        assert outcome.accepted is True
        assert adapter.closed is False
    assert adapter.closed is True
    adapter.close()
    assert adapter.closed is True
    with pytest.raises(LiveVisionClosedError):
        adapter.process_packet(
            ScrcpyVideoPacket(pts_us=1_001_000, payload=lobby_aus[1])
        )
    with pytest.raises(LiveVisionClosedError):
        adapter.process_raw_packet(_pack_raw(1_001_000, lobby_aus[1]))
    with pytest.raises(LiveVisionClosedError):
        adapter.process_packets([])
    with pytest.raises(LiveVisionClosedError):
        adapter.reset()


def test_adapter_does_not_touch_network_subprocess_adb_or_sleep(
    config_parts: tuple[bytes, bytes],
    stripped_keyframe: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qiuqiu.device.adb import AdbClient
    from qiuqiu.device.scrcpy import ScrcpySession
    from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController

    def forbidden(*_args, **_kwargs):
        raise AssertionError("real device / network / process / sleep access is forbidden")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(time, "sleep", forbidden)
    monkeypatch.setattr(AdbClient, "__init__", forbidden)
    monkeypatch.setattr(ScrcpySession, "__init__", forbidden)
    monkeypatch.setattr(ScrcpyTouchController, "__init__", forbidden)

    sps, pps = config_parts
    config = sps + pps
    clock = FakeClock(1000.0)
    provider = FakeProvider(lambda ts: known_observation(ts))
    adapter = make_adapter(clock, provider=provider)
    outcomes = adapter.process_packets(
        [
            _pack_raw(0, config, is_config=True),
            _pack_raw(1_000_000, stripped_keyframe, is_key_frame=True),
        ]
    )
    assert outcomes[1].accepted is True
    assert isinstance(outcomes[0].config_size, int)
    assert SCRCPY_ADAPTER_VERSION


def test_adapter_is_offline_provider_and_config_forwarded() -> None:
    # Adapter forwards the injected config/classifier to the M3J pipeline.
    class MinimalProvider:
        def __init__(self) -> None:
            self.calls = 0

        def observe(self, frame_bgr, timestamp_ms: float):
            self.calls += 1
            return known_observation(timestamp_ms)

    provider = MinimalProvider()
    assert isinstance(provider, ScreenStateProvider)
    custom = LiveVisionConfig(expected_width=640, expected_height=360, min_confidence=0.7)
    adapter = ScrcpyVisionAdapter(
        now_ms=FakeClock(1000.0),
        config=custom,
        classifier=provider,
    )
    assert adapter.config is custom
    assert adapter.pipeline.config is custom
    assert adapter.pipeline.config.min_confidence == 0.7
    assert adapter.pipeline.include_frame_bgr is False
    assert adapter.closed is False
    assert adapter.decoder_failed is False
