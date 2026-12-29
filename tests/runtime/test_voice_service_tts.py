from __future__ import annotations

import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
import pytest

from qiuqiu.runtime.voice_loop import AnnouncementStatus
from qiuqiu.runtime.voice_pipeline import AudioChunk, RawSegment
from qiuqiu.runtime.voice_service import VoiceServiceState
from qiuqiu.runtime.voice_wiring import (
    wire_cached_voice_runtime,
    wire_voice_stream_service,
)
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.audio_io import write_wav
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.tts_engine import TTSResult

PHRASES = ["请确认口令", "当前只识别不执行", "干得漂亮"]
SR = 16000


class ToneSynth:
    def __call__(self, text: str, out_path: Path) -> TTSResult:
        t = np.arange(1600, dtype=np.float32) / float(SR)
        write_wav(out_path, 0.2 * np.sin(2 * np.pi * 440.0 * t), SR)
        return TTSResult(
            path=str(out_path),
            text=text,
            engine="fake",
            voice="fake",
            sample_rate=SR,
            duration_s=0.1,
            size_bytes=Path(out_path).stat().st_size,
            latency_ms=1.0,
        )


class StatePlayer:
    """Stateful fake player: no audio hardware is touched."""

    name = "state"

    def __init__(self, *, fail_stop: bool = False) -> None:
        self._lock = threading.Lock()
        self.fail_stop = fail_stop
        self.played: list[Path] = []
        self.play_calls = 0
        self.stop_calls = 0
        self.playing = False

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self.playing

    def play(self, path: Path) -> None:
        with self._lock:
            self.played.append(Path(path))
            self.play_calls += 1
            self.playing = True

    def stop(self) -> None:
        with self._lock:
            self.stop_calls += 1
            if self.fail_stop:
                raise RuntimeError("player stop failed")
            self.playing = False


class RecordingSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1


class OneShotVAD:
    def __init__(self, segments: list[RawSegment] | None = None) -> None:
        self._segments = list(segments or [])
        self._emitted = False
        self.pending_samples = 0
        self.reset_calls = 0

    def push(self, samples: np.ndarray) -> list[RawSegment]:
        if not self._emitted:
            self._emitted = True
            return list(self._segments)
        return []

    def flush(self) -> list[RawSegment]:
        return []

    def reset(self) -> None:
        self.reset_calls += 1
        self.pending_samples = 0


class FakeASR:
    def __init__(self, text: str = "顶给我") -> None:
        self.text = text
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        self.calls += 1
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.0,
            audio_duration_s=0.1,
            rtf=0.01,
        )


class BlockingASR:
    def __init__(self, text: str = "顶给我", timeout_s: float = 5.0) -> None:
        self.text = text
        self.timeout_s = timeout_s
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = SR) -> ASRResult:
        self.calls += 1
        self.entered.set()
        self.release.wait(timeout=self.timeout_s)
        self.finished.set()
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.0,
            audio_duration_s=0.1,
            rtf=0.01,
        )


