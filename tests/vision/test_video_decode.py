import shutil
import subprocess
import time
from pathlib import Path

import pytest

av = pytest.importorskip("av")
np = pytest.importorskip("numpy")

from qiuqiu.vision.video_decode import (
    CorruptVideoError,
    DecoderClosedError,
    DecoderConsumedError,
    EmptyVideoInputError,
    H264FrameDecoder,
    TimestampCountError,
    TimestampOrderError,
    TimestampSource,
    TimestampUnavailableError,
    TimestampValueError,
    TruncatedVideoError,
    VideoDecodeError,
    decode_h264_bytes,
    decode_h264_file,
    iter_h264_file,
)

REAL_STREAM = Path(
    r"D:\QiuQiuCopilot-wt-device\artifacts\probe\video_animated.h264"
)
SYNTHETIC_FRAMES = 12


def _generate_video(ffmpeg: str, output: Path, format_args: list[str]) -> bool:
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=96x64:rate=12:duration=1",
        "-frames:v",
        str(SYNTHETIC_FRAMES),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        *format_args,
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
        pytest.skip("ffmpeg not available; synthetic H.264 fixture skipped")
    return ffmpeg


@pytest.fixture(scope="module")
def synthetic_h264(ffmpeg_binary: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("vision_h264") / "synthetic.h264"
    ok = _generate_video(
        ffmpeg_binary,
        output,
        [
            "-x264-params",
            "keyint=12:min-keyint=12:scenecut=0",
            "-f",
            "h264",
        ],
    )
    if not ok:
        pytest.skip("ffmpeg could not generate the synthetic H.264 fixture")
    return output


@pytest.fixture(scope="module")
def synthetic_mp4(ffmpeg_binary: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("vision_mp4") / "synthetic.mp4"
    if not _generate_video(ffmpeg_binary, output, ["-f", "mp4"]):
        pytest.skip("ffmpeg could not generate the synthetic MP4 fixture")
    return output


def test_decode_bytes_with_fps_timestamps_and_bgr_layout(synthetic_h264: Path) -> None:
    data = synthetic_h264.read_bytes()
    frames = decode_h264_bytes(data, fps=20.0)
    assert len(frames) == SYNTHETIC_FRAMES
    for index, frame in enumerate(frames):
        assert frame.index == index
        assert frame.timestamp_ms == pytest.approx(index * 50.0)
        assert frame.timestamp_source is TimestampSource.FPS
        assert frame.bgr.shape == (64, 96, 3)
        assert frame.width == 96
        assert frame.height == 64
        assert frame.bgr.dtype == np.uint8
        assert frame.bgr.flags["C_CONTIGUOUS"]

    capped = decode_h264_bytes(data, fps=10.0, timestamp_offset_ms=1000.0, max_frames=3)
    assert len(capped) == 3
    assert [frame.timestamp_ms for frame in capped] == [1000.0, 1100.0, 1200.0]


def test_decode_file_with_external_timestamps(synthetic_h264: Path) -> None:
    timestamps = [index * 25.0 + 3.0 for index in range(SYNTHETIC_FRAMES)]
    frames = decode_h264_file(synthetic_h264, timestamps_ms=timestamps)
    assert len(frames) == SYNTHETIC_FRAMES
    assert [frame.timestamp_ms for frame in frames] == timestamps
    assert all(frame.timestamp_source is TimestampSource.EXTERNAL for frame in frames)

    streamed = list(iter_h264_file(synthetic_h264, fps=12.0))
    assert len(streamed) == SYNTHETIC_FRAMES
    assert streamed[-1].timestamp_ms == pytest.approx(11 * 1000.0 / 12.0)


def test_decode_container_stream_uses_pts(synthetic_mp4: Path) -> None:
    frames = decode_h264_file(synthetic_mp4, input_format=None)
    assert len(frames) == SYNTHETIC_FRAMES
    assert all(frame.timestamp_source is TimestampSource.PTS for frame in frames)
    assert frames[0].timestamp_ms == pytest.approx(0.0)
    assert frames[-1].timestamp_ms > 900.0
    assert [frame.timestamp_ms for frame in frames] == sorted(
        frame.timestamp_ms for frame in frames
    )

    from_bytes = decode_h264_bytes(synthetic_mp4.read_bytes(), input_format=None)
    assert len(from_bytes) == SYNTHETIC_FRAMES
    assert from_bytes[1].timestamp_source is TimestampSource.PTS


def test_raw_annexb_without_timestamps_fails_closed(synthetic_h264: Path) -> None:
    with pytest.raises(TimestampUnavailableError, match="timestamps_ms|fps"):
        decode_h264_bytes(synthetic_h264.read_bytes())


def test_timestamp_validation_errors(synthetic_h264: Path) -> None:
    data = synthetic_h264.read_bytes()

    with pytest.raises(TimestampCountError, match="fewer external timestamps"):
        decode_h264_bytes(data, timestamps_ms=[0.0, 40.0])
    with pytest.raises(TimestampCountError, match="does not match decoded frame count"):
        decode_h264_bytes(
            data,
            timestamps_ms=[index * 10.0 for index in range(SYNTHETIC_FRAMES + 1)],
        )
    with pytest.raises(TimestampOrderError):
        decode_h264_bytes(
            data,
            timestamps_ms=[0.0, 100.0, 50.0] + [200.0 + i for i in range(9)],
        )
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, timestamps_ms=[float("nan")] * SYNTHETIC_FRAMES)
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, timestamps_ms=[0.0] * (SYNTHETIC_FRAMES - 1) + [float("inf")])
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, timestamps_ms=[True] * SYNTHETIC_FRAMES)
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, fps=0.0)
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, fps=-12.0)
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, fps=float("nan"))
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, fps=12.0, timestamp_offset_ms=-1.0)
    with pytest.raises(TimestampValueError):
        decode_h264_bytes(data, timestamps_ms=[0.0], timestamp_offset_ms=-1.0)
    with pytest.raises(ValueError, match="max_frames"):
        decode_h264_bytes(data, fps=12.0, max_frames=0)


