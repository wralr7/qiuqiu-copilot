import socket
import subprocess
import time

import pytest
from pydantic import ValidationError

from qiuqiu.vision.live_state import LiveFrameReason, LiveVisionFrameResult
from qiuqiu.vision.screen_state import ScreenObservation, ScreenPage, ui_state_for_page
from qiuqiu.vision.snapshot_adapter import (
    DEFAULT_MAX_AGE_MS,
    DEFAULT_MIN_CONFIDENCE,
    VisionSnapshotAdapter,
    VisionSnapshotConfigError,
    VisionSnapshotReason,
    VisionSnapshotResult,
    VisionStateProvider,
    observation_to_world_snapshot,
)
from qiuqiu.world.models import (
    GameProfileRef,
    GameUiState,
    StateProviderKind,
    WorldSnapshot,
)


def make_profile(**overrides: object) -> GameProfileRef:
    data: dict[str, object] = {
        "profile_id": "fixture_profile",
        "game_version": "19.6.0",
        "mode": "fixture_mode",
        "ui_layout_hash": "fixture_hash",
        "validated": True,
    }
    data.update(overrides)
    return GameProfileRef(**data)  # type: ignore[arg-type]


def make_observation(
    *,
    page: ScreenPage = ScreenPage.LOBBY,
    ui_state: GameUiState | None = None,
    confidence: float = 0.90,
    timestamp_ms: float = 1000.0,
    evidence: dict | None = None,
) -> ScreenObservation:
    if ui_state is None:
        ui_state = ui_state_for_page(page)
    return ScreenObservation(
        timestamp_ms=timestamp_ms,
        ui_state=ui_state,
        page=page,
        confidence=confidence,
        evidence=evidence if evidence is not None else {"reason": "fixture"},
    )


def make_live(
    observation: ScreenObservation | None = None,
    *,
    accepted: bool = True,
    reason: LiveFrameReason = LiveFrameReason.OK,
    pts_ms: float | None = None,
    age_ms: float = 50.0,
    now_ms: float | None = None,
    width: int | None = 640,
    height: int | None = 360,
) -> LiveVisionFrameResult:
    if observation is None:
        observation = make_observation(timestamp_ms=1000.0 if pts_ms is None else pts_ms)
    pts = float(observation.timestamp_ms) if pts_ms is None else float(pts_ms)
    resolved_now = pts + float(age_ms) if now_ms is None else float(now_ms)
    return LiveVisionFrameResult(
        pts_ms=pts,
        now_ms=resolved_now,
        frame_age_ms=float(age_ms),
        width=width,
        height=height,
        observation=observation,
        accepted=accepted,
        reason=reason,
        is_key_frame=True,
    )


class FakeClock:
    def __init__(self, value) -> None:
        self.value = value
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.value


def assert_rejected(
    result: VisionSnapshotResult,
    expected_reason: VisionSnapshotReason,
    *,
    detail_contains: str | None = None,
) -> None:
    assert isinstance(result, VisionSnapshotResult)
    assert result.accepted is False
    assert result.reason is expected_reason
    if detail_contains is not None:
        assert detail_contains in result.detail
    snapshot = result.snapshot
    assert isinstance(snapshot, WorldSnapshot)
    assert snapshot.ui_state is GameUiState.UNKNOWN
    assert snapshot.mode == "unknown"
    assert snapshot.game_profile is None
    assert snapshot.entities == []
    assert snapshot.confidence == 0.0
    assert snapshot.provider is StateProviderKind.VISION
    assert snapshot.provider_verified is False
    assert snapshot.stale is True
    assert snapshot.timestamp_ms >= 0


# ---------------------------------------------------------------------------
# Accepted mapping
# ---------------------------------------------------------------------------


def test_accepts_known_lobby_with_exact_field_mapping() -> None:
    observation = make_observation(
        page=ScreenPage.LOBBY,
        confidence=0.87,
        timestamp_ms=1000.0,
    )
    result = observation_to_world_snapshot(observation, now_ms=1200, max_age_ms=500)
    assert result.accepted is True
    assert result.reason is VisionSnapshotReason.OK
    assert result.detail == ""
    snapshot = result.snapshot
    assert isinstance(snapshot.timestamp_ms, int)
    assert snapshot.timestamp_ms == 1000
    assert snapshot.ui_state is GameUiState.LOBBY
    assert snapshot.mode == "unknown"
    assert snapshot.game_profile is None
    assert snapshot.entities == []
    assert snapshot.own_entities == []
    assert snapshot.teammate_entities == []
    assert snapshot.enemy_entities == []
    assert snapshot.spike_entities == []
    assert snapshot.edible_entities == []
    assert snapshot.own_cells == []
    assert snapshot.teammate_cells == []
    assert snapshot.enemy_cells == []
    assert snapshot.spike_cells == []
    assert snapshot.edible_cells == []
    assert snapshot.confidence == pytest.approx(0.87)
    assert snapshot.provider is StateProviderKind.VISION
    assert snapshot.provider_verified is False
    assert snapshot.stale is False
    assert snapshot.is_stale(1200, 500) is False
    assert snapshot.is_fresh(1200, 500) is True


