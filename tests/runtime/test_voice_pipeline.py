from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from qiuqiu.runtime.voice_loop import (
    AnnouncementStatus,
    VoiceAction,
    VoiceRuntime,
)
from qiuqiu.runtime.voice_pipeline import (
    AudioChunk,
    PipelineStopResult,
    RawSegment,
    SoundDeviceAudioSource,
    StreamingEnergyVAD,
    StreamingSileroVAD,
    VoicePipeline,
    VoicePipelineError,
)
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.audio_io import load_audio, write_wav
from qiuqiu.speech.tts_engine import CachedPhraseBank, NullPlayer, TTSResult
from qiuqiu.speech.vad import (
    DEFAULT_VAD_MODEL_PATH,
    EnergyVAD,
    EnergyVADConfig,
    SileroVAD,
    VADConfig,
)

ROOT = Path(__file__).resolve().parents[2]
SAPI_CLIP = ROOT / "artifacts" / "voice_bench" / "sapi" / "feed_all_to_player__00.wav"
SR = 16000
PHRASES = ["请确认口令", "当前只识别不执行", "干得漂亮", "配合得好", "好球"]


def _tone(freq: float, seconds: float, sr: int = SR, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float64) / float(sr)
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def _zeros(seconds: float, sr: int = SR) -> np.ndarray:
    return np.zeros(int(sr * seconds), dtype=np.float32)


class ToneSynth:
    def __call__(self, text: str, out_path: Path) -> TTSResult:
        t = np.arange(1600, dtype=np.float32) / 16000.0
        write_wav(out_path, 0.2 * np.sin(2 * np.pi * 440.0 * t), 16000)
        return TTSResult(
            path=str(out_path),
            text=text,
            engine="fake",
            voice="fake",
            sample_rate=16000,
            duration_s=0.1,
            size_bytes=Path(out_path).stat().st_size,
            latency_ms=1.0,
        )


class FakeSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1


class FakeASR:
    def __init__(self, texts: list[str] | None = None) -> None:
        self.texts = list(texts or [])
        self.calls = 0
        self.sample_calls: list[tuple[int, int]] = []
        self.received: list[np.ndarray] = []

    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        text = self.texts[self.calls] if self.calls < len(self.texts) else ""
        self.calls += 1
        self.sample_calls.append((len(arr), sample_rate))
        self.received.append(arr.copy())
        return ASRResult(
            text=text,
            raw_text=text,
            latency_ms=1.0,
            wall_ms=1.5,
            audio_duration_s=len(arr) / float(SR),
            rtf=0.002,
        )


class FailingASR:
    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        raise RuntimeError("asr boom")


class FlakyRuntime:
    def __init__(self, inner: VoiceRuntime, fail_text: str) -> None:
        self.inner = inner
        self.fail_text = fail_text
        self.texts: list[str] = []

    def handle_transcript(self, text: str, now_ms: int):
        self.texts.append(text)
        if text == self.fail_text:
            raise RuntimeError("runtime boom")
        return self.inner.handle_transcript(text, now_ms)


class ScriptedVAD:
    """Emits pre-built RawSegments for pipeline stop/empty tests."""

    def __init__(self, batches: list[list[RawSegment]]) -> None:
        self.batches = batches
        self.reset_calls = 0
        self.pending_samples = 0

    def push(self, samples: np.ndarray) -> list[RawSegment]:
        return self.batches.pop(0) if self.batches else []

    def flush(self) -> list[RawSegment]:
        return []

    def reset(self) -> None:
        self.reset_calls += 1
        self.batches.clear()
        self.pending_samples = 0


class FakeChunkSource:
    def __init__(self, chunks: list[AudioChunk]) -> None:
        self._chunks = list(chunks)
        self.read_calls = 0
        self.close_calls = 0

    def read(self) -> AudioChunk | None:
        self.read_calls += 1
        return self._chunks.pop(0) if self._chunks else None

    def close(self) -> None:
        self.close_calls += 1
        self._chunks.clear()


class StopDuringASR:
    def __init__(self, text: str, stop_now_ms: int) -> None:
        self.text = text
        self.stop_now_ms = stop_now_ms
        self.pipeline: VoicePipeline | None = None
        self.stop_result: PipelineStopResult | None = None

    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        if self.pipeline is not None:
            self.stop_result = self.pipeline.stop(self.stop_now_ms)
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.0,
            audio_duration_s=0.1,
            rtf=0.01,
        )


