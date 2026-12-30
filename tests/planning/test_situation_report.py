import ast
import math
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from qiuqiu.planning import (
    EntityCounts,
    NearestEnemyFact,
    PositionSpace,
    ReportReason,
    ReportStatus,
    ScreenDirection,
    SituationFacts,
    SituationReport,
    SituationReportConfig,
    SituationReporter,
    report_situation,
)
from qiuqiu.world.geometry import Vec2
from qiuqiu.world.models import (
    Cell,
    Entity,
    EntityKind,
    GameUiState,
    StateProviderKind,
    WorldSnapshot,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PLANNING_MODULE = REPO_ROOT / "src" / "qiuqiu" / "planning" / "situation_report.py"
PLANNING_INIT = REPO_ROOT / "src" / "qiuqiu" / "planning" / "__init__.py"

DIRECTION_ZH = {
    "right": "右",
    "down_right": "右下",
    "down": "下",
    "down_left": "左下",
    "left": "左",
    "up_left": "左上",
    "up": "上",
    "up_right": "右上",
}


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
    entity_uid: int | None = None,
    uid_provider: str | None = None,
    uid_verified: bool = False,
) -> Entity:
    return Entity(
        entity_id=entity_id,
        kind=kind,
        cells=[make_cell()] if cells is None else cells,
        confidence=confidence,
        entity_uid=entity_uid,
        uid_provider=uid_provider,
        uid_verified=uid_verified,
    )


def make_snapshot(
    entities: list[Entity] | None = None,
    *,
    timestamp_ms: int = 1000,
    ui_state: GameUiState = GameUiState.ALIVE,
    mode: str = "unknown",
    confidence: float = 0.9,
    provider: StateProviderKind = StateProviderKind.VISION,
    provider_verified: bool = False,
    stale: bool = False,
) -> WorldSnapshot:
    return WorldSnapshot(
        timestamp_ms=timestamp_ms,
        ui_state=ui_state,
        mode=mode,
        entities=[] if entities is None else entities,
        confidence=confidence,
        provider=provider,
        provider_verified=provider_verified,
        stale=stale,
    )


def normalized_config() -> SituationReportConfig:
    return SituationReportConfig(
        position_space=PositionSpace.NORMALIZED_SCREEN,
        screen_width=1920,
        screen_height=1080,
    )


def pixel_config(
    width: float = 1920, height: float = 1080
) -> SituationReportConfig:
    return SituationReportConfig(
        position_space=PositionSpace.PIXELS,
        screen_width=width,
        screen_height=height,
    )


def single_pair_snapshot(
    own_xy: tuple[float, float] = (0.5, 0.5),
    enemy_xy: tuple[float, float] = (0.75, 0.5),
    *,
    mode: str = "巨星大逃杀",
    ui_state: GameUiState = GameUiState.ALIVE,
    confidence: float = 0.9,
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
        mode=mode,
        ui_state=ui_state,
        confidence=confidence,
    )


def test_config_defaults_valid_values_and_strict_rejection() -> None:
    default = SituationReportConfig()
    assert default.max_age_ms == 500
    assert default.min_confidence == 0.60
    assert default.position_space is None
    assert default.screen_width is None
    assert default.screen_height is None

    assert SituationReportConfig(max_age_ms=0).max_age_ms == 0
    assert SituationReportConfig(min_confidence=0).min_confidence == 0.0
    assert SituationReportConfig(min_confidence=1).min_confidence == 1.0
    normalized = normalized_config()
    assert normalized.position_space is PositionSpace.NORMALIZED_SCREEN
    assert normalized.screen_width == 1920.0
    assert normalized.screen_height == 1080.0
    pixels = pixel_config()
    assert pixels.position_space is PositionSpace.PIXELS
    assert (
        SituationReportConfig(position_space="normalized_screen").position_space
        is PositionSpace.NORMALIZED_SCREEN
    )
    assert SituationReportConfig(position_space="pixels").screen_width is None
    assert (
        SituationReportConfig(position_space="pixels").screen_height is None
    )

    invalid_configs = [
        {"max_age_ms": -1},
        {"max_age_ms": True},
        {"max_age_ms": 1.5},
        {"max_age_ms": "500"},
        {"min_confidence": -0.01},
        {"min_confidence": 1.01},
        {"min_confidence": True},
        {"min_confidence": float("nan")},
        {"min_confidence": float("inf")},
        {"min_confidence": "0.6"},
        {"screen_width": 1920.0},
        {"screen_height": 1080.0},
        {"position_space": "pixels", "screen_width": 1920.0},
        {"position_space": None, "screen_width": 1920.0, "screen_height": 1080.0},
        {"position_space": "pixels", "screen_width": 0.0, "screen_height": 1080.0},
        {"position_space": "pixels", "screen_width": -1.0, "screen_height": 1080.0},
        {"position_space": "pixels", "screen_width": True, "screen_height": 1080.0},
        {"position_space": "bogus"},
        {"extra_field": 1},
    ]
    for payload in invalid_configs:
        with pytest.raises(ValidationError):
            SituationReportConfig.model_validate(payload)


