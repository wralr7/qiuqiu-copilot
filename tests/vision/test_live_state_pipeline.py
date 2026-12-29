import inspect
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

av = pytest.importorskip("av")
np = pytest.importorskip("numpy")

from qiuqiu.vision.live_state import (
    DEFAULT_EXPECTED_HEIGHT,
    DEFAULT_EXPECTED_WIDTH,
    DEFAULT_MAX_FRAME_AGE_MS,
    DEFAULT_MIN_CONFIDENCE,
    PIPELINE_VERSION,
    LiveFrameReason,
    LivePacketError,
    LiveVisionClockError,
    LiveVisionClosedError,
    LiveVisionConfig,
    LiveVisionConfigError,
    LiveVisionFrameResult,
    LiveVisionStatePipeline,
    TimestampedVideoPacket,
)
from qiuqiu.vision.screen_state import (
    ConservativeScreenStateClassifier,
    ScreenObservation,
    ScreenPage,
    ScreenStateProvider,
)
from qiuqiu.world.models import GameUiState

REAL_STREAM = Path(
    r"D:\QiuQiuCopilot-wt-device\artifacts\probe\video_animated.h264"
)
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


def _generate_video(
    ffmpeg: str,
    output: Path,
    source: str,
    *,
    frames: int = 8,
) -> bool:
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
    output = tmp_path_factory.mktemp("live_vision") / "lobby_640x360.h264"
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
def gray_aus(ffmpeg_binary: str, tmp_path_factory: pytest.TempPathFactory) -> list[bytes]:
    output = tmp_path_factory.mktemp("live_vision_gray") / "gray_640x360.h264"
    ok = _generate_video(
        ffmpeg_binary,
        output,
        "color=c=0x808080:s=640x360:r=12:d=1",
        frames=2,
    )
    if not ok:
        pytest.skip("ffmpeg could not generate the synthetic gray H.264 fixture")
    units = _split_annexb_access_units(output.read_bytes())
    assert len(units) == 2
    return units


class FakeClock:
    def __init__(self, value: float) -> None:
        self.value = float(value)
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return self.value


class SequenceClock:
    def __init__(self, values: list[float]) -> None:
        self.values = [float(value) for value in values]
        self.index = 0
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        value = self.values[min(self.index, len(self.values) - 1)]
        self.index += 1
        return value


def known_observation(
    timestamp_ms: float,
    *,
    confidence: float = 0.90,
    page: ScreenPage = ScreenPage.LOBBY,
    ui_state: GameUiState = GameUiState.LOBBY,
) -> ScreenObservation:
    return ScreenObservation(
        timestamp_ms=float(timestamp_ms),
        ui_state=ui_state,
        page=page,
        confidence=confidence,
        evidence={"reason": "fixture", "baseline_version": "fixture"},
    )


class FakeProvider:
    def __init__(self, result_factory) -> None:
        self.result_factory = result_factory
        self.calls: list[tuple[tuple[int, ...], float]] = []

    def observe(self, frame_bgr, timestamp_ms: float):
        self.calls.append((tuple(frame_bgr.shape), float(timestamp_ms)))
        if isinstance(self.result_factory, BaseException):
            raise self.result_factory
        if callable(self.result_factory):
            return self.result_factory(timestamp_ms)
        return self.result_factory


def fixture_config(**overrides) -> LiveVisionConfig:
    params = {"expected_width": WIDTH, "expected_height": HEIGHT}
    params.update(overrides)
    return LiveVisionConfig(**params)


def make_pipeline(
    clock,
    *,
    config: LiveVisionConfig | None = None,
    provider=None,
    include_frame_bgr: bool = False,
) -> LiveVisionStatePipeline:
    return LiveVisionStatePipeline(
        now_ms=clock,
        config=fixture_config() if config is None else config,
        classifier=provider,
        include_frame_bgr=include_frame_bgr,
    )


def run_one(
    aus: list[bytes],
    *,
    pts_ms: float = 1000.0,
    now_ms: float = 1100.0,
    config: LiveVisionConfig | None = None,
    provider=None,
    include_frame_bgr: bool = False,
    index: int = 0,
    is_key_frame: bool | None = None,
) -> tuple[LiveVisionFrameResult, object, FakeClock]:
    clock = FakeClock(now_ms)
    pipeline = make_pipeline(
        clock,
        config=config,
        provider=provider,
        include_frame_bgr=include_frame_bgr,
    )
    packet = TimestampedVideoPacket(
        pts_ms=pts_ms,
        data=aus[index],
        is_key_frame=is_key_frame,
    )
    return pipeline.process_packet(packet), provider, clock


