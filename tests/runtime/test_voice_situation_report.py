from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from qiuqiu.planning.situation_report import (
    PositionSpace,
    SituationReportConfig,
    SituationReporter,
)
from qiuqiu.runtime import voice_loop
from qiuqiu.runtime.voice_loop import (
    AnnouncementStatus,
    VoiceAction,
    VoiceRuntime,
)
from qiuqiu.runtime.voice_pipeline import RawSegment, VoicePipeline
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.tts_engine import NullPlayer, PlaybackResult
from qiuqiu.world.geometry import Vec2
from qiuqiu.world.models import (
    Cell,
    Entity,
    EntityKind,
    GameUiState,
    StateProviderKind,
    WorldSnapshot,
)

PHRASES = ["请确认口令", "当前只识别不执行", "干得漂亮"]


def make_cell(
    cell_id: str = "cell-1",
    x: float = 0.5,
    y: float = 0.5,
    *,
    radius: float = 10.0,
    confidence: float = 1.0,
) -> Cell:
    return Cell(
        cell_id=cell_id,
        position=Vec2(x=x, y=y),
        radius=radius,
        confidence=confidence,
    )


def make_entity(
    entity_id: str,
    kind: EntityKind,
    *,
    cells: list[Cell] | None = None,
    confidence: float = 0.9,
) -> Entity:
    return Entity(
        entity_id=entity_id,
        kind=kind,
        cells=[make_cell()] if cells is None else cells,
        confidence=confidence,
    )


def make_snapshot(
    entities: list[Entity] | None = None,
    *,
    timestamp_ms: int = 1000,
    ui_state: GameUiState = GameUiState.ALIVE,
    mode: str = "unknown",
    confidence: float = 0.9,
    provider: StateProviderKind = StateProviderKind.VISION,
    stale: bool = False,
) -> WorldSnapshot:
    return WorldSnapshot(
        timestamp_ms=timestamp_ms,
        ui_state=ui_state,
        mode=mode,
        entities=[] if entities is None else entities,
        confidence=confidence,
        provider=provider,
        stale=stale,
    )


def single_pair_snapshot(
    own_xy: tuple[float, float] = (0.5, 0.5),
    enemy_xy: tuple[float, float] = (0.75, 0.5),
    *,
    timestamp_ms: int = 1000,
    mode: str = "巨星大逃杀",
    ui_state: GameUiState = GameUiState.ALIVE,
    confidence: float = 0.9,
    stale: bool = False,
) -> WorldSnapshot:
    return make_snapshot(
        [
            make_entity(
                "own-1",
                EntityKind.OWN,
                cells=[make_cell("own-cell", own_xy[0], own_xy[1])],
            ),
            make_entity(
                "enemy-1",
                EntityKind.ENEMY,
                cells=[make_cell("enemy-cell", enemy_xy[0], enemy_xy[1])],
            ),
        ],
        timestamp_ms=timestamp_ms,
        mode=mode,
        ui_state=ui_state,
        confidence=confidence,
        stale=stale,
    )


def normalized_config(*, max_age_ms: int = 500) -> SituationReportConfig:
    return SituationReportConfig(
        max_age_ms=max_age_ms,
        position_space=PositionSpace.NORMALIZED_SCREEN,
        screen_width=1920,
        screen_height=1080,
    )


class FakeSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1


class RecordingBank:
    def __init__(self, phrases: tuple[str, ...] = tuple(PHRASES)) -> None:
        self._phrases = set(phrases)
        self.get_calls: list[str] = []
        self.play_calls: list[str] = []
        self.stop_calls = 0

    def get(self, phrase: str) -> Path | None:
        self.get_calls.append(phrase)
        return Path(f"fake/{phrase}.wav") if phrase in self._phrases else None

    def play_phrase(self, phrase: str, player=None) -> PlaybackResult:
        self.play_calls.append(phrase)
        return PlaybackResult(
            phrase=phrase,
            path=f"fake/{phrase}.wav",
            decoded_hit=True,
            prepare_ms=0.0,
            play_call_ms=0.0,
            total_ms=0.0,
            duration_s=0.1,
            player="fake",
        )

    def stop(self, player=None) -> float:
        self.stop_calls += 1
        return 0.0