def test_fresh_empty_entities_is_not_alive_or_safe_claim() -> None:
    snapshot = make_snapshot([], ui_state=GameUiState.ALIVE, mode="unknown")
    report = report_situation(snapshot, 1100)
    assert report.status is ReportStatus.FRESH
    assert report.reason is ReportReason.OK
    assert report.claim_scope == "visible_entities_only"
    assert report.facts == SituationFacts(
        mode="unknown",
        ui_state=GameUiState.ALIVE,
        age_ms=100,
        counts=EntityCounts(),
        total_visible_entities=0,
        ignored_low_confidence=0,
        ignored_no_cells=0,
        ignored_unknown_kind=0,
        invalid_position_cells=None,
        nearest_enemy=None,
        position_space=None,
    )
    assert report.text == "模式未知。画面内未检测到可见实体。不能据此判定存活或安全。"
    assert "未检测到可见实体" in report.text
    assert "模式未知" in report.text
    assert "不能据此判定存活或安全" in report.text
    assert report.counts_summary == "自身0、队友0、可见敌人0、刺球0、可吃目标0"
    assert "屏外" in "".join(report.limitations)
    assert "屏幕相对" in "".join(report.limitations)
    assert "存活" in "".join(report.limitations)
    assert "安全" in "".join(report.limitations)
    assert any("未检测到可见实体不等同于存活或安全" in item for item in report.limitations)
    assert any("未检测到可见敌人" in item for item in report.limitations)


def test_fresh_counts_ignore_low_confidence_no_cell_and_unknown_kind() -> None:
    snapshot = make_snapshot(
        [
            make_entity("own-1", EntityKind.OWN, confidence=0.9),
            make_entity("mate-1", EntityKind.TEAMMATE, confidence=0.9),
            make_entity(
                "enemy-1",
                EntityKind.ENEMY,
                cells=[make_cell("e1c1", 0.7, 0.5)],
                confidence=0.9,
            ),
            make_entity(
                "enemy-2",
                EntityKind.ENEMY,
                cells=[make_cell("e2c1", 0.6, 0.5)],
                confidence=0.6,
            ),
            make_entity("spike-1", EntityKind.SPIKE, confidence=0.9),
            make_entity("edible-1", EntityKind.EDIBLE_TARGET, confidence=0.9),
            make_entity(
                "enemy-low-entity",
                EntityKind.ENEMY,
                cells=[make_cell("low-entity-cell", 0.51, 0.5)],
                confidence=0.59,
            ),
            make_entity(
                "enemy-low-cell",
                EntityKind.ENEMY,
                cells=[
                    make_cell("low-conf-cell", 0.52, 0.5, confidence=0.59),
                    make_cell("high-conf-cell", 0.8, 0.5, confidence=0.9),
                ],
                confidence=0.9,
            ),
            make_entity(
                "enemy-all-low-cells",
                EntityKind.ENEMY,
                cells=[make_cell("low-only", 0.53, 0.5, confidence=0.5)],
                confidence=0.9,
            ),
            make_entity("spike-no-cells", EntityKind.SPIKE, cells=[], confidence=0.9),
            make_entity("unknown-1", EntityKind.UNKNOWN, confidence=0.9),
        ],
        mode="巨星大逃杀",
        ui_state=GameUiState.ALIVE,
    )
    report = report_situation(snapshot, 1100, normalized_config())
    assert report.status is ReportStatus.FRESH
    counts = report.facts.counts
    assert counts is not None
    assert counts.own == 1
    assert counts.teammate == 1
    assert counts.enemy == 3
    assert counts.spike == 1
    assert counts.edible_target == 1
    assert counts.total == 7
    assert report.facts.total_visible_entities == 7
    assert report.facts.ignored_low_confidence == 2
    assert report.facts.ignored_no_cells == 1
    assert report.facts.ignored_unknown_kind == 1
    assert "已忽略低置信实体2个" in report.text
    assert report.counts_summary == "自身1、队友1、可见敌人3、刺球1、可吃目标1"
    nearest = report.facts.nearest_enemy
    assert nearest is not None
    # Low-confidence cells/entities near own position are excluded from geometry.
    assert nearest.direction is ScreenDirection.RIGHT
    assert nearest.distance_px == 192.0


