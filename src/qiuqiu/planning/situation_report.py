"""Deterministic Chinese situation reporter from ``WorldSnapshot`` (M5B).

This is a pure offline read-only layer:

* no LLM, network, socket, device, emulator, ADB, audio/TTS, subprocess or
  action execution is used;
* only fresh, known-UI, confidence-qualified snapshots produce entity facts;
  stale/future/unknown-UI/low-confidence snapshots fail closed with explicit
  unknown/stale text and no entity/alive/safe claims;
* only visible entities (own/teammate/enemy/spike/edible_target) with
  confidence at or above the threshold and at least one visible cell are
  counted; low-confidence/no-cell/unknown-kind entities are reported only as
  ignored counts and never used for nearest-enemy geometry;
* direction and distance are computed only when an explicit ``position_space``
  and positive screen dimensions are configured, using the centroid of all
  usable own cells and the nearest usable enemy cell center (in pixel space);
  eight-direction labels are screen-relative, not character heading, and never
  imply off-screen information;
* entity UIDs, provider provenance and entity/cell identifiers are never read
  for inference and never appear in text/facts; no nickname/UID is emitted;
* empty visible entities truthfully produce "未检测到可见实体" and never imply
  alive/safe; an unknown snapshot mode is explicitly reported as unknown and
  never inferred.

The reporter mutates nothing and returns an immutable ``SituationReport``.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from qiuqiu.world.models import EntityKind, GameUiState, WorldSnapshot

__all__ = [
    "EntityCounts",
    "NearestEnemyFact",
    "PositionSpace",
    "ReportReason",
    "ReportStatus",
    "ScreenDirection",
    "SituationFacts",
    "SituationReport",
    "SituationReportConfig",
    "SituationReporter",
    "report_situation",
]

_COUNTED_KINDS: tuple[EntityKind, ...] = (
    EntityKind.OWN,
    EntityKind.TEAMMATE,
    EntityKind.ENEMY,
    EntityKind.SPIKE,
    EntityKind.EDIBLE_TARGET,
)

_DIRECTION_ZH: dict[str, str] = {
    "right": "右",
    "down_right": "右下",
    "down": "下",
    "down_left": "左下",
    "left": "左",
    "up_left": "左上",
    "up": "上",
    "up_right": "右上",
}


class PositionSpace(str, Enum):
    """Declared coordinate space for entity positions."""

    NORMALIZED_SCREEN = "normalized_screen"
    PIXELS = "pixels"


class ScreenDirection(str, Enum):
    """Eight screen-relative directions in pixel space (origin top-left)."""

    RIGHT = "right"
    DOWN_RIGHT = "down_right"
    DOWN = "down"
    DOWN_LEFT = "down_left"
    LEFT = "left"
    UP_LEFT = "up_left"
    UP = "up"
    UP_RIGHT = "up_right"


_DIRECTION_ORDER: tuple[ScreenDirection, ...] = (
    ScreenDirection.RIGHT,
    ScreenDirection.DOWN_RIGHT,
    ScreenDirection.DOWN,
    ScreenDirection.DOWN_LEFT,
    ScreenDirection.LEFT,
    ScreenDirection.UP_LEFT,
    ScreenDirection.UP,
    ScreenDirection.UP_RIGHT,
)


class ReportStatus(str, Enum):
    """Overall status of a situation report."""

    FRESH = "fresh"
    STALE = "stale"
    UNKNOWN = "unknown"


class ReportReason(str, Enum):
    """Machine-readable primary reason for the report status."""

    OK = "ok"
    SNAPSHOT_STALE_FLAG = "snapshot_stale_flag"
    FUTURE_TIMESTAMP = "future_timestamp"
    AGE_EXCEEDED = "age_exceeded"
    UI_STATE_UNKNOWN = "ui_state_unknown"
    SNAPSHOT_LOW_CONFIDENCE = "snapshot_low_confidence"
    INVALID_NOW = "invalid_now_ms"
    INVALID_SNAPSHOT = "invalid_snapshot"


_LIMITATION_VISIBLE = "仅统计画面内可见实体；屏外目标、隐藏信息与未检测内容未知。"
_LIMITATION_DIRECTION = (
    "方向为屏幕相对八方向，不是角色朝向，也不代表屏外信息。"
)
_LIMITATION_SAFETY = "画面内可见实体与空结果均不能用于判定自身存活或是否安全。"
_LIMITATION_LOW_CONFIDENCE = (
    "只使用置信度达到阈值且具有可见 cell 的实体；低置信、无可见 cell 或未知类型已忽略。"
)
_LIMITATION_MODE_UNKNOWN = "快照未提供可验证模式，模式未知且未推断模式。"
_LIMITATION_EMPTY = "未检测到可见实体不等同于存活或安全。"
_LIMITATION_NO_ENEMY = "画面内未检测到可见敌人，未计算最近敌方方向与距离。"
_LIMITATION_NO_SPACE = "未声明 position_space，未计算或输出方向与距离。"
_LIMITATION_NO_DIMENSIONS = "未提供屏幕宽高，未计算或输出方向与距离。"
_LIMITATION_INVALID_POSITION = (
    "部分自身或敌方 cell 坐标不在声明的坐标空间/屏幕范围内，已省略方向与距离。"
)
_LIMITATION_NO_OWN_POSITION = "缺少有效的自身可见 cell 位置，已省略最近敌方方向与距离。"
_LIMITATION_NO_ENEMY_POSITION = "缺少有效的可见敌方 cell 位置，已省略最近敌方方向与距离。"
_LIMITATION_ZERO_DISTANCE = (
    "自身与最近可见敌方 cell 距离为零，方向无法判定，已省略方向与距离。"
)
_COUNTS_UNAVAILABLE = "未评估（当前无有效新鲜快照）"


def _strict_int(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite_float(value: Any) -> float:
    if not _is_number(value):
        raise ValueError("must be a finite number")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("must be a finite number")
    return converted


class SituationReportConfig(BaseModel):
    """Strict configuration for the deterministic situation reporter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_age_ms: int = 500
    min_confidence: float = 0.60
    position_space: PositionSpace | None = None
    screen_width: float | None = None
    screen_height: float | None = None

    @field_validator("max_age_ms", mode="before")
    @classmethod
    def _validate_max_age_type(cls, value: Any) -> int:
        return _strict_int(value)

    @field_validator("max_age_ms")
    @classmethod
    def _validate_max_age(cls, value: int) -> int:
        if value < 0:
            raise ValueError("max_age_ms must be >= 0")
        return value

    @field_validator("min_confidence", mode="before")
    @classmethod
    def _validate_min_confidence_type(cls, value: Any) -> float:
        return _finite_float(value)

    @field_validator("min_confidence")
    @classmethod
    def _validate_min_confidence(cls, value: float) -> float:
        if value < 0.0 or value > 1.0:
            raise ValueError("min_confidence must be within [0, 1]")
        return value

    @field_validator("screen_width", "screen_height", mode="before")
    @classmethod
    def _validate_dimension_type(cls, value: Any) -> float | None:
        if value is None:
            return None
        converted = _finite_float(value)
        if converted <= 0.0:
            raise ValueError("screen_width and screen_height must be > 0")
        return converted

    @model_validator(mode="after")
    def _validate_consistency(self) -> SituationReportConfig:
        if (self.screen_width is None) != (self.screen_height is None):
            raise ValueError(
                "screen_width and screen_height must both be provided or both be null"
            )
        if self.position_space is None and self.screen_width is not None:
            raise ValueError("screen dimensions require an explicit position_space")
        return self