def _runtime(
    *,
    provider=None,
    config: SituationReportConfig | None = None,
    sink: FakeSink | None = None,
    bank: RecordingBank | None = None,
    player: NullPlayer | None = None,
) -> tuple[VoiceRuntime, FakeSink, RecordingBank, NullPlayer]:
    sink = sink or FakeSink()
    bank = bank or RecordingBank()
    player = player or NullPlayer()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        parser=IntentParser(),
        player=player,
        cooldown_ms=0,
        min_interval_ms=0,
        situation_provider=provider,
        situation_config=config,
    )
    return runtime, sink, bank, player


# -- fresh / deterministic report text -------------------------------------


def test_fresh_snapshot_uses_situation_reporter_text_and_never_dispatches() -> None:
    snapshot = single_pair_snapshot(timestamp_ms=1000)
    config = normalized_config()
    calls: list[int] = []

    def provider() -> WorldSnapshot:
        calls.append(1)
        return snapshot

    runtime, sink, bank, player = _runtime(provider=provider, config=config)
    result = runtime.handle_transcript("报点", 1100)

    expected = SituationReporter(config).report(snapshot, 1100).text
    assert result.action is VoiceAction.INFO
    assert result.decision.intent_id == "report_situation"
    assert result.decision.execution_status == "planned"
    assert result.decision.executable is False
    assert result.envelope is None
    assert result.text_response == expected
    assert "模式：巨星大逃杀" in result.text_response
    assert "不能据此判定存活或安全" in result.text_response
    assert "当前只识别不执行" not in result.text_response
    assert result.announcement is None
    assert result.asr is None
    assert sink.dispatched == []
    assert sink.stop_calls == 0
    assert bank.get_calls == []
    assert bank.play_calls == []
    assert player.played == []
    assert len(calls) == 1
    assert result.text_response != (result.decision.response_text or "")


@pytest.mark.parametrize("phrase", ["报点", "现在什么情况", "周围有人吗", "报情况"])
def test_report_situation_aliases_route_to_situation_text(phrase: str) -> None:
    snapshot = single_pair_snapshot(timestamp_ms=1000)
    config = normalized_config()
    runtime, sink, bank, player = _runtime(
        provider=lambda: snapshot, config=config
    )
    result = runtime.handle_transcript(phrase, 1100)
    expected = SituationReporter(config).report(snapshot, 1100).text
    assert result.action is VoiceAction.INFO
    assert result.decision.intent_id == "report_situation"
    assert result.text_response == expected
    assert result.announcement is None
    assert sink.dispatched == []
    assert bank.play_calls == []
    assert player.played == []


def test_now_ms_is_passed_to_reporter_for_freshness() -> None:
    snapshot = single_pair_snapshot(timestamp_ms=1000)
    config = normalized_config(max_age_ms=500)
    runtime, _sink, _bank, _player = _runtime(
        provider=lambda: snapshot, config=config
    )
    fresh = runtime.handle_transcript("报点", 1200)
    stale = runtime.handle_transcript("报点", 1600)
    reporter = SituationReporter(config)
    assert fresh.text_response == reporter.report(snapshot, 1200).text
    assert stale.text_response == reporter.report(snapshot, 1600).text
    assert "模式：" in fresh.text_response
    assert "已过期" in stale.text_response
    assert "超过最大时效500毫秒" in stale.text_response
    assert "模式：" not in stale.text_response


# -- provider unavailable / failing / invalid ------------------------------


def test_without_provider_returns_safe_unavailable_text() -> None:
    runtime, sink, bank, player = _runtime(provider=None)
    result = runtime.handle_transcript("报点", 1000)
    assert result.action is VoiceAction.INFO
    assert result.decision.intent_id == "report_situation"
    assert result.decision.executable is False
    assert result.text_response == voice_loop.SITUATION_NO_PROVIDER_TEXT
    assert "无法报点" in result.text_response
    assert result.announcement is None
    assert sink.dispatched == []
    assert bank.get_calls == []
    assert bank.play_calls == []
    assert player.played == []