@pytest.mark.parametrize(
    ("page", "expected_ui"),
    [
        (ScreenPage.LOBBY, GameUiState.LOBBY),
        (ScreenPage.MODES, GameUiState.MENU),
        (ScreenPage.RULES, GameUiState.MENU),
        (ScreenPage.SETTINGS, GameUiState.MENU),
        (ScreenPage.TRAINING_TAB, GameUiState.MENU),
    ],
)
def test_known_pages_map_to_expected_ui_state(
    page: ScreenPage, expected_ui: GameUiState
) -> None:
    observation = make_observation(page=page, timestamp_ms=2000.0)
    result = observation_to_world_snapshot(observation, now_ms=2010)
    assert result.accepted is True
    assert result.snapshot.ui_state is expected_ui
    assert result.snapshot.entities == []
    assert result.snapshot.provider is StateProviderKind.VISION
    assert result.snapshot.provider_verified is False
    assert result.snapshot.mode == "unknown"


def test_accepts_accepted_live_frame_result() -> None:
    observation = make_observation(
        page=ScreenPage.LOBBY,
        confidence=0.91,
        timestamp_ms=1000.0,
    )
    live = make_live(observation, accepted=True, reason=LiveFrameReason.OK, age_ms=50.0)
    result = observation_to_world_snapshot(live, now_ms=1050, max_age_ms=500)
    assert result.accepted is True
    assert result.reason is VisionSnapshotReason.OK
    snapshot = result.snapshot
    assert snapshot.timestamp_ms == 1000
    assert snapshot.ui_state is GameUiState.LOBBY
    assert snapshot.confidence == pytest.approx(0.91)
    assert snapshot.mode == "unknown"
    assert snapshot.game_profile is None
    assert snapshot.entities == []
    assert snapshot.provider is StateProviderKind.VISION
    assert snapshot.provider_verified is False
    assert snapshot.stale is False
    assert snapshot.is_fresh(1050, 500) is True

    later = observation_to_world_snapshot(live, now_ms=1400, max_age_ms=500)
    assert later.accepted is True
    assert later.snapshot.is_fresh(1400, 500) is True


def test_live_result_rounding_boundary_and_rejected_stale_consistency() -> None:
    observation = make_observation(timestamp_ms=1000.6, confidence=0.9)
    live = make_live(observation, pts_ms=1000.6, age_ms=50.0)
    accepted = observation_to_world_snapshot(live, now_ms=1500, max_age_ms=500)
    assert accepted.accepted is True
    assert accepted.snapshot.timestamp_ms == 1001
    assert accepted.snapshot.is_fresh(1500, 500) is True

    # Raw age 500.4 > 500 must be rejected even though rounded timestamp would
    # give an age of 500; the rejected snapshot is stale regardless.
    stale = observation_to_world_snapshot(live, now_ms=1501, max_age_ms=500)
    assert stale.accepted is False
    assert stale.reason is VisionSnapshotReason.STALE
    assert stale.snapshot.timestamp_ms == 1001
    assert stale.snapshot.is_stale(1501, 500) is True
    assert stale.snapshot.is_fresh(1501, 500) is False


# ---------------------------------------------------------------------------
# Age / future boundaries
# ---------------------------------------------------------------------------


def test_age_boundaries_equal_accepted_and_above_rejected() -> None:
    observation = make_observation(timestamp_ms=1000.0)
    accepted = observation_to_world_snapshot(observation, now_ms=1500, max_age_ms=500)
    assert accepted.accepted is True
    assert accepted.snapshot.timestamp_ms == 1000
    assert accepted.snapshot.is_stale(1500, 500) is False
    assert accepted.snapshot.is_fresh(1500, 500) is True

    rejected = observation_to_world_snapshot(observation, now_ms=1501, max_age_ms=500)
    assert_rejected(rejected, VisionSnapshotReason.STALE)
    assert rejected.snapshot.timestamp_ms == 1000
    assert rejected.snapshot.is_stale(1501, 500) is True
    assert rejected.snapshot.is_fresh(1501, 500) is False
    assert rejected.snapshot.is_stale(1000, 500) is True
    assert rejected.snapshot.is_stale(999999, 100000) is True

    zero_boundary = observation_to_world_snapshot(
        observation, now_ms=1000, max_age_ms=0
    )
    assert zero_boundary.accepted is True
    zero_rejected = observation_to_world_snapshot(
        observation, now_ms=1001, max_age_ms=0
    )
    assert_rejected(zero_rejected, VisionSnapshotReason.STALE)