def _make_runtime(
    tmp_path: Path,
    *,
    cooldown_ms: int = 0,
    min_interval_ms: int = 0,
):
    player = NullPlayer()
    bank = CachedPhraseBank(tmp_path / "bank", player=player)
    assert bank.prepare(PHRASES, ToneSynth()).misses == len(PHRASES)
    sink = FakeSink()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        cooldown_ms=cooldown_ms,
        min_interval_ms=min_interval_ms,
    )
    return runtime, sink, player, bank


def _energy_cfg() -> EnergyVADConfig:
    return EnergyVADConfig(
        frame_ms=20.0,
        threshold_dbfs=-35.0,
        min_speech_ms=100.0,
        min_silence_ms=200.0,
    )


def _feed_chunks(
    pipeline: VoicePipeline,
    signal: np.ndarray,
    *,
    chunk_samples: int = 320,
    sample_rate: int = SR,
    start_ms: int = 0,
) -> list:
    results = []
    fed = 0
    for offset in range(0, len(signal), chunk_samples):
        chunk = signal[offset : offset + chunk_samples]
        fed += len(chunk)
        now_ms = start_ms + round(fed / float(sample_rate) * 1000.0)
        results.extend(pipeline.feed(chunk, sample_rate, now_ms))
        if pipeline.is_failed or pipeline.is_stopped:
            break
    return results


def _stream_vad_segments(vad, signal: np.ndarray, chunks: list[int]) -> list:
    segments = []
    offset = 0
    index = 0
    while offset < len(signal):
        size = chunks[index % len(chunks)]
        segments.extend(vad.push(signal[offset : offset + size]))
        offset += size
        index += 1
    segments.extend(vad.flush())
    return segments


def test_streaming_energy_vad_matches_offline_energy_vad() -> None:
    cfg = _energy_cfg()
    offline = EnergyVAD(cfg)
    signals = [
        np.concatenate(
            [
                _zeros(0.15),
                _tone(440.0, 0.3),
                _zeros(0.4),
                _tone(660.0, 0.2),
                _zeros(0.4),
            ]
        ),
        np.concatenate(
            [_zeros(0.2), _tone(440.0, 0.25), _zeros(0.1), _tone(440.0, 0.25), _zeros(0.3)]
        ),
        np.concatenate([_zeros(0.2), _tone(440.0, 0.06), _zeros(0.4)]),
    ]
    chunks = [73, 211, 512, 97, 401]
    for signal in signals:
        expected = offline.process(signal, SR).segments
        streaming = StreamingEnergyVAD(cfg)
        actual = _stream_vad_segments(streaming, signal, chunks)
        assert len(actual) == len(expected)
        for got, want in zip(actual, expected, strict=True):
            assert got.start_sample == want.start_sample
            assert got.end_sample == want.end_sample
            assert got.ready_at_sample == round(want.ready_at_ms * SR / 1000.0)
            assert np.array_equal(got.samples, want.samples)


class FakeSileroSegment:
    def __init__(self, start: int, samples: np.ndarray) -> None:
        self.start = start
        self.samples = samples


class FakeSileroDetector:
    def __init__(self, *, window_size: int = 512) -> None:
        self.window_size = window_size
        self.reset_calls = 0
        self.flushed = False
        self.chunks: list[np.ndarray] = []
        self.queue: list[FakeSileroSegment] = []
        self._fed = 0
        self._emitted = False
        self.total_chunks = 0
        self.flush_calls = 0

    def reset(self) -> None:
        self.reset_calls += 1
        self.chunks = []
        self.queue = []
        self._fed = 0
        self._emitted = False
        self.flushed = False

    def accept_waveform(self, chunk) -> None:
        arr = np.asarray(chunk, dtype=np.float32)
        assert len(arr) == self.window_size
        self.chunks.append(arr.copy())
        self.total_chunks += 1
        self._fed += len(arr)
        if not self._emitted and self._fed >= 3 * self.window_size:
            self._emitted = True
            self.queue.append(FakeSileroSegment(512, np.ones(512, dtype=np.float32)))

    def flush(self) -> None:
        self.flushed = True
        self.flush_calls += 1
        self.queue.append(FakeSileroSegment(1500, np.ones(100, dtype=np.float32)))

    def empty(self) -> bool:
        return not self.queue

    @property
    def front(self):
        return self.queue[0]

    def pop(self) -> None:
        self.queue.pop(0)


