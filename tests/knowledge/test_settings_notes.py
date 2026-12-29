import copy
from pathlib import Path

import pytest
import yaml

from tools.knowledge.validate_settings import (
    DEFAULT_NOTES_PATH,
    DEFAULT_PROFILE_PATH,
    DEFAULT_SETTINGS_PATH,
    DEFAULT_SOURCE_REGISTER_PATH,
    SOURCE_ID,
    SettingsValidationError,
    extract_competitive_start,
    extract_setting_surfaces,
    extract_start_caution,
    validate_settings,
    validate_settings_documents,
)

EXPECTED_CATEGORY_COUNTS = {
    "control": 12,
    "display": 7,
    "audio": 5,
    "social": 10,
    "recommendation": 1,
}
EXPECTED_OBSERVATION_COUNTS = {
    "matches": 12,
    "name_differs": 8,
    "not_observed": 14,
    "device_specific": 1,
}


@pytest.fixture(scope="module")
def settings_doc() -> dict:
    return yaml.safe_load(DEFAULT_SETTINGS_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def notes_text() -> str:
    return DEFAULT_NOTES_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def profile_doc() -> dict:
    return yaml.safe_load(DEFAULT_PROFILE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def source_register_text() -> str:
    return DEFAULT_SOURCE_REGISTER_PATH.read_text(encoding="utf-8")


def _by_id(settings_doc: dict) -> dict[str, dict]:
    return {entry["id"]: entry for entry in settings_doc["settings"]}


def test_settings_notes_intact_and_extract_all_surfaces(notes_text: str) -> None:
    assert SOURCE_ID in notes_text
    for heading in ("操作设置", "画面与性能", "声音设置", "游戏与社交", "竞技玩家常用起点"):
        assert heading in notes_text
    surfaces = extract_setting_surfaces(notes_text)
    assert len(surfaces) == 48
    for sample in (
        "摇杆区域",
        "左半屏",
        "摇杆大小",
        "分身阻尼",
        "分身阻力",
        "合球动画",
        "动画速度",
        "自定义键位",
        "iPad",
        "平板视野适配",
        "高画质“显小”类效果",
        "操作音效",
        "按键音",
        "魔灵语音",
        "局内语音",
        "自动网络优化",
        "允许观战",
        "展示战绩",
        "新设备验证",
        "语音二级密码",
    ):
        assert sample in surfaces
    assert "设置项" not in surfaces
    assert "作用原理" not in surfaces

    starts = extract_competitive_start(notes_text)
    assert len(starts) == 7
    assert starts[0] == ("摇杆区域", "左半屏")
    assert starts[2] == ("摇杆响应、灵敏度", "偏高或拉满")
    assert starts[-1] == ("球主题和多余特效", "降低或关闭")
    assert "不要直接照搬主播数值" in extract_start_caution(notes_text)
    assert "先用大摇杆练稳，再逐步缩小" in extract_start_caution(notes_text)


def test_validate_settings_full_coverage_and_distribution() -> None:
    report = validate_settings()
    assert report.setting_count == 35
    assert report.source_surface_count == 48
    assert report.missing_surfaces == ()
    assert report.coverage == 1.0
    assert report.competitive_start_count == 7
    assert report.ambiguity_count > 0
    assert report.category_counts == EXPECTED_CATEGORY_COUNTS
    assert report.observation_counts == EXPECTED_OBSERVATION_COUNTS


def test_every_setting_has_required_fields_and_community_evidence(
    settings_doc: dict, profile_doc: dict
) -> None:
    assert settings_doc["source_id"] == SOURCE_ID
    seen_ids: set[str] = set()
    seen_surfaces: set[str] = set()
    for entry in settings_doc["settings"]:
        assert entry["id"] not in seen_ids
        seen_ids.add(entry["id"])
        assert isinstance(entry["canonical_name"], str) and entry["canonical_name"].strip()
        assert isinstance(entry["aliases"], list)
        for surface in [entry["canonical_name"], *entry["aliases"]]:
            assert surface not in seen_surfaces
            seen_surfaces.add(surface)
        assert entry["category"] in EXPECTED_CATEGORY_COUNTS
        assert isinstance(entry["claimed_effect"], str) and entry["claimed_effect"].strip()
        assert isinstance(entry["claimed_benefits"], list) and entry["claimed_benefits"]
        assert all(isinstance(item, str) and item.strip() for item in entry["claimed_benefits"])
        assert isinstance(entry["cautions"], list) and entry["cautions"]
        assert all(isinstance(item, str) and item.strip() for item in entry["cautions"])
        assert entry["competitive_suggestion"] is None or isinstance(
            entry["competitive_suggestion"], str
        )
        assert entry["evidence_level"] == "community"
        assert entry["verified_for_version"] == []
        assert entry["source"] == SOURCE_ID
        assert isinstance(entry["ambiguities"], list) and entry["ambiguities"]
        assert all(isinstance(item, str) and item.strip() for item in entry["ambiguities"])
        observation = entry["client_observation"]
        assert observation["status"] in EXPECTED_OBSERVATION_COUNTS
        assert isinstance(observation["notes"], str) and observation["notes"].strip()
        if observation["status"] in {"not_observed", "device_specific"}:
            assert observation["e0_label"] is None
            assert observation["e0_default"] is None
        else:
            assert isinstance(observation["e0_label"], str) and observation["e0_label"].strip()

    baseline = profile_doc["clean_emulator_baseline"]
    assert baseline["runtime_identity"]["in_game_version_label"] == "19.7.3(83001217)"
    assert settings_doc["e0_reference"]["base_apk_version"] == "19.6.0 (1960)"
    assert settings_doc["e0_reference"]["runtime_version"] == "19.7.3(83001217)"


def test_e0_defaults_and_community_suggestions_are_separated(settings_doc: dict) -> None:
    by_id = _by_id(settings_doc)
    assert by_id["joystick_area"]["client_observation"]["e0_default"] == "全屏摇杆"
    assert by_id["joystick_area"]["competitive_suggestion"] == "左半屏"
    assert "不是默认" in by_id["joystick_area"]["client_observation"]["notes"]

    assert by_id["split_trigger"]["client_observation"]["e0_default"] == "抬起分身"
    assert by_id["split_trigger"]["competitive_suggestion"] == "抬起"
    assert by_id["joystick_sensitivity"]["client_observation"]["e0_default"] == "0%"
    assert by_id["joystick_sensitivity"]["competitive_suggestion"] == "偏高或拉满"
    assert by_id["joystick_response_speed"]["client_observation"]["e0_default"] == "0%"
    assert by_id["joystick_response_speed"]["competitive_suggestion"] == "偏高或拉满"
    assert "开启分身阻尼" in by_id["split_damping"]["client_observation"]["e0_default"]
    assert by_id["split_damping"]["competitive_suggestion"] == "关闭或很低"
    assert "不是默认" in by_id["split_damping"]["client_observation"]["notes"]

    assert by_id["merge_animation"]["client_observation"]["e0_default"] == 0
    assert by_id["merge_animation"]["competitive_suggestion"] == "降低"
    assert by_id["graphics_quality"]["client_observation"]["e0_default"] == "高"
    assert by_id["resolution"]["client_observation"]["e0_default"] == "标准"
    assert by_id["antialiasing"]["client_observation"]["e0_default"] == "关闭"
    assert "开启快捷技巧功能" in by_id["quick_tips"]["client_observation"]["e0_default"]
    assert "所有模式" in by_id["virtual_cursor"]["client_observation"]["e0_default"]

    assert by_id["magic_voice"]["client_observation"]["e0_label"] == "允许游戏中播放魔灵语音"
    assert by_id["magic_voice"]["client_observation"]["e0_default"] is True
    assert by_id["in_game_voice"]["client_observation"]["e0_label"] == "语音设置"
    assert by_id["in_game_voice"]["client_observation"]["e0_default"] == "开启"
    assert by_id["auto_network_optimization"]["client_observation"]["e0_label"] == "是否开启双网络通道"
    assert by_id["auto_network_optimization"]["client_observation"]["e0_default"] is False
    assert by_id["allow_spectate"]["client_observation"]["e0_label"] == "允许观战留言"
    assert by_id["allow_spectate"]["client_observation"]["e0_default"] is False
    assert "快捷聊天" in by_id["quick_messages"]["client_observation"]["e0_label"]
    assert by_id["quick_messages"]["client_observation"]["e0_default"] is True
    assert by_id["team_invites"]["client_observation"]["e0_default"] is False
    assert by_id["stranger_messages"]["client_observation"]["e0_default"] is True


def test_unobserved_and_device_specific_settings_are_not_fabricated(settings_doc: dict) -> None:
    by_id = _by_id(settings_doc)
    expected_not_observed = {
        "joystick_size",
        "frame_rate",
        "ball_theme_effects",
        "watch_count_other_info",
        "high_graphics_small_look",
        "game_music",
        "game_sfx",
        "operation_sfx",
        "show_stats",
        "cooperative_signals",
        "new_device_verification",
        "device_management",
        "voice_secondary_password",
        "competitive_player_start",
    }
    observed_not_observed = {
        setting_id
        for setting_id, entry in by_id.items()
        if entry["client_observation"]["status"] == "not_observed"
    }
    assert observed_not_observed == expected_not_observed
    assert by_id["tablet_fov"]["client_observation"]["status"] == "device_specific"
    assert "手机端通常没有" in " ".join(by_id["tablet_fov"]["cautions"])
    for setting_id in expected_not_observed:
        entry = by_id[setting_id]
        assert entry["client_observation"]["e0_label"] is None
        assert entry["client_observation"]["e0_default"] is None


def test_conflicts_ambiguities_and_cautions_are_explicit(settings_doc: dict) -> None:
    by_id = _by_id(settings_doc)

    merge_ambiguities = " ".join(by_id["merge_animation"]["ambiguities"])
    assert "纯视觉" in merge_ambiguities
    assert "绝对无敌" in merge_ambiguities
    assert "默认已是 0" in merge_ambiguities

    small_ambiguities = " ".join(by_id["high_graphics_small_look"]["ambiguities"])
    assert "显小" in small_ambiguities
    assert "未证实" in small_ambiguities
    assert "固定技巧" in small_ambiguities

    tablet_ambiguities = " ".join(by_id["tablet_fov"]["ambiguities"])
    assert "平板上是否存在" in tablet_ambiguities
    assert "设备 profile" in tablet_ambiguities

    size_text = " ".join(by_id["joystick_size"]["cautions"])
    assert "不要直接照搬主播数值" in size_text
    assert "先用大摇杆练稳，再逐步缩小" in size_text
    assert by_id["joystick_size"]["competitive_suggestion"] is None

    damping_ambiguities = " ".join(by_id["split_damping"]["ambiguities"])
    assert "表述不完全一致" in damping_ambiguities
    assert "需以客户端实测为准" in damping_ambiguities

    frame_rate_notes = by_id["frame_rate"]["client_observation"]["notes"]
    assert "不是游戏设置值" in frame_rate_notes


def test_competitive_start_bullets_and_caution_preserved(
    settings_doc: dict, notes_text: str
) -> None:
    expected = extract_competitive_start(notes_text)
    actual = [
        (item["source_label"], item["suggested_value"])
        for item in settings_doc["competitive_start"]
    ]
    assert actual == expected
    assert len(actual) == 7
    by_id = _by_id(settings_doc)
    for item in settings_doc["competitive_start"]:
        for setting_id in item["setting_ids"]:
            assert setting_id in by_id
            assert by_id[setting_id]["competitive_suggestion"] == item["suggested_value"]
    assert settings_doc["competitive_start_caution"] == extract_start_caution(notes_text)
    start_entry = by_id["competitive_player_start"]
    assert start_entry["category"] == "recommendation"
    assert "不是官方推荐" in " ".join(start_entry["cautions"])
    assert "不是默认值" in " ".join(start_entry["cautions"])


def test_source_register_records_settings_source(source_register_text: str) -> None:
    assert SOURCE_ID in source_register_text
    assert "来源数量为 **33**" in source_register_text
    assert "user-settings-notes-2026-12-30.md" in source_register_text
    assert "非官方设置文档" in source_register_text
    assert "不得据此自动修改设置" in source_register_text
    assert Path(DEFAULT_NOTES_PATH).is_file()


def test_validator_rejects_missing_surface_bad_evidence_and_bad_e0_label(
    settings_doc: dict,
    notes_text: str,
    profile_doc: dict,
    source_register_text: str,
) -> None:
    broken = copy.deepcopy(settings_doc)
    area = _by_id(broken)["joystick_area"]
    area["canonical_name"] = "摇杆区"
    area["aliases"] = []
    with pytest.raises(SettingsValidationError, match="unmapped setting surfaces"):
        validate_settings_documents(broken, notes_text, profile_doc, source_register_text)

    tested = copy.deepcopy(settings_doc)
    entry = _by_id(tested)["joystick_area"]
    entry["evidence_level"] = "tested"
    entry["verified_for_version"] = ["19.7.3(83001217)"]
    with pytest.raises(SettingsValidationError) as exc_info:
        validate_settings_documents(tested, notes_text, profile_doc, source_register_text)
    message = str(exc_info.value)
    assert "evidence_level must be community" in message
    assert "verified_for_version must be empty" in message

    bad_label = copy.deepcopy(settings_doc)
    _by_id(bad_label)["joystick_area"]["client_observation"]["e0_label"] = "不存在的E0项"
    with pytest.raises(SettingsValidationError, match="is not an E0 observed label"):
        validate_settings_documents(bad_label, notes_text, profile_doc, source_register_text)

    bad_status = copy.deepcopy(settings_doc)
    _by_id(bad_status)["joystick_area"]["client_observation"]["status"] = "invented"
    with pytest.raises(SettingsValidationError, match="invalid client_observation.status"):
        validate_settings_documents(bad_status, notes_text, profile_doc, source_register_text)

    bad_start = copy.deepcopy(settings_doc)
    bad_start["competitive_start"][0]["suggested_value"] = "全屏"
    with pytest.raises(SettingsValidationError) as start_exc:
        validate_settings_documents(bad_start, notes_text, profile_doc, source_register_text)
    assert "competitive_start" in str(start_exc.value)