def test_provider_none_and_invalid_returns_are_safe() -> None:
    holder: dict[str, object] = {"value": None}
    runtime, sink, _bank, _player = _runtime(provider=lambda: holder["value"])
    missing = runtime.handle_transcript("报点", 1000)
    assert missing.action is VoiceAction.INFO
    assert missing.text_response == voice_loop.SITUATION_NO_SNAPSHOT_TEXT
    assert "无法报点" in missing.text_response

    for invalid in (object(), {"not": "a snapshot"}, "text"):
        holder["value"] = invalid
        result = runtime.handle_transcript("报点", 1000)
        assert result.action is VoiceAction.INFO
        assert result.text_response == voice_loop.SITUATION_INVALID_SNAPSHOT_TEXT
        assert "无法报点" in result.text_response
    assert sink.dispatched == []
    assert sink.stop_calls == 0


def test_provider_exception_is_swallowed_without_leaking_details_and_recovers() -> None:
    snapshot = single_pair_snapshot(timestamp_ms=1000)
    config = normalized_config()
    state = {"fail": True}

    def provider() -> WorldSnapshot:
        if state["fail"]:
            raise RuntimeError("secret-token-xyz provider boom")
        return snapshot

    runtime, sink, _bank, _player = _runtime(provider=provider, config=config)
    failed = runtime.handle_transcript("报点", 1100)
    assert failed.action is VoiceAction.INFO
    assert failed.text_response == voice_loop.SITUATION_PROVIDER_ERROR_TEXT
    assert "secret-token-xyz" not in failed.text_response
    assert "boom" not in failed.text_response
    assert "RuntimeError" not in failed.text_response
    assert sink.dispatched == []

    state["fail"] = False
    recovered = runtime.handle_transcript("报点", 1200)
    assert recovered.text_response == SituationReporter(config).report(
        snapshot, 1200
    ).text
    assert sink.dispatched == []