def test_entity_and_snapshot_confidence_thresholds_are_inclusive() -> None:
    exact = single_pair_snapshot(confidence=0.60)
    report_exact = report_situation(exact, 1100)
    assert report_exact.status is ReportStatus.FRESH
    assert report_exact.facts.counts is not None
    assert report_exact.facts.counts.enemy == 1

    below = single_pair_snapshot(confidence=0.5999)
    report_below = report_situation(below, 1100)
    assert report_below.status is ReportStatus.UNKNOWN
    assert report_below.reason is ReportReason.SNAPSHOT_LOW_CONFIDENCE
    assert report_below.facts.counts is None
    assert report_below.facts.total_visible_entities is None
    assert report_below.facts.nearest_enemy is None
    assert report_below.counts_summary == "未评估（当前无有效新鲜快照）"
    assert "画面内可见：" not in report_below.text
    assert "最近可见敌方" not in report_below.text
    assert "模式" not in report_below.text
    assert report_below.text == (
        "当前局势未知：快照置信度低于阈值0.60，无法确认可见实体、存活或安全状态。"
    )

    entity_exact = make_snapshot(
        [
            make_entity("own-exact", EntityKind.OWN, confidence=0.60),
            make_entity(
                "enemy-low",
                EntityKind.ENEMY,
                cells=[make_cell("low", 0.75, 0.5)],
                confidence=0.5999,
            ),
        ],
        mode="巨星大逃杀",
    )
    report_entity = report_situation(entity_exact, 1100)
    assert report_entity.status is ReportStatus.FRESH
    assert report_entity.facts.counts is not None
    assert report_entity.facts.counts.own == 1
    assert report_entity.facts.counts.enemy == 0
    assert report_entity.facts.ignored_low_confidence == 1

    cell_exact = make_snapshot(
        [
            make_entity("own-cell", EntityKind.OWN, cells=[make_cell(confidence=0.60)]),
        ],
        mode="巨星大逃杀",
    )
    report_cell = report_situation(cell_exact, 1100)
    assert report_cell.facts.counts is not None
    assert report_cell.facts.counts.own == 1
    assert report_cell.facts.ignored_low_confidence == 0

    cell_below = make_snapshot(
        [
            make_entity("own-cell", EntityKind.OWN, cells=[make_cell(confidence=0.5999)]),
        ],
        mode="巨星大逃杀",
    )
    report_cell_below = report_situation(cell_below, 1100)
    assert report_cell_below.facts.counts is not None
    assert report_cell_below.facts.counts.own == 0
    assert report_cell_below.facts.ignored_low_confidence == 1

    custom = SituationReportConfig(min_confidence=0.80)
    assert (
        report_situation(single_pair_snapshot(confidence=0.79), 1100, custom).reason
        is ReportReason.SNAPSHOT_LOW_CONFIDENCE
    )
    assert (
        report_situation(single_pair_snapshot(confidence=0.80), 1100, custom).status
        is ReportStatus.FRESH
    )


def test_stale_future_timeout_and_flag_boundaries() -> None:
    snapshot = single_pair_snapshot()
    assert report_situation(snapshot, 1500).status is ReportStatus.FRESH
    assert report_situation(snapshot, 1000).status is ReportStatus.FRESH

    exceeded = report_situation(snapshot, 1501)
    assert exceeded.status is ReportStatus.STALE
    assert exceeded.reason is ReportReason.AGE_EXCEEDED
    assert exceeded.facts.age_ms == 501
    assert exceeded.facts.counts is None
    assert exceeded.facts.total_visible_entities is None
    assert exceeded.facts.nearest_enemy is None
    assert exceeded.text == (
        "当前局势已过期（超过最大时效500毫秒），无法确认可见实体、存活或安全状态。"
    )
    assert "画面内可见：" not in exceeded.text
    assert "未检测到可见实体" not in exceeded.text
    assert "已忽略" not in exceeded.text

    future = report_situation(snapshot, 999)
    assert future.status is ReportStatus.STALE
    assert future.reason is ReportReason.FUTURE_TIMESTAMP
    assert future.facts.age_ms == -1
    assert future.facts.counts is None
    assert future.text == (
        "当前局势未知：快照时间晚于当前时间，无法确认可见实体、存活或安全状态。"
    )

    flagged = make_snapshot(
        [make_entity("own-1", EntityKind.OWN)],
        stale=True,
    )
    flagged_report = report_situation(flagged, 1000)
    assert flagged_report.status is ReportStatus.STALE
    assert flagged_report.reason is ReportReason.SNAPSHOT_STALE_FLAG
    assert flagged_report.facts.counts is None
    assert "快照被标记为过期" in flagged_report.text

    zero_age = SituationReportConfig(max_age_ms=0)
    assert report_situation(snapshot, 1000, zero_age).status is ReportStatus.FRESH
    assert (
        report_situation(snapshot, 1001, zero_age).reason
        is ReportReason.AGE_EXCEEDED
    )

    custom_age = SituationReportConfig(max_age_ms=1000)
    assert report_situation(snapshot, 2000, custom_age).status is ReportStatus.FRESH
    assert (
        report_situation(snapshot, 2001, custom_age).status is ReportStatus.STALE
    )

    # Report freshness agrees with the shared WorldSnapshot.is_stale contract
    # whenever the other gates pass.
    for now_ms in (999, 1000, 1500, 1501, 2001):
        cfg = SituationReportConfig(max_age_ms=500)
        assert (report_situation(snapshot, now_ms, cfg).status is ReportStatus.FRESH) is (
            snapshot.is_fresh(now_ms, 500)
        )