def test_fractional_timestamp_rounding_and_age_gate() -> None:
    accepted = observation_to_world_snapshot(
        make_observation(timestamp_ms=1000.4),
        now_ms=1500,
        max_age_ms=500,
    )
    assert accepted.accepted is True
    assert accepted.snapshot.timestamp_ms == 1000
    assert accepted.snapshot.is_fresh(1500, 500) is True

    # Raw age is 500.4ms (> 500) even though rounding would yield 500ms.
    rejected = observation_to_world_snapshot(
        make_observation(timestamp_ms=999.6),
        now_ms=1500,
        max_age_ms=500,
    )
    assert_rejected(rejected, VisionSnapshotReason.STALE)

    rounded_up = observation_to_world_snapshot(
        make_observation(timestamp_ms=1000.6),
        now_ms=1500,
        max_age_ms=500,
    )
    assert rounded_up.accepted is True
    assert rounded_up.snapshot.timestamp_ms == 1001
    assert rounded_up.snapshot.is_fresh(1500, 500) is True


def test_future_timestamps_rejected() -> None:
    future_observation = make_observation(timestamp_ms=1001.0)
    rejected = observation_to_world_snapshot(
        future_observation, now_ms=1000, max_age_ms=500
    )
    assert_rejected(rejected, VisionSnapshotReason.FUTURE)
    assert rejected.snapshot.timestamp_ms == 1001
    assert rejected.snapshot.is_stale(1000, 500) is True

    fractional_future = observation_to_world_snapshot(
        make_observation(timestamp_ms=1000.6), now_ms=1000, max_age_ms=500
    )
    assert_rejected(fractional_future, VisionSnapshotReason.FUTURE)

    live_future = make_live(
        make_observation(timestamp_ms=1001.0),
        pts_ms=1001.0,
        age_ms=-1.0,
        now_ms=1000.0,
    )
    live_rejected = observation_to_world_snapshot(
        live_future, now_ms=1000, max_age_ms=500
    )
    assert_rejected(live_rejected, VisionSnapshotReason.FUTURE)
    assert "negative" in live_rejected.detail


# ---------------------------------------------------------------------------
# Observation state / confidence / consistency
# ---------------------------------------------------------------------------


def test_unknown_observation_rejected() -> None:
    unknown = make_observation(
        page=ScreenPage.UNKNOWN,
        ui_state=GameUiState.UNKNOWN,
        confidence=0.0,
    )
    result = observation_to_world_snapshot(unknown, now_ms=1000)
    assert_rejected(result, VisionSnapshotReason.UNKNOWN_STATE)
    assert result.snapshot.timestamp_ms == 1000


def test_inconsistent_page_ui_state_rejected_without_leaking_known_state() -> None:
    mismatched = make_observation(
        page=ScreenPage.LOBBY,
        ui_state=GameUiState.MENU,
        confidence=0.99,
    )
    result = observation_to_world_snapshot(mismatched, now_ms=1000)
    assert_rejected(result, VisionSnapshotReason.INCONSISTENT_OBSERVATION)

    alive = make_observation(
        page=ScreenPage.LOBBY,
        ui_state=GameUiState.ALIVE,
        confidence=0.99,
    )
    alive_result = observation_to_world_snapshot(alive, now_ms=1000)
    assert_rejected(alive_result, VisionSnapshotReason.INCONSISTENT_OBSERVATION)
    assert alive_result.snapshot.ui_state is GameUiState.UNKNOWN

    page_unknown_but_ui_known = make_observation(
        page=ScreenPage.UNKNOWN,
        ui_state=GameUiState.LOBBY,
        confidence=0.99,
    )
    unknown_result = observation_to_world_snapshot(
        page_unknown_but_ui_known, now_ms=1000
    )
    assert_rejected(unknown_result, VisionSnapshotReason.UNKNOWN_STATE)


def test_low_confidence_and_threshold_boundaries() -> None:
    low = observation_to_world_snapshot(
        make_observation(confidence=0.5999), now_ms=1000, min_confidence=0.60
    )
    assert_rejected(low, VisionSnapshotReason.LOW_CONFIDENCE)
    assert "0.5999" in low.detail

    at_min = observation_to_world_snapshot(
        make_observation(confidence=0.60), now_ms=1000, min_confidence=0.60
    )
    assert at_min.accepted is True
    assert at_min.snapshot.confidence == pytest.approx(0.60)

    custom_low = observation_to_world_snapshot(
        make_observation(confidence=0.79), now_ms=1000, min_confidence=0.80
    )
    assert_rejected(custom_low, VisionSnapshotReason.LOW_CONFIDENCE)
    custom_ok = observation_to_world_snapshot(
        make_observation(confidence=0.80), now_ms=1000, min_confidence=0.80
    )
    assert custom_ok.accepted is True

    assert DEFAULT_MIN_CONFIDENCE == 0.60


