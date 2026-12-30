import ast
import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from qiuqiu.vision.live_state import LiveFrameReason, LiveVisionFrameResult
from qiuqiu.vision.match_state import (
    EXPECTED_HEIGHT,
    EXPECTED_WIDTH,
    ConservativeMatchStateClassifier,
    MatchGateReason,
    MatchStateConfig,
    MatchStateGate,
    MatchStateGateResult,
    MatchStateObservation,
    MatchStateReason,
    MatchUiState,
)
from qiuqiu.vision.screen_state import ScreenObservation, ScreenPage
from qiuqiu.world.models import GameUiState

REPO_ROOT = Path(__file__).resolve().parents[2]
MATCH_MODULE = REPO_ROOT / "src" / "qiuqiu" / "vision" / "match_state.py"
BENCH_JSON = REPO_ROOT / "tools" / "vision_bench" / "results" / "match_state_bench.json"
IGNORED_E7 = Path(
    r"D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3\e7_frames"
)


def make_hud_frame() -> np.ndarray:
    frame = np.full((EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), (40, 20, 35), dtype=np.uint8)
    border = (10, 210, 30)  # BGR bright green
    frame[80:90, 1510:1908] = border
    frame[465:475, 1510:1908] = border
    frame[80:475, 1510:1520] = border
    frame[80:475, 1895:1906] = border
    frame[105:450, 1540:1870] = (27, 50, 40)  # dark green interior (BGR)
    frame[20:70, 40:280] = (230, 230, 230)  # shield region white
    frame[140:260, 70:190] = (230, 230, 230)  # mic region white
    return frame


def make_result_overlay_frame() -> np.ndarray:
    frame = make_hud_frame()
    frame[40:120, 400:1500] = (250, 250, 250)
    return frame


def make_result_stable_frame() -> np.ndarray:
    frame = np.full((EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), (30, 20, 10), dtype=np.uint8)
    frame[40:120, 400:1500] = (250, 250, 250)
    frame[260:400, 1120:1480] = (30, 180, 240)  # BGR gold
    return frame


def make_queue_frame() -> np.ndarray:
    return np.full(
        (EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), (150, 220, 105), dtype=np.uint8
    )


def make_unknown_frame() -> np.ndarray:
    return np.full(
        (EXPECTED_HEIGHT, EXPECTED_WIDTH, 3), (40, 20, 35), dtype=np.uint8
    )


def make_screen_observation(
    *,
    timestamp_ms: float = 1000.0,
    ui_state: GameUiState = GameUiState.LOBBY,
    page: ScreenPage = ScreenPage.LOBBY,
    confidence: float = 0.90,
) -> ScreenObservation:
    return ScreenObservation(
        timestamp_ms=timestamp_ms,
        ui_state=ui_state,
        page=page,
        confidence=confidence,
        evidence={},
    )


def make_live_result(
    *,
    pts_ms: float = 1000.0,
    now_ms: float = 1010.0,
    frame_age_ms: float = 10.0,
    accepted: bool = True,
    reason: LiveFrameReason = LiveFrameReason.OK,
    observation: ScreenObservation | None = None,
    width: int = EXPECTED_WIDTH,
    height: int = EXPECTED_HEIGHT,
) -> LiveVisionFrameResult:
    if observation is None:
        observation = make_screen_observation(timestamp_ms=pts_ms)
    return LiveVisionFrameResult(
        pts_ms=pts_ms,
        now_ms=now_ms,
        frame_age_ms=frame_age_ms,
        width=width,
        height=height,
        observation=observation,
        accepted=accepted,
        reason=reason,
    )


class StaticClassifier:
    def __init__(self, observation: MatchStateObservation) -> None:
        self.observation = observation

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> MatchStateObservation:
        return self.observation


class RaisingClassifier:
    def observe(self, frame_bgr: Any, timestamp_ms: float) -> MatchStateObservation:
        raise RuntimeError("fixture classifier failure")


class WrongTypeClassifier:
    def observe(self, frame_bgr: Any, timestamp_ms: float) -> Any:
        return {"not": "an observation"}