def test_ui_unknown_and_mode_unknown_semantics() -> None:
    unknown_ui = report_situation(
        single_pair_snapshot(ui_state=GameUiState.UNKNOWN), 1100
    )
    assert unknown_ui.status is ReportStatus.UNKNOWN
    assert unknown_ui.reason is ReportReason.UI_STATE_UNKNOWN
    assert unknown_ui.facts.counts is None
    assert unknown_ui.facts.total_visible_entities is None
    assert unknown_ui.facts.nearest_enemy is None
    assert unknown_ui.counts_summary == "未评估（当前无有效新鲜快照）"
    assert unknown_ui.text == (
        "当前局势未知：界面状态未知，无法确认可见实体、存活或安全状态。"
    )
    assert "画面内可见：" not in unknown_ui.text
    assert "最近" not in unknown_ui.text
    assert "模式" not in unknown_ui.text

    unknown_mode = report_situation(
        single_pair_snapshot(mode="unknown"), 1100, normalized_config()
    )
    assert unknown_mode.status is ReportStatus.FRESH
    assert unknown_mode.facts.mode == "unknown"
    assert "模式未知" in unknown_mode.text
    assert any("模式未知且未推断模式" in item for item in unknown_mode.limitations)

    known_mode = report_situation(
        single_pair_snapshot(mode="巨星大逃杀"), 1100, normalized_config()
    )
    assert known_mode.facts.mode == "巨星大逃杀"
    assert "模式：巨星大逃杀。" in known_mode.text
    assert "模式未知" not in known_mode.text
    assert not any("模式未知且未推断模式" in item for item in known_mode.limitations)


def test_invalid_now_and_invalid_snapshot_fail_closed() -> None:
    snapshot = single_pair_snapshot()
    for bad_now in (-1, True, 1.5, "100", None):
        report = report_situation(snapshot, bad_now)  # type: ignore[arg-type]
        assert report.status is ReportStatus.UNKNOWN
        assert report.reason is ReportReason.INVALID_NOW
        assert report.facts.counts is None
        assert report.facts.mode is None
        assert report.facts.age_ms is None
        assert report.text == (
            "当前局势未知：时间参数无效，无法确认可见实体、存活或安全状态。"
        )
        assert "画面内可见：" not in report.text
        assert report.counts_summary == "未评估（当前无有效新鲜快照）"

    invalid_snapshot = report_situation({}, 1000)  # type: ignore[arg-type]
    assert invalid_snapshot.status is ReportStatus.UNKNOWN
    assert invalid_snapshot.reason is ReportReason.INVALID_SNAPSHOT
    assert invalid_snapshot.facts.counts is None
    assert "快照无效" in invalid_snapshot.text

    with pytest.raises(TypeError):
        report_situation(snapshot, 1000, "bad-config")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("dx", "dy", "expected"),
    [
        (300.0, 0.0, ScreenDirection.RIGHT),
        (300.0, 300.0, ScreenDirection.DOWN_RIGHT),
        (0.0, 200.0, ScreenDirection.DOWN),
        (-300.0, 300.0, ScreenDirection.DOWN_LEFT),
        (-400.0, 0.0, ScreenDirection.LEFT),
        (-300.0, -300.0, ScreenDirection.UP_LEFT),
        (0.0, -200.0, ScreenDirection.UP),
        (300.0, -300.0, ScreenDirection.UP_RIGHT),
    ],
)
def test_normalized_screen_eight_directions_and_distances(
    dx: float, dy: float, expected: ScreenDirection
) -> None:
    own_px = (960.0, 540.0)
    enemy_norm = (
        (own_px[0] + dx) / 1920.0,
        (own_px[1] + dy) / 1080.0,
    )
    snapshot = single_pair_snapshot(
        own_xy=(0.5, 0.5), enemy_xy=enemy_norm, mode="巨星大逃杀"
    )
    report = report_situation(snapshot, 1100, normalized_config())
    assert report.status is ReportStatus.FRESH
    nearest = report.facts.nearest_enemy
    assert isinstance(nearest, NearestEnemyFact)
    assert nearest is not None
    expected_distance = round(math.hypot(dx, dy), 1)
    assert nearest.direction is expected
    assert nearest.direction_zh == DIRECTION_ZH[expected.value]
    assert nearest.distance_px == expected_distance
    assert nearest.distance_unit == "px"
    assert nearest.position_space is PositionSpace.NORMALIZED_SCREEN
    assert nearest.basis == "own_centroid_to_nearest_enemy_cell_center"
    assert f"屏幕相对{DIRECTION_ZH[expected.value]}方向" in report.text
    assert f"约{expected_distance:.1f}像素" in report.text
    assert "不能据此判定存活或安全" in report.text