@pytest.mark.parametrize(
    "bad_min_confidence",
    [float("nan"), float("inf"), -0.1, 1.1, True, "0.6", None],
)
def test_invalid_min_confidence_rejected(bad_min_confidence) -> None:
    result = observation_to_world_snapshot(
        make_observation(),
        now_ms=1000,
        min_confidence=bad_min_confidence,
    )
    assert_rejected(result, VisionSnapshotReason.INVALID_MIN_CONFIDENCE)
    assert result.snapshot.timestamp_ms == 1000


# ---------------------------------------------------------------------------
# LiveVisionFrameResult rejection mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("live_reason", "expected_reason"),
    [
        (LiveFrameReason.FRAME_STALE, VisionSnapshotReason.STALE),
        (LiveFrameReason.FUTURE_PTS, VisionSnapshotReason.FUTURE),
        (LiveFrameReason.GEOMETRY_MISMATCH, VisionSnapshotReason.GEOMETRY),
        (LiveFrameReason.ROTATION_MISMATCH, VisionSnapshotReason.GEOMETRY),
        (LiveFrameReason.DECODE_ERROR, VisionSnapshotReason.DECODE_ERROR),
        (LiveFrameReason.DECODER_FAILED, VisionSnapshotReason.DECODE_ERROR),
        (LiveFrameReason.NO_FRAME_DECODED, VisionSnapshotReason.DECODE_ERROR),
        (LiveFrameReason.UNEXPECTED_FRAME_COUNT, VisionSnapshotReason.DECODE_ERROR),
        (LiveFrameReason.PTS_DUPLICATE, VisionSnapshotReason.PTS_ERROR),
        (LiveFrameReason.PTS_REGRESSION, VisionSnapshotReason.PTS_ERROR),
        (LiveFrameReason.CLOCK_REGRESSION, VisionSnapshotReason.CLOCK_REGRESSION),
        (LiveFrameReason.LOW_CONFIDENCE, VisionSnapshotReason.LOW_CONFIDENCE),
        (LiveFrameReason.UNKNOWN_STATE, VisionSnapshotReason.UNKNOWN_STATE),
        (LiveFrameReason.CLASSIFICATION_ERROR, VisionSnapshotReason.LIVE_REJECTED),
        (LiveFrameReason.INVALID_OBSERVATION, VisionSnapshotReason.LIVE_REJECTED),
        (
            LiveFrameReason.OBSERVATION_TIMESTAMP_MISMATCH,
            VisionSnapshotReason.LIVE_REJECTED,
        ),
    ],
)
def test_live_rejected_results_map_fail_closed(
    live_reason: LiveFrameReason, expected_reason: VisionSnapshotReason
) -> None:
    live = make_live(
        make_observation(confidence=0.95),
        accepted=False,
        reason=live_reason,
        width=None,
        height=None,
    )
    result = observation_to_world_snapshot(live, now_ms=1050, max_age_ms=500)
    assert_rejected(result, expected_reason, detail_contains=live_reason.value)
    assert result.snapshot.timestamp_ms == 1000


def test_live_rejected_with_ok_reason_still_rejected() -> None:
    live = make_live(make_observation(), accepted=False, reason=LiveFrameReason.OK)
    result = observation_to_world_snapshot(live, now_ms=1050)
    assert_rejected(result, VisionSnapshotReason.LIVE_REJECTED)


def test_live_accepted_true_inconsistent_results_rejected() -> None:
    inconsistent_reason = make_live(
        make_observation(),
        accepted=True,
        reason=LiveFrameReason.FRAME_STALE,
    )
    result = observation_to_world_snapshot(inconsistent_reason, now_ms=1050)
    assert_rejected(result, VisionSnapshotReason.LIVE_REJECTED, detail_contains="inconsistent")

    mismatched_observation = make_observation(timestamp_ms=1000.0)
    mismatched_pts = make_live(
        mismatched_observation,
        accepted=True,
        pts_ms=1001.0,
        age_ms=50.0,
    )
    mismatch = observation_to_world_snapshot(mismatched_pts, now_ms=1050)
    assert_rejected(mismatch, VisionSnapshotReason.TIMESTAMP_MISMATCH)
    assert "1000.0" in mismatch.detail

    inconsistent_age = LiveVisionFrameResult(
        pts_ms=1000.0,
        now_ms=1060.0,
        frame_age_ms=50.0,  # should be 60.0
        width=640,
        height=360,
        observation=make_observation(timestamp_ms=1000.0),
        accepted=True,
        reason=LiveFrameReason.OK,
    )
    age_result = observation_to_world_snapshot(inconsistent_age, now_ms=1060)
    assert_rejected(age_result, VisionSnapshotReason.INVALID_INPUT)
    assert "frame_age_ms" in age_result.detail

    stale_source = make_live(
        make_observation(timestamp_ms=1000.0),
        accepted=True,
        pts_ms=1000.0,
        age_ms=600.0,
    )
    stale_result = observation_to_world_snapshot(stale_source, now_ms=1600, max_age_ms=500)
    assert_rejected(stale_result, VisionSnapshotReason.STALE)

    unknown_observation = make_observation(
        page=ScreenPage.UNKNOWN,
        ui_state=GameUiState.UNKNOWN,
        confidence=0.0,
        timestamp_ms=1000.0,
    )
    unknown_live = make_live(unknown_observation, accepted=True, age_ms=10.0)
    unknown_result = observation_to_world_snapshot(unknown_live, now_ms=1010)
    assert_rejected(unknown_result, VisionSnapshotReason.UNKNOWN_STATE)


