from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from qiuqiu.runtime.voice_loop import (
    AnnouncementStatus,
    VoiceAction,
    VoiceAnnouncements,
    VoiceRuntime,
    VoiceRuntimeError,
)
from qiuqiu.skills.spec import TechniqueLibrary, TechniquePhase, TechniqueSpec
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.audio_io import write_wav
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.tts_engine import (
    CachedPhraseBank,
    NullPlayer,
    TTSResult,
)
from qiuqiu.world.models import CommandSource

PHRASES = ["请确认口令", "当前只识别不执行", "干得漂亮", "配合得好", "好球"]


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


class FakeSink:
    def __init__(self, *, fail_stop: bool = False, fail_dispatch: bool = False) -> None:
        self.fail_stop = fail_stop
        self.fail_dispatch = fail_dispatch
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        if self.fail_dispatch:
            raise RuntimeError("sink dispatch failed")
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1
        if self.fail_stop:
            raise RuntimeError("sink stop failed")


class FakeASR:
    def __init__(self, text: str = "全喂我") -> None:
        self.text = text
        self.sample_calls: list[tuple[int, int]] = []
        self.file_calls: list[str] = []

    def recognize_samples(self, samples, sample_rate: int = 16000) -> ASRResult:
        self.sample_calls.append((len(np.asarray(samples)), sample_rate))
        return self._result()

    def recognize_file(self, path: str | Path) -> ASRResult:
        self.file_calls.append(str(path))
        return self._result()

    def _result(self) -> ASRResult:
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.5,
            audio_duration_s=0.5,
            rtf=0.002,
        )


class FakeBank:
    """Minimal phrase-bank double for failure/network assertions."""

    def __init__(
        self,
        phrases: tuple[str, ...] = (),
        *,
        fail_play: bool = False,
        fail_stop: bool = False,
    ) -> None:
        self._phrases = set(phrases)
        self.fail_play = fail_play
        self.fail_stop = fail_stop
        self.play_calls: list[str] = []
        self.stop_calls = 0
        self._player: NullPlayer | None = None

    def get(self, phrase: str) -> Path | None:
        return Path(f"fake/{phrase}.wav") if phrase in self._phrases else None

    def play_phrase(self, phrase: str, player=None):
        if self.fail_play:
            raise RuntimeError("play failed")
        self.play_calls.append(phrase)
        if player is not None:
            player.play(self.get(phrase) or Path("fake.wav"))

    def stop(self, player=None) -> float:
        self.stop_calls += 1
        if player is not None:
            player.stop()
        if self.fail_stop:
            raise RuntimeError("bank stop failed")
        return 0.0


def _bank(tmp_path: Path, player: NullPlayer, phrases: list[str] | None = None):
    chosen = list(PHRASES if phrases is None else phrases)
    bank = CachedPhraseBank(tmp_path / "bank", player=player)
    report = bank.prepare(chosen, ToneSynth())
    assert report.misses == len(chosen)
    return bank


def _verified_center_spit() -> TechniqueLibrary:
    technique = TechniqueSpec(
        id="center_spit",
        name="fixture verified center spit",
        aliases=["夹具中吐"],
        evidence_level="tested",
        verified_for_version=["19.6.0"],
        modes=["fixture_mode"],
        preconditions=["fixture precondition"],
        phases=[TechniquePhase(step="fixture step", detail="fixture detail")],
        timings={"stage_ms": 100},
        success=["fixture success"],
        failures=["fixture failure"],
        sources=["TEST-FIXTURE"],
        open_questions=[],
    )
    return TechniqueLibrary([technique])