def test_normalized_coordinates_use_screen_aspect_ratio_for_direction() -> None:
    # Pixel delta (300, 120) = 21.8 degrees clockwise from +x -> RIGHT.
    # Naively applying atan2 to normalized deltas gives ~35 degrees -> DOWN_RIGHT.
    enemy_norm = ((960.0 + 300.0) / 1920.0, (540.0 + 120.0) / 1080.0)
    snapshot = single_pair_snapshot(own_xy=(0.5, 0.5), enemy_xy=enemy_norm)
    report = report_situation(snapshot, 1100, normalized_config())
    nearest = report.facts.nearest_enemy
    assert nearest is not None
    assert nearest.direction is ScreenDirection.RIGHT
    assert nearest.distance_px == round(math.hypot(300.0, 120.0), 1)


def test_pixels_space_eight_directions_and_inclusive_screen_bounds() -> None:
    snapshot = single_pair_snapshot(
        own_xy=(0.0, 0.0), enemy_xy=(1920.0, 1080.0), mode="巨星大逃杀"
    )
    report = report_situation(snapshot, 1100, pixel_config())
    assert report.status is ReportStatus.FRESH
    assert report.facts.invalid_position_cells == 0
    nearest = report.facts.nearest_enemy
    assert nearest is not None
    assert nearest.direction is ScreenDirection.DOWN_RIGHT
    assert nearest.direction_zh == "右下"
    assert nearest.distance_px == round(math.hypot(1920.0, 1080.0), 1)
    assert nearest.position_space is PositionSpace.PIXELS
    assert "约2202.9像素" in report.text

    # A pixel-space vector crossing the 22.5-degree sector boundary, using a
    # large explicit screen so both points are valid.
    config = pixel_config(5000, 5000)
    own = (2500.0, 2500.0)
    for angle_deg, expected in (
        (22.4, ScreenDirection.RIGHT),
        (22.6, ScreenDirection.DOWN_RIGHT),
        (67.4, ScreenDirection.DOWN_RIGHT),
        (67.6, ScreenDirection.DOWN),
        (337.4, ScreenDirection.UP_RIGHT),
        (337.6, ScreenDirection.RIGHT),
    ):
        radians = math.radians(angle_deg)
        enemy = (
            own[0] + math.cos(radians) * 1000.0,
            own[1] + math.sin(radians) * 1000.0,
        )
        boundary_snapshot = single_pair_snapshot(own_xy=own, enemy_xy=enemy)
        boundary_report = report_situation(boundary_snapshot, 1100, config)
        boundary_nearest = boundary_report.facts.nearest_enemy
        assert boundary_nearest is not None
        assert boundary_nearest.direction is expected
        assert boundary_nearest.position_space is PositionSpace.PIXELS


def test_own_centroid_and_nearest_enemy_cell_selection() -> None:
    snapshot = make_snapshot(
        [
            make_entity(
                "own-1",
                EntityKind.OWN,
                cells=[
                    make_cell("own-c1", 0.4, 0.5),
                    make_cell("own-c2", 0.6, 0.5),
                ],
            ),
            make_entity(
                "enemy-1",
                EntityKind.ENEMY,
                cells=[
                    make_cell("enemy-near", 0.55, 0.5),
                    make_cell("enemy-far", 0.9, 0.5),
                ],
            ),
            make_entity(
                "enemy-2",
                EntityKind.ENEMY,
                cells=[make_cell("enemy-second", 0.5, 0.6)],
            ),
        ],
        mode="巨星大逃杀",
    )
    report = report_situation(snapshot, 1100, normalized_config())
    nearest = report.facts.nearest_enemy
    assert nearest is not None
    # Own centroid = (0.5, 0.5) -> (960, 540) px; nearest cell = 0.55 -> 1056 px.
    assert nearest.direction is ScreenDirection.RIGHT
    assert nearest.distance_px == 96.0
    assert report.facts.counts is not None
    assert report.facts.counts.own == 1
    assert report.facts.counts.enemy == 2

    # Deterministic tie-break: the first minimum-distance enemy cell wins.
    tie_snapshot = make_snapshot(
        [
            make_entity(
                "own-1",
                EntityKind.OWN,
                cells=[make_cell("own-c", 960.0, 540.0)],
            ),
            make_entity(
                "enemy-left-first",
                EntityKind.ENEMY,
                cells=[make_cell("left", 860.0, 540.0)],
            ),
            make_entity(
                "enemy-right-second",
                EntityKind.ENEMY,
                cells=[make_cell("right", 1060.0, 540.0)],
            ),
        ],
        mode="巨星大逃杀",
    )
    tie_report = report_situation(tie_snapshot, 1100, pixel_config())
    tie_nearest = tie_report.facts.nearest_enemy
    assert tie_nearest is not None
    assert tie_nearest.direction is ScreenDirection.LEFT
    assert tie_nearest.distance_px == 100.0