def test_live_invalid_fields_rejected() -> None:
    observation = make_observation(timestamp_ms=1000.0)
    base_kwargs = {
        "pts_ms": 1000.0,
        "now_ms": 1050.0,
        "frame_age_ms": 50.0,
        "width": 640,
        "height": 360,
        "observation": observation,
        "accepted": True,
        "reason": LiveFrameReason.OK,
    }
    bad_observation = LiveVisionFrameResult(**{**base_kwargs, "observation": "bad"})
    assert_rejected(
        observation_to_world_snapshot(bad_observation, now_ms=1050),
        VisionSnapshotReason.INVALID_INPUT,
    )
    bad_accepted = LiveVisionFrameResult(**{**base_kwargs, "accepted": "yes"})
    assert_rejected(
        observation_to_world_snapshot(bad_accepted, now_ms=1050),
        VisionSnapshotReason.INVALID_INPUT,
    )
    bad_reason = LiveVisionFrameResult(**{**base_kwargs, "reason": "ok"})
    assert_rejected(
        observation_to_world_snapshot(bad_reason, now_ms=1050),
        VisionSnapshotReason.INVALID_INPUT,
    )
    bad_pts = LiveVisionFrameResult(**{**base_kwargs, "pts_ms": float("nan")})
    assert_rejected(
        observation_to_world_snapshot(bad_pts, now_ms=1050),
        VisionSnapshotReason.INVALID_INPUT,
    )
    bad_source_now = LiveVisionFrameResult(**{**base_kwargs, "now_ms": float("inf")})
    assert_rejected(
        observation_to_world_snapshot(bad_source_now, now_ms=1050),
        VisionSnapshotReason.INVALID_INPUT,
    )
    bad_age = LiveVisionFrameResult(**{**base_kwargs, "frame_age_ms": float("nan")})
    assert_rejected(
        observation_to_world_snapshot(bad_age, now_ms=1050),
        VisionSnapshotReason.INVALID_INPUT,
    )


# ---------------------------------------------------------------------------
# Profile handling
# ---------------------------------------------------------------------------


def test_profile_matching_and_mode_rules() -> None:
    observation = make_observation(confidence=0.90, timestamp_ms=1000.0)
    profile = make_profile()
    expected = make_profile()

    no_profile = observation_to_world_snapshot(observation, now_ms=1010)
    assert no_profile.accepted is True
    assert no_profile.snapshot.mode == "unknown"
    assert no_profile.snapshot.game_profile is None

    with_profile = observation_to_world_snapshot(
        observation, now_ms=1010, profile=profile
    )
    assert with_profile.accepted is True
    assert with_profile.snapshot.mode == profile.mode
    assert with_profile.snapshot.game_profile is profile
    assert with_profile.snapshot.entities == []
    assert with_profile.snapshot.provider is StateProviderKind.VISION
    assert with_profile.snapshot.provider_verified is False

    matched = observation_to_world_snapshot(
        observation,
        now_ms=1010,
        profile=profile,
        expected_profile=expected,
        require_profile=True,
    )
    assert matched.accepted is True
    assert matched.snapshot.mode == profile.mode
    assert matched.snapshot.game_profile is profile


@pytest.mark.parametrize(
    "profile_overrides",
    [
        {"profile_id": "other_profile"},
        {"game_version": "19.6.1"},
        {"mode": "other_mode"},
        {"ui_layout_hash": "other_hash"},
        {"validated": False},
    ],
)
def test_profile_mismatch_or_unvalidated_rejected(profile_overrides: dict) -> None:
    observation = make_observation()
    profile = make_profile(**profile_overrides)
    expected = make_profile()
    result = observation_to_world_snapshot(
        observation,
        now_ms=1010,
        profile=profile,
        expected_profile=expected,
    )
    assert_rejected(result, VisionSnapshotReason.PROFILE_MISMATCH)
    assert result.snapshot.mode == "unknown"
    assert result.snapshot.game_profile is None


