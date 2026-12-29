from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import pytest

from qiuqiu.runtime.voice_loop import (
    AnnouncementStatus,
    VoiceAction,
    VoiceRuntime,
)
from qiuqiu.speech.audio_io import write_wav
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.tts_engine import (
    CachedPhraseBank,
    OptInPlayer,
    TTSError,
    TTSResult,
    WinsoundPlayer,
)

PHRASES = ["请确认口令", "当前只识别不执行", "干得漂亮"]


class ToneSynth:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, text: str, out_path: Path) -> TTSResult:
        self.calls.append(text)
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


class StatePlayer:
    """Stateful fake audio player: tracks playing state and call ordering."""

    name = "state"

    def __init__(
        self,
        *,
        fail_play: bool = False,
        fail_stop: bool = False,
        play_delay_s: float = 0.0,
        stop_delay_s: float = 0.0,
    ) -> None:
        self._lock = threading.Lock()
        self.fail_play = fail_play
        self.fail_stop = fail_stop
        self.play_delay_s = play_delay_s
        self.stop_delay_s = stop_delay_s
        self.played: list[Path] = []
        self.play_attempts = 0
        self.play_calls = 0
        self.stop_calls = 0
        self.playing = False
        self.events: list[tuple[str, str]] = []

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self.playing

    def play(self, path: Path) -> None:
        with self._lock:
            self.play_attempts += 1
            if self.fail_play:
                raise RuntimeError("player play failed")
            self.played.append(Path(path))
        if self.play_delay_s:
            time.sleep(self.play_delay_s)
        with self._lock:
            self.play_calls += 1
            self.playing = True
            self.events.append(("play", str(path)))

    def stop(self) -> None:
        if self.stop_delay_s:
            time.sleep(self.stop_delay_s)
        with self._lock:
            self.stop_calls += 1
            self.events.append(("stop", ""))
            if self.fail_stop:
                raise RuntimeError("player stop failed")
            self.playing = False


class FakeWinsound:
    SND_FILENAME = 1
    SND_ASYNC = 2
    SND_NODEFAULT = 4

    def __init__(self, *, raise_play: bool = False, raise_stop: bool = False) -> None:
        self.calls: list[tuple] = []
        self.raise_play = raise_play
        self.raise_stop = raise_stop

    def PlaySound(self, path, flags):
        self.calls.append((path, flags))
        if path is None and self.raise_stop:
            raise RuntimeError("winsound stop boom")
        if path is not None and self.raise_play:
            raise RuntimeError("winsound play boom")


class FakeSink:
    def __init__(self, *, fail_stop: bool = False) -> None:
        self.fail_stop = fail_stop
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1
        if self.fail_stop:
            raise RuntimeError("sink stop failed")


def _bank(
    tmp_path: Path, player, phrases: list[str] | None = None
) -> CachedPhraseBank:
    chosen = list(PHRASES if phrases is None else phrases)
    bank = CachedPhraseBank(tmp_path / "bank", player=player)
    report = bank.prepare(chosen, ToneSynth())
    assert report.misses == len(chosen)
    return bank


def _runtime(
    bank: CachedPhraseBank, player, sink: FakeSink | None = None
) -> VoiceRuntime:
    return VoiceRuntime(
        tts_bank=bank,
        sink=sink or FakeSink(),
        parser=IntentParser(),
        player=player,
        cooldown_ms=0,
        min_interval_ms=0,
    )


# -- OptInPlayer explicit gate ---------------------------------------------