def test_empty_and_corrupt_inputs_raise_explicit_errors(synthetic_h264: Path, tmp_path: Path) -> None:
    with pytest.raises(EmptyVideoInputError):
        decode_h264_bytes(b"", fps=12.0)
    empty_file = tmp_path / "empty.h264"
    empty_file.write_bytes(b"")
    with pytest.raises(EmptyVideoInputError):
        decode_h264_file(empty_file, fps=12.0)

    with pytest.raises(CorruptVideoError, match="start code|invalid|corrupt"):
        decode_h264_bytes(b"this is not h264 data at all" * 20, fps=12.0)
    with pytest.raises(CorruptVideoError, match="start code"):
        decode_h264_bytes(b"\x00\x00\x00\x00not-a-start-code", fps=12.0)
    with pytest.raises(CorruptVideoError):
        decode_h264_bytes(b"\x00\x00\x01\xff" * 16, fps=12.0)
    with pytest.raises(FileNotFoundError):
        decode_h264_file(tmp_path / "missing.h264", fps=12.0)


def test_truncated_stream_raises_explicit_error(synthetic_h264: Path) -> None:
    data = synthetic_h264.read_bytes()
    truncated = data[: len(data) // 2]
    with pytest.raises(TruncatedVideoError, match="truncated|corrupt"):
        decode_h264_bytes(truncated, fps=12.0)

    truncated_tail = data[:-20]
    with pytest.raises((TruncatedVideoError, CorruptVideoError)):
        decode_h264_bytes(truncated_tail, fps=12.0)


def test_resource_release_and_single_pass_contract(synthetic_h264: Path) -> None:
    data = synthetic_h264.read_bytes()

    decoder = H264FrameDecoder(data, fps=12.0)
    assert decoder.closed is False
    iterator = iter(decoder)
    first = next(iterator)
    assert first.index == 0
    assert decoder.closed is False
    with pytest.raises(DecoderConsumedError):
        iter(decoder)
    iterator.close()
    assert decoder.closed is True
    decoder.close()
    assert decoder.closed is True
    with pytest.raises(DecoderClosedError):
        iter(decoder)

    with H264FrameDecoder(data, fps=12.0) as context_decoder:
        context_iterator = iter(context_decoder)
        assert next(context_iterator).index == 0
        assert context_decoder.closed is False
    assert context_decoder.closed is True
    context_iterator.close()
    assert context_iterator.gi_frame is None

    exhausted = H264FrameDecoder(data, fps=12.0)
    frames = exhausted.decode_all()
    assert len(frames) == SYNTHETIC_FRAMES
    assert exhausted.closed is True


def test_decoded_video_failures_are_video_decode_errors(synthetic_h264: Path) -> None:
    # Truncation is still a VideoDecodeError with an explicit human-readable message.
    data = synthetic_h264.read_bytes()
    with pytest.raises(VideoDecodeError) as exc_info:
        decode_h264_bytes(data[: len(data) * 2 // 3], fps=12.0)
    assert "truncated" in str(exc_info.value) or "corrupt" in str(exc_info.value)


def test_real_scrcpy_stream_if_present() -> None:
    if not REAL_STREAM.is_file():
        pytest.skip(
            "ignored real stream absent at "
            f"{REAL_STREAM}; synthetic H.264 tests still cover decoding"
        )

    started = time.perf_counter()
    count = 0
    first_shape = None
    first_source = None
    last_timestamp = None
    for frame in iter_h264_file(REAL_STREAM, fps=30.0):
        if first_shape is None:
            first_shape = frame.bgr.shape
            first_source = frame.timestamp_source
        last_timestamp = frame.timestamp_ms
        count += 1
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert count == 296
    assert first_shape == (2712, 1224, 3)
    assert first_source is TimestampSource.FPS
    assert last_timestamp == pytest.approx(295 * 1000.0 / 30.0)
    assert elapsed_ms < 30000.0
    print(
        f"real scrcpy stream: {count} frames in {elapsed_ms:.1f} ms "
        f"({count / (elapsed_ms / 1000.0):.1f} fps decode+BGR)"
    )