def test_streaming_silero_mock_matches_offline_and_resets_after_flush() -> None:
    cfg = VADConfig(window_size=512)
    offline_detector = FakeSileroDetector()
    offline_vad = SileroVAD(
        cfg, detector_factory=lambda c: offline_detector, model_report={"size": 1}
    )
    x = np.arange(1500, dtype=np.float32) / 1500.0
    expected = offline_vad.process(x, 16000)
    assert len(expected.segments) == 2

    streaming_detector = FakeSileroDetector()
    streaming = StreamingSileroVAD(
        cfg, detector_factory=lambda c: streaming_detector, model_report={"size": 1}
    )
    actual = _stream_vad_segments(streaming, x, [333, 400, 767])
    assert len(actual) == len(expected.segments)
    for got, want in zip(actual, expected.segments, strict=True):
        assert got.start_sample == want.start_sample
        assert got.end_sample == want.end_sample
        assert got.ready_at_sample == round(want.ready_at_ms * SR / 1000.0)
        assert np.allclose(got.samples, want.samples)
    assert streaming_detector.total_chunks == 3
    assert streaming_detector.flush_calls == 1
    assert streaming_detector.reset_calls == 1
    assert streaming.pending_samples == 0

    # After flush the stream resets; a new push starts from sample zero.
    second = streaming.push(np.ones(512, dtype=np.float32))
    assert second == []
    assert streaming.pending_samples == 0


def test_pipeline_routes_streaming_segments_to_fake_asr_and_runtime(
    tmp_path: Path,
) -> None:
    signal = np.concatenate(
        [
            _zeros(0.2),
            _tone(440.0, 0.3),
            _zeros(0.5),
            _tone(660.0, 0.3),
            _zeros(0.5),
            _tone(520.0, 0.3),
            _zeros(0.4),
        ]
    )
    asr = FakeASR(["停", "全喂我", "今天天气不错"])
    runtime, sink, player, bank = _make_runtime(tmp_path)
    pipeline = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()), asr=asr, runtime=runtime
    )
    results = _feed_chunks(pipeline, signal, chunk_samples=160)
    results.extend(pipeline.flush())
    assert len(results) == 3
    assert asr.calls == 3

    for result in results:
        assert result.error is None
        assert result.asr_text in {"停", "全喂我", "今天天气不错"}
        assert result.voice_result is not None
        assert result.asr_ms >= 0.0
        assert result.decision_ms >= 0.0
        assert result.vad_lag_ms >= 0.0
        assert result.e2e_latency_ms == pytest.approx(
            result.vad_lag_ms + result.asr_ms + result.decision_ms
        )
        assert result.e2e_latency_ms >= 0.0
    assert [len(samples) for samples in asr.received] == [
        r.end_sample - r.start_sample for r in results
    ]
    assert all(sr == 16000 for _, sr in asr.sample_calls)

    stop_result, clarification, ignored = [r.voice_result for r in results]
    assert stop_result is not None and stop_result.action is VoiceAction.STOP
    assert stop_result.queue_cleared == 0
    assert clarification is not None
    assert clarification.action is VoiceAction.CLARIFICATION
    assert clarification.decision.intent_id == "feed_all_to_player"
    assert clarification.decision.executable is False
    assert clarification.announcement is not None
    assert clarification.announcement.status is AnnouncementStatus.PLAYED
    assert ignored is not None and ignored.action is VoiceAction.IGNORED
    assert ignored.decision.executable is False
    assert ignored.announcement is None

    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert sink.dispatched == []
    assert player.played == [bank.get("请确认口令")]
    assert pipeline.segment_count == 3


def test_pipeline_stop_preempts_clears_buffers_sink_tts_and_source(
    tmp_path: Path,
) -> None:
    source = FakeChunkSource([])
    runtime, sink, player, _ = _make_runtime(tmp_path)
    assert runtime.enqueue_announcement("请确认口令", 0).queued
    assert runtime.enqueue_announcement("干得漂亮", 0).queued
    pipeline = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()),
        asr=FakeASR(["停"]),
        runtime=runtime,
        audio_source=source,
    )
    # Speech with only a short silence gap stays pending inside the VAD.
    pending_signal = np.concatenate([_zeros(0.1), _tone(440.0, 0.3), _zeros(0.05)])
    assert pipeline.feed(pending_signal, SR, 450) == ()
    assert pipeline.pending_audio_samples > 0
    assert runtime.pending_count == 2

    stopped = pipeline.stop(now_ms=500)
    assert pipeline.is_stopped is True
    assert stopped.runtime_result is not None
    assert stopped.runtime_result.action is VoiceAction.STOP
    assert stopped.runtime_result.sink_stopped is True
    assert stopped.runtime_result.tts_stopped is True
    assert stopped.cleared_segments == 0
    assert stopped.cleared_audio_samples > 0
    assert stopped.source_closed is True
    assert stopped.errors == ()
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert player.played == []
    assert runtime.pending_count == 0
    assert pipeline.pending_audio_samples == 0
    assert source.close_calls == 1

    again = pipeline.stop(now_ms=600)
    assert again.cleared_segments == 0
    assert again.cleared_audio_samples == 0
    assert again.source_closed is False
    assert source.close_calls == 1
    assert sink.stop_calls == 2
    assert player.stop_calls == 2

    with pytest.raises(VoicePipelineError, match="stopped"):
        pipeline.feed(np.ones(160, dtype=np.float32), SR, 700)
    with pytest.raises(VoicePipelineError, match="stopped"):
        pipeline.flush()