def test_optin_player_requires_start_and_shutdown_disarms(tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    inner = StatePlayer()
    gate = OptInPlayer(inner)
    assert gate.name == "optin:state"
    assert gate.armed is False
    with pytest.raises(TTSError, match="not started"):
        gate.play(wav)
    assert inner.play_attempts == 0
    assert inner.is_playing is False
    assert gate.rejected_play_calls == 1

    # stop is always allowed (silence) even before the gate is armed.
    gate.stop()
    assert inner.stop_calls == 1

    gate.start()
    assert gate.armed is True
    gate.play(wav)
    assert inner.play_calls == 1
    assert gate.play_calls == 1
    assert inner.is_playing is True
    assert gate.is_playing is True
    assert gate.last_play_call_ms is not None and gate.last_play_call_ms >= 0.0

    gate.stop()
    assert inner.stop_calls == 2
    assert inner.is_playing is False
    assert gate.stop_calls == 2
    assert gate.last_stop_call_ms is not None and gate.last_stop_call_ms >= 0.0

    gate.shutdown()
    assert gate.armed is False
    assert inner.stop_calls == 3
    with pytest.raises(TTSError, match="not started"):
        gate.play(wav)
    assert inner.play_attempts == 1
    gate.shutdown()  # idempotent
    assert inner.stop_calls == 4


def test_optin_player_propagates_inner_errors_and_shutdown_disarms(tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    inner = StatePlayer(fail_play=True, fail_stop=True)
    gate = OptInPlayer(inner)
    gate.start()
    with pytest.raises(RuntimeError, match="player play failed"):
        gate.play(wav)
    assert gate.play_calls == 0
    assert gate.last_play_call_ms is not None
    with pytest.raises(RuntimeError, match="player stop failed"):
        gate.stop()
    assert gate.last_stop_call_ms is not None
    assert gate.stop_calls == 1
    with pytest.raises(RuntimeError, match="player stop failed"):
        gate.shutdown()
    assert gate.armed is False


# -- WinsoundPlayer -------------------------------------------------------


def test_winsound_player_tracks_state_and_wraps_errors(tmp_path: Path) -> None:
    fake = FakeWinsound()
    player = WinsoundPlayer(winsound_module=fake)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    player.play(wav)
    assert fake.calls == [
        (
            str(wav),
            FakeWinsound.SND_FILENAME
            | FakeWinsound.SND_ASYNC
            | FakeWinsound.SND_NODEFAULT,
        )
    ]
    assert player.is_playing is True
    assert player.play_calls == 1
    assert player.last_path == wav
    player.stop()
    player.stop()  # idempotent stop
    assert fake.calls[1:] == [(None, 0), (None, 0)]
    assert player.is_playing is False
    assert player.stop_calls == 2

    with pytest.raises(TTSError, match="not found"):
        player.play(tmp_path / "missing.wav")
    assert player.play_calls == 1

    fake.raise_play = True
    with pytest.raises(TTSError, match="winsound playback failed"):
        player.play(wav)
    assert player.is_playing is False
    assert player.play_calls == 1
    fake.raise_play = False

    fake.raise_stop = True
    with pytest.raises(TTSError, match="winsound stop failed"):
        player.stop()
    assert player.is_playing is False
    assert player.stop_calls == 3


# -- CachedPhraseBank with a stateful fake player --------------------------


def test_cached_bank_play_stop_and_cache_miss_fail_closed(tmp_path: Path) -> None:
    player = StatePlayer()
    bank = _bank(tmp_path, player)
    result = bank.play_phrase("干得漂亮")
    assert result.phrase == "干得漂亮"
    assert player.play_calls == 1
    assert player.is_playing is True
    stop_ms = bank.stop()
    assert stop_ms >= 0.0
    assert player.stop_calls == 1
    assert player.is_playing is False
    assert bank.stop_calls == 1
    bank.stop()
    assert player.stop_calls == 2
    assert bank.stop_calls == 2

    with pytest.raises(TTSError, match="not cached"):
        bank.play_phrase("不存在的短语")
    with pytest.raises(TTSError, match="not cached"):
        bank.prepare_playback("不存在的短语")
    assert player.play_calls == 1
    assert bank.get("不存在的短语") is None


def test_cached_bank_player_errors_wrap_and_stop_can_retry(tmp_path: Path) -> None:
    player = StatePlayer(fail_play=True, fail_stop=True)
    bank = _bank(tmp_path, player)
    with pytest.raises(TTSError, match="playback failed"):
        bank.play_phrase("干得漂亮")
    assert player.play_calls == 0
    assert player.play_attempts == 1

    with pytest.raises(RuntimeError, match="player stop failed"):
        bank.stop()
    assert bank.stop_calls == 1
    assert player.stop_calls == 1

    player.fail_play = False
    player.fail_stop = False
    bank.stop()
    assert bank.stop_calls == 2
    assert player.stop_calls == 2
    player.stop()  # final safety silence


def test_cached_bank_concurrent_play_and_stop_serialized(tmp_path: Path) -> None:
    player = StatePlayer(play_delay_s=0.0005, stop_delay_s=0.0005)
    bank = _bank(tmp_path, player)
    errors: list[BaseException] = []

    def player_loop() -> None:
        try:
            for _ in range(15):
                bank.play_phrase("干得漂亮")
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    def stopper_loop() -> None:
        try:
            for _ in range(12):
                bank.stop()
                time.sleep(0.001)
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    threads = [threading.Thread(target=player_loop) for _ in range(3)]
    threads.append(threading.Thread(target=stopper_loop))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)
        assert not thread.is_alive()
    assert errors == []
    bank.stop()  # final stop after every play thread joined
    assert bank.stop_calls >= 13
    assert player.is_playing is False
    assert player.events[-1][0] == "stop"
    assert player.play_calls > 0


# -- VoiceRuntime stop / queue / miss / failure paths ----------------------


def test_runtime_queued_announcements_cleared_on_stop_no_playback_after(
    tmp_path: Path,
) -> None:
    player = StatePlayer()
    sink = FakeSink()
    bank = _bank(tmp_path, player)
    runtime = _runtime(bank, player, sink)
    first = runtime.enqueue_announcement("请确认口令", 100)
    second = runtime.enqueue_announcement("当前只识别不执行", 120)
    assert first.status is AnnouncementStatus.QUEUED
    assert second.status is AnnouncementStatus.QUEUED
    assert runtime.pending_announcements == ("请确认口令", "当前只识别不执行")
    assert player.play_calls == 0

    result = runtime.handle_transcript("停", 200)
    assert result.action is VoiceAction.STOP
    assert result.queue_cleared == 2
    assert result.sink_stopped is True
    assert result.tts_stopped is True
    assert result.errors == ()
    assert runtime.pending_count == 0
    assert runtime.pending_announcements == ()
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert player.play_calls == 0
    assert player.is_playing is False

    # Nothing queued before the stop may start playing afterwards.
    assert runtime.flush_announcements(5000) == ()
    assert player.play_calls == 0
    assert runtime.pending_count == 0


def test_runtime_stop_interrupts_playing_phrase(tmp_path: Path) -> None:
    player = StatePlayer()
    sink = FakeSink()
    bank = _bank(tmp_path, player)
    runtime = _runtime(bank, player, sink)
    played = runtime.announce_praise(0, "干得漂亮")
    assert played.status is AnnouncementStatus.PLAYED
    assert played.played is True
    assert player.is_playing is True
    assert player.play_calls == 1

    result = runtime.handle_transcript("取消", 100)
    assert result.action is VoiceAction.STOP
    assert result.tts_stopped is True
    assert result.sink_stopped is True
    assert player.stop_calls == 1
    assert player.is_playing is False
    assert player.play_calls == 1
    assert runtime.flush_announcements(1000) == ()
    assert player.play_calls == 1


def test_runtime_cache_miss_fail_closed_without_player_call(tmp_path: Path) -> None:
    player = StatePlayer()
    bank = _bank(tmp_path, player, ["干得漂亮"])
    runtime = _runtime(bank, player)
    miss = runtime.announce("请确认口令", 0)
    assert miss.status is AnnouncementStatus.CACHE_MISS
    assert miss.cache_hit is False
    assert miss.played is False
    assert miss.queued is False
    assert player.play_calls == 0
    assert player.is_playing is False

    routed = runtime.handle_transcript("顶给我", 100)
    assert routed.action is VoiceAction.CLARIFICATION
    assert routed.announcement is not None
    assert routed.announcement.status is AnnouncementStatus.CACHE_MISS
    assert routed.announcement.played is False
    assert player.play_calls == 0

    queued_miss = runtime.enqueue_announcement("不存在的短语", 200)
    assert queued_miss.status is AnnouncementStatus.CACHE_MISS
    assert queued_miss.queued is False
    assert runtime.pending_count == 0
    assert player.play_calls == 0


def test_runtime_playback_error_fail_closed_and_stop_still_works(
    tmp_path: Path,
) -> None:
    player = StatePlayer(fail_play=True)
    sink = FakeSink()
    bank = _bank(tmp_path, player)
    runtime = _runtime(bank, player, sink)
    result = runtime.announce("干得漂亮", 0)
    assert result.status is AnnouncementStatus.PLAYBACK_ERROR
    assert result.played is False
    assert result.error is not None and "playback failed" in result.error
    assert player.play_calls == 0
    assert player.is_playing is False

    player.fail_play = False
    stop = runtime.handle_transcript("停", 100)
    assert stop.action is VoiceAction.STOP
    assert stop.tts_stopped is True
    assert stop.sink_stopped is True
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert player.is_playing is False


def test_runtime_stop_records_tts_error_but_still_stops_sink_and_clears_queue(
    tmp_path: Path,
) -> None:
    player = StatePlayer(fail_stop=True)
    sink = FakeSink()
    bank = _bank(tmp_path, player)
    runtime = _runtime(bank, player, sink)
    runtime.enqueue_announcement("请确认口令", 100)
    runtime.enqueue_announcement("当前只识别不执行", 120)
    assert runtime.pending_count == 2

    result = runtime.handle_transcript("停", 200)
    assert result.action is VoiceAction.STOP
    assert result.sink_stopped is True
    assert result.tts_stopped is False
    assert result.queue_cleared == 2
    assert runtime.pending_count == 0
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert any("tts_bank.stop" in error for error in result.errors)
    assert any("player stop failed" in error for error in result.errors)
    assert runtime.flush_announcements(1000) == ()
    assert player.play_calls == 0


def test_runtime_concurrent_stop_is_serialized(tmp_path: Path) -> None:
    player = StatePlayer()
    sink = FakeSink()
    bank = _bank(tmp_path, player)
    runtime = _runtime(bank, player, sink)
    runtime.enqueue_announcement("请确认口令", 100)
    barrier = threading.Barrier(2)
    results: list = []
    errors: list[BaseException] = []

    def stop_worker() -> None:
        try:
            barrier.wait(timeout=2.0)
            results.append(runtime.handle_transcript("停", 100))
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    threads = [threading.Thread(target=stop_worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)
        assert not thread.is_alive()
    assert errors == []
    assert len(results) == 2
    assert all(result.action is VoiceAction.STOP for result in results)
    assert runtime.pending_count == 0
    assert runtime.stop_count == 2
    assert sink.stop_calls == 2
    assert player.stop_calls == 2


def test_runtime_concurrent_announce_and_stop_smoke(tmp_path: Path) -> None:
    player = StatePlayer(play_delay_s=0.0002, stop_delay_s=0.0002)
    bank = _bank(tmp_path, player)
    runtime = _runtime(bank, player)
    errors: list[BaseException] = []

    def announce_worker() -> None:
        try:
            for index in range(15):
                runtime.announce("干得漂亮", 100 + index)
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    def stop_worker() -> None:
        try:
            for index in range(10):
                runtime.handle_transcript("停", 100 + index)
                time.sleep(0.0005)
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=announce_worker),
        threading.Thread(target=stop_worker),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)
        assert not thread.is_alive()
    assert errors == []
    final = runtime.handle_transcript("停", 10000)
    assert final.action is VoiceAction.STOP
    assert runtime.pending_count == 0
    assert player.is_playing is False
    assert runtime.flush_announcements(20000) == ()