def test_stop_preempts_clears_queue_and_stops_sink_and_tts(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        cooldown_ms=1000,
        min_interval_ms=100,
    )
    assert runtime.enqueue_announcement("请确认口令", 1000).queued
    assert runtime.enqueue_announcement("干得漂亮", 1000).queued
    assert runtime.pending_count == 2
    assert player.played == []

    result = runtime.handle_transcript("停", 1100)
    assert result.action is VoiceAction.STOP
    assert result.decision.is_stop
    assert result.queue_cleared == 2
    assert runtime.pending_count == 0
    assert result.sink_stopped is True
    assert result.tts_stopped is True
    assert result.errors == ()
    assert result.envelope is None
    assert result.announcement is None
    assert result.text_response is None
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert player.played == []
    assert runtime.stop_count == 1
    assert runtime.last_stop_ms == 1100

    # Queue is empty; flushing after stop plays nothing.
    assert runtime.flush_announcements(1200) == ()
    assert player.played == []

    # Repeated stop still preempts and is safe.
    second = runtime.handle_transcript("取消", 1300)
    assert second.action is VoiceAction.STOP
    assert second.queue_cleared == 0
    assert sink.stop_calls == 2
    assert player.stop_calls == 2
    assert second.announcement is None


def test_stop_attempts_both_sink_and_tts_even_when_sink_raises(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink(fail_stop=True)
    runtime = VoiceRuntime(tts_bank=bank, sink=sink, player=player)
    runtime.enqueue_announcement("请确认口令", 1000)

    result = runtime.handle_transcript("别动", 1100)
    assert result.action is VoiceAction.STOP
    assert result.queue_cleared == 1
    assert result.sink_stopped is False
    assert result.tts_stopped is True
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    assert any("sink.stop_all" in err for err in result.errors)
    assert runtime.pending_count == 0


def test_stop_attempts_sink_even_when_tts_stop_raises(tmp_path: Path) -> None:
    sink = FakeSink()
    bank = FakeBank(phrases=("请确认口令",), fail_stop=True)
    runtime = VoiceRuntime(tts_bank=bank, sink=sink)
    runtime.enqueue_announcement("请确认口令", 1000)

    result = runtime.handle_transcript("全停", 1100)
    assert result.action is VoiceAction.STOP
    assert result.queue_cleared == 1
    assert result.sink_stopped is True
    assert result.tts_stopped is False
    assert sink.stop_calls == 1
    assert bank.stop_calls == 1
    assert any("tts_bank.stop" in err for err in result.errors)


def test_stop_preempts_after_dispatch_and_resets_throttle(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(tts_bank=bank, sink=sink, player=player, cooldown_ms=5000)
    assert runtime.announce_praise(1000).played is True
    assert runtime.announce_praise(1050).status is AnnouncementStatus.THROTTLED

    role = runtime.handle_transcript("你辅助", 1100)
    assert role.action is VoiceAction.DISPATCH
    assert sink.dispatched[-1].intent == "switch_role_support"

    stopped = runtime.handle_transcript("停", 1200)
    assert stopped.action is VoiceAction.STOP
    assert sink.stop_calls == 1
    assert player.stop_calls == 1
    # Stop resets announcement throttling; a later deliberate praise can play.
    after = runtime.announce_praise(1300)
    assert after.played is True


def test_clarification_never_dispatches_and_plays_cached_phrase(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        cooldown_ms=1000,
        min_interval_ms=100,
    )

    result = runtime.handle_transcript("全喂我", 1000)
    assert result.action is VoiceAction.CLARIFICATION
    assert result.decision.intent_id == "feed_all_to_player"
    assert result.decision.executable is False
    assert result.decision.requires_confirmation is True
    assert result.envelope is None
    assert sink.dispatched == []
    assert sink.stop_calls == 0
    assert result.announcement is not None
    assert result.announcement.status is AnnouncementStatus.PLAYED
    assert result.announcement.phrase == "请确认口令"
    assert result.announcement.cache_hit is True
    assert result.announcement.played is True
    assert player.played == [bank.get("请确认口令")]
    assert result.text_response
    assert "尚未" in (result.text_response or "")

    # Ambiguous and research-technique clarifications also never dispatch.
    for text, now in (("分身", 3000), ("四分中合", 5000)):
        decision = runtime.handle_transcript(text, now)
        assert decision.action is VoiceAction.CLARIFICATION
        assert decision.envelope is None
        assert sink.dispatched == []
    assert sink.stop_calls == 0


def test_research_matched_command_is_info_only(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(tts_bank=bank, sink=sink, player=player)

    result = runtime.handle_transcript("中吐", 1000)
    assert result.action is VoiceAction.INFO
    assert result.decision.intent_id == "center_spit"
    assert result.decision.executable is False
    assert result.decision.technique_verified is False
    assert result.envelope is None
    assert sink.dispatched == []
    assert sink.stop_calls == 0
    assert result.announcement is not None
    assert result.announcement.phrase == "当前只识别不执行"
    assert result.announcement.played is True
    assert player.played == [bank.get("当前只识别不执行")]


def test_verified_technique_fixture_dispatches_command_envelope(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        techniques=_verified_center_spit(),
        game_version="19.6.0",
        mode="fixture_mode",
        command_deadline_ms=1200,
    )

    result = runtime.handle_transcript("中吐", 1000)
    assert result.action is VoiceAction.DISPATCH
    assert result.envelope is not None
    envelope = result.envelope
    assert envelope.intent == "center_spit"
    assert envelope.executable is True
    assert envelope.requires_confirmation is False
    assert envelope.priority == 60
    assert envelope.target == "center_direction"
    assert envelope.raw_text == "中吐"
    assert envelope.normalized_text == "中吐"
    assert envelope.created_at_ms == 1000
    assert envelope.deadline_ms == 1200
    assert envelope.source is CommandSource.VOICE
    assert envelope.id == "voice-1000-1"
    assert envelope.is_expired(2199) is False
    assert envelope.is_expired(2201) is True
    assert sink.dispatched == [envelope]
    assert sink.stop_calls == 0
    assert result.announcement is None
    assert player.played == []

    # A pinyin homophone still requires confirmation and never dispatches.
    homophone = runtime.handle_transcript("中图", 4000)
    assert homophone.action is VoiceAction.CLARIFICATION
    assert homophone.envelope is None
    assert len(sink.dispatched) == 1
    assert homophone.announcement is not None
    assert homophone.announcement.played is True


def test_exact_role_switch_dispatches_but_pinyin_role_switch_requires_confirmation(
    tmp_path: Path,
) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(tts_bank=bank, sink=sink, player=player, cooldown_ms=500)

    exact = runtime.handle_transcript("你辅助", 1000)
    assert exact.action is VoiceAction.DISPATCH
    assert exact.envelope is not None
    assert exact.envelope.intent == "switch_role_support"
    assert exact.envelope.executable is True
    assert len(sink.dispatched) == 1

    fuzzy = runtime.handle_transcript("逆指挥", 2000)
    assert fuzzy.action is VoiceAction.CLARIFICATION
    assert fuzzy.decision.intent_id == "switch_role_commander"
    assert fuzzy.decision.executable is False
    assert fuzzy.envelope is None
    assert len(sink.dispatched) == 1
    assert fuzzy.announcement is not None
    assert fuzzy.announcement.played is True


def test_unknown_and_low_confidence_fail_closed(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    runtime = VoiceRuntime(tts_bank=bank, sink=sink, player=player)

    for text in ("今天天气不错", "别了。", ""):
        result = runtime.handle_transcript(text, 1000)
        assert result.action is VoiceAction.IGNORED
        assert result.decision.executable is False
        assert result.envelope is None
        assert result.announcement is None
    assert sink.dispatched == []
    assert player.played == []

    strict_parser = IntentParser(min_confidence=0.95)
    strict_runtime = VoiceRuntime(
        tts_bank=bank, sink=sink, player=player, parser=strict_parser
    )
    low = strict_runtime.handle_transcript("爆点", 3000)
    assert low.action is VoiceAction.IGNORED
    assert low.decision.reason == "low_confidence"
    assert low.decision.executable is False
    assert sink.dispatched == []
    assert player.played == []

    configured = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        announcements=VoiceAnnouncements(unknown="请再说一遍"),
    )
    unknown = configured.handle_transcript("你好", 5000)
    assert unknown.action is VoiceAction.IGNORED
    assert unknown.decision.executable is False
    assert unknown.envelope is None
    assert sink.dispatched == []


def test_unknown_phrase_announcement_only_when_cached(tmp_path: Path) -> None:
    phrases = PHRASES + ["请再说一遍"]
    player = NullPlayer()
    bank = _bank(tmp_path, player, phrases)
    sink = FakeSink()
    configured = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        announcements=VoiceAnnouncements(unknown="请再说一遍"),
    )
    result = configured.handle_transcript("你好", 1000)
    assert result.action is VoiceAction.IGNORED
    assert result.envelope is None
    assert result.announcement is not None
    assert result.announcement.phrase == "请再说一遍"
    assert result.announcement.status is AnnouncementStatus.PLAYED
    assert player.played == [bank.get("请再说一遍")]


def test_cache_miss_fails_closed_without_play_or_network(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player, ["请确认口令"])
    sink = FakeSink()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        announcements=VoiceAnnouncements(
            clarification="未缓存的确认句", not_executable="未缓存的说明句"
        ),
    )
    result = runtime.handle_transcript("全喂我", 1000)
    assert result.action is VoiceAction.CLARIFICATION
    assert result.announcement is not None
    assert result.announcement.status is AnnouncementStatus.CACHE_MISS
    assert result.announcement.cache_hit is False
    assert result.announcement.queued is False
    assert result.announcement.played is False
    assert result.announcement.reason == "not_in_cache"
    assert result.text_response
    assert player.played == []
    assert runtime.pending_count == 0
    assert sink.dispatched == []

    # A bank that raises if play is reached proves the miss returns early.
    strict_bank = FakeBank(phrases=("请确认口令",))
    strict_bank.play_phrase = lambda *args, **kwargs: (_ for _ in ()).throw(  # type: ignore[method-assign]
        AssertionError("play_phrase must not be called on cache miss")
    )
    strict_runtime = VoiceRuntime(
        tts_bank=strict_bank,
        sink=sink,
        announcements=VoiceAnnouncements(praise=("未缓存夸奖",)),
    )
    miss = strict_runtime.announce_praise(1000)
    assert miss.status is AnnouncementStatus.CACHE_MISS
    assert miss.played is False


def test_cooldown_dedup_and_rate_limit(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=FakeSink(),
        player=player,
        cooldown_ms=1000,
        min_interval_ms=100,
        max_queue=2,
    )
    first = runtime.handle_transcript("全喂我", 1000)
    assert first.announcement is not None
    assert first.announcement.status is AnnouncementStatus.PLAYED

    same_too_soon = runtime.handle_transcript("全喂我", 1100)
    assert same_too_soon.announcement is not None
    assert same_too_soon.announcement.status is AnnouncementStatus.COOLDOWN
    assert same_too_soon.announcement.played is False

    throttled = runtime.announce_praise(2050)
    assert throttled.status is AnnouncementStatus.PLAYED  # 1050ms since last play

    # Immediate next announcement is throttled by global min_interval.
    rate_limited = runtime.announce_praise(2100)
    assert rate_limited.status is AnnouncementStatus.THROTTLED
    assert rate_limited.played is False

    praise = runtime.announce_praise(2300)
    assert praise.status is AnnouncementStatus.PLAYED
    assert praise.phrase in {"干得漂亮", "配合得好", "好球"}

    # Same praise phrase again after min_interval but inside its cooldown.
    again = runtime.announce_praise(2500, phrase=praise.phrase)
    assert again.status is AnnouncementStatus.COOLDOWN

    # Queued duplicate and queue capacity gates (flush=False).
    q1 = runtime.enqueue_announcement("请确认口令", 5000)
    assert q1.status is AnnouncementStatus.QUEUED
    dup = runtime.enqueue_announcement("请确认口令", 5000)
    assert dup.status is AnnouncementStatus.DUPLICATE_QUEUED
    q2 = runtime.enqueue_announcement("干得漂亮", 5000)
    assert q2.status is AnnouncementStatus.QUEUED
    full = runtime.enqueue_announcement("好球", 5000)
    assert full.status is AnnouncementStatus.QUEUE_FULL
    assert runtime.pending_announcements == ("请确认口令", "干得漂亮")

    played = runtime.flush_announcements(6000, max_items=1)
    assert len(played) == 1
    assert played[0].phrase == "请确认口令"
    assert played[0].status is AnnouncementStatus.PLAYED
    assert runtime.pending_announcements == ("干得漂亮",)
    second = runtime.flush_announcements(7000, max_items=1)
    assert len(second) == 1
    assert second[0].phrase == "干得漂亮"
    assert second[0].status is AnnouncementStatus.PLAYED
    assert runtime.pending_count == 0


def test_announcement_empty_no_praise_and_clock_regression(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=FakeSink(),
        player=player,
        announcements=VoiceAnnouncements(praise=()),
        min_interval_ms=0,
        cooldown_ms=1000,
    )
    assert runtime.announce("   ", 1000).status is AnnouncementStatus.EMPTY
    assert runtime.announce_praise(1000).status is AnnouncementStatus.NO_PHRASE
    assert runtime.announce("干得漂亮", 2000).status is AnnouncementStatus.PLAYED
    regression = runtime.announce("干得漂亮", 1500)
    assert regression.status is AnnouncementStatus.CLOCK_REGRESSION
    assert regression.played is False


def test_sink_dispatch_error_fails_closed_and_calls_stop_all(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink(fail_dispatch=True)
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        techniques=_verified_center_spit(),
        game_version="19.6.0",
        mode="fixture_mode",
    )
    result = runtime.handle_transcript("中吐", 1000)
    assert result.action is VoiceAction.ERROR
    assert result.envelope is not None
    assert result.envelope.intent == "center_spit"
    assert sink.stop_calls == 1
    assert any("sink.dispatch" in err for err in result.errors)
    assert runtime.pending_count == 0


def test_fake_asr_injection_and_audio_entry_points(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    asr = FakeASR("全喂我")
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        player=player,
        asr=asr,
        cooldown_ms=500,
        min_interval_ms=100,
    )
    audio_result = runtime.handle_audio(np.zeros(16000, dtype=np.float32), 16000, 1000)
    assert audio_result.action is VoiceAction.CLARIFICATION
    assert audio_result.transcript == "全喂我"
    assert audio_result.asr is not None
    assert audio_result.asr.text == "全喂我"
    assert asr.sample_calls == [(16000, 16000)]
    assert sink.dispatched == []

    file_result = runtime.handle_audio_file(Path("ignored.wav"), 3000)
    assert file_result.action is VoiceAction.CLARIFICATION
    assert asr.file_calls == ["ignored.wav"]
    assert sink.dispatched == []

    no_asr = VoiceRuntime(tts_bank=bank, sink=sink, player=player)
    with pytest.raises(VoiceRuntimeError):
        no_asr.handle_audio(np.zeros(10, dtype=np.float32), 16000, 1000)
    with pytest.raises(VoiceRuntimeError):
        no_asr.handle_audio_file(Path("x.wav"), 1000)


def test_playback_error_is_reported_not_raised(tmp_path: Path) -> None:
    sink = FakeSink()
    bank = FakeBank(phrases=("请确认口令",), fail_play=True)
    runtime = VoiceRuntime(tts_bank=bank, sink=sink)
    result = runtime.handle_transcript("全喂我", 1000)
    assert result.action is VoiceAction.CLARIFICATION
    assert result.announcement is not None
    assert result.announcement.status is AnnouncementStatus.PLAYBACK_ERROR
    assert result.announcement.played is False
    assert result.announcement.error
    assert runtime.pending_count == 0


def test_argument_validation(tmp_path: Path) -> None:
    player = NullPlayer()
    bank = _bank(tmp_path, player)
    sink = FakeSink()
    for kwargs in (
        {"cooldown_ms": -1},
        {"min_interval_ms": True},
        {"max_queue": 0},
        {"command_deadline_ms": 0},
    ):
        with pytest.raises(ValueError):
            VoiceRuntime(tts_bank=bank, sink=sink, player=player, **kwargs)
    runtime = VoiceRuntime(tts_bank=bank, sink=sink, player=player)
    for now in (-1, True, 1.5, "1000"):
        with pytest.raises(ValueError):
            runtime.handle_transcript("停", now)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        VoiceRuntime(tts_bank=bank, sink=sink, source="voice")  # type: ignore[arg-type]