# ---------------------------------------------------------------------------
# Packet / config / signature contract
# ---------------------------------------------------------------------------


def test_packet_requires_explicit_pts_and_rejects_invalid_fields() -> None:
    packet = TimestampedVideoPacket(pts_ms=0, data=b"\x00\x00\x00\x01\x65")
    assert packet.pts_ms == 0.0
    assert isinstance(packet.pts_ms, float)
    assert packet.is_key_frame is None

    from_bytearray = TimestampedVideoPacket(
        pts_ms=12.5,
        data=bytearray(b"\x00\x00\x01\x65"),
        is_key_frame=True,
    )
    assert isinstance(from_bytearray.data, bytes)
    assert from_bytearray.is_key_frame is True
    from_memoryview = TimestampedVideoPacket(
        pts_ms=12.5, data=memoryview(b"\x00\x00\x01\x65")
    )
    assert isinstance(from_memoryview.data, bytes)

    with pytest.raises(TypeError):
        TimestampedVideoPacket(data=b"\x00\x00\x01\x65")  # type: ignore[call-arg]
    for bad_pts in (None, float("nan"), float("inf"), -1.0, True, "100", object()):
        with pytest.raises(LivePacketError):
            TimestampedVideoPacket(pts_ms=bad_pts, data=b"\x00\x00\x01\x65")
    for bad_data in (b"", bytearray(), memoryview(b""), "not-bytes", None, 123):
        with pytest.raises(LivePacketError):
            TimestampedVideoPacket(pts_ms=1000.0, data=bad_data)
    for bad_key in ("yes", 1, 0):
        with pytest.raises(LivePacketError):
            TimestampedVideoPacket(
                pts_ms=1000.0,
                data=b"\x00\x00\x01\x65",
                is_key_frame=bad_key,
            )


def test_no_fps_parameter_and_now_ms_is_required() -> None:
    packet_sig = inspect.signature(TimestampedVideoPacket)
    assert "fps" not in packet_sig.parameters
    assert packet_sig.parameters["pts_ms"].default is inspect.Parameter.empty
    assert "pts_ms" in packet_sig.parameters
    config_sig = inspect.signature(LiveVisionConfig)
    assert "fps" not in config_sig.parameters
    pipeline_sig = inspect.signature(LiveVisionStatePipeline.__init__)
    assert "fps" not in pipeline_sig.parameters
    assert pipeline_sig.parameters["now_ms"].default is inspect.Parameter.empty
    assert pipeline_sig.parameters["now_ms"].kind is inspect.Parameter.KEYWORD_ONLY


def test_config_defaults_to_clean_e0_profile() -> None:
    config = LiveVisionConfig()
    assert config.expected_width == DEFAULT_EXPECTED_WIDTH == 1920
    assert config.expected_height == DEFAULT_EXPECTED_HEIGHT == 1080
    assert config.rotation_quarter_turns == 0
    assert config.max_frame_age_ms == DEFAULT_MAX_FRAME_AGE_MS == 500.0
    assert config.min_confidence == DEFAULT_MIN_CONFIDENCE == 0.60

    explicit = LiveVisionConfig(
        expected_width=640,
        expected_height=360,
        rotation_quarter_turns=0,
        max_frame_age_ms=120.0,
        min_confidence=0.7,
    )
    assert explicit.expected_width == 640
    assert explicit.max_frame_age_ms == 120.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expected_width": 96, "expected_height": 64},
        {"expected_width": 640, "expected_height": 400},
        {"expected_width": 360, "expected_height": 640},
        {"expected_width": 100, "expected_height": 100},
        {"expected_width": 0, "expected_height": 360},
        {"expected_width": True, "expected_height": 360},
        {"expected_width": 640.0, "expected_height": 360},
        {"rotation_quarter_turns": 4},
        {"rotation_quarter_turns": -1},
        {"rotation_quarter_turns": True},
        {"rotation_quarter_turns": 1.0},
        {"max_frame_age_ms": 0},
        {"max_frame_age_ms": -1},
        {"max_frame_age_ms": float("nan")},
        {"max_frame_age_ms": float("inf")},
        {"max_frame_age_ms": True},
        {"min_confidence": -0.1},
        {"min_confidence": 1.1},
        {"min_confidence": float("nan")},
        {"min_confidence": True},
        {"min_confidence": "0.6"},
    ],
)
def test_config_rejects_invalid_values(kwargs) -> None:
    with pytest.raises(LiveVisionConfigError):
        fixture_config(**kwargs)