def test_low_confidence_cells_do_not_participate_in_geometry() -> None:
    snapshot = make_snapshot(
        [
            make_entity(
                "own-1",
                EntityKind.OWN,
                cells=[make_cell("own-c", 0.5, 0.5)],
            ),
            make_entity(
                "enemy-1",
                EntityKind.ENEMY,
                cells=[
                    make_cell("low-cell-near", 0.51, 0.5, confidence=0.59),
                    make_cell("high-cell-far", 0.6, 0.5, confidence=0.9),
                ],
            ),
        ],
        mode="巨星大逃杀",
    )
    report = report_situation(snapshot, 1100, normalized_config())
    assert report.status is ReportStatus.FRESH
    nearest = report.facts.nearest_enemy
    assert nearest is not None
    assert nearest.direction is ScreenDirection.RIGHT
    assert nearest.distance_px == 192.0  # 0.1 * 1920; ignores 0.01 * 1920 = 19.2
    assert report.facts.ignored_low_confidence == 0


def test_missing_own_enemy_positions_and_space_config_omit_geometry() -> None:
    # Missing own cell/entity: enemies counted but no geometry fact.
    no_own = make_snapshot(
        [
            make_entity(
                "enemy-1",
                EntityKind.ENEMY,
                cells=[make_cell("e", 0.75, 0.5)],
            )
        ],
        mode="巨星大逃杀",
    )
    missing_own = report_situation(no_own, 1100, normalized_config())
    assert missing_own.status is ReportStatus.FRESH
    assert missing_own.facts.counts is not None
    assert missing_own.facts.counts.own == 0
    assert missing_own.facts.counts.enemy == 1
    assert missing_own.facts.nearest_enemy is None
    assert missing_own.facts.invalid_position_cells == 0
    assert any("缺少有效的自身可见 cell 位置" in item for item in missing_own.limitations)
    assert "最近敌方方向与距离不可用" in missing_own.text

    # Only own entities: no visible enemy -> no geometry and no "unavailable" text.
    no_enemy = make_snapshot(
        [make_entity("own-1", EntityKind.OWN)], mode="巨星大逃杀"
    )
    missing_enemy = report_situation(no_enemy, 1100, normalized_config())
    assert missing_enemy.facts.nearest_enemy is None
    assert missing_enemy.facts.invalid_position_cells is None
    assert any("未检测到可见敌人" in item for item in missing_enemy.limitations)
    assert "最近敌方方向与距离不可用" not in missing_enemy.text

    # position_space not declared (default config) with a valid own/enemy pair.
    no_space = report_situation(single_pair_snapshot(), 1100)
    assert no_space.facts.nearest_enemy is None
    assert no_space.facts.invalid_position_cells is None
    assert no_space.facts.position_space is None
    assert any("未声明 position_space" in item for item in no_space.limitations)
    assert "最近敌方方向与距离不可用" in no_space.text

    # position_space declared but screen dimensions missing.
    space_only = SituationReportConfig(
        position_space=PositionSpace.NORMALIZED_SCREEN
    )
    no_dims = report_situation(single_pair_snapshot(), 1100, space_only)
    assert no_dims.facts.nearest_enemy is None
    assert no_dims.facts.invalid_position_cells is None
    assert any("未提供屏幕宽高" in item for item in no_dims.limitations)
    assert "最近敌方方向与距离不可用" in no_dims.text