def test_config_defaults_bounds_and_invalid_values() -> None:
    config = MatchStateConfig()
    assert config.min_confidence == 0.60
    assert config.min_hud_border_green == 0.25
    assert config.min_hud_interior_dark_green == 0.50
    assert config.min_hud_shield_white == 0.02
    assert config.min_hud_mic_white == 0.05
    assert config.min_result_title_white == 0.12
    assert config.min_result_gold == 0.005
    assert config.min_result_dark_green == 0.50
    assert config.min_other_full_green == 0.50

    assert MatchStateConfig(min_confidence=0).min_confidence == 0.0
    assert MatchStateConfig(min_confidence=1).min_confidence == 1.0
    for payload in (
        {"min_confidence": -0.01},
        {"min_confidence": 1.01},
        {"min_confidence": True},
        {"min_confidence": "0.6"},
        {"min_confidence": float("nan")},
        {"min_confidence": float("inf")},
        {"min_hud_border_green": -0.1},
        {"min_result_gold": 1.2},
        {"extra_field": 1},
    ):
        with pytest.raises(ValidationError):
            MatchStateConfig.model_validate(payload)

    default_classifier = ConservativeMatchStateClassifier()
    assert default_classifier.config == MatchStateConfig()
    override = ConservativeMatchStateClassifier(min_confidence=0.80)
    assert override.config.min_confidence == 0.80
    with pytest.raises(ValidationError):
        ConservativeMatchStateClassifier(min_confidence=1.5)
    with pytest.raises(TypeError):
        ConservativeMatchStateClassifier("bad")  # type: ignore[arg-type]


def test_synthetic_hud_observation_evidence_determinism_and_readonly() -> None:
    classifier = ConservativeMatchStateClassifier()
    frame = make_hud_frame()
    original = frame.copy()
    observation = classifier.observe(frame, 1234.5)
    assert observation.state is MatchUiState.IN_MATCH_HUD
    assert observation.reason is MatchStateReason.HUD_LAYOUT_MATCHED
    assert observation.timestamp_ms == 1234.5
    assert observation.confidence == 0.75
    assert observation.is_known is True
    assert observation.is_in_match_hud is True
    assert np.array_equal(frame, original)
    assert observation == classifier.observe(frame, 1234.5)
    assert observation == MatchStateObservation.model_validate_json(
        observation.model_dump_json()
    )

    dumped = observation.model_dump(mode="json")
    assert set(dumped) == {"timestamp_ms", "state", "confidence", "reason", "evidence"}
    assert dumped["state"] == "in_match_hud"
    assert dumped["reason"] == "hud_layout_matched"
    serialized = observation.model_dump_json()
    for forbidden in ("frame_bgr", "image", "uid", "nickname", "D:\\\\", "/home/"):
        assert forbidden not in serialized
    for key in (
        "top_white_fraction",
        "rank_gold_fraction",
        "minimap_border_green_fraction",
        "minimap_interior_dark_green_fraction",
        "shield_white_fraction",
        "mic_white_fraction",
    ):
        assert key in observation.evidence
        assert isinstance(observation.evidence[key], float)
    assert observation.evidence["minimap_border_green_fraction"] == 1.0
    assert observation.evidence["minimap_interior_dark_green_fraction"] == 1.0


def test_synthetic_result_overlay_takes_priority_over_hud_features() -> None:
    classifier = ConservativeMatchStateClassifier()
    overlay = classifier.observe(make_result_overlay_frame(), 10.0)
    assert overlay.state is MatchUiState.RESULT_OR_OVERLAY
    assert overlay.reason is MatchStateReason.RESULT_PANEL_MATCHED
    assert overlay.confidence == 0.75
    assert overlay.evidence["minimap_border_green_fraction"] == 1.0
    assert overlay.evidence["top_white_fraction"] > 0.40

    stable = classifier.observe(make_result_stable_frame(), 11.0)
    assert stable.state is MatchUiState.RESULT_OR_OVERLAY
    assert stable.reason is MatchStateReason.RESULT_PANEL_MATCHED
    assert stable.confidence == pytest.approx(0.8711, abs=0.001)
    assert stable.evidence["rank_gold_fraction"] == 1.0
    assert stable.evidence["minimap_interior_dark_green_fraction"] == 0.0

    queue = classifier.observe(make_queue_frame(), 12.0)
    assert queue.state is MatchUiState.LOADING_OR_MENU
    assert queue.reason is MatchStateReason.QUEUE_OR_MENU_MATCHED
    assert queue.confidence == 0.75
    assert queue.evidence["overall_green_fraction"] == 1.0

    unknown = classifier.observe(make_unknown_frame(), 13.0)
    assert unknown.state is MatchUiState.UNKNOWN
    assert unknown.reason is MatchStateReason.NO_RULE_MATCHED
    assert unknown.confidence == 0.0
    assert unknown.is_known is False
    assert "overall_green_fraction" in unknown.evidence