class EntityCounts(BaseModel):
    """Counts of high-confidence visible entities with usable cells."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    own: int = Field(default=0, ge=0)
    teammate: int = Field(default=0, ge=0)
    enemy: int = Field(default=0, ge=0)
    spike: int = Field(default=0, ge=0)
    edible_target: int = Field(default=0, ge=0)

    @property
    def total(self) -> int:
        return (
            self.own
            + self.teammate
            + self.enemy
            + self.spike
            + self.edible_target
        )


class NearestEnemyFact(BaseModel):
    """Nearest visible enemy cell geometry relative to the own-cell centroid."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    direction: ScreenDirection
    direction_zh: str
    distance_px: float = Field(ge=0.0)
    distance_unit: Literal["px"] = "px"
    position_space: PositionSpace
    basis: Literal["own_centroid_to_nearest_enemy_cell_center"] = (
        "own_centroid_to_nearest_enemy_cell_center"
    )

    @field_validator("distance_px", mode="before")
    @classmethod
    def _validate_distance_type(cls, value: Any) -> float:
        return _finite_float(value)

    @model_validator(mode="after")
    def _validate_direction_text(self) -> NearestEnemyFact:
        expected = _DIRECTION_ZH[self.direction.value]
        if self.direction_zh != expected:
            raise ValueError("direction_zh must match direction")
        return self


