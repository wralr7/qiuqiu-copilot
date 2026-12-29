from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _path in (str(ROOT), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from qiuqiu.skills.spec import TechniqueLibrary, TechniquePhase, TechniqueSpec
from qiuqiu.speech.intents import IntentParser, IntentStatus, RoleSession
from qiuqiu.world.models import Role
from tools.voice_bench.eval_intents import evaluate

ASR_RESULTS = ROOT / "tools" / "voice_bench" / "results" / "asr_bench.json"


def _pass1_rows() -> list[dict]:
    data = json.loads(ASR_RESULTS.read_text(encoding="utf-8"))
    return [row for row in data["rows"] if row.get("pass") == 1]


ROWS = _pass1_rows()
# "别浪" -> "别了" is not a homophone (lang vs le); task card requires leaving
# it ignored/clarification rather than forcing a match.
NON_RECOVERABLE = {("retreat", "别了。")}
MISMATCH_ROWS = [
    (row["source"], row["intent"], row["expected"], row["hypothesis"])
    for row in ROWS
    if not row["exact"]
]


@pytest.fixture(scope="module")
def parser() -> IntentParser:
    return IntentParser(enable_pinyin=True)


def test_asr_bench_has_all_54_first_pass_rows() -> None:
    assert len(ROWS) == 54
    assert len(MISMATCH_ROWS) == 16
    unique_pairs = {(row[1], row[3]) for row in MISMATCH_ROWS}
    assert len(unique_pairs) == 13
    assert ("retreat", "别了。") in unique_pairs


def test_all_real_asr_rows_recovered_or_explicitly_unrecoverable(
    parser: IntentParser,
) -> None:
    raw_parser = IntentParser(enable_pinyin=False)
    for row in ROWS:
        text = row["hypothesis"]
        decision = parser.parse(text)
        raw_decision = raw_parser.parse(text)
        key = (row["intent"], text)
        if key in NON_RECOVERABLE:
            assert decision.status is IntentStatus.IGNORED
            assert decision.reason == "unknown"
            assert decision.intent_id is None
            assert decision.executable is False
            assert decision.is_stop is False
        else:
            assert decision.intent_id == row["intent"], (row, decision)
        if raw_decision.intent_id == row["intent"]:
            assert decision.intent_id == row["intent"], f"regression: {row}"
        if row["intent"] == "stop":
            assert decision.is_stop
            assert decision.priority == 100
            assert decision.executable is True
            assert decision.requires_confirmation is False
        elif decision.match_kind in ("pinyin", "pinyin_fuzzy"):
            assert decision.executable is False, (row, decision)


@pytest.mark.parametrize(
    ("source", "intent_id", "expected_text", "asr_text"),
    MISMATCH_ROWS,
)
def test_every_asr_misrecognition_regression(
    parser: IntentParser,
    source: str,
    intent_id: str,
    expected_text: str,
    asr_text: str,
) -> None:
    decision = parser.parse(asr_text)
    if (intent_id, asr_text) in NON_RECOVERABLE:
        assert decision.status is IntentStatus.IGNORED
        assert decision.executable is False
        return
    assert decision.intent_id == intent_id, (source, expected_text, asr_text, decision)
    assert decision.match_kind in ("pinyin", "pinyin_fuzzy")
    assert decision.status is not IntentStatus.IGNORED
    if intent_id in ("feed_all_to_player", "merge_to_player"):
        assert decision.status is IntentStatus.CLARIFICATION
        assert decision.execution_status == "research_only"
        assert decision.executable is False
        assert decision.requires_confirmation is True
        assert decision.confirmation_prompt


@pytest.mark.parametrize(
    ("text", "intent_id", "match_kind", "confirmation"),
    [
        ("全为我。", "feed_all_to_player", "pinyin", True),
        ("给我何求。", "merge_to_player", "pinyin", True),
        ("逆指挥。", "switch_role_commander", "pinyin", True),
        ("逆辅助。", "switch_role_support", "pinyin", True),
        ("或指挥。", "switch_role_support", "pinyin_fuzzy", True),
        ("或辅助。", "switch_role_commander", "pinyin_fuzzy", True),
        ("扯。", "retreat", "pinyin", True),
        ("毛点", "report_situation", "pinyin_fuzzy", True),
    ],
)
def test_non_stop_normalized_matches_are_confirmation_gated(
    parser: IntentParser,
    text: str,
    intent_id: str,
    match_kind: str,
    confirmation: bool,
) -> None:
    decision = parser.parse(text)
    assert decision.intent_id == intent_id
    assert decision.match_kind == match_kind
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.reason == "confirmation_required"
    assert decision.executable is False
    assert decision.requires_confirmation is confirmation
    assert decision.confirmation_prompt


def test_exact_pinyin_planned_report_stays_non_executable(parser: IntentParser) -> None:
    decision = parser.parse("爆点。")
    assert decision.intent_id == "report_situation"
    assert decision.match_kind == "pinyin"
    assert decision.status is IntentStatus.MATCHED
    assert decision.executable is False
    assert decision.reason == "planned_not_implemented"
    assert decision.requires_confirmation is False


def test_role_switch_pinyin_not_applied_but_exact_still_works(
    parser: IntentParser,
) -> None:
    session = RoleSession()
    for text in ("逆指挥。", "或辅助。"):
        decision = parser.parse(text)
        assert decision.intent_id == "switch_role_commander"
        assert decision.executable is False
        assert decision.requires_confirmation is True
        assert session.apply(decision) is Role.SOLO_ASSIST
    assert len(session.history) == 0

    exact = parser.parse("你指挥")
    assert exact.status is IntentStatus.MATCHED
    assert exact.executable is True
    assert session.apply(exact) is Role.COMMANDER
    assert len(session.history) == 1


def test_pinyin_cannot_bypass_verified_technique_gate(parser: IntentParser) -> None:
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
    library = TechniqueLibrary([technique])

    exact = parser.parse(
        "中吐", techniques=library, game_version="19.6.0", mode="fixture_mode"
    )
    assert exact.status is IntentStatus.MATCHED
    assert exact.executable is True
    assert exact.technique_verified is True

    homophone = parser.parse(
        "中图", techniques=library, game_version="19.6.0", mode="fixture_mode"
    )
    assert homophone.intent_id == "center_spit"
    assert homophone.match_kind == "pinyin"
    assert homophone.technique_verified is True
    assert homophone.status is IntentStatus.CLARIFICATION
    assert homophone.executable is False
    assert homophone.requires_confirmation is True
    assert homophone.reason == "confirmation_required"


@pytest.mark.parametrize("text", ["听", "定", "听一下", "别洞", "全厅"])
def test_stop_pinyin_and_near_homophones_stop_immediately(
    parser: IntentParser, text: str
) -> None:
    decision = parser.parse(text)
    assert decision.is_stop
    assert decision.intent_id == "stop"
    assert decision.priority == 100
    assert decision.executable is True
    assert decision.requires_confirmation is False
    assert decision.match_kind in ("pinyin", "pinyin_fuzzy")


@pytest.mark.parametrize(
    "text",
    ["听一下全为我", "全为我，停", "爆点，别动", "逆指挥然后取消", "不要全喂我"],
)
def test_stop_preempts_normalized_or_exact_commands(
    parser: IntentParser, text: str
) -> None:
    decision = parser.parse(text)
    assert decision.is_stop
    assert decision.priority == 100
    assert decision.executable is True
    assert decision.requires_confirmation is False


@pytest.mark.parametrize(
    "text",
    [
        "今天天气不错",
        "你好",
        "我们去吃饭吧",
        "随便说点什么",
        "帮我看看",
        "吃了吗",
        "情况怎么样",
        "这是什么",
        "我有点累",
        "报个点",
        "四分之一",
        "上号",
        "别了。",
        "别饿",
    ],
)
def test_unknown_text_is_ignored_fail_closed(parser: IntentParser, text: str) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.IGNORED
    assert decision.reason == "unknown"
    assert decision.intent_id is None
    assert decision.executable is False
    assert decision.is_stop is False


def test_single_char_pinyin_near_miss_is_clarification_not_execution(
    parser: IntentParser,
) -> None:
    decision = parser.parse("车")
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.intent_id == "retreat"
    assert decision.match_kind == "pinyin"
    assert decision.executable is False
    assert decision.requires_confirmation is True
    assert decision.reason == "confirmation_required"


def test_eval_script_metrics_and_safety_gates() -> None:
    payload = evaluate(ASR_RESULTS)
    counts = payload["counts"]
    assert counts["rows_total"] == 54
    assert counts["raw_intent_hits"] == 38
    assert counts["normalized_intent_hits"] == 53
    assert counts["recovered"] == 15
    assert counts["regressed"] == 0
    assert counts["stop_total"] == 9
    assert counts["raw_stop_correct"] == 9
    assert counts["normalized_stop_correct"] == 9
    assert counts["high_risk_total"] == 14
    assert counts["high_risk_gated"] == 14
    assert counts["normalized_match_rows_non_stop_executable"] == 0
    assert counts["fuzzy_non_stop_confirmation_violations"] == 0
    assert counts["unknown_fail_closed"] == counts["unknown_total"] == 13
    assert payload["gates_ok"] is True
    assert len(payload["remaining_errors"]) == 1
    assert payload["remaining_errors"][0]["asr_text"] == "别了。"
    assert payload["remaining_errors"][0]["expected_intent"] == "retreat"