def test_hud_dark_green_threshold_equality_and_confidence_boundary() -> None:
    frame = make_hud_frame()
    interior = frame[105:450, 1540:1870]
    interior[:] = (0, 0, 0)
    # Interior box is 345*330 = 113850 pixels; 56760 + 165 = 56925 = exactly 50%.
    interior[:172] = (27, 50, 40)
    interior[172, :165] = (27, 50, 40)

    exact = ConservativeMatchStateClassifier(min_confidence=0.5).observe(frame, 0.0)
    assert exact.state is MatchUiState.IN_MATCH_HUD
    assert exact.confidence == 0.5
    assert exact.reason is MatchStateReason.HUD_LAYOUT_MATCHED

    default = ConservativeMatchStateClassifier().observe(frame, 0.0)
    assert default.state is MatchUiState.UNKNOWN
    assert default.reason is MatchStateReason.LOW_CONFIDENCE
    assert default.confidence == 0.0
    assert default.evidence["candidate_state"] == "in_match_hud"

    below = make_hud_frame()
    below_interior = below[105:450, 1540:1870]
    below_interior[:] = (0, 0, 0)
    below_interior[:172] = (27, 50, 40)
    below_interior[172, :164] = (27, 50, 40)
    below_obs = ConservativeMatchStateClassifier(min_confidence=0.5).observe(
        below, 0.0
    )
    assert below_obs.state is MatchUiState.UNKNOWN
    assert below_obs.reason is MatchStateReason.NO_RULE_MATCHED
    assert below_obs.confidence == 0.0


def test_result_title_white_threshold_equality_and_confidence_boundary() -> None:
    base = make_result_stable_frame()
    # Remove the default white block, then fill exactly 12% of the 1350x140 band.
    base[20:160, 300:1650] = (30, 20, 10)
    band = base[20:160, 300:1650]
    band[:16, :] = (250, 250, 250)  # 16*1350 = 21600
    band[16, :1080] = (250, 250, 250)  # +1080 = 22680 = 189000 * 0.12
    exact = ConservativeMatchStateClassifier(min_confidence=0.5).observe(base, 0.0)
    assert exact.state is MatchUiState.RESULT_OR_OVERLAY
    assert exact.confidence == 0.5
    assert exact.reason is MatchStateReason.RESULT_PANEL_MATCHED

    default = ConservativeMatchStateClassifier().observe(base, 0.0)
    assert default.state is MatchUiState.UNKNOWN
    assert default.reason is MatchStateReason.LOW_CONFIDENCE
    assert default.evidence["candidate_state"] == "result_or_overlay"

    below = base.copy()
    below[20 + 16, 300 + 1079] = (30, 20, 10)
    below_obs = ConservativeMatchStateClassifier(min_confidence=0.5).observe(
        below, 0.0
    )
    assert below_obs.state is MatchUiState.UNKNOWN
    assert below_obs.reason is MatchStateReason.NO_RULE_MATCHED


@pytest.mark.parametrize(
    "bad_timestamp",
    [-1, -0.01, True, False, float("nan"), float("inf"), "100", None],
)
def test_invalid_timestamp_fails_closed(bad_timestamp: Any) -> None:
    observation = ConservativeMatchStateClassifier().observe(
        make_hud_frame(), bad_timestamp
    )
    assert observation.state is MatchUiState.UNKNOWN
    assert observation.reason is MatchStateReason.INVALID_TIMESTAMP
    assert observation.timestamp_ms == 0.0
    assert observation.confidence == 0.0