# -- Wiring: real cached bank + opt-in player ------------------------------


def test_wire_cached_voice_runtime_with_optin_gate(tmp_path: Path) -> None:
    from qiuqiu.runtime.voice_wiring import wire_cached_voice_runtime

    inner = StatePlayer()
    gate = OptInPlayer(inner)
    sink = FakeSink()
    wired = wire_cached_voice_runtime(
        cache_dir=tmp_path / "bank",
        sink=sink,
        player=gate,
        parser=IntentParser(),
        cooldown_ms=0,
        min_interval_ms=0,
    )
    assert wired.player is gate
    assert isinstance(wired.player, OptInPlayer)
    assert wired.bank.player is gate
    assert wired.runtime.player is gate
    wired.bank.prepare(PHRASES, ToneSynth())

    # Not armed yet: playback fails closed and never reaches the inner player.
    blocked = wired.runtime.announce("干得漂亮", 0)
    assert blocked.status is AnnouncementStatus.PLAYBACK_ERROR
    assert blocked.played is False
    assert blocked.error is not None and "not started" in blocked.error
    assert inner.play_attempts == 0
    assert gate.rejected_play_calls == 1

    wired.arm_player()
    assert gate.armed is True
    played = wired.runtime.announce("干得漂亮", 1000)
    assert played.status is AnnouncementStatus.PLAYED
    assert inner.play_calls == 1
    assert inner.is_playing is True

    wired.shutdown_player()
    assert gate.armed is False
    assert inner.stop_calls == 1
    assert inner.is_playing is False
    after = wired.runtime.announce("干得漂亮", 5000)
    assert after.status is AnnouncementStatus.PLAYBACK_ERROR
    assert inner.play_attempts == 1
    wired.shutdown_player()
    assert inner.stop_calls == 2


def test_wire_cached_voice_runtime_default_player_is_unarmed_optin(
    tmp_path: Path,
) -> None:
    pytest.importorskip("winsound")
    from qiuqiu.runtime.voice_wiring import wire_cached_voice_runtime

    wired = wire_cached_voice_runtime(
        cache_dir=tmp_path / "bank",
        sink=FakeSink(),
        parser=IntentParser(),
        cooldown_ms=0,
        min_interval_ms=0,
    )
    try:
        assert isinstance(wired.player, OptInPlayer)
        assert wired.player.armed is False
        wired.bank.prepare(PHRASES, ToneSynth())
        blocked = wired.runtime.announce("干得漂亮", 0)
        assert blocked.status is AnnouncementStatus.PLAYBACK_ERROR
        assert blocked.played is False
        assert wired.player.rejected_play_calls == 1
        assert wired.player.play_calls == 0
    finally:
        wired.shutdown_player()
