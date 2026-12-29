import copy
from pathlib import Path

import pytest
import yaml

from qiuqiu.skills.spec import load_techniques
from tools.knowledge.validate_terms import (
    DEFAULT_NOTES_PATH,
    DEFAULT_SOURCE_REGISTER_PATH,
    DEFAULT_TECHNIQUES_PATH,
    DEFAULT_TERMS_PATH,
    SOURCE_ID,
    TermValidationError,
    extract_source_terms,
    validate_documents,
    validate_terms,
)

ORIGINAL_TECHNIQUE_IDS = {
    "move",
    "stop",
    "split",
    "spit",
    "center_spit",
    "straight_four_center_merge",
    "four_way_center_merge",
    "eight_part_center_merge",
    "triangle_side_merge",
    "rotation_merge",
    "four_quarter_hook",
    "outer_wrap",
    "bow_arrow",
    "side_expand",
    "mother_body",
    "flower_mother_body",
    "launch",
    "side_launch",
    "teleport_launch",
    "hidden_launch",
    "cannon",
    "immortal_guide",
    "shooting",
    "fixed_point_spit",
    "snake_hand",
    "ball_lock",
}
NEW_TECHNIQUE_IDS = {"cross_spit", "spike_scatter"}


@pytest.fixture(scope="module")
def terms_doc() -> dict:
    return yaml.safe_load(DEFAULT_TERMS_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def techniques_doc() -> dict:
    return yaml.safe_load(DEFAULT_TECHNIQUES_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def notes_text() -> str:
    return DEFAULT_NOTES_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def source_register_text() -> str:
    return DEFAULT_SOURCE_REGISTER_PATH.read_text(encoding="utf-8")


def test_source_notes_intact_and_extract_expected_surface_count(notes_text: str) -> None:
    assert SOURCE_ID in notes_text
    assert "抖音、B 站、TapTap" in notes_text
    surfaces = extract_source_terms(notes_text)
    assert len(surfaces) == 105
    assert "分身" in surfaces
    assert "中分" in surfaces
    assert "原地合" in surfaces
    assert "侧胀" in surfaces
    assert "测涨" in surfaces
    assert "跳勾" in surfaces
    assert "外包蛇手" in surfaces
    assert "贴边射分" in surfaces
    assert "弹射瞬移" in surfaces
    assert "卡点反制" in surfaces
    assert "别名" not in surfaces
    assert "细分" not in surfaces


def test_validate_terms_covers_every_source_surface() -> None:
    report = validate_terms()
    assert report.term_count == 54
    assert report.source_surface_count == 105
    assert report.missing_surfaces == ()
    assert report.coverage == 1.0
    assert report.extra_alias_count > 0
    assert report.ambiguity_count > 0
    assert report.technique_count == 28
    assert set(report.category_counts) == {
        "mechanism",
        "finisher",
        "spatial",
        "mindset",
        "control",
    }
    assert all(count > 0 for count in report.category_counts.values())


def test_every_term_obeys_evidence_source_and_schema_constraints(
    terms_doc: dict, techniques_doc: dict
) -> None:
    technique_ids = {spec["id"] for spec in techniques_doc["techniques"]}
    assert ORIGINAL_TECHNIQUE_IDS <= technique_ids
    assert NEW_TECHNIQUE_IDS <= technique_ids
    assert len(technique_ids) == len(ORIGINAL_TECHNIQUE_IDS | NEW_TECHNIQUE_IDS)

    seen_ids = set()
    for term in terms_doc["terms"]:
        assert term["id"] not in seen_ids
        seen_ids.add(term["id"])
        assert term["evidence_level"] == "community"
        assert term["verified_for_version"] == []
        assert term["source"] == SOURCE_ID
        assert term["category"] in {"mechanism", "finisher", "spatial", "mindset", "control"}
        assert isinstance(term["summary"], str) and term["summary"].strip()
        assert isinstance(term["aliases"], list)
        assert isinstance(term["ambiguities"], list) and term["ambiguities"]
        assert all(isinstance(item, str) and item.strip() for item in term["ambiguities"])
        assert isinstance(term["related_technique_ids"], list)
        assert set(term["related_technique_ids"]) <= technique_ids
        if term["category"] in {"mechanism", "finisher", "spatial"}:
            assert term["related_technique_ids"], term["id"]

    assert terms_doc["source_id"] == SOURCE_ID
    assert [entry["name"] for entry in terms_doc["memory_framework"]] == [
        "基础功",
        "终结技",
        "空间技",
        "心理战",
    ]


def test_technique_cards_remain_fail_closed_and_new_cards_are_community(
    techniques_doc: dict,
) -> None:
    cards = {spec["id"]: spec for spec in techniques_doc["techniques"]}
    for spec in cards.values():
        assert spec["verified_for_version"] == []
        assert spec["evidence_level"] in {
            "official",
            "community",
            "historical",
            "tested",
            "hypothesis",
        }
    for new_id in NEW_TECHNIQUE_IDS:
        assert cards[new_id]["evidence_level"] == "community"
        assert cards[new_id]["verified_for_version"] == []
        assert SOURCE_ID in cards[new_id]["sources"]

    library = load_techniques()
    assert all(spec_id in library for spec_id in ORIGINAL_TECHNIQUE_IDS | NEW_TECHNIQUE_IDS)
    assert all(
        spec.is_executable_for("19.6.0", "team_fixture") is False for spec in library
    )


def test_conflicting_terms_and_ambiguities_are_explicit(terms_doc: dict) -> None:
    by_id = {term["id"]: term for term in terms_doc["terms"]}

    def surfaces(term_id: str) -> set[str]:
        term = by_id[term_id]
        return {term["canonical_name"], *term["aliases"]}

    def ambiguities(term_id: str) -> str:
        return "\n".join(by_id[term_id]["ambiguities"])

    assert {"侧涨", "侧胀", "测涨"} <= surfaces("side_expand")
    assert "完全" in ambiguities("side_expand") or "同一" in ambiguities("side_expand")

    assert {"勾球", "跳勾", "四分钩球"} <= surfaces("hook_ball")
    assert "旋转合球" in ambiguities("hook_ball")
    assert "二分" in ambiguities("hook_ball") and "十六分" in ambiguities("hook_ball")

    assert {"外包", "外包蛇手"} <= surfaces("outer_wrap")
    assert "蛇手" in ambiguities("outer_wrap")

    assert "贴边四分" in ambiguities("bow_arrow")
    assert "母体升级版" in ambiguities("bow_arrow")

    assert "运球推进" in ambiguities("shooting")
    assert "内吐" in ambiguities("shooting")

    assert "弹射子类" in ambiguities("teleport_launch")
    assert "老说法" in ambiguities("teleport_launch") or "统称" in ambiguities(
        "teleport_launch"
    )

    assert {"中吐", "中分", "原地合"} <= surfaces("center_spit")
    assert "完全等同" in ambiguities("center_spit")
    assert "中分" in ambiguities("cross_spit") or "交叉合" in ambiguities("cross_spit")

    assert "隐弹" in ambiguities("cannon")
    assert "大炮" in ambiguities("hidden_launch")
    assert "层级" in ambiguities("cannon") or "冲突" in ambiguities("cannon")

    assert {"倒计时", "远距离花母"} <= surfaces("countdown_flower_mother")
    assert "倒数" in ambiguities("countdown_flower_mother")
    assert "倒数" in surfaces("listen_commands")

    assert {"拐弯吞杀", "体内拐", "体外拐"} <= surfaces("corner_swallow")
    assert "体内炮" in ambiguities("corner_swallow")

    assert "留球" in surfaces("leave_ball_quick_merge")
    assert "hold_ball" in ambiguities("leave_ball_quick_merge") or "保留质量" in ambiguities(
        "leave_ball_quick_merge"
    )


def test_source_register_records_user_oral_source(source_register_text: str) -> None:
    assert SOURCE_ID in source_register_text
    assert "来源数量为 **32**" in source_register_text
    assert "user-oral-notes-2026-12-30.md" in source_register_text
    assert "不是官方术语表" in source_register_text
    assert "未逐项实测" in source_register_text


def test_validator_rejects_missing_surface_bad_evidence_and_bad_reference(
    terms_doc: dict,
    notes_text: str,
    techniques_doc: dict,
    source_register_text: str,
) -> None:
    broken = copy.deepcopy(terms_doc)
    broken["terms"][0]["canonical_name"] = "分"
    broken["terms"][0]["aliases"] = []
    with pytest.raises(TermValidationError, match="unmapped source surfaces"):
        validate_documents(broken, notes_text, techniques_doc, source_register_text)

    tested = copy.deepcopy(terms_doc)
    tested["terms"][0]["evidence_level"] = "tested"
    tested["terms"][0]["verified_for_version"] = ["19.6.0"]
    with pytest.raises(TermValidationError) as exc_info:
        validate_documents(tested, notes_text, techniques_doc, source_register_text)
    message = str(exc_info.value)
    assert "evidence_level must be community" in message
    assert "verified_for_version must be empty" in message

    bad_ref = copy.deepcopy(terms_doc)
    bad_ref["terms"][0]["related_technique_ids"] = ["missing_technique"]
    with pytest.raises(TermValidationError, match="unknown technique id"):
        validate_documents(bad_ref, notes_text, techniques_doc, source_register_text)

    upgraded_technique = copy.deepcopy(techniques_doc)
    upgraded_technique["techniques"][0]["verified_for_version"] = ["19.6.0"]
    with pytest.raises(TermValidationError, match="non-empty verified_for_version"):
        validate_documents(
            terms_doc, notes_text, upgraded_technique, source_register_text
        )

    assert Path(DEFAULT_NOTES_PATH).is_file()
