"""Version-neutral world snapshot contracts for the offline core.

Design invariants:

* ``entity_uid`` is never fabricated. It may exist only when a verified state
  provider supplies it; vision/tracker groupings use ``entity_id`` instead.
* Snapshots carry their capture timestamp and can reject themselves as stale.
* A snapshot from an unverified provider cannot contain any UID.
* Unknown or unsafe states stay explicit instead of being defaulted to ``alive``.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qiuqiu.world.geometry import Vec2

__all__ = [
    "Cell",
    "CommandEnvelope",
    "CommandSource",
    "Entity",
    "EntityKind",
    "GameProfileRef",
    "GameUiState",
    "Role",
    "StateProviderKind",
    "WorldSnapshot",
]


class Role(str, Enum):
    """Behavioral role contracts (not official game classes)."""

    SUPPORT = "support"
    COMMANDER = "commander"
    SOLO_ASSIST = "solo_assist"


class GameUiState(str, Enum):
    MENU = "menu"
    LOBBY = "lobby"
    ALIVE = "alive"
    DEAD = "dead"
    SPECTATOR = "spectator"
    UNKNOWN = "unknown"


class EntityKind(str, Enum):
    OWN = "own"
    TEAMMATE = "teammate"
    ENEMY = "enemy"
    SPIKE = "spike"
    EDIBLE_TARGET = "edible_target"
    UNKNOWN = "unknown"


class StateProviderKind(str, Enum):
    VISION = "vision"
    INTERNAL_VERIFIED = "internal_verified"
    MANUAL = "manual"
    UNKNOWN = "unknown"


class Cell(BaseModel):
    """One visible cell/fragment of an entity or a static scene object."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    cell_id: str = Field(min_length=1)
    position: Vec2
    radius: float = Field(gt=0.0)
    mass_score: float | None = Field(default=None, ge=0.0)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class Entity(BaseModel):
    """A tracked entity grouping one or more cells.

    ``entity_id`` is a local tracker/detector identity. ``entity_uid`` is only
    accepted together with ``uid_verified=True`` and a non-empty verified
    ``uid_provider``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    entity_id: str = Field(min_length=1)
    kind: EntityKind
    cells: list[Cell] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    entity_uid: int | None = Field(default=None, ge=0)
    uid_provider: str | None = None
    uid_verified: bool = False

    @model_validator(mode="after")
    def _validate_uid_provenance(self) -> Entity:
        if self.entity_uid is not None:
            if not self.uid_verified:
                raise ValueError("entity_uid requires uid_verified=True from a verified provider")
            if not self.uid_provider or not self.uid_provider.strip():
                raise ValueError("entity_uid requires a non-empty uid_provider")
        elif self.uid_verified:
            raise ValueError("uid_verified=True requires entity_uid")
        if self.uid_provider is not None and self.entity_uid is None:
            raise ValueError("uid_provider must not be set without entity_uid")
        return self

    @property
    def has_verified_uid(self) -> bool:
        return self.entity_uid is not None and self.uid_verified


class GameProfileRef(BaseModel):
    """Calibration/profile reference attached to a world snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    profile_id: str = Field(min_length=1)
    game_version: str = Field(min_length=1)
    mode: str = Field(min_length=1)
    ui_layout_hash: str | None = None
    validated: bool = False

    def matches(self, game_version: str, mode: str) -> bool:
        """Return True only for a validated profile matching version and mode."""
        return (
            self.validated
            and self.game_version == game_version
            and self.mode == mode
        )


class WorldSnapshot(BaseModel):
    """One immutable perception snapshot. Consumers must reject stale data."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    timestamp_ms: int = Field(ge=0)
    ui_state: GameUiState = GameUiState.UNKNOWN
    mode: str = "unknown"
    game_profile: GameProfileRef | None = None
    entities: list[Entity] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    provider: StateProviderKind = StateProviderKind.VISION
    provider_verified: bool = False
    stale: bool = False

    @model_validator(mode="after")
    def _validate_snapshot_invariants(self) -> WorldSnapshot:
        if self.game_profile is not None and self.mode != self.game_profile.mode:
            raise ValueError("snapshot mode must match game_profile.mode")
        contains_uid = any(entity.entity_uid is not None for entity in self.entities)
        if contains_uid:
            if not self.provider_verified:
                raise ValueError("entity UID requires provider_verified=True")
            if self.provider in (StateProviderKind.VISION, StateProviderKind.UNKNOWN):
                raise ValueError("entity UID cannot come from vision or an unknown provider")
        return self

    def age_ms(self, now_ms: int) -> int:
        """Age of the snapshot in milliseconds (negative if from the future)."""
        return now_ms - self.timestamp_ms

    def is_stale(self, now_ms: int, max_age_ms: int) -> bool:
        """Fail closed on source-stale flags, future timestamps, or excessive age."""
        if max_age_ms < 0:
            raise ValueError("max_age_ms must be >= 0")
        if self.stale:
            return True
        age = self.age_ms(now_ms)
        return age < 0 or age > max_age_ms

    def is_fresh(self, now_ms: int, max_age_ms: int) -> bool:
        return not self.is_stale(now_ms, max_age_ms)

    def _entities_of(self, kind: EntityKind) -> list[Entity]:
        return [entity for entity in self.entities if entity.kind is kind]

    @property
    def own_entities(self) -> list[Entity]:
        return self._entities_of(EntityKind.OWN)

    @property
    def teammate_entities(self) -> list[Entity]:
        return self._entities_of(EntityKind.TEAMMATE)

    @property
    def enemy_entities(self) -> list[Entity]:
        return self._entities_of(EntityKind.ENEMY)

    @property
    def spike_entities(self) -> list[Entity]:
        return self._entities_of(EntityKind.SPIKE)

    @property
    def edible_entities(self) -> list[Entity]:
        return self._entities_of(EntityKind.EDIBLE_TARGET)

    @property
    def own_cells(self) -> list[Cell]:
        return [cell for entity in self.own_entities for cell in entity.cells]

    @property
    def teammate_cells(self) -> list[Cell]:
        return [cell for entity in self.teammate_entities for cell in entity.cells]

    @property
    def enemy_cells(self) -> list[Cell]:
        return [cell for entity in self.enemy_entities for cell in entity.cells]

    @property
    def spike_cells(self) -> list[Cell]:
        return [cell for entity in self.spike_entities for cell in entity.cells]

    @property
    def edible_cells(self) -> list[Cell]:
        return [cell for entity in self.edible_entities for cell in entity.cells]


class CommandSource(str, Enum):
    VOICE = "voice"
    TEXT = "text"
    SYSTEM = "system"
    TEST = "test"


class CommandEnvelope(BaseModel):
    """A deterministic, time-bounded command handed to the runtime arbiter."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    id: str = Field(min_length=1)
    created_at_ms: int = Field(ge=0)
    raw_text: str
    normalized_text: str
    intent: str = Field(min_length=1)
    target: str
    confidence: float = Field(ge=0.0, le=1.0)
    priority: int = Field(ge=0, le=100)
    deadline_ms: int = Field(ge=0)
    interruptible: bool = True
    source: CommandSource = CommandSource.TEXT
    requires_confirmation: bool = False
    executable: bool = False

    def age_ms(self, now_ms: int) -> int:
        return now_ms - self.created_at_ms

    def is_expired(self, now_ms: int) -> bool:
        """Expire on elapsed deadline or clock moving backwards (fail closed)."""
        age = self.age_ms(now_ms)
        return age < 0 or age > self.deadline_ms