def test_invalid_positions_zero_distance_and_boundaries_omit_geometry() -> None:
    # Normalized out-of-range enemy coordinate.
    normalized_invalid = single_pair_snapshot(
        own_xy=(0.5, 0.5), enemy_xy=(1.2, 0.5), mode="巨星大逃杀"
    )
    report_norm = report_situation(normalized_invalid, 1100, normalized_config())
    assert report_norm.status is ReportStatus.FRESH
    assert report_norm.facts.counts is not None
    assert report_norm.facts.counts.enemy == 1
    assert report_norm.facts.nearest_enemy is None
    assert report_norm.facts.invalid_position_cells == 1
    assert any(
        "不在声明的坐标空间/屏幕范围内" in item
        for item in report_norm.limitations
    )
    assert "最近敌方方向与距离不可用" in report_norm.text

    # Pixel out-of-range enemy coordinate.
    pixel_invalid = single_pair_snapshot(
        own_xy=(960.0, 540.0), enemy_xy=(1920.1, 540.0), mode="巨星大逃杀"
    )
    report_px = report_situation(pixel_invalid, 1100, pixel_config())
    assert report_px.facts.nearest_enemy is None
    assert report_px.facts.invalid_position_cells == 1
    assert any(
        "不在声明的坐标空间/屏幕范围内" in item
        for item in report_px.limitations
    )

    # Zero distance: direction undefined, geometry omitted fail-closed.
    zero_distance = single_pair_snapshot(
        own_xy=(0.5, 0.5), enemy_xy=(0.5, 0.5), mode="巨星大逃杀"
    )
    zero_report = report_situation(zero_distance, 1100, normalized_config())
    assert zero_report.facts.counts is not None
    assert zero_report.facts.counts.enemy == 1
    assert zero_report.facts.nearest_enemy is None
    assert zero_report.facts.invalid_position_cells == 0
    assert any("距离为零" in item for item in zero_report.limitations)
    assert "最近敌方方向与距离不可用" in zero_report.text

    # Normalized boundaries [0, 1] and [0, width/height] are inclusive.
    boundary_norm = single_pair_snapshot(
        own_xy=(0.0, 0.0), enemy_xy=(1.0, 1.0), mode="巨星大逃杀"
    )
    boundary_norm_report = report_situation(boundary_norm, 1100, normalized_config())
    assert boundary_norm_report.facts.invalid_position_cells == 0
    assert boundary_norm_report.facts.nearest_enemy is not None

    boundary_px = single_pair_snapshot(
        own_xy=(0.0, 0.0), enemy_xy=(1920.0, 1080.0), mode="巨星大逃杀"
    )
    boundary_px_report = report_situation(boundary_px, 1100, pixel_config())
    assert boundary_px_report.facts.invalid_position_cells == 0
    assert boundary_px_report.facts.nearest_enemy is not None


def test_uid_and_entity_identifiers_are_never_read_or_leaked() -> None:
    uid_snapshot = make_snapshot(
        [
            make_entity(
                "own-secret-entity-id",
                EntityKind.OWN,
                cells=[make_cell("own-secret-cell-id", 0.5, 0.5)],
                entity_uid=123456789012345,
                uid_provider="verified-fixture-provider",
                uid_verified=True,
            ),
            make_entity(
                "enemy-secret-entity-id",
                EntityKind.ENEMY,
                cells=[make_cell("enemy-secret-cell-id", 0.75, 0.5)],
                entity_uid=987654321098765,
                uid_provider="verified-fixture-provider",
                uid_verified=True,
            ),
        ],
        mode="巨星大逃杀",
        provider=StateProviderKind.INTERNAL_VERIFIED,
        provider_verified=True,
    )
    report = report_situation(uid_snapshot, 1100, normalized_config())
    assert report.status is ReportStatus.FRESH
    assert report.facts.counts is not None
    assert report.facts.counts.own == 1
    assert report.facts.counts.enemy == 1
    assert report.facts.nearest_enemy is not None
    dumped = report.model_dump_json()
    for forbidden in (
        "123456789012345",
        "987654321098765",
        "own-secret-entity-id",
        "enemy-secret-entity-id",
        "own-secret-cell-id",
        "enemy-secret-cell-id",
        "verified-fixture-provider",
        "uid_provider",
        "uid_verified",
        "entity_uid",
    ):
        assert forbidden not in dumped
        assert forbidden not in report.text
    assert "UID" not in report.text
    assert "昵称" not in report.text

    no_uid_snapshot = make_snapshot(
        [
            make_entity(
                "own-1",
                EntityKind.OWN,
                cells=[make_cell("own-cell", 0.5, 0.5)],
            ),
            make_entity(
                "enemy-1",
                EntityKind.ENEMY,
                cells=[make_cell("enemy-cell", 0.75, 0.5)],
            ),
        ],
        mode="巨星大逃杀",
    )
    no_uid_report = report_situation(no_uid_snapshot, 1100, normalized_config())
    assert report == no_uid_report