def test_invalid_and_unsupported_frames_fail_closed() -> None:
    classifier = ConservativeMatchStateClassifier()
    cases: list[tuple[Any, MatchStateReason]] = [
        (None, MatchStateReason.INVALID_FRAME),
        ({"not": "array"}, MatchStateReason.INVALID_FRAME),
        (np.zeros((1080, 1920), dtype=np.uint8), MatchStateReason.INVALID_FRAME),
        (np.zeros((1080, 1920, 4), dtype=np.uint8), MatchStateReason.INVALID_FRAME),
        (np.zeros((1080, 1920, 3), dtype=np.float32), MatchStateReason.INVALID_FRAME),
        (
            np.zeros((720, 1280, 3), dtype=np.uint8),
            MatchStateReason.UNSUPPORTED_FRAME_GEOMETRY,
        ),
        (
            np.zeros((1080, 1280, 3), dtype=np.uint8),
            MatchStateReason.UNSUPPORTED_FRAME_GEOMETRY,
        ),
    ]
    for frame, expected_reason in cases:
        observation = classifier.observe(frame, 321.0)
        assert observation.state is MatchUiState.UNKNOWN
        assert observation.reason is expected_reason
        assert observation.confidence == 0.0
        assert observation.timestamp_ms in (0.0, 321.0)
    assert classifier.observe(np.zeros((720, 1280, 3), dtype=np.uint8), 321.0).timestamp_ms == 321.0


def test_real_m6a_e7_keyframes_when_ignored_frames_exist() -> None:
    if not IGNORED_E7.is_dir():
        pytest.skip("ignored M6A real frames are not available")
    av = pytest.importorskip("av")
    classifier = ConservativeMatchStateClassifier()

    def decode_first(path: Path) -> np.ndarray:
        with av.open(str(path)) as container:
            for frame in container.decode(video=0):
                return frame.to_ndarray(format="bgr24")
        raise AssertionError("no decoded frame")

    for name in (
        "01_match_hud_15s.png",
        "02_match_hud_20s.png",
        "03_match_hud_25s.png",
        "04_match_hud_30s.png",
        "05_opponent_visible_32s.png",
    ):
        observation = classifier.observe(decode_first(IGNORED_E7 / name), 0.0)
        assert observation.state is MatchUiState.IN_MATCH_HUD
        assert observation.confidence >= 0.60

    for name in (
        "06_result_overlay_34s.png",
        "07_result_screen_36s.png",
        "08_result_screen_45s.png",
    ):
        observation = classifier.observe(decode_first(IGNORED_E7 / name), 0.0)
        assert observation.state is MatchUiState.RESULT_OR_OVERLAY
        assert observation.confidence >= 0.60
        assert not observation.is_in_match_hud

    queue = classifier.observe(
        decode_first(IGNORED_E7 / "00_queue_100_of_100.png"), 0.0
    )
    assert queue.state is MatchUiState.LOADING_OR_MENU
    assert not queue.is_in_match_hud
    assert queue.confidence >= 0.60


def test_benchmark_json_has_real_frame_metrics_and_no_paths() -> None:
    assert BENCH_JSON.is_file()
    text = BENCH_JSON.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["benchmark"] == "M6B-match-state-classifier"
    assert data["source"]["kind"] == "ignored_m6a_run3_h264"
    assert data["source"]["decoded_frames"] == 1774
    assert data["source"]["raw_media_committed"] is False
    assert data["overall"]["frames"] == 1774
    assert data["overall"]["state_counts"] == {
        "in_match_hud": 607,
        "loading_or_menu": 130,
        "result_or_overlay": 821,
        "unknown": 216,
    }
    assert data["labeling"]["audited_label_counts"] == {
        "other": 346,
        "hud": 607,
        "result": 821,
        "total": 1774,
    }
    assert data["labeling"]["m6a_documented_hud_frames"] == 606
    assert data["labeling"]["hud_core_606_frames"] == 606
    metrics = data["metrics"]
    assert metrics["hud_visual_frames"] == 607
    assert metrics["hud_accepted"] == 607
    assert metrics["hud_accept_rate"] == 1.0
    assert metrics["hud_core_606_frames"] == 606
    assert metrics["hud_core_606_accepted"] == 606
    assert metrics["hud_core_606_accept_rate"] == 1.0
    assert metrics["result_frames"] == 821
    assert metrics["result_detected_as_result"] == 821
    assert metrics["false_hud_on_result"] == 0
    assert metrics["other_frames"] == 346
    assert metrics["false_hud_on_other"] == 0
    assert data["overall"]["confusion"]["hud"] == {"in_match_hud": 607}
    assert data["overall"]["confusion"]["result"] == {"result_or_overlay": 821}
    assert set(data["overall"]["confusion"]["other"]) <= {
        "loading_or_menu",
        "unknown",
    }
    assert "in_match_hud" not in data["overall"]["confusion"]["other"]
    assert data["config"]["min_confidence"] == 0.6
    assert data["config"]["min_hud_border_green"] == 0.25
    assert data["latency_ms"]["count"] == 1774
    assert data["latency_ms"]["p50_ms"] > 0.0
    for forbidden in ("D:\\\\", "Users", "artifacts", "match3_capture"):
        assert forbidden not in text