def test_pipeline_constructor_validates_injected_components() -> None:
    with pytest.raises(TypeError, match="now_ms"):
        LiveVisionStatePipeline(now_ms=None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="config"):
        LiveVisionStatePipeline(now_ms=FakeClock(0), config={"width": 640})  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="classifier"):
        LiveVisionStatePipeline(now_ms=FakeClock(0), classifier=object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="include_frame_bgr"):
        LiveVisionStatePipeline(now_ms=FakeClock(0), include_frame_bgr=1)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Real synthetic H.264 decoding with explicit external PTS
# ---------------------------------------------------------------------------


def test_irregular_external_pts_map_one_to_one_without_fps(
    lobby_aus: list[bytes],
) -> None:
    pts_values = [1000.0, 1000.5, 1020.25, 1075.0, 1400.0, 1400.1, 2000.0, 2500.5]
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(0.0)
    pipeline = make_pipeline(clock, provider=provider)
    results: list[LiveVisionFrameResult] = []
    for index, (pts, data) in enumerate(zip(pts_values, lobby_aus)):
        clock.value = pts + 10.0
        result = pipeline.process_packet(
                TimestampedVideoPacket(
                    pts_ms=pts,
                    data=data,
                    is_key_frame=True if index in (0, 4) else None,
                )
        )
        results.append(result)
    assert len(results) == 8
    assert [result.pts_ms for result in results] == pts_values
    assert all(result.accepted for result in results)
    assert all(result.reason is LiveFrameReason.OK for result in results)
    assert [result.frame_age_ms for result in results] == [10.0] * 8
    assert [result.now_ms for result in results] == [pts + 10.0 for pts in pts_values]
    assert [(result.width, result.height) for result in results] == [
        (WIDTH, HEIGHT)
    ] * 8
    assert [observation.timestamp_ms for observation in (r.observation for r in results)] == pts_values
    assert [result.is_key_frame for result in results] == [
        True,
        None,
        None,
        None,
        True,
        None,
        None,
        None,
    ]
    assert [call[1] for call in provider.calls] == pts_values
    assert all(call[0] == (HEIGHT, WIDTH, 3) for call in provider.calls)
    assert pipeline.last_pts_ms == pts_values[-1]