def test_exact_fresh_text_and_limitations_template() -> None:
    snapshot = single_pair_snapshot(
        own_xy=(0.5, 0.5), enemy_xy=(0.6, 0.5), mode="巨星大逃杀"
    )
    report = report_situation(snapshot, 1100, normalized_config())
    assert report.status is ReportStatus.FRESH
    assert report.text == (
        "模式：巨星大逃杀。画面内可见：自身1个、队友0个、敌人1个、刺球0个、可吃目标0个。"
        "最近可见敌方细胞位于屏幕相对右方向，约192.0像素。"
        "不能据此判定存活或安全。"
    )
    assert report.counts_summary == "自身1、队友0、可见敌人1、刺球0、可吃目标0"
    assert report.facts.counts == EntityCounts(own=1, enemy=1)
    nearest = report.facts.nearest_enemy
    assert nearest is not None
    assert nearest.direction is ScreenDirection.RIGHT
    assert nearest.direction_zh == "右"
    assert nearest.distance_px == 192.0
    assert len(report.limitations) == 4
    joined = "".join(report.limitations)
    assert "仅统计画面内可见实体" in joined
    assert "屏外目标" in joined
    assert "屏幕相对八方向" in joined
    assert "不是角色朝向" in joined
    assert "存活或是否安全" in joined
    assert "低置信" in joined
    assert not any("未声明 position_space" in item for item in report.limitations)
    assert not any("模式未知" in item for item in report.limitations)


def test_determinism_and_snapshot_immutability() -> None:
    snapshot = single_pair_snapshot(mode="巨星大逃杀")
    config = normalized_config()
    before_snapshot = snapshot.model_dump(mode="json")
    before_config = config.model_dump(mode="json")
    first = report_situation(snapshot, 1100, config)
    second = report_situation(snapshot, 1100, config)
    assert first == second
    assert first.model_dump_json() == second.model_dump_json()
    assert snapshot.model_dump(mode="json") == before_snapshot
    assert config.model_dump(mode="json") == before_config

    rebuilt = single_pair_snapshot(mode="巨星大逃杀")
    assert report_situation(rebuilt, 1100, normalized_config()) == first

    # Output models are immutable and carry only read-only report fields.
    with pytest.raises(ValidationError):
        first.text = "changed"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        config.max_age_ms = 5000  # type: ignore[misc]
    dumped_keys = set(first.model_dump(mode="json"))
    assert dumped_keys == {
        "claim_scope",
        "text",
        "status",
        "reason",
        "facts",
        "limitations",
        "counts_summary",
    }
    assert "action" not in first.model_dump_json()
    assert "dispatch" not in first.model_dump_json()


def test_reporter_wrapper_uses_fixed_config_and_validates_types() -> None:
    snapshot = single_pair_snapshot(mode="巨星大逃杀")
    config = normalized_config()
    reporter = SituationReporter(config)
    assert reporter.config is config
    assert reporter.report(snapshot, 1100) == report_situation(snapshot, 1100, config)
    assert reporter.report(snapshot, 1501).status is ReportStatus.STALE

    default_reporter = SituationReporter()
    assert default_reporter.config == SituationReportConfig()
    assert default_reporter.report(snapshot, 1100) == report_situation(
        snapshot, 1100
    )

    with pytest.raises(TypeError):
        SituationReporter("bad")  # type: ignore[arg-type]


def test_reporter_has_no_llm_network_device_or_action_imports(monkeypatch: pytest.MonkeyPatch) -> None:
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
        "onnxruntime",
        "llama",
        "llm",
        "qiuqiu.device",
        "qiuqiu.vision",
        "qiuqiu.speech",
        "qiuqiu.runtime",
        "qiuqiu.skills",
        "qiuqiu.review",
        "winsound",
        "sounddevice",
        "pyttsx3",
        "adb",
        "scrcpy",
    )
    for path in (PLANNING_MODULE, PLANNING_INIT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        for module_name in imported:
            assert not module_name.startswith(forbidden_prefixes), (
                f"{path.name} imports forbidden module {module_name}"
            )

    def blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network/subprocess/sleep/device access is forbidden")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(time, "sleep", blocked)

    snapshot = single_pair_snapshot(mode="巨星大逃杀")
    report = report_situation(snapshot, 1100, normalized_config())
    assert report.status is ReportStatus.FRESH
    assert report.facts.nearest_enemy is not None
    assert SituationReporter().report(snapshot, 1100).status is ReportStatus.FRESH


def test_report_model_rejects_extra_fields_and_invalid_facts() -> None:
    report = report_situation(single_pair_snapshot(), 1100, normalized_config())
    data = report.model_dump(mode="json")
    data["extra_key"] = "not allowed"
    with pytest.raises(ValidationError):
        SituationReport.model_validate(data)

    with pytest.raises(ValidationError):
        NearestEnemyFact(
            direction=ScreenDirection.RIGHT,
            direction_zh="左",
            distance_px=10.0,
            position_space=PositionSpace.PIXELS,
        )
    with pytest.raises(ValidationError):
        NearestEnemyFact(
            direction=ScreenDirection.RIGHT,
            direction_zh="右",
            distance_px=-1.0,
            position_space=PositionSpace.PIXELS,
        )
    with pytest.raises(ValidationError):
        EntityCounts(own=-1)
    with pytest.raises(ValidationError):
        SituationFacts.model_validate({"ignored_low_confidence": -1})
    with pytest.raises(ValidationError):
        SituationReportConfig.model_validate({"extra": 1})