class SituationFacts(BaseModel):
    """Structured facts; evaluation fields stay ``None`` when fail-closed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: str | None = None
    ui_state: GameUiState | None = None
    age_ms: int | None = None
    counts: EntityCounts | None = None
    total_visible_entities: int | None = Field(default=None, ge=0)
    ignored_low_confidence: int | None = Field(default=None, ge=0)
    ignored_no_cells: int | None = Field(default=None, ge=0)
    ignored_unknown_kind: int | None = Field(default=None, ge=0)
    invalid_position_cells: int | None = Field(default=None, ge=0)
    nearest_enemy: NearestEnemyFact | None = None
    position_space: PositionSpace | None = None


class SituationReport(BaseModel):
    """Immutable deterministic Chinese situation report (read-only advice)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_scope: Literal["visible_entities_only"] = "visible_entities_only"
    text: str = Field(min_length=1)
    status: ReportStatus
    reason: ReportReason
    facts: SituationFacts
    limitations: tuple[str, ...]
    counts_summary: str = Field(min_length=1)


def _eight_direction(dx: float, dy: float) -> ScreenDirection | None:
    """Map a pixel-space delta to one of eight screen-relative directions.

    Pixel space has origin at top-left, +x right, +y down. Angles are measured
    clockwise from +x in [0, 360). Each sector is half-open and 45 degrees wide,
    centered on the cardinal/diagonal direction; exact 22.5-degree boundaries
    belong to the clockwise-next sector. A zero-length delta has no direction.
    """

    if abs(dx) <= 1e-9 and abs(dy) <= 1e-9:
        return None
    angle = math.degrees(math.atan2(dy, dx)) % 360.0
    index = int(((angle + 22.5) % 360.0) // 45.0) % 8
    return _DIRECTION_ORDER[index]


def _cell_position_px(
    cell_position: Any,
    position_space: PositionSpace,
    screen_width: float,
    screen_height: float,
) -> tuple[float, float] | None:
    """Validate a cell position in the declared space and convert to pixels."""

    x = cell_position.x
    y = cell_position.y
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    if position_space is PositionSpace.NORMALIZED_SCREEN:
        if x < 0.0 or x > 1.0 or y < 0.0 or y > 1.0:
            return None
        return (x * screen_width, y * screen_height)
    if x < 0.0 or x > screen_width or y < 0.0 or y > screen_height:
        return None
    return (x, y)


def _evaluate_entities(
    snapshot: WorldSnapshot,
    config: SituationReportConfig,
) -> tuple[
    EntityCounts,
    int,
    int,
    int,
    int | None,
    NearestEnemyFact | None,
    list[str],
]:
    counts_dict = {kind: 0 for kind in _COUNTED_KINDS}
    ignored_low_confidence = 0
    ignored_no_cells = 0
    ignored_unknown_kind = 0
    own_cells: list[Any] = []
    enemy_cells: list[Any] = []

    for entity in snapshot.entities:
        kind = entity.kind
        if kind not in counts_dict:
            ignored_unknown_kind += 1
            continue
        if entity.confidence < config.min_confidence:
            ignored_low_confidence += 1
            continue
        if not entity.cells:
            ignored_no_cells += 1
            continue
        usable_cells = [
            cell for cell in entity.cells if cell.confidence >= config.min_confidence
        ]
        if not usable_cells:
            ignored_low_confidence += 1
            continue
        counts_dict[kind] += 1
        if kind is EntityKind.OWN:
            own_cells.extend(usable_cells)
        elif kind is EntityKind.ENEMY:
            enemy_cells.extend(usable_cells)

    counts = EntityCounts(
        own=counts_dict[EntityKind.OWN],
        teammate=counts_dict[EntityKind.TEAMMATE],
        enemy=counts_dict[EntityKind.ENEMY],
        spike=counts_dict[EntityKind.SPIKE],
        edible_target=counts_dict[EntityKind.EDIBLE_TARGET],
    )

    limitations: list[str] = []
    nearest: NearestEnemyFact | None = None
    invalid_position_cells: int | None = None

    if counts.enemy == 0:
        limitations.append(_LIMITATION_NO_ENEMY)
    elif config.position_space is None:
        limitations.append(_LIMITATION_NO_SPACE)
    elif config.screen_width is None or config.screen_height is None:
        limitations.append(_LIMITATION_NO_DIMENSIONS)
    else:
        width = config.screen_width
        height = config.screen_height
        space = config.position_space
        own_pixels: list[tuple[float, float]] = []
        enemy_pixels: list[tuple[float, float]] = []
        invalid_own = 0
        invalid_enemy = 0
        for cell in own_cells:
            converted = _cell_position_px(cell.position, space, width, height)
            if converted is None:
                invalid_own += 1
            else:
                own_pixels.append(converted)
        for cell in enemy_cells:
            converted = _cell_position_px(cell.position, space, width, height)
            if converted is None:
                invalid_enemy += 1
            else:
                enemy_pixels.append(converted)
        invalid_position_cells = invalid_own + invalid_enemy
        if invalid_position_cells > 0:
            limitations.append(_LIMITATION_INVALID_POSITION)
        elif not own_pixels:
            limitations.append(_LIMITATION_NO_OWN_POSITION)
        elif not enemy_pixels:
            limitations.append(_LIMITATION_NO_ENEMY_POSITION)
        else:
            self_x = sum(point[0] for point in own_pixels) / len(own_pixels)
            self_y = sum(point[1] for point in own_pixels) / len(own_pixels)
            best_distance: float | None = None
            best_point: tuple[float, float] | None = None
            for point in enemy_pixels:
                candidate = math.hypot(point[0] - self_x, point[1] - self_y)
                if best_distance is None or candidate < best_distance:
                    best_distance = candidate
                    best_point = point
            if best_distance is None or best_point is None:
                limitations.append(_LIMITATION_NO_ENEMY_POSITION)
            else:
                direction = _eight_direction(
                    best_point[0] - self_x,
                    best_point[1] - self_y,
                )
                if direction is None:
                    limitations.append(_LIMITATION_ZERO_DISTANCE)
                else:
                    nearest = NearestEnemyFact(
                        direction=direction,
                        direction_zh=_DIRECTION_ZH[direction.value],
                        distance_px=round(best_distance, 1),
                        position_space=space,
                    )

    return (
        counts,
        ignored_low_confidence,
        ignored_no_cells,
        ignored_unknown_kind,
        invalid_position_cells,
        nearest,
        limitations,
    )


def _fail_closed_report(
    *,
    config: SituationReportConfig,
    status: ReportStatus,
    reason: ReportReason,
    text: str,
    fail_limitation: str,
    age_ms: int | None,
) -> SituationReport:
    limitations: list[str] = [fail_limitation]
    for item in (
        _LIMITATION_VISIBLE,
        _LIMITATION_DIRECTION,
        _LIMITATION_SAFETY,
    ):
        if item not in limitations:
            limitations.append(item)
    facts = SituationFacts(
        age_ms=age_ms,
        position_space=config.position_space,
    )
    return SituationReport(
        text=text,
        status=status,
        reason=reason,
        facts=facts,
        limitations=tuple(limitations),
        counts_summary=_COUNTS_UNAVAILABLE,
    )


def _valid_now_ms(now_ms: Any) -> bool:
    return type(now_ms) is int and now_ms >= 0


def report_situation(
    snapshot: WorldSnapshot,
    now_ms: int,
    config: SituationReportConfig | None = None,
) -> SituationReport:
    """Return a deterministic read-only Chinese situation report.

    The snapshot is never mutated and no action/advice beyond read-only facts
    is produced. Invalid configs are rejected eagerly by
    ``SituationReportConfig``; invalid runtime inputs fail closed as unknown.
    """

    if config is None:
        resolved_config = SituationReportConfig()
    elif isinstance(config, SituationReportConfig):
        resolved_config = config
    else:
        raise TypeError("config must be a SituationReportConfig or None")

    if not _valid_now_ms(now_ms):
        return _fail_closed_report(
            config=resolved_config,
            status=ReportStatus.UNKNOWN,
            reason=ReportReason.INVALID_NOW,
            text="当前局势未知：时间参数无效，无法确认可见实体、存活或安全状态。",
            fail_limitation="时间参数无效，未基于快照报告任何实体、存活或安全结论。",
            age_ms=None,
        )

    if not isinstance(snapshot, WorldSnapshot):
        return _fail_closed_report(
            config=resolved_config,
            status=ReportStatus.UNKNOWN,
            reason=ReportReason.INVALID_SNAPSHOT,
            text="当前局势未知：快照无效，无法确认可见实体、存活或安全状态。",
            fail_limitation="快照输入无效，未报告任何实体、存活或安全结论。",
            age_ms=None,
        )

    age_ms = snapshot.age_ms(now_ms)
    # Use the shared WorldSnapshot freshness contract first; never invent data.
    if snapshot.is_stale(now_ms, resolved_config.max_age_ms):
        if snapshot.stale:
            return _fail_closed_report(
                config=resolved_config,
                status=ReportStatus.STALE,
                reason=ReportReason.SNAPSHOT_STALE_FLAG,
                text="当前局势已过期（快照被标记为过期），无法确认可见实体、存活或安全状态。",
                fail_limitation="快照已过期，未基于其报告任何实体、存活或安全结论。",
                age_ms=age_ms,
            )
        if age_ms < 0:
            return _fail_closed_report(
                config=resolved_config,
                status=ReportStatus.STALE,
                reason=ReportReason.FUTURE_TIMESTAMP,
                text="当前局势未知：快照时间晚于当前时间，无法确认可见实体、存活或安全状态。",
                fail_limitation=(
                    "快照时间戳来自未来（或时钟倒退），已按过期处理，"
                    "未报告任何实体、存活或安全结论。"
                ),
                age_ms=age_ms,
            )
        return _fail_closed_report(
            config=resolved_config,
            status=ReportStatus.STALE,
            reason=ReportReason.AGE_EXCEEDED,
            text=(
                f"当前局势已过期（超过最大时效{resolved_config.max_age_ms}毫秒），"
                "无法确认可见实体、存活或安全状态。"
            ),
            fail_limitation="快照超过最大时效，未基于其报告任何实体、存活或安全结论。",
            age_ms=age_ms,
        )

    if snapshot.ui_state is GameUiState.UNKNOWN:
        return _fail_closed_report(
            config=resolved_config,
            status=ReportStatus.UNKNOWN,
            reason=ReportReason.UI_STATE_UNKNOWN,
            text="当前局势未知：界面状态未知，无法确认可见实体、存活或安全状态。",
            fail_limitation="界面状态为未知，未报告任何实体、存活或安全结论。",
            age_ms=age_ms,
        )

    if snapshot.confidence < resolved_config.min_confidence:
        return _fail_closed_report(
            config=resolved_config,
            status=ReportStatus.UNKNOWN,
            reason=ReportReason.SNAPSHOT_LOW_CONFIDENCE,
            text=(
                f"当前局势未知：快照置信度低于阈值{resolved_config.min_confidence:.2f}，"
                "无法确认可见实体、存活或安全状态。"
            ),
            fail_limitation="快照置信度低于阈值，未报告任何实体、存活或安全结论。",
            age_ms=age_ms,
        )

    (
        counts,
        ignored_low_confidence,
        ignored_no_cells,
        ignored_unknown_kind,
        invalid_position_cells,
        nearest,
        geometry_limitations,
    ) = _evaluate_entities(snapshot, resolved_config)

    mode_unknown = snapshot.mode == "unknown"
    text_parts: list[str] = []
    text_parts.append("模式未知。" if mode_unknown else f"模式：{snapshot.mode}。")
    if counts.total == 0:
        text_parts.append("画面内未检测到可见实体。")
    else:
        text_parts.append(
            "画面内可见："
            f"自身{counts.own}个、队友{counts.teammate}个、敌人{counts.enemy}个、"
            f"刺球{counts.spike}个、可吃目标{counts.edible_target}个。"
        )
    if ignored_low_confidence > 0:
        text_parts.append(f"已忽略低置信实体{ignored_low_confidence}个。")
    if nearest is not None:
        text_parts.append(
            f"最近可见敌方细胞位于屏幕相对{nearest.direction_zh}方向，"
            f"约{nearest.distance_px:.1f}像素。"
        )
    elif counts.enemy > 0:
        text_parts.append("最近敌方方向与距离不可用。")
    text_parts.append("不能据此判定存活或安全。")
    text = "".join(text_parts)

    limitations: list[str] = [
        _LIMITATION_VISIBLE,
        _LIMITATION_DIRECTION,
        _LIMITATION_SAFETY,
        _LIMITATION_LOW_CONFIDENCE,
    ]
    if mode_unknown:
        limitations.append(_LIMITATION_MODE_UNKNOWN)
    if counts.total == 0:
        limitations.append(_LIMITATION_EMPTY)
    for item in geometry_limitations:
        if item not in limitations:
            limitations.append(item)

    facts = SituationFacts(
        mode=snapshot.mode,
        ui_state=snapshot.ui_state,
        age_ms=age_ms,
        counts=counts,
        total_visible_entities=counts.total,
        ignored_low_confidence=ignored_low_confidence,
        ignored_no_cells=ignored_no_cells,
        ignored_unknown_kind=ignored_unknown_kind,
        invalid_position_cells=invalid_position_cells,
        nearest_enemy=nearest,
        position_space=resolved_config.position_space,
    )
    counts_summary = (
        f"自身{counts.own}、队友{counts.teammate}、可见敌人{counts.enemy}、"
        f"刺球{counts.spike}、可吃目标{counts.edible_target}"
    )
    return SituationReport(
        text=text,
        status=ReportStatus.FRESH,
        reason=ReportReason.OK,
        facts=facts,
        limitations=tuple(limitations),
        counts_summary=counts_summary,
    )


class SituationReporter:
    """Small stateless wrapper around ``report_situation`` with fixed config."""

    def __init__(self, config: SituationReportConfig | None = None) -> None:
        if config is None:
            self._config = SituationReportConfig()
        elif isinstance(config, SituationReportConfig):
            self._config = config
        else:
            raise TypeError("config must be a SituationReportConfig or None")

    @property
    def config(self) -> SituationReportConfig:
        return self._config

    def report(self, snapshot: WorldSnapshot, now_ms: int) -> SituationReport:
        return report_situation(snapshot, now_ms, self._config)