def test_default_pipeline_rejects_non_profile_geometry(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    result, _provider, _clock = run_one(
        lobby_aus,
        config=LiveVisionConfig(),
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.GEOMETRY_MISMATCH
    assert (result.width, result.height) == (WIDTH, HEIGHT)
    assert result.observation.is_unknown
    assert result.observation.ui_state is GameUiState.UNKNOWN
    assert result.observation.page is ScreenPage.UNKNOWN
    assert result.observation.evidence["reason"] == "geometry_mismatch"
    assert result.observation.evidence["expected_width"] == 1920
    assert result.observation.evidence["expected_height"] == 1080
    assert provider.calls == []


def test_real_classifier_accepts_synthetic_lobby_frame(
    lobby_aus: list[bytes],
) -> None:
    result, _provider, clock = run_one(
        lobby_aus,
        pts_ms=1000.0,
        now_ms=1250.0,
        include_frame_bgr=False,
    )
    assert clock.calls == 1
    assert result.accepted is True
    assert result.reason is LiveFrameReason.OK
    assert result.pts_ms == 1000.0
    assert result.now_ms == 1250.0
    assert result.frame_age_ms == 250.0
    assert (result.width, result.height) == (WIDTH, HEIGHT)
    assert result.observation.page is ScreenPage.LOBBY
    assert result.observation.ui_state is GameUiState.LOBBY
    assert result.observation.confidence >= 0.60
    assert result.observation.timestamp_ms == 1000.0
    assert result.frame_bgr is None


def test_real_classifier_unknown_gray_frame_fails_closed(
    gray_aus: list[bytes],
) -> None:
    result, _provider, _clock = run_one(
        gray_aus,
        pts_ms=500.0,
        now_ms=510.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.UNKNOWN_STATE
    assert result.observation.is_unknown
    assert result.observation.ui_state is GameUiState.UNKNOWN
    assert result.observation.evidence["classifier_reason"] == "no_rule_matched"
    assert (result.width, result.height) == (WIDTH, HEIGHT)


def test_optional_frame_bgr_is_returned_only_when_requested(
    lobby_aus: list[bytes],
) -> None:
    default_result, _provider, _clock = run_one(lobby_aus)
    assert default_result.accepted
    assert default_result.frame_bgr is None

    provider = FakeProvider(lambda ts: known_observation(ts))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        include_frame_bgr=True,
    )
    assert result.accepted
    assert result.frame_bgr is not None
    assert isinstance(result.frame_bgr, np.ndarray)
    assert result.frame_bgr.shape == (HEIGHT, WIDTH, 3)
    assert result.frame_bgr.dtype == np.uint8
    assert result.frame_bgr.flags["C_CONTIGUOUS"]


def test_process_packets_batch_preserves_order(
    lobby_aus: list[bytes],
) -> None:
    pts_values = [1000.0, 1001.0, 1050.0, 1075.0]
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(10_000.0)
    config = fixture_config(max_frame_age_ms=100_000.0)
    pipeline = make_pipeline(clock, config=config, provider=provider)
    packets = [
        TimestampedVideoPacket(pts_ms=pts, data=data)
        for pts, data in zip(pts_values, lobby_aus[:4])
    ]
    results = pipeline.process_packets(packets)
    assert [result.pts_ms for result in results] == pts_values
    assert all(result.accepted for result in results)
    assert [result.frame_age_ms for result in results] == [
        10_000.0 - pts for pts in pts_values
    ]


# ---------------------------------------------------------------------------
# Frame-age / clock gates
# ---------------------------------------------------------------------------


def test_frame_age_boundary_accepted_at_threshold_and_stale_above(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    accepted, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        config=fixture_config(max_frame_age_ms=500.0),
        pts_ms=1000.0,
        now_ms=1500.0,
    )
    assert accepted.accepted is True
    assert accepted.frame_age_ms == 500.0
    assert accepted.reason is LiveFrameReason.OK

    stale_provider = FakeProvider(lambda ts: known_observation(ts))
    stale, _provider, _clock = run_one(
        lobby_aus,
        provider=stale_provider,
        config=fixture_config(max_frame_age_ms=500.0),
        pts_ms=1000.0,
        now_ms=1500.0001,
    )
    assert stale.accepted is False
    assert stale.reason is LiveFrameReason.FRAME_STALE
    assert stale.frame_age_ms == pytest.approx(500.0001)
    assert (stale.width, stale.height) == (WIDTH, HEIGHT)
    assert stale.observation.is_unknown
    assert stale.observation.evidence["reason"] == "frame_stale"
    assert stale_provider.calls == []


def test_custom_frame_age_threshold_boundary(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    accepted, _p, _c = run_one(
        lobby_aus,
        provider=provider,
        config=fixture_config(max_frame_age_ms=120.0),
        pts_ms=1000.0,
        now_ms=1120.0,
    )
    assert accepted.accepted is True
    stale_provider = FakeProvider(lambda ts: known_observation(ts))
    stale, _p, _c = run_one(
        lobby_aus,
        provider=stale_provider,
        config=fixture_config(max_frame_age_ms=120.0),
        pts_ms=1000.0,
        now_ms=1120.01,
    )
    assert stale.accepted is False
    assert stale.reason is LiveFrameReason.FRAME_STALE
    assert stale_provider.calls == []


def test_future_pts_is_rejected(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=999.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.FUTURE_PTS
    assert result.frame_age_ms == -1.0
    assert result.observation.is_unknown
    assert (result.width, result.height) == (WIDTH, HEIGHT)
    assert provider.calls == []


def test_clock_regression_fails_closed(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = SequenceClock([1000.0, 900.0, 1200.0])
    pipeline = make_pipeline(clock, provider=provider)
    first = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0]))
    assert first.accepted is True
    second = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1100.0, data=lobby_aus[1]))
    assert second.accepted is False
    assert second.reason is LiveFrameReason.CLOCK_REGRESSION
    assert (second.width, second.height) == (WIDTH, HEIGHT)
    assert second.observation.is_unknown
    third = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1200.0, data=lobby_aus[2]))
    assert third.accepted is True
    assert len(provider.calls) == 2