def test_observation_models_are_frozen_and_reject_extra_fields() -> None:
    observation = ConservativeMatchStateClassifier().observe(make_hud_frame(), 1.0)
    with pytest.raises(ValidationError):
        observation.state = MatchUiState.UNKNOWN  # type: ignore[misc]
    data = observation.model_dump(mode="json")
    data["extra_field"] = 1
    with pytest.raises(ValidationError):
        MatchStateObservation.model_validate(data)

    gate_result = MatchStateGateResult(
        allowed=False,
        state=MatchUiState.UNKNOWN,
        confidence=0.0,
        reason=MatchGateReason.INVALID_INPUT,
    )
    with pytest.raises(ValidationError):
        gate_result.allowed = True  # type: ignore[misc]
    gate_data = gate_result.model_dump(mode="json")
    gate_data["extra"] = 1
    with pytest.raises(ValidationError):
        MatchStateGateResult.model_validate(gate_data)
    assert set(gate_result.model_dump(mode="json")) == {
        "allowed",
        "state",
        "confidence",
        "reason",
        "timestamp_ms",
        "frame_age_ms",
        "observation",
    }


def test_gate_allows_only_fresh_accepted_hud_at_age_boundary() -> None:
    frame = make_hud_frame()
    gate = MatchStateGate(max_age_ms=500)
    live = make_live_result(pts_ms=1000.0, now_ms=1010.0, frame_age_ms=10.0)

    result = gate.evaluate_live(live, frame, now_ms=1500.0)
    assert result.allowed is True
    assert result.hud_gate_open is True
    assert result.state is MatchUiState.IN_MATCH_HUD
    assert result.confidence == 0.75
    assert result.reason is MatchGateReason.OK
    assert result.timestamp_ms == 1000.0
    assert result.frame_age_ms == 500.0
    assert result.observation is not None
    assert result.observation.state is MatchUiState.IN_MATCH_HUD

    stale = gate.evaluate_live(live, frame, now_ms=1501.0)
    assert stale.allowed is False
    assert stale.state is MatchUiState.UNKNOWN
    assert stale.confidence == 0.0
    assert stale.reason is MatchGateReason.STALE
    assert stale.observation is None

    future = gate.evaluate_live(live, frame, now_ms=999.0)
    assert future.allowed is False
    assert future.state is MatchUiState.UNKNOWN
    assert future.reason is MatchGateReason.FUTURE
    assert future.observation is None

    zero_gate = MatchStateGate(max_age_ms=0)
    zero_live = make_live_result(pts_ms=1000.0, now_ms=1000.0, frame_age_ms=0.0)
    assert zero_gate.evaluate_live(zero_live, frame, now_ms=1000.0).allowed is True
    assert (
        zero_gate.evaluate_live(zero_live, frame, now_ms=1001.0).reason
        is MatchGateReason.STALE
    )