def test_profile_requirements_and_invalid_profile_types() -> None:
    observation = make_observation()

    required = observation_to_world_snapshot(
        observation, now_ms=1010, require_profile=True
    )
    assert_rejected(required, VisionSnapshotReason.PROFILE_REQUIRED)

    expected_without_profile = observation_to_world_snapshot(
        observation, now_ms=1010, expected_profile=make_profile()
    )
    assert_rejected(expected_without_profile, VisionSnapshotReason.PROFILE_MISMATCH)

    profile = make_profile()
    unvalidated = observation_to_world_snapshot(
        observation, now_ms=1010, profile=make_profile(validated=False)
    )
    assert_rejected(unvalidated, VisionSnapshotReason.PROFILE_MISMATCH)

    wrong_profile = observation_to_world_snapshot(
        observation, now_ms=1010, profile={"mode": "fixture_mode"}  # type: ignore[arg-type]
    )
    assert_rejected(wrong_profile, VisionSnapshotReason.INVALID_INPUT)
    wrong_expected = observation_to_world_snapshot(
        observation,
        now_ms=1010,
        profile=profile,
        expected_profile="fixture",  # type: ignore[arg-type]
    )
    assert_rejected(wrong_expected, VisionSnapshotReason.INVALID_INPUT)


def test_profile_not_attached_on_rejected_snapshot() -> None:
    profile = make_profile()
    stale = observation_to_world_snapshot(
        make_observation(timestamp_ms=1000.0),
        now_ms=2000,
        max_age_ms=500,
        profile=profile,
    )
    assert_rejected(stale, VisionSnapshotReason.STALE)
    assert stale.snapshot.game_profile is None
    assert stale.snapshot.mode == "unknown"

    low = observation_to_world_snapshot(
        make_observation(confidence=0.1),
        now_ms=1000,
        profile=profile,
    )
    assert_rejected(low, VisionSnapshotReason.LOW_CONFIDENCE)
    assert low.snapshot.game_profile is None
    assert low.snapshot.mode == "unknown"


# ---------------------------------------------------------------------------
# Invalid input / clock / thresholds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_source",
    [None, "observation", 123, object(), {"page": "lobby"}, []],
)
def test_invalid_sources_fail_closed(bad_source) -> None:
    result = observation_to_world_snapshot(bad_source, now_ms=1234)
    assert_rejected(result, VisionSnapshotReason.INVALID_INPUT)
    assert result.snapshot.timestamp_ms == 1234


@pytest.mark.parametrize("bad_now", [None, -1, True, 1000.5, "1000"])
def test_invalid_now_fails_closed(bad_now) -> None:
    result = observation_to_world_snapshot(make_observation(), now_ms=bad_now)
    assert_rejected(result, VisionSnapshotReason.INVALID_NOW)
    assert result.snapshot.timestamp_ms == 1000


@pytest.mark.parametrize("bad_max_age", [-1, True, 1.5, "500", None])
def test_invalid_max_age_fails_closed(bad_max_age) -> None:
    result = observation_to_world_snapshot(
        make_observation(), now_ms=1000, max_age_ms=bad_max_age
    )
    assert_rejected(result, VisionSnapshotReason.INVALID_MAX_AGE)
    assert result.snapshot.timestamp_ms == 1000


@pytest.mark.parametrize("bad_require_profile", [1, "yes", None])
def test_invalid_require_profile_fails_closed(bad_require_profile) -> None:
    result = observation_to_world_snapshot(
        make_observation(), now_ms=1000, require_profile=bad_require_profile
    )
    assert_rejected(result, VisionSnapshotReason.INVALID_INPUT)


def test_rejection_timestamp_fallback_is_safe() -> None:
    invalid_source = object()
    result = observation_to_world_snapshot(invalid_source, now_ms=-5)
    assert result.accepted is False
    assert result.reason is VisionSnapshotReason.INVALID_NOW
    assert result.snapshot.timestamp_ms == 0
    assert result.snapshot.stale is True

    invalid_now_valid_source = observation_to_world_snapshot(
        make_observation(timestamp_ms=1000.0), now_ms=None
    )
    assert invalid_now_valid_source.reason is VisionSnapshotReason.INVALID_NOW
    assert invalid_now_valid_source.snapshot.timestamp_ms == 1000
    assert invalid_now_valid_source.snapshot.is_stale(1000, 500) is True


def test_defaults_are_explicit() -> None:
    assert DEFAULT_MAX_AGE_MS == 500
    assert DEFAULT_MIN_CONFIDENCE == 0.60


# ---------------------------------------------------------------------------
# WorldSnapshot consistency
# ---------------------------------------------------------------------------


def test_rejected_snapshot_always_stale_across_valid_now_max_pairs() -> None:
    cases = [
        observation_to_world_snapshot(
            make_observation(page=ScreenPage.UNKNOWN, ui_state=GameUiState.UNKNOWN),
            now_ms=1000,
        ),
        observation_to_world_snapshot(
            make_observation(confidence=0.1), now_ms=1000
        ),
        observation_to_world_snapshot(
            make_observation(timestamp_ms=1000.0), now_ms=2000, max_age_ms=500
        ),
        observation_to_world_snapshot(
            make_observation(timestamp_ms=1001.0), now_ms=1000
        ),
    ]
    for result in cases:
        assert result.accepted is False
        for now, max_age in ((1000, 500), (2000, 500), (0, 0), (100000, 100000)):
            assert result.snapshot.is_stale(now, max_age) is True
            assert result.snapshot.is_fresh(now, max_age) is False