@pytest.mark.parametrize("bad_now", [None, float("nan"), float("inf"), -1.0, True, "100"])
def test_invalid_now_ms_raises_clock_error(lobby_aus: list[bytes], bad_now) -> None:
    pipeline = make_pipeline(lambda: bad_now, provider=FakeProvider(lambda ts: known_observation(ts)))
    with pytest.raises(LiveVisionClockError):
        pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0]))


# ---------------------------------------------------------------------------
# PTS regression / duplicate gates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_pts", "expected_reason"),
    [
        (1000.0, LiveFrameReason.PTS_DUPLICATE),
        (999.0, LiveFrameReason.PTS_REGRESSION),
    ],
)
def test_duplicate_or_regressed_pts_rejected_without_decoding(
    lobby_aus: list[bytes],
    bad_pts: float,
    expected_reason: LiveFrameReason,
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(0.0)
    pipeline = make_pipeline(clock, provider=provider)

    clock.value = 1000.0
    first = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0]))
    assert first.accepted is True

    clock.value = 1100.0
    bad = pipeline.process_packet(TimestampedVideoPacket(pts_ms=bad_pts, data=lobby_aus[1]))
    assert bad.accepted is False
    assert bad.reason is expected_reason
    assert bad.width is None
    assert bad.height is None
    assert bad.observation.is_unknown
    assert bad.observation.evidence["last_pts_ms"] == 1000.0
    assert len(provider.calls) == 1
    assert pipeline.last_pts_ms == 1000.0

    # The rejected packet was never decoded, so this AU continues the stream.
    clock.value = 1101.0
    third = pipeline.process_packet(
        TimestampedVideoPacket(pts_ms=1100.0, data=lobby_aus[1])
    )
    assert third.accepted is True
    assert third.pts_ms == 1100.0
    assert len(provider.calls) == 2
    assert pipeline.last_pts_ms == 1100.0


# ---------------------------------------------------------------------------
# Decode errors / packet structure
# ---------------------------------------------------------------------------


def test_corrupt_packet_marks_decoder_failed_until_explicit_reset(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(1000.0)
    pipeline = make_pipeline(clock, provider=provider)

    assert pipeline.decoder_failed is False
    first = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0]))
    assert first.accepted is True

    corrupt = bytearray(lobby_aus[1])
    corrupt[len(corrupt) // 2] ^= 0xFF
    clock.value = 1100.0
    bad = pipeline.process_packet(
        TimestampedVideoPacket(pts_ms=1100.0, data=bytes(corrupt))
    )
    assert bad.accepted is False
    assert bad.reason is LiveFrameReason.DECODE_ERROR
    assert bad.width is None
    assert bad.height is None
    assert bad.observation.is_unknown
    assert "error_type" in bad.observation.evidence
    assert pipeline.decoder_failed is True

    clock.value = 1200.0
    after = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1200.0, data=lobby_aus[2]))
    assert after.accepted is False
    assert after.reason is LiveFrameReason.DECODER_FAILED
    assert after.width is None
    assert len(provider.calls) == 1

    pipeline.reset()
    assert pipeline.decoder_failed is False
    assert pipeline.last_pts_ms is None
    clock.value = 5000.0
    recovered = pipeline.process_packet(
        TimestampedVideoPacket(pts_ms=5000.0, data=lobby_aus[0])
    )
    assert recovered.accepted is True
    assert recovered.pts_ms == 5000.0
    assert len(provider.calls) == 2


def test_corrupt_first_packet_fails_closed(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1000.0,
        index=1,  # non-keyframe P slice without parameter sets
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.DECODE_ERROR
    assert result.observation.is_unknown
    assert provider.calls == []


def test_multi_access_unit_packet_fails_closed(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    combined = lobby_aus[0] + lobby_aus[1]
    clock = FakeClock(1000.0)
    pipeline = make_pipeline(clock, provider=provider)
    result = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=combined))
    assert result.accepted is False
    assert result.reason in {
        LiveFrameReason.DECODE_ERROR,
        LiveFrameReason.UNEXPECTED_FRAME_COUNT,
    }
    assert result.observation.is_unknown
    assert provider.calls == []
    assert pipeline.decoder_failed is True


