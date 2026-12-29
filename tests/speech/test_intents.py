from collections import defaultdict

import pytest

from qiuqiu.skills.spec import TechniqueLibrary, TechniquePhase, TechniqueSpec
from qiuqiu.speech.intents import (
    CommandCatalog,
    CommandValidationError,
    IntentParser,
    IntentStatus,
    RoleSession,
    normalize_command_text,
)
from qiuqiu.world.models import Role


@pytest.fixture(scope="module")
def parser() -> IntentParser:
    return IntentParser(enable_pinyin=False)


@pytest.fixture(scope="module")
def catalog(parser: IntentParser) -> CommandCatalog:
    return parser.catalog


def test_normalize_text_is_deterministic() -> None:
    assert normalize_command_text(" 停 ！") == "停"
    assert normalize_command_text("　全　喂　我？！") == "全喂我"
    assert normalize_command_text("ＭＯＶＥ") == "move"
    assert normalize_command_text("，。！？ \t\n") == ""
    assert normalize_command_text("") == ""
    assert normalize_command_text(None) == ""  # type: ignore[arg-type]


def test_catalog_contract(catalog: CommandCatalog) -> None:
    assert len(catalog) == 23
    assert sum(len(spec.aliases) for spec in catalog) == 80
    assert catalog.stop.id == "stop"
    assert catalog.stop.priority == 100
    assert all(spec.priority < catalog.stop.priority for spec in catalog if spec.id != "stop")
    ids = [spec.id for spec in catalog]
    assert len(ids) == len(set(ids))
    assert {spec.execution_status for spec in catalog} <= {
        "project_rule",
        "planned",
        "research_only",
    }
    assert catalog.version == 2
    assert "default" in catalog.ambiguity_policy


def test_every_alias_maps_to_its_intent_or_reports_ambiguity(
    parser: IntentParser, catalog: CommandCatalog
) -> None:
    owners: dict[str, set[str]] = defaultdict(set)
    for spec in catalog:
        for alias in spec.aliases:
            owners[normalize_command_text(alias)].add(spec.id)

    checked = 0
    for spec in catalog:
        for alias in spec.aliases:
            decision = parser.parse(alias)
            checked += 1
            norm = normalize_command_text(alias)
            assert decision.status is not IntentStatus.IGNORED, (spec.id, alias, decision.reason)
            assert decision.normalized_text == norm
            if len(owners[norm]) == 1:
                assert decision.intent_id == spec.id, (spec.id, alias, decision.intent_id)
            else:
                assert decision.status is IntentStatus.CLARIFICATION
                assert decision.reason == "ambiguous"
                assert decision.executable is False
                assert spec.id in decision.candidate_intents
                assert set(decision.candidate_intents) == owners[norm]
    assert checked == 80


@pytest.mark.parametrize(
    "text",
    [
        "停",
        "停下",
        "别动",
        "取消",
        "不要",
        "收手",
        "全停",
        "停！",
        " 停 ！",
        "帮我停一下",
        "不要分身",
        "全喂我，停",
        "你指挥然后取消",
        "先别动啊",
        "停下吧，不要分",
    ],
)
def test_stop_preempts_and_is_always_executable(parser: IntentParser, text: str) -> None:
    decision = parser.parse(text)
    assert decision.is_stop
    assert decision.status is IntentStatus.MATCHED
    assert decision.intent_id == "stop"
    assert decision.priority == 100
    assert decision.executable is True
    assert decision.requires_confirmation is False
    assert decision.reason == "stop_preempt"
    assert decision.matched_alias in {
        "停",
        "停下",
        "别动",
        "取消",
        "不要",
        "收手",
        "全停",
    }