# ---------------------------------------------------------------------------
# Adapter: injected clock, regression, no old state
# ---------------------------------------------------------------------------


def test_adapter_observe_and_snapshot_with_injected_clock() -> None:
    clock = FakeClock(1000)
    adapter = VisionSnapshotAdapter(
        now_ms=clock,
        max_age_ms=500,
        min_confidence=0.60,
    )
    assert isinstance(adapter, VisionStateProvider)
    assert adapter.max_age_ms == 500
    assert adapter.min_confidence == 0.60
    assert adapter.profile is None
    assert adapter.expected_profile is None
    assert adapter.require_profile is False

    observation = make_observation(timestamp_ms=950.0, confidence=0.88)
    result = adapter.observe(observation)
    assert result.accepted is True
    assert clock.calls == 1
    assert adapter.last_now_ms == 1000
    assert result.snapshot.ui_state is GameUiState.LOBBY
    assert result.snapshot.timestamp_ms == 950
    assert result.snapshot.confidence == pytest.approx(0.88)
    assert result.snapshot.entities == []
    assert result.snapshot.provider_verified is False

    snapshot = adapter.snapshot(observation, now_ms=1100)
    assert isinstance(snapshot, WorldSnapshot)
    assert snapshot.is_fresh(1100, 500) is True
    assert adapter.last_now_ms == 1100


def test_adapter_clock_regression_and_no_old_state_reuse() -> None:
    clock = FakeClock(2000)
    adapter = VisionSnapshotAdapter(now_ms=clock, max_age_ms=500)

    lobby = make_observation(
        page=ScreenPage.LOBBY, timestamp_ms=1950.0, confidence=0.90
    )
    accepted = adapter.observe(lobby)
    assert accepted.accepted is True
    assert accepted.snapshot.ui_state is GameUiState.LOBBY
    assert accepted.snapshot.is_fresh(2000, 500) is True

    clock.value = 1900
    regressed = adapter.observe(
        make_observation(page=ScreenPage.MODES, timestamp_ms=1850.0, confidence=0.95)
    )
    assert_rejected(regressed, VisionSnapshotReason.CLOCK_REGRESSION)
    assert regressed.snapshot.timestamp_ms == 1850
    assert regressed.snapshot.ui_state is GameUiState.UNKNOWN
    assert adapter.last_now_ms == 2000

    clock.value = 2100
    low = adapter.observe(
        make_observation(page=ScreenPage.LOBBY, timestamp_ms=2050.0, confidence=0.10)
    )
    assert_rejected(low, VisionSnapshotReason.LOW_CONFIDENCE)
    assert low.snapshot.ui_state is GameUiState.UNKNOWN
    assert low.snapshot.confidence == 0.0
    assert low.snapshot.entities == []

    clock.value = 2200
    menu = adapter.observe(
        make_observation(page=ScreenPage.MODES, timestamp_ms=2150.0, confidence=0.80)
    )
    assert menu.accepted is True
    assert menu.snapshot.ui_state is GameUiState.MENU
    assert menu.snapshot.is_fresh(2200, 500) is True
    assert menu.snapshot.is_stale(2200, 500) is False

    clock.value = 2300
    invalid = adapter.observe(object())  # type: ignore[arg-type]
    assert_rejected(invalid, VisionSnapshotReason.INVALID_INPUT)
    assert invalid.snapshot.timestamp_ms == 2300


def test_adapter_explicit_now_overrides_clock_and_updates_watermark() -> None:
    clock = FakeClock(1000)
    adapter = VisionSnapshotAdapter(now_ms=clock)
    obs = make_observation(timestamp_ms=2900.0)
    result = adapter.observe(obs, now_ms=3000)
    assert result.accepted is True
    assert clock.calls == 0
    assert adapter.last_now_ms == 3000
    clock.value = 2500
    regressed = adapter.observe(make_observation(timestamp_ms=2450.0))
    assert_rejected(regressed, VisionSnapshotReason.CLOCK_REGRESSION)


@pytest.mark.parametrize("bad_clock_value", [None, 1000.5, True, -1, "1000"])
def test_adapter_invalid_clock_value_fails_closed(bad_clock_value) -> None:
    adapter = VisionSnapshotAdapter(now_ms=lambda: bad_clock_value)
    result = adapter.observe(make_observation(timestamp_ms=1000.0))
    assert_rejected(result, VisionSnapshotReason.INVALID_NOW)
    assert result.snapshot.timestamp_ms == 1000
    assert adapter.last_now_ms is None