def test_packet_without_frame_data_fails_closed(lobby_aus: list[bytes]) -> None:
    nals = _split_nals(lobby_aus[0])
    sps_pps = b"".join(raw for nal_type, raw in nals if nal_type in (7, 8))
    assert sps_pps
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(1000.0)
    pipeline = make_pipeline(clock, provider=provider)
    result = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=sps_pps))
    assert result.accepted is False
    assert result.reason in {
        LiveFrameReason.DECODE_ERROR,
        LiveFrameReason.NO_FRAME_DECODED,
    }
    assert result.observation.is_unknown
    assert provider.calls == []
    assert pipeline.last_pts_ms is None


# ---------------------------------------------------------------------------
# Rotation gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("turns", [1, 2, 3])
def test_nonzero_rotation_config_rejects_every_frame(
    lobby_aus: list[bytes], turns: int
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    result, _provider, _clock = run_one(
        lobby_aus,
        config=fixture_config(rotation_quarter_turns=turns),
        provider=provider,
        pts_ms=1000.0,
        now_ms=1000.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.ROTATION_MISMATCH
    assert result.width is None
    assert result.height is None
    assert result.observation.is_unknown
    assert result.observation.evidence["rotation_quarter_turns"] == turns
    assert result.observation.evidence["required_rotation_quarter_turns"] == 0
    assert provider.calls == []


# ---------------------------------------------------------------------------
# Provider gates (confidence / unknown / invalid observation / exception)
# ---------------------------------------------------------------------------


def test_low_confidence_known_page_rejected(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts, confidence=0.2))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.LOW_CONFIDENCE
    assert result.observation.is_unknown
    assert result.observation.ui_state is GameUiState.UNKNOWN
    assert result.observation.confidence == pytest.approx(0.2)
    assert result.observation.evidence["observed_page"] == "lobby"
    assert result.observation.evidence["min_confidence"] == 0.60


def test_unknown_state_with_high_confidence_rejected(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(
        lambda ts: ScreenObservation(
            timestamp_ms=ts,
            ui_state=GameUiState.UNKNOWN,
            page=ScreenPage.UNKNOWN,
            confidence=0.99,
            evidence={"reason": "no_rule_matched"},
        )
    )
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.UNKNOWN_STATE
    assert result.observation.is_unknown
    assert result.observation.evidence["classifier_reason"] == "no_rule_matched"


def test_confidence_minimum_boundary(lobby_aus: list[bytes]) -> None:
    at_min = FakeProvider(lambda ts: known_observation(ts, confidence=0.60))
    accepted, _p, _c = run_one(
        lobby_aus,
        provider=at_min,
        config=fixture_config(min_confidence=0.60),
    )
    assert accepted.accepted is True
    assert accepted.observation.confidence == pytest.approx(0.60)

    below = FakeProvider(lambda ts: known_observation(ts, confidence=0.5999))
    rejected, _p, _c = run_one(
        lobby_aus,
        provider=below,
        config=fixture_config(min_confidence=0.60),
    )
    assert rejected.accepted is False
    assert rejected.reason is LiveFrameReason.LOW_CONFIDENCE


def test_custom_min_confidence_is_enforced(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts, confidence=0.75))
    rejected, _p, _c = run_one(
        lobby_aus,
        provider=provider,
        config=fixture_config(min_confidence=0.80),
    )
    assert rejected.accepted is False
    assert rejected.reason is LiveFrameReason.LOW_CONFIDENCE
    accepted, _p, _c = run_one(
        lobby_aus,
        provider=FakeProvider(lambda ts: known_observation(ts, confidence=0.75)),
        config=fixture_config(min_confidence=0.70),
    )
    assert accepted.accepted is True


def test_observation_timestamp_mismatch_rejected(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts + 1.0))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.OBSERVATION_TIMESTAMP_MISMATCH
    assert result.observation.is_unknown
    assert result.observation.evidence["observation_timestamp_ms"] == 1001.0


def test_invalid_observation_type_rejected(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda _ts: {"page": "lobby"})
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.INVALID_OBSERVATION
    assert result.observation.is_unknown


def test_provider_exception_rejected_as_classification_error(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(RuntimeError("fixture provider failure"))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.CLASSIFICATION_ERROR
    assert result.observation.is_unknown
    assert result.observation.evidence["error_type"] == "RuntimeError"
    assert result.observation.evidence["detail"] == "fixture provider failure"
    assert (result.width, result.height) == (WIDTH, HEIGHT)


def test_provider_observation_evidence_kept_for_accepted_frame(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts, confidence=0.91))
    result, _provider, _clock = run_one(
        lobby_aus,
        provider=provider,
        pts_ms=1000.0,
        now_ms=1100.0,
    )
    assert result.accepted is True
    assert result.reason is LiveFrameReason.OK
    assert result.observation.confidence == pytest.approx(0.91)
    assert result.observation.evidence["reason"] == "fixture"