def test_stop_during_asr_discards_segment_and_queued_segments(tmp_path: Path) -> None:
    seg1 = RawSegment(0, 400, 400, np.ones(400, dtype=np.float32))
    seg2 = RawSegment(400, 800, 800, np.ones(400, dtype=np.float32))
    vad = ScriptedVAD([[seg1, seg2]])
    asr = StopDuringASR("全喂我", 1200)
    runtime, sink, player, _ = _make_runtime(tmp_path)
    source = FakeChunkSource([])
    pipeline = VoicePipeline(
        vad=vad, asr=asr, runtime=runtime, audio_source=source
    )
    asr.pipeline = pipeline
    results = pipeline.feed(np.ones(800, dtype=np.float32), SR, 1000)
    assert len(results) == 1
    assert results[0].error == "stopped_before_decision"
    assert results[0].voice_result is None
    assert results[0].asr_text == "全喂我"
    assert pipeline.is_stopped is True
    assert asr.stop_result is not None
    assert asr.stop_result.cleared_segments == 1
    assert asr.stop_result.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert sink.dispatched == []
    assert player.played == []
    assert runtime.pending_count == 0
    assert pipeline.pending_segment_count == 0


def test_pipeline_asr_exception_fails_closed_and_halts(tmp_path: Path) -> None:
    signal = np.concatenate([_zeros(0.1), _tone(440.0, 0.3), _zeros(0.4)])
    runtime, sink, player, _ = _make_runtime(tmp_path)
    pipeline = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()), asr=FailingASR(), runtime=runtime
    )
    results = _feed_chunks(pipeline, signal, chunk_samples=320)
    assert len(results) == 1
    result = results[0]
    assert result.error is not None and "asr: RuntimeError: asr boom" in result.error
    assert result.voice_result is not None
    assert result.voice_result.action is VoiceAction.STOP
    assert result.voice_result.sink_stopped is True
    assert result.voice_result.tts_stopped is True
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert sink.dispatched == []
    assert pipeline.is_failed is True
    assert pipeline.last_error is not None and "asr" in pipeline.last_error
    with pytest.raises(VoicePipelineError, match="halted"):
        pipeline.feed(np.ones(160, dtype=np.float32), SR, 5000)
    with pytest.raises(VoicePipelineError, match="halted"):
        pipeline.flush()


def test_pipeline_runtime_exception_fails_closed_and_halts(tmp_path: Path) -> None:
    signal = np.concatenate([_zeros(0.1), _tone(440.0, 0.3), _zeros(0.4)])
    runtime, sink, player, _ = _make_runtime(tmp_path)
    flaky = FlakyRuntime(runtime, "爆")
    pipeline = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()),
        asr=FakeASR(["爆"]),
        runtime=flaky,
    )
    results = _feed_chunks(pipeline, signal, chunk_samples=320)
    assert len(results) == 1
    result = results[0]
    assert result.error is not None and "runtime: RuntimeError: runtime boom" in result.error
    assert result.voice_result is not None
    assert result.voice_result.action is VoiceAction.STOP
    assert flaky.texts == ["爆", "停"]
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert sink.dispatched == []
    assert pipeline.is_failed is True
    with pytest.raises(VoicePipelineError, match="halted"):
        pipeline.feed(np.ones(160, dtype=np.float32), SR, 5000)