def test_adapter_clock_callable_exception_fails_closed() -> None:
    def broken_clock():
        raise RuntimeError("clock down")

    adapter = VisionSnapshotAdapter(now_ms=broken_clock)
    result = adapter.observe(make_observation(timestamp_ms=1000.0))
    assert_rejected(result, VisionSnapshotReason.INVALID_NOW)
    assert "clock down" in result.detail
    assert adapter.last_now_ms is None


def test_adapter_without_clock_or_now_rejected() -> None:
    adapter = VisionSnapshotAdapter()
    result = adapter.observe(make_observation(timestamp_ms=1000.0))
    assert_rejected(result, VisionSnapshotReason.INVALID_NOW)
    assert result.snapshot.timestamp_ms == 1000
    accepted = adapter.observe(make_observation(timestamp_ms=1000.0), now_ms=1010)
    assert accepted.accepted is True


def test_adapter_constructor_validates_static_configuration() -> None:
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(max_age_ms=-1)
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(max_age_ms=True)
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(max_age_ms=1.5)  # type: ignore[arg-type]
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(min_confidence=1.1)
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(min_confidence=float("nan"))
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(min_confidence=True)  # type: ignore[arg-type]
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(require_profile=1)  # type: ignore[arg-type]
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(profile={"mode": "x"})  # type: ignore[arg-type]
    with pytest.raises(VisionSnapshotConfigError):
        VisionSnapshotAdapter(expected_profile={"mode": "x"})  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        VisionSnapshotAdapter(now_ms=123)  # type: ignore[arg-type]


def test_adapter_profile_and_threshold_config_forwarded() -> None:
    profile = make_profile()
    clock = FakeClock(1100)
    adapter = VisionSnapshotAdapter(
        now_ms=clock,
        max_age_ms=100,
        min_confidence=0.80,
        profile=profile,
        expected_profile=make_profile(),
        require_profile=True,
    )
    assert adapter.profile is profile
    assert adapter.expected_profile is not None
    assert adapter.require_profile is True
    assert adapter.max_age_ms == 100
    assert adapter.min_confidence == 0.80

    accepted = adapter.observe(
        make_observation(timestamp_ms=1000.0, confidence=0.90)
    )
    assert accepted.accepted is True
    assert accepted.snapshot.mode == profile.mode
    assert accepted.snapshot.game_profile is profile
    assert accepted.snapshot.is_fresh(1100, 100) is True

    clock.value = 1101
    stale = adapter.observe(make_observation(timestamp_ms=1000.0, confidence=0.90))
    assert_rejected(stale, VisionSnapshotReason.STALE)

    low = adapter.observe(make_observation(timestamp_ms=1001.0, confidence=0.79))
    assert_rejected(low, VisionSnapshotReason.LOW_CONFIDENCE)


def test_adapter_profile_mismatch_returns_rejected_snapshot() -> None:
    adapter = VisionSnapshotAdapter(
        now_ms=FakeClock(1010),
        profile=make_profile(mode="other_mode"),
        expected_profile=make_profile(),
    )
    result = adapter.observe(make_observation(timestamp_ms=1000.0))
    assert_rejected(result, VisionSnapshotReason.PROFILE_MISMATCH)
    assert result.snapshot.game_profile is None
    assert result.snapshot.mode == "unknown"


# ---------------------------------------------------------------------------
# Offline / no device access
# ---------------------------------------------------------------------------


def test_snapshot_adapter_does_not_touch_network_device_or_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qiuqiu.device.adb import AdbClient
    from qiuqiu.device.scrcpy import ScrcpySession
    from qiuqiu.device.scrcpy_protocol import ScrcpyTouchController

    def forbidden(*_args, **_kwargs):
        raise AssertionError("real device / network / process / sleep access is forbidden")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(time, "sleep", forbidden)
    monkeypatch.setattr(AdbClient, "__init__", forbidden)
    monkeypatch.setattr(ScrcpySession, "__init__", forbidden)
    monkeypatch.setattr(ScrcpyTouchController, "__init__", forbidden)

    observation = make_observation(timestamp_ms=1000.0, confidence=0.90)
    live = make_live(observation, accepted=True, age_ms=20.0)
    accepted = observation_to_world_snapshot(live, now_ms=1020)
    assert accepted.accepted is True
    rejected = observation_to_world_snapshot(live, now_ms=2000, max_age_ms=500)
    assert rejected.accepted is False

    adapter = VisionSnapshotAdapter(now_ms=FakeClock(1050))
    adapter_result = adapter.observe(observation)
    assert adapter_result.accepted is True
    assert isinstance(adapter.snapshot(observation), WorldSnapshot)


def test_snapshot_result_and_snapshot_are_immutable() -> None:
    result = observation_to_world_snapshot(make_observation(), now_ms=1010)
    with pytest.raises(AttributeError):
        result.accepted = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        result.snapshot.ui_state = GameUiState.UNKNOWN  # type: ignore[misc]