def test_gate_blocks_upstream_rejection_unknown_low_confidence_mismatch() -> None:
    frame = make_hud_frame()
    gate = MatchStateGate(max_age_ms=500)

    rejected = make_live_result(accepted=False, reason=LiveFrameReason.FRAME_STALE)
    assert gate.evaluate_live(rejected, frame, now_ms=1010.0).reason is (
        MatchGateReason.UPSTREAM_REJECTED
    )
    inconsistent = make_live_result(accepted=True, reason=LiveFrameReason.UNKNOWN_STATE)
    assert gate.evaluate_live(inconsistent, frame, now_ms=1010.0).reason is (
        MatchGateReason.UPSTREAM_REJECTED
    )

    unknown_observation = make_screen_observation(
        ui_state=GameUiState.UNKNOWN, page=ScreenPage.UNKNOWN
    )
    unknown_live = make_live_result(observation=unknown_observation)
    blocked = gate.evaluate_live(unknown_live, frame, now_ms=1010.0)
    assert blocked.allowed is False
    assert blocked.state is MatchUiState.UNKNOWN
    assert blocked.reason is MatchGateReason.UPSTREAM_OBSERVATION_UNKNOWN
    assert blocked.observation is None

    low_confidence_observation = make_screen_observation(confidence=0.59)
    low_live = make_live_result(observation=low_confidence_observation)
    assert gate.evaluate_live(low_live, frame, now_ms=1010.0).reason is (
        MatchGateReason.UPSTREAM_OBSERVATION_LOW_CONFIDENCE
    )

    mismatch_observation = make_screen_observation(timestamp_ms=999.0)
    mismatch_live = make_live_result(pts_ms=1000.0, observation=mismatch_observation)
    assert gate.evaluate_live(mismatch_live, frame, now_ms=1010.0).reason is (
        MatchGateReason.UPSTREAM_TIMESTAMP_MISMATCH
    )

    upstream_stale = make_live_result(frame_age_ms=501.0)
    assert gate.evaluate_live(upstream_stale, frame, now_ms=1010.0).reason is (
        MatchGateReason.UPSTREAM_STALE
    )
    upstream_future = make_live_result(frame_age_ms=-1.0)
    assert gate.evaluate_live(upstream_future, frame, now_ms=1010.0).reason is (
        MatchGateReason.UPSTREAM_FUTURE
    )


def test_gate_blocks_result_menu_unknown_and_classifier_failures() -> None:
    gate = MatchStateGate(max_age_ms=500)
    live = make_live_result()

    result_overlay = gate.evaluate_live(live, make_result_overlay_frame(), now_ms=1010.0)
    assert result_overlay.allowed is False
    assert result_overlay.state is MatchUiState.UNKNOWN
    assert result_overlay.confidence == 0.0
    assert result_overlay.observation is None
    assert result_overlay.reason is MatchGateReason.NOT_IN_MATCH_HUD

    result_stable = gate.evaluate_live(live, make_result_stable_frame(), now_ms=1010.0)
    assert result_stable.reason is MatchGateReason.NOT_IN_MATCH_HUD
    assert result_stable.allowed is False

    menu = gate.evaluate_live(live, make_queue_frame(), now_ms=1010.0)
    assert menu.reason is MatchGateReason.NOT_IN_MATCH_HUD
    assert menu.allowed is False

    unknown_frame = gate.evaluate_live(live, make_unknown_frame(), now_ms=1010.0)
    assert unknown_frame.allowed is False
    assert unknown_frame.state is MatchUiState.UNKNOWN
    assert unknown_frame.observation is None

    crash_gate = MatchStateGate(
        max_age_ms=500,
        classifier=RaisingClassifier(),  # type: ignore[arg-type]
    )
    crashed = crash_gate.evaluate_live(make_live_result(), make_hud_frame(), now_ms=1010.0)
    assert crashed.allowed is False
    assert crashed.state is MatchUiState.UNKNOWN
    assert crashed.reason is MatchGateReason.CLASSIFIER_ERROR
    assert crashed.observation is None

    wrong_gate = MatchStateGate(
        max_age_ms=500,
        classifier=WrongTypeClassifier(),  # type: ignore[arg-type]
    )
    wrong = wrong_gate.evaluate_live(make_live_result(), make_hud_frame(), now_ms=1010.0)
    assert wrong.reason is MatchGateReason.INVALID_OBSERVATION
    assert wrong.allowed is False

    low_obs = MatchStateObservation(
        timestamp_ms=1000.0,
        state=MatchUiState.IN_MATCH_HUD,
        confidence=0.59,
        reason=MatchStateReason.HUD_LAYOUT_MATCHED,
        evidence={},
    )
    low_gate = MatchStateGate(
        max_age_ms=500,
        classifier=StaticClassifier(low_obs),  # type: ignore[arg-type]
    )
    assert low_gate.evaluate_live(make_live_result(), make_hud_frame(), now_ms=1010.0).reason is (
        MatchGateReason.LOW_CONFIDENCE
    )

    unknown_obs = MatchStateObservation(
        timestamp_ms=1000.0,
        state=MatchUiState.UNKNOWN,
        confidence=0.90,
        reason=MatchStateReason.NO_RULE_MATCHED,
        evidence={},
    )
    unknown_gate = MatchStateGate(
        max_age_ms=500,
        classifier=StaticClassifier(unknown_obs),  # type: ignore[arg-type]
    )
    assert unknown_gate.evaluate_live(
        make_live_result(), make_hud_frame(), now_ms=1010.0
    ).reason is MatchGateReason.UNKNOWN_MATCH_STATE

    mismatch_obs = MatchStateObservation(
        timestamp_ms=999.0,
        state=MatchUiState.IN_MATCH_HUD,
        confidence=0.90,
        reason=MatchStateReason.HUD_LAYOUT_MATCHED,
        evidence={},
    )
    mismatch_gate = MatchStateGate(
        max_age_ms=500,
        classifier=StaticClassifier(mismatch_obs),  # type: ignore[arg-type]
    )
    assert mismatch_gate.evaluate_live(
        make_live_result(), make_hud_frame(), now_ms=1010.0
    ).reason is MatchGateReason.OBSERVATION_MISMATCH