def test_reporter_exception_returns_safe_text(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = single_pair_snapshot(timestamp_ms=1000)

    class BoomReporter:
        def report(self, snapshot: WorldSnapshot, now_ms: int):
            raise RuntimeError("reporter boom secret")

    runtime, sink, _bank, _player = _runtime(provider=lambda: snapshot)
    monkeypatch.setattr(runtime, "_situation_reporter", BoomReporter())
    result = runtime.handle_transcript("报点", 1100)
    assert result.action is VoiceAction.INFO
    assert result.text_response == voice_loop.SITUATION_REPORT_ERROR_TEXT
    assert "reporter boom" not in result.text_response
    assert sink.dispatched == []


# -- M5B fail-closed snapshot texts ----------------------------------------


def test_stale_flag_future_timestamp_and_age_exceeded_use_m5b_texts() -> None:
    config = normalized_config(max_age_ms=500)
    reporter = SituationReporter(config)
    cases = [
        (single_pair_snapshot(timestamp_ms=1000, stale=True), 1100),
        (single_pair_snapshot(timestamp_ms=5000), 1000),
        (single_pair_snapshot(timestamp_ms=1000), 1700),
    ]
    for snapshot, now_ms in cases:
        runtime, sink, _bank, _player = _runtime(
            provider=lambda snap=snapshot: snap, config=config
        )
        result = runtime.handle_transcript("报点", now_ms)
        expected = reporter.report(snapshot, now_ms).text
        assert result.action is VoiceAction.INFO
        assert result.text_response == expected
        assert "当前局势已过期" in result.text_response or "当前局势未知" in result.text_response
        assert "画面内可见：" not in result.text_response
        assert sink.dispatched == []
        assert result.decision.executable is False


def test_unknown_ui_and_low_confidence_use_m5b_fail_closed_texts() -> None:
    config = normalized_config()
    reporter = SituationReporter(config)
    unknown_ui = single_pair_snapshot(
        timestamp_ms=1000, ui_state=GameUiState.UNKNOWN
    )
    low_confidence = single_pair_snapshot(timestamp_ms=1000, confidence=0.3)
    for snapshot, marker in (
        (unknown_ui, "界面状态未知"),
        (low_confidence, "低于阈值0.60"),
    ):
        runtime, sink, _bank, _player = _runtime(
            provider=lambda snap=snapshot: snap, config=config
        )
        result = runtime.handle_transcript("报点", 1100)
        expected = reporter.report(snapshot, 1100).text
        assert result.action is VoiceAction.INFO
        assert result.text_response == expected
        assert marker in result.text_response
        assert "画面内可见：" not in result.text_response
        assert sink.dispatched == []
        assert sink.stop_calls == 0


def test_empty_entity_fresh_snapshot_is_truthful_read_only() -> None:
    snapshot = make_snapshot([], timestamp_ms=1000, mode="unknown")
    config = normalized_config()
    runtime, sink, _bank, _player = _runtime(
        provider=lambda: snapshot, config=config
    )
    result = runtime.handle_transcript("报点", 1100)
    expected = SituationReporter(config).report(snapshot, 1100).text
    assert result.action is VoiceAction.INFO
    assert result.text_response == expected
    assert "画面内未检测到可见实体" in result.text_response
    assert "模式未知" in result.text_response
    assert "不能据此判定存活或安全" in result.text_response
    assert sink.dispatched == []
    assert result.envelope is None


# -- stop priority / other intents unchanged -------------------------------


@pytest.mark.parametrize("stop_phrase", ["停", "取消", "别动"])
def test_stop_preempts_and_never_calls_situation_provider(stop_phrase: str) -> None:
    provider_calls: list[int] = []

    def provider() -> WorldSnapshot:
        provider_calls.append(1)
        return single_pair_snapshot(timestamp_ms=1000)

    runtime, sink, bank, player = _runtime(
        provider=provider, config=normalized_config()
    )
    first = runtime.enqueue_announcement("请确认口令", 100)
    second = runtime.enqueue_announcement("当前只识别不执行", 120)
    assert first.status is AnnouncementStatus.QUEUED
    assert second.status is AnnouncementStatus.QUEUED
    assert runtime.pending_count == 2

    result = runtime.handle_transcript(stop_phrase, 200)
    assert result.action is VoiceAction.STOP
    assert result.queue_cleared == 2
    assert runtime.pending_count == 0
    assert runtime.pending_announcements == ()
    assert result.sink_stopped is True
    assert result.tts_stopped is True
    assert result.envelope is None
    assert result.announcement is None
    assert provider_calls == []
    assert sink.dispatched == []
    assert sink.stop_calls == 1
    assert bank.stop_calls == 1
    assert bank.play_calls == []
    assert player.played == []


def test_other_intents_clarification_and_research_paths_unchanged() -> None:
    provider_calls: list[int] = []

    def provider() -> WorldSnapshot:
        provider_calls.append(1)
        return single_pair_snapshot(timestamp_ms=1000)

    runtime, sink, bank, _player = _runtime(
        provider=provider, config=normalized_config()
    )

    clarification = runtime.handle_transcript("全喂我", 100)
    assert clarification.action is VoiceAction.CLARIFICATION
    assert clarification.decision.intent_id == "feed_all_to_player"
    assert clarification.decision.executable is False
    assert clarification.announcement is not None
    assert clarification.announcement.phrase == "请确认口令"
    assert bank.play_calls == ["请确认口令"]
    assert provider_calls == []
    assert sink.dispatched == []

    research = runtime.handle_transcript("中吐", 200)
    assert research.action is VoiceAction.INFO
    assert research.decision.intent_id == "center_spit"
    assert research.decision.executable is False
    assert research.announcement is not None
    assert research.announcement.phrase == "当前只识别不执行"
    assert bank.play_calls == ["请确认口令", "当前只识别不执行"]
    assert provider_calls == []
    assert sink.dispatched == []

    dispatched = runtime.handle_transcript("你辅助", 300)
    assert dispatched.action is VoiceAction.DISPATCH
    assert dispatched.decision.intent_id == "switch_role_support"
    assert len(sink.dispatched) == 1
    assert sink.dispatched[0].intent == "switch_role_support"
    assert provider_calls == []

    report = runtime.handle_transcript("报点", 1100)
    assert report.action is VoiceAction.INFO
    assert report.text_response == SituationReporter(normalized_config()).report(
        single_pair_snapshot(timestamp_ms=1000), 1100
    ).text
    assert provider_calls == [1]
    assert len(sink.dispatched) == 1


def test_report_situation_never_uses_decision_response_or_generic_tts() -> None:
    snapshot = single_pair_snapshot(timestamp_ms=1000)
    runtime, sink, bank, player = _runtime(
        provider=lambda: snapshot, config=normalized_config()
    )
    result = runtime.handle_transcript("报点", 1100)
    assert result.announcement is None
    assert bank.get_calls == []
    assert bank.play_calls == []
    assert player.played == []
    assert player.stop_calls == 0
    assert result.text_response != (result.decision.response_text or "")
    assert "当前只识别不执行" not in result.text_response
    assert result.decision.executable is False
    assert result.decision.execution_status == "planned"
    assert sink.dispatched == []


def test_invalid_constructor_arguments_raise() -> None:
    sink = FakeSink()
    bank = RecordingBank()
    with pytest.raises(TypeError, match="situation_provider"):
        VoiceRuntime(
            tts_bank=bank,
            sink=sink,
            situation_provider="not-callable",  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError):
        VoiceRuntime(
            tts_bank=bank,
            sink=sink,
            situation_config="not-a-config",  # type: ignore[arg-type]
        )
    config = normalized_config()
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        situation_provider=lambda: None,
        situation_config=config,
    )
    assert runtime.situation_config == config
    assert runtime.situation_provider is not None