class LiveSource:
    """Live chunk source: ``None`` is a read timeout until closed."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._chunks: deque[AudioChunk] = deque()
        self._closed = False
        self.close_calls = 0
        self.dropped_chunks = 0

    @property
    def is_started(self) -> bool:
        with self._cond:
            return not self._closed

    def push(self, chunk: AudioChunk) -> None:
        with self._cond:
            self._chunks.append(chunk)
            self._cond.notify_all()

    def read(self, timeout_s: float = 0.1) -> AudioChunk | None:
        with self._cond:
            if self._chunks:
                return self._chunks.popleft()
            if self._closed:
                return None
            self._cond.wait(timeout_s)
            if self._chunks:
                return self._chunks.popleft()
            return None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self.close_calls += 1
            self._cond.notify_all()


def _chunk(now_ms: int = 20, size: int = 320) -> AudioChunk:
    return AudioChunk(
        samples=np.zeros(size, dtype=np.float32), sample_rate=SR, now_ms=now_ms
    )


def _segment() -> RawSegment:
    return RawSegment(
        start_sample=0,
        end_sample=320,
        ready_at_sample=320,
        samples=np.ones(320, dtype=np.float32),
    )


def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _wired(tmp_path: Path, player: StatePlayer) -> tuple:
    sink = RecordingSink()
    wired = wire_cached_voice_runtime(
        cache_dir=tmp_path / "bank",
        sink=sink,
        parser=IntentParser(),
        player=player,
        cooldown_ms=0,
        min_interval_ms=0,
    )
    wired.bank.prepare(PHRASES, ToneSynth())
    return wired, sink


def _service(wired, vad, asr, source):
    return wire_voice_stream_service(
        wired=wired,
        vad=vad,
        asr=asr,
        source=source,
        pipeline_kwargs={"segment_padding_ms": 160, "enable_stop_recheck": False},
        service_kwargs={"queue_capacity": 8, "read_timeout_s": 0.05},
    )


def test_service_stop_stops_playing_announcement_and_prevents_more(
    tmp_path: Path,
) -> None:
    player = StatePlayer()
    wired, sink = _wired(tmp_path, player)
    source = LiveSource()
    service = _service(wired, OneShotVAD([_segment()]), FakeASR("顶给我"), source)
    service.start()
    source.push(_chunk())
    assert _wait_until(lambda: player.play_calls == 1)
    assert player.is_playing is True
    assert wired.runtime.pending_count == 0

    assert service.request_stop("user") is True
    assert player.is_playing is False
    assert player.stop_calls >= 1
    assert wired.runtime.pending_count == 0
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.stop_reason == "user"
    assert snap.halted is False
    assert snap.last_error is None
    assert service.join(timeout=3.0) is True
    assert snap.dispatched_commands == 0

    plays_after_stop = player.play_calls
    assert plays_after_stop == 1
    assert wired.runtime.flush_announcements(99999) == ()
    assert player.play_calls == plays_after_stop
    assert sink.stop_calls >= 1


def test_service_stop_clears_pending_announcement_queue(tmp_path: Path) -> None:
    player = StatePlayer()
    wired, sink = _wired(tmp_path, player)
    source = LiveSource()
    service = _service(wired, OneShotVAD([]), FakeASR("x"), source)
    service.start()
    first = wired.runtime.enqueue_announcement("请确认口令", 100)
    second = wired.runtime.enqueue_announcement("当前只识别不执行", 120)
    assert first.status is AnnouncementStatus.QUEUED
    assert second.status is AnnouncementStatus.QUEUED
    assert wired.runtime.pending_count == 2
    assert player.play_calls == 0

    assert service.request_stop("user") is True
    assert wired.runtime.pending_count == 0
    assert wired.runtime.pending_announcements == ()
    assert player.stop_calls >= 1
    assert player.play_calls == 0
    assert service.join(timeout=3.0) is True

    assert wired.runtime.flush_announcements(5000) == ()
    assert player.play_calls == 0
    snap = service.snapshot()
    assert snap.halted is False
    assert snap.last_error is None
    assert sink.stop_calls >= 1


def test_service_stop_during_slow_asr_never_starts_playback_after_stop(
    tmp_path: Path,
) -> None:
    player = StatePlayer()
    wired, _sink = _wired(tmp_path, player)
    asr = BlockingASR("顶给我")
    source = LiveSource()
    service = _service(wired, OneShotVAD([_segment()]), asr, source)
    service.start()
    source.push(_chunk())
    assert asr.entered.wait(timeout=5.0)
    assert asr.finished.is_set() is False

    assert service.request_stop("user") is True
    assert asr.finished.is_set() is False
    assert player.play_calls == 0
    assert player.stop_calls >= 1
    assert wired.runtime.pending_count == 0

    asr.release.set()
    assert service.join(timeout=3.0) is True
    snap = service.snapshot()
    assert snap.halted is False
    assert snap.last_error is None
    assert snap.dropped_late_results >= 1
    # The late "顶给我" clarification would have announced 请确认口令; it must
    # never reach the phrase bank / player after the stop.
    assert player.play_calls == 0
    assert player.is_playing is False
    assert wired.runtime.pending_count == 0
    assert wired.runtime.flush_announcements(99999) == ()
    assert player.play_calls == 0


def test_service_stop_tts_error_marks_halted_and_still_closes_source(
    tmp_path: Path,
) -> None:
    player = StatePlayer(fail_stop=True)
    wired, sink = _wired(tmp_path, player)
    source = LiveSource()
    service = _service(wired, OneShotVAD([]), FakeASR("x"), source)
    service.start()
    assert service.request_stop("user") is True
    snap = service.snapshot()
    assert snap.state is VoiceServiceState.STOPPED
    assert snap.halted is True
    assert snap.last_error is not None and "player stop failed" in snap.last_error
    assert snap.source_closed is True
    assert source.close_calls == 1
    assert sink.stop_calls == 1
    assert player.stop_calls >= 1
    assert service.join(timeout=3.0) is True


@pytest.mark.parametrize("reason", ["user", "context_exit"])
def test_service_stop_reasons_keep_tts_stop_semantics(
    tmp_path: Path, reason: str
) -> None:
    player = StatePlayer()
    wired, _sink = _wired(tmp_path, player)
    source = LiveSource()
    service = _service(wired, OneShotVAD([]), FakeASR("x"), source)
    service.start()
    assert service.request_stop(reason) is True
    snap = service.snapshot()
    assert snap.stop_reason == reason
    assert snap.halted is False
    assert player.stop_calls >= 1
    assert wired.runtime.pending_count == 0
    assert service.join(timeout=3.0) is True