def test_gate_observation_and_explicit_timestamp_paths() -> None:
    frame = make_hud_frame()
    gate = MatchStateGate(max_age_ms=500)
    observation = make_screen_observation(timestamp_ms=1000.0, confidence=0.90)
    result = gate.evaluate_observation(observation, frame, now_ms=1500.0)
    assert result.allowed is True
    assert result.state is MatchUiState.IN_MATCH_HUD
    assert result.reason is MatchGateReason.OK

    assert (
        gate.evaluate_observation(observation, frame, now_ms=1501.0).reason
        is MatchGateReason.STALE
    )
    assert (
        gate.evaluate_observation(observation, frame, now_ms=999.0).reason
        is MatchGateReason.FUTURE
    )
    unknown = make_screen_observation(
        ui_state=GameUiState.UNKNOWN, page=ScreenPage.UNKNOWN
    )
    assert gate.evaluate_observation(unknown, frame, now_ms=1000.0).reason is (
        MatchGateReason.UPSTREAM_OBSERVATION_UNKNOWN
    )
    low = make_screen_observation(confidence=0.59)
    assert gate.evaluate_observation(low, frame, now_ms=1000.0).reason is (
        MatchGateReason.UPSTREAM_OBSERVATION_LOW_CONFIDENCE
    )

    explicit = gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=1500.0)
    assert explicit.allowed is True
    assert explicit.reason is MatchGateReason.OK
    assert gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=1501.0).reason is (
        MatchGateReason.STALE
    )
    assert gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=999.0).reason is (
        MatchGateReason.FUTURE
    )
    assert gate.evaluate_frame(
        make_result_overlay_frame(), timestamp_ms=1000.0, now_ms=1010.0
    ).reason is MatchGateReason.NOT_IN_MATCH_HUD

    for bad_timestamp in (-1.0, True, "1000", float("nan"), None):
        blocked = gate.evaluate(
            frame, now_ms=1000.0, timestamp_ms=bad_timestamp
        )
        assert blocked.allowed is False
        assert blocked.state is MatchUiState.UNKNOWN
        assert blocked.reason in {
            MatchGateReason.INVALID_TIMESTAMP_MS,
            MatchGateReason.INVALID_INPUT,
        }