def test_pipeline_pump_source_flush_and_resample(tmp_path: Path) -> None:
    runtime, sink, _, _ = _make_runtime(tmp_path)
    signal = np.concatenate(
        [
            _zeros(0.1),
            _tone(440.0, 0.3),
            _zeros(0.4),
            _tone(520.0, 0.3),
            _zeros(0.4),
        ]
    )
    chunks = []
    fed = 0
    for offset in range(0, len(signal), 320):
        part = signal[offset : offset + 320]
        fed += len(part)
        chunks.append(
            AudioChunk(
                samples=part,
                sample_rate=SR,
                now_ms=round(fed / float(SR) * 1000.0),
            )
        )
    source = FakeChunkSource(chunks)
    asr = FakeASR(["全喂我", "干得漂亮"])
    pipeline = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()),
        asr=asr,
        runtime=runtime,
        audio_source=source,
    )
    results = pipeline.pump_source(flush_at_eof=True)
    assert len(results) == 2
    assert [r.voice_result.action for r in results if r.voice_result] == [
        VoiceAction.CLARIFICATION,
        VoiceAction.IGNORED,
    ]
    assert source.read_calls >= len(chunks)
    stopped = pipeline.stop(now_ms=3000)
    assert stopped.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls == 1

    # Non-16 kHz input is resampled per chunk before VAD/ASR.
    sr48 = 48000
    signal48 = np.concatenate(
        [
            _zeros(0.1, sr48),
            _tone(440.0, 0.3, sr48),
            _zeros(0.4, sr48),
        ]
    )
    asr48 = FakeASR(["停"])
    runtime48, sink48, _, _ = _make_runtime(tmp_path / "resample")
    pipeline48 = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()), asr=asr48, runtime=runtime48
    )
    results48 = _feed_chunks(
        pipeline48, signal48, chunk_samples=480, sample_rate=sr48
    )
    results48.extend(pipeline48.flush())
    assert len(results48) == 1
    assert asr48.sample_calls == [(results48[0].end_sample - results48[0].start_sample, 16000)]
    assert results48[0].voice_result is not None
    assert results48[0].voice_result.action is VoiceAction.STOP
    assert sink48.stop_calls == 1


def test_pipeline_flush_pads_pending_speech_and_resets_timeline(tmp_path: Path) -> None:
    runtime, _, _, _ = _make_runtime(tmp_path)
    asr = FakeASR(["全喂我", "全喂我"])
    pipeline = VoicePipeline(
        vad=StreamingEnergyVAD(_energy_cfg()), asr=asr, runtime=runtime
    )
    first = _tone(440.0, 0.25)
    assert _feed_chunks(pipeline, first, chunk_samples=320) == []
    assert pipeline.pending_audio_samples > 0
    flushed = pipeline.flush()
    assert len(flushed) == 1
    assert flushed[0].error is None
    assert flushed[0].end_sample - flushed[0].start_sample > 0
    assert pipeline.flush() == ()
    assert pipeline.pending_audio_samples == 0

    second = _tone(520.0, 0.25)
    results2 = _feed_chunks(pipeline, second, chunk_samples=320, start_ms=5000)
    results2.extend(pipeline.flush())
    assert len(results2) == 1
    assert results2[0].segment_index == 2
    assert results2[0].start_ms < 100.0
    assert asr.calls == 2


def test_pipeline_validation_and_empty_flush(tmp_path: Path) -> None:
    runtime, _, _, _ = _make_runtime(tmp_path)
    vad = StreamingEnergyVAD(_energy_cfg())
    pipeline = VoicePipeline(vad=vad, asr=FakeASR(), runtime=runtime)
    assert pipeline.feed(np.array([], dtype=np.float32), SR, 0) == ()
    assert pipeline.flush() == ()
    with pytest.raises(ValueError):
        pipeline.feed(np.ones(10, dtype=np.float32), SR, -1)
    with pytest.raises(ValueError):
        pipeline.feed(np.ones(10, dtype=np.float32), SR, True)
    with pytest.raises(ValueError):
        pipeline.feed(np.ones(10, dtype=np.float32), 0, 10)
    assert pipeline.feed(np.ones(10, dtype=np.float32), SR, 10) == ()
    with pytest.raises(ValueError):
        pipeline.feed(np.ones(10, dtype=np.float32), SR, 5)  # clock regression
    with pytest.raises(ValueError):
        pipeline.flush(-1)
    with pytest.raises(VoicePipelineError):
        pipeline.pump_source()
    with pytest.raises(VoicePipelineError):
        VoicePipeline(vad=None, asr=FakeASR(), runtime=runtime)  # type: ignore[arg-type]
    stopped = pipeline.stop()
    assert stopped.runtime_result is not None
    assert stopped.source_closed is False
    with pytest.raises(VoicePipelineError):
        pipeline.feed(np.ones(160, dtype=np.float32), SR, 100)


