from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from qiuqiu.vision.phone_match_state import (
    PHONE_HEIGHT,
    PHONE_VIDEO_HEIGHT,
    PHONE_WIDTH,
    PhoneMatchGateReason,
    PhoneMatchStateClassifier,
    PhoneMatchStateConfig,
    PhoneMatchStateGate,
    PhoneMatchStateReason,
    PhoneMatchUiState,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PHONE_MODULE = REPO_ROOT / "src" / "qiuqiu" / "vision" / "phone_match_state.py"
DEATH_BENCH_SCRIPT = (
    REPO_ROOT / "tools" / "vision_bench" / "run_phone_death_overlay_bench.py"
)
DEATH_BENCH_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "phone_death_overlay_bench.json"
)
M6F_BENCH_JSON = (
    REPO_ROOT / "tools" / "vision_bench" / "results" / "phone_match_state_bench.json"
)
IGNORED_M6I = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6i")
IGNORED_M6F = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m6f")

WHITE = (240, 240, 240)
BRIGHT_GREEN = (10, 230, 10)
DARK_GREEN = (30, 80, 30)
BLUE_PANEL = (180, 90, 20)
REVIVE_GREEN = (20, 230, 40)


def blank_frame() -> np.ndarray:
    return np.full((PHONE_HEIGHT, PHONE_WIDTH, 3), 130, dtype=np.uint8)


def add_hud_chrome(frame: np.ndarray) -> np.ndarray:
    frame[120:530, 2200:2630] = BRIGHT_GREEN
    frame[130:520, 2210:2620] = DARK_GREEN
    frame[25:85, 90:330] = WHITE
    frame[140:290, 130:230] = WHITE
    frame[20:70, 2260:2540] = WHITE
    return frame


def hud_frame() -> np.ndarray:
    return add_hud_chrome(blank_frame())


def add_revive_banner(
    frame: np.ndarray,
    *,
    title: bool = True,
    subtext: bool = True,
) -> np.ndarray:
    if title:
        frame[270:340, 1150:1600] = REVIVE_GREEN
    if subtext:
        frame[350:390, 1100:1700] = WHITE
    return frame


def revive_frame() -> np.ndarray:
    return add_revive_banner(hud_frame())


def result_frame() -> np.ndarray:
    frame = blank_frame()
    frame[200:930, 420:2100] = BLUE_PANEL
    frame[60:140, 950:1800] = WHITE
    frame[560:680, 1100:1600] = (240, 240, 220)
    return frame