def test_gate_invalid_now_inputs_and_constructor_validation() -> None:
    gate = MatchStateGate(max_age_ms=500)
    frame = make_hud_frame()
    for bad_now in (-1.0, True, "1000", float("nan"), float("inf"), None):
        blocked = gate.evaluate_frame(frame, timestamp_ms=1000.0, now_ms=bad_now)
        assert blocked.allowed is False
        assert blocked.state is MatchUiState.UNKNOWN
        assert blocked.reason is MatchGateReason.INVALID_NOW_MS
        assert blocked.observation is None

    no_source = gate.evaluate(frame, now_ms=1000.0)
    assert no_source.reason is MatchGateReason.INVALID_INPUT
    multiple_sources = gate.evaluate(
        frame,
        now_ms=1000.0,
        timestamp_ms=1000.0,
        observation=make_screen_observation(),
    )
    assert multiple_sources.reason is MatchGateReason.INVALID_INPUT

    for bad_age in (-1, True, 1.5, "500"):
        with pytest.raises(ValueError):
            MatchStateGate(max_age_ms=bad_age)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        MatchStateGate(config="bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        MatchStateGate(classifier=object())  # type: ignore[arg-type]
    config = MatchStateConfig(min_confidence=0.70, min_hud_border_green=0.30)
    gated = MatchStateGate(config=config, max_age_ms=250)
    assert gated.config == config
    assert gated.max_age_ms == 250
    assert gated.evaluate_live(
        make_live_result(), make_hud_frame(), now_ms=1010.0
    ).allowed is True


def test_gate_is_stateless_after_failure_and_never_emits_actions() -> None:
    gate = MatchStateGate(max_age_ms=500)
    live = make_live_result()
    first = gate.evaluate_live(live, make_hud_frame(), now_ms=1010.0)
    assert first.allowed is True

    blocked = gate.evaluate_live(live, make_result_overlay_frame(), now_ms=1010.0)
    assert blocked.allowed is False
    assert blocked.state is MatchUiState.UNKNOWN
    assert blocked.observation is None
    again = gate.evaluate_live(live, make_hud_frame(), now_ms=1010.0)
    assert again.allowed is True

    dumped_result = first.model_dump(mode="json")
    for forbidden_key in ("action", "actions", "command", "dispatch", "touch", "tap"):
        assert forbidden_key not in dumped_result
    assert dumped_result["allowed"] is True
    assert dumped_result["state"] == "in_match_hud"
    assert dumped_result["observation"]["state"] == "in_match_hud"

    forbidden_prefixes = (
        "socket",
        "subprocess",
        "urllib",
        "http",
        "requests",
        "httpx",
        "openai",
        "anthropic",
        "transformers",
        "torch",
        "llm",
        "av",
        "qiuqiu.device",
        "qiuqiu.speech",
        "qiuqiu.runtime",
        "qiuqiu.skills",
        "winsound",
        "sounddevice",
        "pyttsx3",
        "adb",
        "scrcpy",
    )
    tree = ast.parse(MATCH_MODULE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for module_name in imported:
        assert not module_name.startswith(forbidden_prefixes), (
            f"match_state.py imports forbidden module {module_name}"
        )

    def blocked_call(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network/subprocess/sleep/device access is forbidden")

    original_socket = socket.socket
    original_popen = subprocess.Popen
    original_run = subprocess.run
    original_sleep = time.sleep
    socket.socket = blocked_call  # type: ignore[misc]
    subprocess.Popen = blocked_call  # type: ignore[misc]
    subprocess.run = blocked_call  # type: ignore[misc]
    time.sleep = blocked_call  # type: ignore[misc]
    try:
        observation = ConservativeMatchStateClassifier().observe(make_hud_frame(), 0.0)
        assert observation.state is MatchUiState.IN_MATCH_HUD
        allowed = MatchStateGate(max_age_ms=500).evaluate_frame(
            make_hud_frame(), timestamp_ms=0.0, now_ms=0.0
        )
        assert allowed.allowed is True
    finally:
        socket.socket = original_socket  # type: ignore[misc]
        subprocess.Popen = original_popen  # type: ignore[misc]
        subprocess.run = original_run  # type: ignore[misc]
        time.sleep = original_sleep  # type: ignore[misc]
