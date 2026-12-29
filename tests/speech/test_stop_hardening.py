from __future__ import annotations

import pytest

from qiuqiu.speech.intents import IntentParser, IntentStatus, RoleSession
from qiuqiu.world.models import Role


@pytest.fixture(scope="module")
def parser() -> IntentParser:
    return IntentParser()


@pytest.mark.parametrize(
    ("text", "matched_alias"),
    [
        ("交。", "取消"),
        ("消。", "取消"),
        ("笑。", "取消"),
        ("销。", "取消"),
        ("要。", "不要"),
        ("下。", "停下"),
        ("动。", "别动"),
        ("手。", "收手"),
    ],
)
def test_stop_fragment_protection_triggers_only_conservative_stop(
    parser: IntentParser, text: str, matched_alias: str
) -> None:
    decision = parser.parse(text)
    assert decision.is_stop
    assert decision.intent_id == "stop"
    assert decision.priority == 100
    assert decision.executable is True
    assert decision.requires_confirmation is False
    assert decision.match_kind == "stop_fragment"
    assert decision.matched_alias == matched_alias
    assert decision.normalized_text == text.rstrip("。")


@pytest.mark.parametrize(
    ("text", "intent_id"),
    [
        ("跑", "retreat"),
        ("撤", "retreat"),
        ("退", "retreat"),
        ("上", "split_attack"),
    ],
)
def test_stop_fragment_never_hijacks_exact_non_stop_aliases(
    parser: IntentParser, text: str, intent_id: str
) -> None:
    decision = parser.parse(text)
    assert not decision.is_stop
    assert decision.intent_id == intent_id
    assert decision.executable is False


@pytest.mark.parametrize("text", ["好。", "可。", "对。", "会。", "别。", "交给我"])
def test_stop_fragment_negative_unknowns_are_not_stop(
    parser: IntentParser, text: str
) -> None:
    decision = parser.parse(text)
    assert not decision.is_stop
    assert decision.intent_id != "stop"
    assert decision.executable is False


def test_stop_fragment_protection_can_be_disabled_and_requires_pinyin() -> None:
    disabled = IntentParser(enable_stop_fragment_protection=False)
    assert not disabled.parse("交。").is_stop
    assert disabled.parse("交。").status is IntentStatus.IGNORED
    assert disabled.parse("取消。").is_stop

    no_pinyin = IntentParser(enable_pinyin=False)
    assert not no_pinyin.parse("交。").is_stop
    assert no_pinyin.parse("交。").status is IntentStatus.IGNORED


@pytest.mark.parametrize(
    ("text", "intent_id", "match_kind", "normalized_text"),
    [
        ("全为我全为我。", "feed_all_to_player", "repeat_pinyin", "全为我全为我"),
        (
            "全为我全为我全为我",
            "feed_all_to_player",
            "repeat_pinyin",
            "全为我全为我全为我",
        ),
        ("顶给我顶给我。", "feed_all_to_player", "repeat_exact", "顶给我顶给我"),
        ("给我何求给我何求。", "merge_to_player", "repeat_pinyin", "给我何求给我何求"),
        ("爆点爆点。", "report_situation", "repeat_pinyin", "爆点爆点"),
        ("逆指挥逆指挥。", "switch_role_commander", "repeat_pinyin", "逆指挥逆指挥"),
        ("跑跑。", "retreat", "repeat_exact", "跑跑"),
        ("扯扯。", "retreat", "repeat_pinyin", "扯扯"),
    ],
)
def test_repeat_folding_recovers_repeated_aliases_but_requires_confirmation(
    parser: IntentParser,
    text: str,
    intent_id: str,
    match_kind: str,
    normalized_text: str,
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.reason == "confirmation_required"
    assert decision.intent_id == intent_id
    assert decision.match_kind == match_kind
    assert decision.normalized_text == normalized_text
    assert decision.executable is False
    assert decision.requires_confirmation is True
    assert decision.confirmation_prompt
    assert decision.response_text


def test_repeated_exact_role_switch_requires_confirmation_not_apply(
    parser: IntentParser,
) -> None:
    repeated = parser.parse("你辅助你辅助")
    assert repeated.status is IntentStatus.CLARIFICATION
    assert repeated.intent_id == "switch_role_support"
    assert repeated.match_kind == "repeat_exact"
    assert repeated.executable is False
    assert repeated.requires_confirmation is True

    session = RoleSession()
    assert session.apply(repeated) is Role.SOLO_ASSIST
    assert session.history == ()

    exact = parser.parse("你辅助")
    assert exact.status is IntentStatus.MATCHED
    assert exact.executable is True
    assert session.apply(exact) is Role.SUPPORT
    assert len(session.history) == 1


@pytest.mark.parametrize("text", ["停停", "停停停", "取消取消", "不要不要"])
def test_repeated_stop_phrases_remain_immediate_stop(
    parser: IntentParser, text: str
) -> None:
    decision = parser.parse(text)
    assert decision.is_stop
    assert decision.intent_id == "stop"
    assert decision.priority == 100
    assert decision.executable is True
    assert decision.requires_confirmation is False
    assert decision.match_kind == "repeat_exact"


@pytest.mark.parametrize("text", ["哈哈", "谢谢谢谢", "好好好好", "别了别了", "别饿别饿"])
def test_repeat_folding_does_not_invent_matches_for_unknown_repeats(
    parser: IntentParser, text: str
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.IGNORED
    assert decision.reason == "unknown"
    assert decision.intent_id is None
    assert decision.executable is False
    assert decision.is_stop is False


def test_repeat_folding_only_applies_to_whole_utterance() -> None:
    parser = IntentParser()
    # A trailing particle makes it no longer exact whole-utterance repetition.
    decision = parser.parse("全为我全为我吧")
    assert decision.status is IntentStatus.IGNORED
    assert decision.intent_id is None
    assert decision.executable is False

    disabled = IntentParser(enable_repeat_folding=False)
    assert disabled.parse("全为我全为我。").status is IntentStatus.IGNORED
    assert disabled.parse("全为我全为我。").intent_id is None


def test_repeat_folding_respects_min_confidence_and_pinyin_toggle() -> None:
    strict = IntentParser(min_confidence=0.95)
    low = strict.parse("全为我全为我。")
    assert low.status is IntentStatus.IGNORED
    assert low.reason == "low_confidence"
    assert low.executable is False

    no_pinyin = IntentParser(enable_pinyin=False)
    assert no_pinyin.parse("全为我全为我。").status is IntentStatus.IGNORED
    exact = no_pinyin.parse("顶给我顶给我")
    assert exact.intent_id == "feed_all_to_player"
    assert exact.status is IntentStatus.CLARIFICATION
    assert exact.requires_confirmation is True
    assert exact.executable is False