# ---------------------------------------------------------------------------
# Closing / reset / resource handling
# ---------------------------------------------------------------------------


def test_context_manager_closes_and_closed_pipeline_refuses_packets(
    lobby_aus: list[bytes],
) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(1000.0)
    packet = TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0])
    with make_pipeline(clock, provider=provider) as pipeline:
        assert pipeline.closed is False
        result = pipeline.process_packet(packet)
        assert result.accepted is True
        assert pipeline.closed is False
    assert pipeline.closed is True
    pipeline.close()
    assert pipeline.closed is True
    with pytest.raises(LiveVisionClosedError):
        pipeline.process_packet(packet)
    with pytest.raises(LiveVisionClosedError):
        pipeline.reset()


def test_reset_clears_pts_state_for_explicit_resync(lobby_aus: list[bytes]) -> None:
    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(1000.0)
    pipeline = make_pipeline(
        clock,
        config=fixture_config(max_frame_age_ms=2000.0),
        provider=provider,
    )
    first = pipeline.process_packet(TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0]))
    assert first.accepted is True
    assert pipeline.last_pts_ms == 1000.0

    pipeline.reset()
    assert pipeline.last_pts_ms is None
    assert pipeline.decoder_failed is False
    clock.value = 1500.0
    second = pipeline.process_packet(TimestampedVideoPacket(pts_ms=500.0, data=lobby_aus[0]))
    assert second.accepted is True
    assert second.pts_ms == 500.0
    assert pipeline.last_pts_ms == 500.0


def test_unknown_packet_object_rejected(lobby_aus: list[bytes]) -> None:
    pipeline = make_pipeline(FakeClock(1000.0))
    with pytest.raises(TypeError, match="TimestampedVideoPacket"):
        pipeline.process_packet(b"raw-bytes")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="TimestampedVideoPacket"):
        pipeline.process_packets([b"raw-bytes"])  # type: ignore[list-item]


# ---------------------------------------------------------------------------
# No device / network / process access
# ---------------------------------------------------------------------------


def test_pipeline_does_not_touch_device_network_subprocess_or_sleep(
    lobby_aus: list[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    from qiuqiu.device.adb import AdbClient
    from qiuqiu.device.scrcpy import ScrcpySession

    def forbidden(*_args, **_kwargs):
        raise AssertionError("real device / network / process / sleep access is forbidden")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(time, "sleep", forbidden)
    monkeypatch.setattr(AdbClient, "__init__", forbidden)
    monkeypatch.setattr(ScrcpySession, "__init__", forbidden)

    provider = FakeProvider(lambda ts: known_observation(ts))
    clock = FakeClock(1000.0)
    with make_pipeline(clock, provider=provider) as pipeline:
        result = pipeline.process_packet(
            TimestampedVideoPacket(pts_ms=1000.0, data=lobby_aus[0])
        )
    assert result.accepted is True
    assert isinstance(result, LiveVisionFrameResult)
    assert result.observation.page is ScreenPage.LOBBY
    assert PIPELINE_VERSION


def test_real_ignored_stream_first_frame_rejected_by_default_geometry() -> None:
    if not REAL_STREAM.is_file():
        pytest.skip(f"ignored real stream absent at {REAL_STREAM}")
    units = _split_annexb_access_units(REAL_STREAM.read_bytes())
    assert units
    provider = FakeProvider(lambda ts: known_observation(ts))
    result, _provider, _clock = run_one(
        units,
        config=LiveVisionConfig(),
        provider=provider,
        pts_ms=0.0,
        now_ms=0.0,
    )
    assert result.accepted is False
    assert result.reason is LiveFrameReason.GEOMETRY_MISMATCH
    assert (result.width, result.height) == (1224, 2712)
    assert result.observation.is_unknown
    assert provider.calls == []


def test_real_classifier_is_still_the_m3c_provider() -> None:
    classifier = ConservativeScreenStateClassifier()
    assert isinstance(classifier, ScreenStateProvider)
    assert classifier.min_confidence == 0.60