@pytest.mark.parametrize(
    ("text", "intent_id"),
    [
        ("全喂我", "feed_all_to_player"),
        ("给我合球", "merge_to_player"),
        ("跟着我", "follow"),
        ("贴着我", "follow"),
        ("分身", "split_attack"),
        ("钩球", "four_quarter_hook"),
        ("四分中合", "four_quarter_center_merge"),
        ("四方四分", "four_way_center_merge"),
        ("直线四分", "straight_four_center_merge"),
        ("八分中和", "eight_part_center_merge"),
        ("三角侧合", "triangle_side_merge"),
    ],
)
def test_confirmation_required_commands_never_execute(
    parser: IntentParser, text: str, intent_id: str
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.intent_id == intent_id
    assert decision.executable is False
    assert decision.requires_confirmation is True
    assert decision.confirmation_prompt
    assert decision.response_text


@pytest.mark.parametrize(
    ("text", "candidate_ids"),
    [
        ("四方四分中合", {"four_quarter_center_merge", "four_way_center_merge"}),
        ("直线四分中合", {"four_quarter_center_merge", "straight_four_center_merge"}),
        ("八分中合", {"four_quarter_center_merge", "eight_part_center_merge"}),
    ],
)
def test_alias_collisions_return_clarification_not_random_choice(
    parser: IntentParser, text: str, candidate_ids: set[str]
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.intent_id is None
    assert decision.reason == "ambiguous"
    assert decision.executable is False
    assert decision.confidence < 1.0
    assert set(decision.candidate_intents) == candidate_ids
    assert "请确认" in (decision.response_text or "")


@pytest.mark.parametrize("text", ["四分中合", "四分中和"])
def test_aggregate_merge_command_requires_technique_disambiguation(
    parser: IntentParser, text: str
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.intent_id == "four_quarter_center_merge"
    assert decision.reason == "technique_disambiguation_required"
    assert decision.executable is False
    assert set(decision.candidate_intents) == {
        "straight_four_center_merge",
        "four_way_center_merge",
        "eight_part_center_merge",
        "triangle_side_merge",
    }


@pytest.mark.parametrize(
    ("text", "intent_id", "proposed_role"),
    [
        ("你跟随", "switch_role_support", Role.SUPPORT),
        ("你带队", "switch_role_commander", Role.COMMANDER),
        ("先走", "retreat", None),
    ],
)
def test_alias_level_ambiguities_require_confirmation(
    parser: IntentParser, text: str, intent_id: str, proposed_role: Role | None
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.CLARIFICATION
    assert decision.intent_id == intent_id
    assert decision.reason == "confirmation_required"
    assert decision.requires_confirmation is True
    assert decision.executable is False
    assert decision.role is proposed_role


@pytest.mark.parametrize(
    ("text", "intent_id", "role"),
    [
        ("你辅助", "switch_role_support", Role.SUPPORT),
        ("你来辅助", "switch_role_support", Role.SUPPORT),
        ("我指挥", "switch_role_support", Role.SUPPORT),
        ("你指挥", "switch_role_commander", Role.COMMANDER),
        ("你来指挥", "switch_role_commander", Role.COMMANDER),
        ("我辅助", "switch_role_commander", Role.COMMANDER),
    ],
)
def test_explicit_role_switch_is_matched_and_local_only(
    parser: IntentParser, text: str, intent_id: str, role: Role
) -> None:
    decision = parser.parse(text)
    assert decision.status is IntentStatus.MATCHED
    assert decision.intent_id == intent_id
    assert decision.role is role
    assert decision.executable is True
    assert decision.reason == "role_switch"
    assert decision.requires_confirmation is False


def test_role_session_applies_only_matched_explicit_switches(parser: IntentParser) -> None:
    session = RoleSession()
    assert session.current is Role.SOLO_ASSIST

    support = parser.parse("你辅助")
    assert session.apply(support) is Role.SUPPORT
    assert len(session.history) == 1
    assert session.history[0].from_role is Role.SOLO_ASSIST
    assert session.history[0].to_role is Role.SUPPORT
    assert session.history[0].intent_id == "switch_role_support"

    assert session.apply(parser.parse("你带队")) is Role.SUPPORT
    assert session.apply(parser.parse("停")) is Role.SUPPORT
    assert session.apply(parser.parse("四分中合")) is Role.SUPPORT
    assert len(session.history) == 1

    commander = parser.parse("你指挥")
    assert session.apply(commander) is Role.COMMANDER
    assert len(session.history) == 2
    assert session.history[1].from_role is Role.SUPPORT
    assert session.history[1].to_role is Role.COMMANDER


def test_research_only_commands_are_never_executable_with_real_catalog(
    parser: IntentParser, catalog: CommandCatalog
) -> None:
    checked = 0
    for spec in catalog:
        if spec.execution_status != "research_only":
            continue
        for alias in spec.aliases:
            decision = parser.parse(alias)
            assert decision.executable is False, (spec.id, alias)
            assert decision.technique_verified is not True
            checked += 1
    assert checked > 0


def test_unverified_skill_explanation(parser: IntentParser) -> None:
    decision = parser.parse("中吐")
    assert decision.status is IntentStatus.MATCHED
    assert decision.intent_id == "center_spit"
    assert decision.executable is False
    assert decision.technique_id == "center_spit"
    assert decision.technique_verified is False
    assert decision.reason == "technique_not_verified"
    assert "尚未" in (decision.response_text or "")

    hook = parser.parse("钩球")
    assert hook.status is IntentStatus.CLARIFICATION
    assert hook.intent_id == "four_quarter_hook"
    assert hook.requires_confirmation is True
    assert hook.executable is False
    assert hook.technique_id == "four_quarter_hook"
    assert hook.technique_verified is False
    assert "尚未" in (hook.response_text or "")

    feed = parser.parse("全喂我")
    assert feed.status is IntentStatus.CLARIFICATION
    assert feed.technique_id is None
    assert feed.technique_verified is None
    assert "尚未绑定" in (feed.response_text or "")


def test_verified_fixture_technique_becomes_executable_for_exact_version_and_mode() -> None:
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
    parser = IntentParser(enable_pinyin=False)

    verified = parser.parse(
        "中吐", techniques=library, game_version="19.6.0", mode="fixture_mode"
    )
    assert verified.status is IntentStatus.MATCHED
    assert verified.technique_verified is True
    assert verified.executable is True
    assert verified.reason == "ok"

    wrong_mode = parser.parse(
        "中吐", techniques=library, game_version="19.6.0", mode="other_mode"
    )
    assert wrong_mode.technique_verified is False
    assert wrong_mode.executable is False
    assert wrong_mode.reason == "technique_not_verified"

    wrong_version = parser.parse(
        "中吐", techniques=library, game_version="19.5.0", mode="fixture_mode"
    )
    assert wrong_version.technique_verified is False
    assert wrong_version.executable is False

    without_library = parser.parse("中吐", game_version="19.6.0", mode="fixture_mode")
    assert without_library.technique_verified is False
    assert without_library.executable is False

    # Confirmation remains mandatory for risky commands even if the card is verified.
    split_fixture = TechniqueSpec(
        id="split",
        name="fixture verified split",
        evidence_level="tested",
        verified_for_version=["19.6.0"],
        modes=["fixture_mode"],
        preconditions=["fixture precondition"],
        phases=[TechniquePhase(step="fixture step", detail="fixture detail")],
        timings={"stage_ms": 100},
        success=["fixture success"],
        failures=["fixture failure"],
        sources=["TEST-FIXTURE"],
    )
    split_library = TechniqueLibrary([split_fixture])
    split = parser.parse(
        "分身", techniques=split_library, game_version="19.6.0", mode="fixture_mode"
    )
    assert split.technique_verified is True
    assert split.status is IntentStatus.CLARIFICATION
    assert split.executable is False
    assert split.requires_confirmation is True


def test_unknown_empty_and_non_string_inputs(parser: IntentParser) -> None:
    unknown = parser.parse("今天天气不错")
    assert unknown.status is IntentStatus.IGNORED
    assert unknown.reason == "unknown"
    assert unknown.confidence == 0.0
    assert unknown.intent_id is None
    assert unknown.candidate_intents == []

    empty = parser.parse("，。！？ ")
    assert empty.status is IntentStatus.IGNORED
    assert empty.reason == "empty"
    assert empty.confidence == 0.0

    assert parser.parse("").reason == "empty"
    assert parser.parse(None).reason == "empty"  # type: ignore[arg-type]


def test_pinyin_fallback_is_optional_and_confidence_gated() -> None:
    def fake_pinyin(text: str) -> str:
        return {
            "停": "ting",
            "听": "ting",
            "报点": "baodian",
            "报典": "baodian",
        }.get(text, text)

    fallback = IntentParser(min_confidence=0.75, pinyin_key=fake_pinyin)

    stop_decision = fallback.parse("听")
    assert stop_decision.is_stop
    assert stop_decision.match_kind == "pinyin"
    assert stop_decision.confidence == 0.8

    report = fallback.parse("报典")
    assert report.status is IntentStatus.MATCHED
    assert report.intent_id == "report_situation"
    assert report.match_kind == "pinyin"
    assert report.confidence == 0.8
    assert report.executable is False
    assert report.reason == "planned_not_implemented"

    strict = IntentParser(min_confidence=0.95, pinyin_key=fake_pinyin)
    low = strict.parse("报典")
    assert low.status is IntentStatus.IGNORED
    assert low.reason == "low_confidence"
    assert low.confidence == 0.8
    assert low.candidate_intents == ["report_situation"]

    # Stop remains fail-safe even under a high threshold.
    assert strict.parse("听").is_stop

    substring_low = strict.parse("报点吧")
    assert substring_low.status is IntentStatus.IGNORED
    assert substring_low.reason == "low_confidence"
    assert substring_low.confidence == 0.9


def test_disabled_pinyin_does_not_guess_homophones() -> None:
    def fake_pinyin(text: str) -> str:
        return {"听": "ting", "停": "ting"}.get(text, text)

    no_pinyin = IntentParser(enable_pinyin=False, pinyin_key=fake_pinyin)
    decision = no_pinyin.parse("听")
    assert decision.status is IntentStatus.IGNORED
    assert decision.reason == "unknown"


def test_invalid_command_yaml_is_rejected(tmp_path: object) -> None:
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    duplicate_path = tmp_path / "duplicate_commands.yaml"
    duplicate_path.write_text(
        """version: 2
intents:
  - id: stop
    priority: 100
    aliases: [停]
    target: none
    confirmation_required: false
    execution_status: project_rule
    description: stop
  - id: stop
    priority: 50
    aliases: [再停]
    target: none
    confirmation_required: false
    execution_status: planned
    description: duplicate
""",
        encoding="utf-8",
    )
    with pytest.raises(CommandValidationError, match="duplicate command intent id"):
        CommandCatalog.from_yaml(duplicate_path)

    priority_path = tmp_path / "priority_commands.yaml"
    priority_path.write_text(
        """version: 2
intents:
  - id: stop
    priority: 50
    aliases: [停]
    target: none
    confirmation_required: false
    execution_status: project_rule
    description: stop
  - id: other
    priority: 60
    aliases: [别的]
    target: none
    confirmation_required: false
    execution_status: planned
    description: other
""",
        encoding="utf-8",
    )
    with pytest.raises(CommandValidationError, match="strictly highest priority"):
        CommandCatalog.from_yaml(priority_path)