def queue_frame() -> np.ndarray:
    frame = np.empty((PHONE_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8)
    frame[...] = (170, 200, 130)
    return frame


def load_image_bgr(path: Path) -> np.ndarray:
    import av

    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            arr = frame.to_ndarray(format="bgr24").copy()
            if arr.shape[0] == PHONE_VIDEO_HEIGHT:
                arr = arr[2 : 2 + PHONE_HEIGHT]
            return arr
    raise AssertionError(f"could not decode {path}")


def load_strict_json(path: Path) -> Any:
    def reject_constant(token: str) -> Any:
        raise AssertionError(f"non-finite JSON constant: {token}")

    return json.loads(
        path.read_text(encoding="utf-8"),
        parse_constant=reject_constant,
    )


def all_json_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(str(key))
            keys |= all_json_keys(child)
    elif isinstance(value, list):
        for child in value:
            keys |= all_json_keys(child)
    return keys


def test_revive_config_defaults_and_validation() -> None:
    config = PhoneMatchStateConfig()
    assert config.min_confidence == 0.60
    assert config.min_revive_title_green == 0.006
    assert config.min_revive_subtext_white == 0.02
    assert config.max_revive_bright_green == 0.48
    assert config.min_hud_minimap_green == 0.007
    assert config.min_hud_shield_white == 0.025
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_revive_title_green=-0.01)
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(min_revive_subtext_white=1.01)
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(max_revive_bright_green=float("nan"))
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig(max_revive_bright_green=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PhoneMatchStateConfig.model_validate(
            {**config.model_dump(), "extra": 1}
        )


def test_synthetic_revive_overlay_precedes_hud_and_blocks_gate() -> None:
    classifier = PhoneMatchStateClassifier()
    frame = revive_frame()
    observation = classifier.observe(frame, 100.0)
    assert observation.state is PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY
    assert observation.reason is (
        PhoneMatchStateReason.REVIVE_OR_DEAD_OVERLAY_MATCHED
    )
    assert observation.confidence >= 0.60
    assert observation.evidence["revive_title_green_fraction"] >= 0.006
    assert observation.evidence["revive_subtext_white_fraction"] >= 0.02
    assert observation.evidence["minimap_green_fraction"] >= 0.007
    assert observation.evidence["minimap_dark_green_fraction"] >= 0.004
    assert observation.evidence["shield_white_fraction"] >= 0.025
    assert observation.evidence["mic_white_fraction"] >= 0.05
    assert observation.evidence["remain_white_fraction"] >= 0.02
    gate = PhoneMatchStateGate()
    result = gate.evaluate_frame(frame, timestamp_ms=100.0, now_ms=100.0)
    assert result.allowed is False
    assert result.state is PhoneMatchUiState.UNKNOWN
    assert result.confidence == 0.0
    assert result.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD
    assert result.observation is None
    raw = np.zeros(
        (PHONE_VIDEO_HEIGHT, PHONE_WIDTH, 3), dtype=np.uint8
    )
    raw[0:2] = 255
    raw[2:1222] = frame
    raw[1222:1224] = 255
    raw_observation = classifier.observe_video_frame(raw, 110.0)
    assert raw_observation.state is PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY
    gate_video = PhoneMatchStateGate()
    video_result = gate_video.evaluate_video_frame(
        raw, timestamp_ms=110.0, now_ms=110.0
    )
    assert video_result.allowed is False
    assert video_result.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD
    assert video_result.observation is None


def test_normal_hud_without_revive_banner_remains_accepted() -> None:
    classifier = PhoneMatchStateClassifier()
    frame = hud_frame()
    observation = classifier.observe(frame, 100.0)
    assert observation.state is PhoneMatchUiState.IN_MATCH_HUD
    assert observation.reason is PhoneMatchStateReason.HUD_LAYOUT_MATCHED
    assert observation.evidence["revive_title_green_fraction"] == 0.0
    assert observation.evidence["revive_subtext_white_fraction"] == 0.0
    gate = PhoneMatchStateGate()
    result = gate.evaluate_frame(frame, timestamp_ms=100.0, now_ms=100.0)
    assert result.allowed is True
    assert result.state is PhoneMatchUiState.IN_MATCH_HUD
    assert result.reason is PhoneMatchGateReason.OK
    assert result.observation is not None
    assert result.frame_age_ms == 0.0


def test_revive_requires_both_green_title_and_white_subtext() -> None:
    classifier = PhoneMatchStateClassifier()
    green_only = add_revive_banner(hud_frame(), title=True, subtext=False)
    green_only_obs = classifier.observe(green_only, 100.0)
    assert green_only_obs.state is PhoneMatchUiState.IN_MATCH_HUD
    white_only = add_revive_banner(hud_frame(), title=False, subtext=True)
    white_only_obs = classifier.observe(white_only, 100.0)
    assert white_only_obs.state is PhoneMatchUiState.IN_MATCH_HUD
    assert white_only_obs.reason is PhoneMatchStateReason.HUD_LAYOUT_MATCHED


def test_revive_precedes_result_overlay() -> None:
    classifier = PhoneMatchStateClassifier()
    combined = add_revive_banner(result_frame())
    observation = classifier.observe(combined, 100.0)
    assert observation.state is PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY
    assert observation.reason is (
        PhoneMatchStateReason.REVIVE_OR_DEAD_OVERLAY_MATCHED
    )
    plain_result = classifier.observe(result_frame(), 100.0)
    assert plain_result.state is PhoneMatchUiState.RESULT_OR_OVERLAY


def test_full_green_queue_with_banner_texts_is_not_revive() -> None:
    classifier = PhoneMatchStateClassifier()
    frame = add_revive_banner(queue_frame())
    observation = classifier.observe(frame, 100.0)
    assert observation.state is PhoneMatchUiState.LOADING_OR_MENU
    assert observation.reason is PhoneMatchStateReason.QUEUE_OR_MENU_MATCHED
    assert observation.evidence["full_bright_green_fraction"] >= 0.48
    gate = PhoneMatchStateGate()
    result = gate.evaluate_frame(frame, timestamp_ms=100.0, now_ms=100.0)
    assert result.allowed is False
    assert result.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD


def test_revive_confidence_boundary_and_min_confidence_override() -> None:
    frame = hud_frame()
    frame[270:306, 1150:1252] = REVIVE_GREEN  # 3672 / 612000 == 0.006
    frame[350:390, 1100:1700] = WHITE
    default_classifier = PhoneMatchStateClassifier()
    rejected = default_classifier.observe(frame, 100.0)
    assert rejected.state is PhoneMatchUiState.UNKNOWN
    assert rejected.reason is PhoneMatchStateReason.LOW_CONFIDENCE
    assert rejected.confidence == 0.0
    assert rejected.evidence["candidate_state"] == "revive_or_dead_overlay"
    assert rejected.evidence["revive_title_green_fraction"] == pytest.approx(
        0.006
    )
    lenient = PhoneMatchStateClassifier(min_confidence=0.5)
    accepted = lenient.observe(frame, 100.0)
    assert accepted.state is PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY
    assert accepted.confidence == pytest.approx(0.5, abs=1e-4)
    gate = PhoneMatchStateGate()
    result = gate.evaluate_frame(frame, timestamp_ms=100.0, now_ms=100.0)
    assert result.allowed is False


def test_revive_threshold_override_can_disable_rule() -> None:
    config = PhoneMatchStateConfig(min_revive_title_green=0.5)
    classifier = PhoneMatchStateClassifier(config)
    observation = classifier.observe(revive_frame(), 100.0)
    assert observation.state is PhoneMatchUiState.IN_MATCH_HUD
    sub_config = PhoneMatchStateConfig(min_revive_subtext_white=0.9)
    sub_classifier = PhoneMatchStateClassifier(sub_config)
    assert (
        sub_classifier.observe(revive_frame(), 100.0).state
        is PhoneMatchUiState.IN_MATCH_HUD
    )
    guard_config = PhoneMatchStateConfig(max_revive_bright_green=0.0)
    assert (
        PhoneMatchStateClassifier(guard_config)
        .observe(revive_frame(), 100.0)
        .state
        is PhoneMatchUiState.IN_MATCH_HUD
    )


def test_gate_does_not_cache_old_hud_or_revive_state() -> None:
    gate = PhoneMatchStateGate()
    hud = hud_frame()
    revive = revive_frame()
    first = gate.evaluate_frame(hud, timestamp_ms=1000.0, now_ms=1000.0)
    assert first.allowed is True
    blocked = gate.evaluate_frame(
        revive, timestamp_ms=1100.0, now_ms=1100.0
    )
    assert blocked.allowed is False
    assert blocked.observation is None
    assert blocked.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD
    recovered = gate.evaluate_frame(
        hud, timestamp_ms=1200.0, now_ms=1200.0
    )
    assert recovered.allowed is True
    assert recovered.frame_age_ms == 0.0
    stale = PhoneMatchStateGate(max_age_ms=500)
    stale_result = stale.evaluate_frame(
        revive, timestamp_ms=1000.0, now_ms=1500.0
    )
    assert stale_result.allowed is False
    assert stale_result.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD
    assert stale_result.observation is None


def test_geometry_timestamp_and_no_action_invariants_unchanged() -> None:
    classifier = PhoneMatchStateClassifier()
    revive = revive_frame()
    unsupported = classifier.observe(
        np.zeros((1080, 1920, 3), dtype=np.uint8), 100.0
    )
    assert unsupported.reason is PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY
    invalid_ts = classifier.observe(revive, float("nan"))
    assert invalid_ts.reason is PhoneMatchStateReason.INVALID_TIMESTAMP
    gate = PhoneMatchStateGate()
    assert gate.max_age_ms == 500
    result = gate.evaluate_frame(revive, timestamp_ms=100.0, now_ms=100.0)
    assert set(result.model_dump()) == {
        "allowed",
        "state",
        "confidence",
        "reason",
        "timestamp_ms",
        "frame_age_ms",
        "observation",
    }
    before = revive.copy()
    classifier.observe(revive, 50.0)
    assert np.array_equal(revive, before)


def test_death_overlay_module_and_bench_no_device_network_action_imports() -> None:
    forbidden_prefixes = (
        "qiuqiu.device",
        "qiuqiu.control",
        "qiuqiu.voice",
        "qiuqiu.llm",
        "qiuqiu.world",
        "socket",
        "subprocess",
        "requests",
        "httpx",
        "urllib",
        "http",
        "adb",
        "scrcpy",
        "openai",
        "anthropic",
        "cv2",
    )
    forbidden_calls = {
        "split",
        "spit",
        "feed",
        "attack",
        "click",
        "tap",
        "popen",
        "Popen",
        "urlopen",
        "eval",
        "exec",
        "os.system",
    }
    for path in (PHONE_MODULE, DEATH_BENCH_SCRIPT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        calls: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    calls.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    if isinstance(node.func.value, ast.Name):
                        calls.add(
                            f"{node.func.value.id}.{node.func.attr}"
                        )
                    else:
                        calls.add(node.func.attr)
        for module_name in imported:
            assert not module_name.startswith(forbidden_prefixes), (
                f"{path.name} imports forbidden module {module_name}"
            )
        assert not (calls & forbidden_calls)


def test_committed_death_overlay_benchmark_and_m6f_regression() -> None:
    report = load_strict_json(DEATH_BENCH_JSON)
    raw = DEATH_BENCH_JSON.read_text(encoding="utf-8")
    assert report["benchmark"] == "M6J-phone-death-overlay-gate"
    assert report["config"] == PhoneMatchStateConfig().model_dump()
    rules = report["rules"]
    assert rules["priority"][0] == "revive_or_dead_overlay"
    assert rules["priority"].index("revive_or_dead_overlay") < rules[
        "priority"
    ].index("in_match_hud")
    revive_rule = rules["revive_rule"]
    assert revive_rule["min_revive_title_green"] == 0.006
    assert revive_rule["min_revive_subtext_white"] == 0.02
    assert revive_rule["guard_full_bright_green_lt"] == 0.48
    assert rules["gate_unrelaxed"]["min_confidence"] == 0.60
    assert rules["gate_unrelaxed"]["max_age_ms"] == 500
    run1 = report["m6i_run1_alive_hud"]
    assert run1["frames"] == 57
    assert run1["state_counts"] == {
        "in_match_hud": 57,
        "result_or_overlay": 0,
        "revive_or_dead_overlay": 0,
        "loading_or_menu": 0,
        "unknown": 0,
    }
    assert run1["reason_counts"] == {"hud_layout_matched": 57}
    assert run1["gate_allowed"] == 57
    assert run1["gate_blocked"] == 0
    assert run1["hud_false_positives"] == 0
    assert run1["confidence"]["min"] == 0.73384
    assert run1["confidence"]["max"] == 0.735758
    assert run1["feature_ranges"]["revive_title_green_fraction"]["max"] == 0.0006
    assert (
        run1["feature_ranges"]["revive_subtext_white_fraction"]["max"]
        == 0.0001
    )
    assert run1["segments"] == [
        {
            **run1["segments"][0],
            "state": "in_match_hud",
            "start_frame": 0,
            "end_frame": 57,
            "frame_count": 57,
            "reasons": ["hud_layout_matched"],
        }
    ]
    run2 = report["m6i_run2_revive_overlay"]
    assert run2["frames"] == 105
    assert run2["state_counts"] == {
        "in_match_hud": 0,
        "result_or_overlay": 0,
        "revive_or_dead_overlay": 105,
        "loading_or_menu": 0,
        "unknown": 0,
    }
    assert run2["reason_counts"] == {
        "revive_or_dead_overlay_matched": 105
    }
    assert run2["hud_false_positives"] == 0
    assert run2["gate_allowed"] == 0
    assert run2["gate_blocked"] == 105
    assert run2["gate_block_reason_counts"] == {"not_in_match_hud": 105}
    assert run2["confidence"]["min"] == 0.79623
    assert run2["confidence"]["max"] == 0.829424
    assert run2["feature_ranges"]["revive_title_green_fraction"]["min"] == 0.0216
    assert run2["feature_ranges"]["revive_subtext_white_fraction"]["min"] == 0.0491
    assert run2["segments"][0]["state"] == "revive_or_dead_overlay"
    assert run2["segments"][0]["start_frame"] == 0
    assert run2["segments"][0]["end_frame"] == 105
    assert run2["boundary_samples"][0]["gate_allowed"] is False
    assert run2["boundary_samples"][0]["gate_reason"] == "not_in_match_hud"
    assert run1["latency_ms"]["p50"] > 0.0
    assert run2["latency_ms"]["p95"] >= run2["latency_ms"]["p50"]
    run1_png = report["m6i_run1_saved_frames"]["summary"]
    assert run1_png["total"] == 5
    assert run1_png["hud_total"] == 5
    assert run1_png["hud_predicted_counts"] == {"in_match_hud": 5}
    assert run1_png["hud_missed"] == 0
    assert run1_png["gate_allowed_total"] == 5
    run2_png = report["m6i_run2_saved_frames"]["summary"]
    assert run2_png["total"] == 9
    assert run2_png["revive_total"] == 9
    assert run2_png["revive_predicted_counts"] == {
        "revive_or_dead_overlay": 9
    }
    assert run2_png["false_hud_on_revive"] == 0
    assert run2_png["gate_allowed_total"] == 0
    post = report["m6i_post_frames"]["summary"]
    assert post["total"] == 7
    assert post["revive_total"] == 4
    assert post["revive_predicted_counts"] == {
        "revive_or_dead_overlay": 4
    }
    assert post["result_total"] == 2
    assert post["result_predicted_counts"] == {"result_or_overlay": 2}
    assert post["other_total"] == 1
    assert post["other_predicted_counts"] == {"unknown": 1}
    assert post["false_hud_on_revive"] == 0
    assert post["false_hud_on_result"] == 0
    assert post["false_hud_on_other"] == 0
    assert post["gate_allowed_total"] == 0
    post_entries = report["m6i_post_frames"]["entries"]
    assert [entry["predicted_state"] for entry in post_entries] == [
        "revive_or_dead_overlay",
        "revive_or_dead_overlay",
        "revive_or_dead_overlay",
        "revive_or_dead_overlay",
        "unknown",
        "result_or_overlay",
        "result_or_overlay",
    ]
    m6f_shots = report["m6f_screenshots_reaudit"]["summary"]
    assert m6f_shots["total"] == 9
    assert m6f_shots["hud_total"] == 4
    assert m6f_shots["hud_predicted_counts"] == {"in_match_hud": 4}
    assert m6f_shots["hud_missed"] == 0
    assert m6f_shots["revive_total"] == 3
    assert m6f_shots["revive_predicted_counts"] == {
        "revive_or_dead_overlay": 3
    }
    assert m6f_shots["false_hud_on_revive"] == 0
    assert m6f_shots["result_total"] == 1
    assert m6f_shots["result_predicted_counts"] == {"result_or_overlay": 1}
    assert m6f_shots["other_total"] == 1
    assert m6f_shots["other_predicted_counts"] == {"loading_or_menu": 1}
    assert m6f_shots["false_hud_on_other"] == 0
    assert m6f_shots["gate_allowed_total"] == 4
    assert m6f_shots["gate_allowed_on_non_hud"] == 0
    m6f_reg = report["m6f_video_regression"]
    assert m6f_reg["frames"] == 2941
    assert m6f_reg["audited_hud_frames"] == 2649
    assert m6f_reg["hud_detected_as_hud"] == 2649
    assert m6f_reg["hud_accept_rate"] == 1.0
    assert m6f_reg["non_hud_frames"] == 292
    assert m6f_reg["false_hud_on_non_hud"] == 0
    assert m6f_reg["revive_overlay_in_labeled_hud_frames"] == 0
    assert m6f_reg["state_counts_video"]["in_match_hud"] == 2649
    assert m6f_reg["state_counts_video"]["revive_or_dead_overlay"] == 0
    assert m6f_reg["config_matches"] is True
    assert m6f_reg["video_confusion"]["hud"] == {"in_match_hud": 2649}
    m6f_direct = load_strict_json(M6F_BENCH_JSON)
    assert m6f_direct["screenshots"]["summary"]["hud_screenshots"] == 4
    assert m6f_direct["screenshots"]["summary"]["revive_screenshots"] == 3
    assert (
        m6f_direct["screenshots"]["summary"]["revive_detected_as_revive"]
        == 3
    )
    direct_entries = {
        entry["alias"]: entry
        for entry in m6f_direct["screenshots"]["entries"]
        if entry.get("available")
    }
    for alias in (
        "classic_observe_05",
        "classic_observe_06",
        "classic_observe_07",
    ):
        assert direct_entries[alias]["predicted_state"] == (
            "revive_or_dead_overlay"
        )
    assert "D:\\" not in raw
    assert "C:\\" not in raw
    assert "QiuQiuCopilot" not in raw
    assert "artifacts" not in raw
    assert "phone_live.h264" not in raw
    assert "05_after_recording.png" not in raw
    forbidden_keys = {
        "action",
        "touch",
        "command",
        "path",
        "h264_path",
        "image",
        "raw_image",
        "uid",
        "nickname",
    }
    for key in all_json_keys(report):
        assert key not in forbidden_keys
    assert isinstance(report["limitations"], list) and report["limitations"]


def test_real_m6i_and_m6f_frames_conditional_smoke() -> None:
    run1_dir = IGNORED_M6I / "run1" / "frames"
    run2_dir = IGNORED_M6I / "run2" / "frames"
    post_dir = IGNORED_M6I / "post"
    m6f_dir = IGNORED_M6F / "classic_observe"
    run1_files = sorted(run1_dir.glob("*.png")) if run1_dir.is_dir() else []
    run2_files = sorted(run2_dir.glob("*.png")) if run2_dir.is_dir() else []
    if not run1_files or not run2_files:
        pytest.skip("ignored M6I run1/run2 frames not available")
    classifier = PhoneMatchStateClassifier()
    for index, path in enumerate(run1_files):
        observation = classifier.observe(load_image_bgr(path), 100.0 + index)
        assert observation.state is PhoneMatchUiState.IN_MATCH_HUD
        assert observation.confidence >= 0.60
        gate = PhoneMatchStateGate()
        result = gate.evaluate_frame(
            load_image_bgr(path),
            timestamp_ms=100.0 + index,
            now_ms=100.0 + index,
        )
        assert result.allowed is True
    for index, path in enumerate(run2_files):
        frame = load_image_bgr(path)
        observation = classifier.observe(frame, 100.0 + index)
        assert observation.state is PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY
        assert observation.confidence >= 0.60
        gate = PhoneMatchStateGate()
        result = gate.evaluate_frame(
            frame,
            timestamp_ms=100.0 + index,
            now_ms=100.0 + index,
        )
        assert result.allowed is False
        assert result.state is PhoneMatchUiState.UNKNOWN
        assert result.reason is PhoneMatchGateReason.NOT_IN_MATCH_HUD
        assert result.observation is None
    if post_dir.is_dir():
        post_files = sorted(post_dir.glob("*.png"))
        states = [
            classifier.observe(load_image_bgr(path), 0.0).state
            for path in post_files
        ]
        assert states.count(PhoneMatchUiState.IN_MATCH_HUD) == 0
    if m6f_dir.is_dir():
        expected_states = {
            "01_queue_15s.png": PhoneMatchUiState.IN_MATCH_HUD,
            "04_near_end.png": PhoneMatchUiState.IN_MATCH_HUD,
            "05_after_recording.png": PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY,
            "06_result_check.png": PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY,
            "07_final_result.png": PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY,
            "08_after_wait.png": PhoneMatchUiState.RESULT_OR_OVERLAY,
        }
        for name, expected_state in expected_states.items():
            path = m6f_dir / name
            if path.is_file():
                observation = classifier.observe(load_image_bgr(path), 0.0)
                assert observation.state is expected_state