class _FakeStream:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.closed = False
        self.callback = kwargs["callback"]

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class _FakeSoundDevice:
    def __init__(self) -> None:
        self.streams: list[_FakeStream] = []

    def InputStream(self, **kwargs) -> _FakeStream:
        stream = _FakeStream(**kwargs)
        self.streams.append(stream)
        return stream


def test_sounddevice_audio_source_adapter_with_fake_module() -> None:
    fake_sd = _FakeSoundDevice()
    source = SoundDeviceAudioSource(
        sample_rate=16000,
        block_ms=20.0,
        sounddevice_module=fake_sd,
    )
    with pytest.raises(VoicePipelineError, match="not been started"):
        source.read()
    source.start()
    assert source.is_started
    assert len(fake_sd.streams) == 1
    stream = fake_sd.streams[0]
    assert stream.started is True
    assert stream.kwargs["samplerate"] == 16000
    assert stream.kwargs["channels"] == 1
    assert stream.kwargs["blocksize"] == 320
    stream.callback(
        np.full((320, 1), 0.05, dtype=np.float32), 320, None, None
    )
    chunk = source.read(timeout_s=0.1)
    assert chunk is not None
    assert isinstance(chunk, AudioChunk)
    assert chunk.sample_rate == 16000
    assert len(chunk.samples) == 320
    assert isinstance(chunk.now_ms, int)
    assert source.read(timeout_s=0.01) is None
    source.close()
    assert source.is_started is False
    assert stream.stopped is True and stream.closed is True
    assert source.read(timeout_s=0.01) is None
    source.close()  # idempotent


class _FakeStreamBroken(_FakeStream):
    def stop(self) -> None:
        self.stopped = True
        raise RuntimeError("stop failed")


class _FakeSoundDeviceBroken:
    def InputStream(self, **kwargs) -> _FakeStream:
        return _FakeStreamBroken(**kwargs)


def test_sounddevice_close_surfaces_errors_and_start_failure() -> None:
    source = SoundDeviceAudioSource(sounddevice_module=_FakeSoundDeviceBroken())
    source.start()
    with pytest.raises(VoicePipelineError, match="stop failed"):
        source.close()
    assert source.read(timeout_s=0.01) is None

    class _BrokenStart:
        def InputStream(self, **kwargs):
            raise RuntimeError("no device")

    bad = SoundDeviceAudioSource(sounddevice_module=_BrokenStart())
    with pytest.raises(VoicePipelineError, match="failed to start"):
        bad.start()
    assert bad.is_started is False


@pytest.mark.skipif(
    not (DEFAULT_VAD_MODEL_PATH.is_file() and SAPI_CLIP.is_file()),
    reason="Silero VAD model or synthetic clip not present locally",
)
def test_real_silero_streaming_matches_offline_segments_if_available(
    tmp_path: Path,
) -> None:
    audio = load_audio(SAPI_CLIP, 16000)
    signal = np.concatenate(
        [
            np.zeros(6400, dtype=np.float32),
            audio.samples,
            np.zeros(12800, dtype=np.float32),
        ]
    )
    cfg = VADConfig()
    offline = SileroVAD(cfg).process(signal, SR)
    assert offline.has_speech

    runtime, sink, _, _ = _make_runtime(tmp_path)
    asr = FakeASR(["全喂我"] * len(offline.segments))
    pipeline = VoicePipeline(
        vad=StreamingSileroVAD(cfg),
        asr=asr,
        runtime=runtime,
    )
    results = _feed_chunks(pipeline, signal, chunk_samples=320)
    results.extend(pipeline.flush())
    assert len(results) == len(offline.segments)
    for result, expected in zip(results, offline.segments, strict=True):
        assert result.start_ms == pytest.approx(expected.start_ms, abs=0.01)
        assert result.end_ms == pytest.approx(expected.end_ms, abs=0.01)
        assert result.vad_ready_sample_ms == pytest.approx(
            expected.ready_at_ms, abs=0.01
        )
        assert result.error is None
    assert sorted(len(samples) for samples in asr.received) == sorted(
        len(segment.samples) for segment in offline.segments
    )
    assert all(
        r.voice_result is not None
        and r.voice_result.action is VoiceAction.CLARIFICATION
        for r in results
    )
    assert sink.dispatched == []
    assert sink.stop_calls == 0