class _ScriptedVAD:
    def __init__(self, segments: list[RawSegment]) -> None:
        self._segments = list(segments)
        self._emitted = False
        self.pending_samples = 0

    def push(self, samples: np.ndarray) -> list[RawSegment]:
        if not self._emitted:
            self._emitted = True
            return list(self._segments)
        return []

    def flush(self) -> list[RawSegment]:
        return []

    def reset(self) -> None:
        self.pending_samples = 0


class _FakeASR:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def recognize_samples(self, samples, sample_rate: int = 16000) -> ASRResult:
        self.calls += 1
        return ASRResult(
            text=self.text,
            raw_text=self.text,
            latency_ms=1.0,
            wall_ms=1.0,
            audio_duration_s=0.1,
            rtf=0.01,
        )


def test_pipeline_routes_report_situation_to_m5b_text_without_dispatch() -> None:
    snapshot = single_pair_snapshot(timestamp_ms=0)
    config = normalized_config(max_age_ms=5000)
    runtime, sink, bank, player = _runtime(
        provider=lambda: snapshot, config=config
    )
    segment = RawSegment(
        start_sample=0,
        end_sample=320,
        ready_at_sample=320,
        samples=np.ones(320, dtype=np.float32),
    )
    asr = _FakeASR("报点")
    pipeline = VoicePipeline(
        vad=_ScriptedVAD([segment]),
        asr=asr,
        runtime=runtime,
        segment_padding_ms=0,
        enable_stop_recheck=False,
    )
    results = pipeline.feed(np.zeros(320, dtype=np.float32), 16000, 500)
    assert len(results) == 1
    assert results[0].error is None
    voice = results[0].voice_result
    assert voice is not None
    assert voice.action is VoiceAction.INFO
    assert voice.decision.intent_id == "report_situation"
    assert voice.decision.executable is False
    assert voice.text_response == SituationReporter(config).report(
        snapshot, 500
    ).text
    assert voice.announcement is None
    assert asr.calls == 1
    assert sink.dispatched == []
    assert sink.stop_calls == 0
    assert bank.play_calls == []
    assert player.played == []
