import pytest
from pydantic import ValidationError

from qiuqiu.world.geometry import Vec2
from qiuqiu.world.models import (
    Cell,
    CommandEnvelope,
    CommandSource,
    Entity,
    EntityKind,
    GameProfileRef,
    GameUiState,
    Role,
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


def make_snapshot(**overrides: object) -> WorldSnapshot:
    data: dict[str, object] = {
        "timestamp_ms": 1000,
        "ui_state": GameUiState.ALIVE,
        "mode": "fixture_mode",
        "game_profile": make_profile(),
        "confidence": 0.9,
    }
    data.update(overrides)
    return WorldSnapshot(**data)  # type: ignore[arg-type]


def test_enums_match_contract_vocabulary() -> None:
    assert {role.value for role in Role} == {"support", "commander", "solo_assist"}
    assert {state.value for state in GameUiState} == {
        "menu",
        "lobby",
        "alive",
        "dead",
        "spectator",
        "unknown",
    }
    assert {kind.value for kind in EntityKind} == {
        "own",
        "teammate",
        "enemy",
        "spike",
        "edible_target",
        "unknown",
    }


def test_cell_validates_geometry_and_confidence() -> None:
    cell = Cell(cell_id="c1", position=Vec2(x=1.0, y=2.0), radius=10.0, mass_score=36.0)
    assert cell.confidence == 1.0
    with pytest.raises(ValidationError):
        Cell(cell_id="c1", position=Vec2(x=1.0, y=2.0), radius=0.0)
    with pytest.raises(ValidationError):
        Cell(cell_id="c1", position=Vec2(x=1.0, y=2.0), radius=1.0, confidence=1.2)
    with pytest.raises(ValidationError):
        Cell(cell_id="c1", position=Vec2(x=1.0, y=2.0), radius=1.0, mass_score=-1.0)
    with pytest.raises(ValidationError):
        Cell(cell_id="", position=Vec2(x=1.0, y=2.0), radius=1.0)


def test_snapshot_entity_cells_properties() -> None:
    own = Entity(
        entity_id="own-track",
        kind=EntityKind.OWN,
        cells=[
            Cell(cell_id="own-1", position=Vec2(x=0.0, y=0.0), radius=5.0),
            Cell(cell_id="own-2", position=Vec2(x=1.0, y=0.0), radius=4.0),
        ],
    )
    teammate = Entity(
        entity_id="mate-track",
        kind=EntityKind.TEAMMATE,
        cells=[Cell(cell_id="mate-1", position=Vec2(x=2.0, y=0.0), radius=3.0)],
    )
    enemy = Entity(
        entity_id="enemy-track",
        kind=EntityKind.ENEMY,
        cells=[Cell(cell_id="enemy-1", position=Vec2(x=3.0, y=0.0), radius=3.0)],
    )
    spike = Entity(
        entity_id="spike-1",
        kind=EntityKind.SPIKE,
        cells=[Cell(cell_id="spike-cell", position=Vec2(x=4.0, y=0.0), radius=2.0)],
    )
    edible = Entity(
        entity_id="edible-1",
        kind=EntityKind.EDIBLE_TARGET,
        cells=[Cell(cell_id="edible-cell", position=Vec2(x=5.0, y=0.0), radius=1.0)],
    )
    snapshot = make_snapshot(entities=[own, teammate, enemy, spike, edible])
    assert snapshot.own_entities == [own]
    assert snapshot.teammate_entities == [teammate]
    assert snapshot.enemy_entities == [enemy]
    assert snapshot.spike_entities == [spike]
    assert snapshot.edible_entities == [edible]
    assert [cell.cell_id for cell in snapshot.own_cells] == ["own-1", "own-2"]
    assert [cell.cell_id for cell in snapshot.teammate_cells] == ["mate-1"]
    assert [cell.cell_id for cell in snapshot.enemy_cells] == ["enemy-1"]
    assert [cell.cell_id for cell in snapshot.spike_cells] == ["spike-cell"]
    assert [cell.cell_id for cell in snapshot.edible_cells] == ["edible-cell"]


def test_entity_uid_requires_verified_provider() -> None:
    with pytest.raises(ValidationError):
        Entity(entity_id="e1", kind=EntityKind.ENEMY, entity_uid=12345)
    with pytest.raises(ValidationError):
        Entity(entity_id="e1", kind=EntityKind.ENEMY, entity_uid=12345, uid_verified=True)
    with pytest.raises(ValidationError):
        Entity(entity_id="e1", kind=EntityKind.ENEMY, uid_verified=True)
    with pytest.raises(ValidationError):
        Entity(entity_id="e1", kind=EntityKind.ENEMY, uid_provider="internal_verified")
    with pytest.raises(ValidationError):
        Entity(entity_id="e1", kind=EntityKind.ENEMY, entity_uid=-1)

    verified = Entity(
        entity_id="e1",
        kind=EntityKind.ENEMY,
        entity_uid=12345,
        uid_provider="internal_verified",
        uid_verified=True,
    )
    assert verified.has_verified_uid
    unverified = Entity(entity_id="e2", kind=EntityKind.OWN)
    assert not unverified.has_verified_uid
    assert unverified.entity_uid is None


def test_snapshot_rejects_uid_without_verified_snapshot_provider() -> None:
    verified_entity = Entity(
        entity_id="e1",
        kind=EntityKind.ENEMY,
        entity_uid=12345,
        uid_provider="internal_verified",
        uid_verified=True,
    )
    with pytest.raises(ValidationError):
        make_snapshot(entities=[verified_entity], provider=StateProviderKind.INTERNAL_VERIFIED)
    with pytest.raises(ValidationError):
        make_snapshot(
            entities=[verified_entity],
            provider=StateProviderKind.VISION,
            provider_verified=True,
        )
    snapshot = make_snapshot(
        entities=[verified_entity],
        provider=StateProviderKind.INTERNAL_VERIFIED,
        provider_verified=True,
    )
    assert snapshot.enemy_entities[0].entity_uid == 12345


def test_game_profile_matching_is_validation_gated() -> None:
    profile = make_profile()
    assert profile.matches("19.6.0", "fixture_mode")
    assert not profile.matches("19.6.1", "fixture_mode")
    assert not profile.matches("19.6.0", "other_mode")
    assert not make_profile(validated=False).matches("19.6.0", "fixture_mode")


def test_snapshot_mode_must_match_profile_mode() -> None:
    with pytest.raises(ValidationError):
        make_snapshot(mode="other_mode")


def test_snapshot_staleness_boundaries_and_flags() -> None:
    snapshot = make_snapshot(timestamp_ms=1000)
    assert snapshot.age_ms(1100) == 100
    assert not snapshot.is_stale(1100, 100)
    assert snapshot.is_fresh(1100, 100)
    assert snapshot.is_stale(1101, 100)
    assert snapshot.is_stale(999, 100)
    assert snapshot.age_ms(999) == -1
    assert make_snapshot(timestamp_ms=1000, stale=True).is_stale(1000, 100)

    with pytest.raises(ValueError):
        snapshot.is_stale(1000, -1)


def test_snapshot_confidence_and_structure_bounds() -> None:
    assert make_snapshot(confidence=0.0).confidence == 0.0
    assert make_snapshot(confidence=1.0).confidence == 1.0
    with pytest.raises(ValidationError):
        make_snapshot(confidence=1.01)
    with pytest.raises(ValidationError):
        make_snapshot(confidence=-0.01)
    with pytest.raises(ValidationError):
        make_snapshot(confidence=float("nan"))
    with pytest.raises(ValidationError):
        make_snapshot(unexpected_field=True)


def test_command_envelope_expiry_and_bounds() -> None:
    envelope = CommandEnvelope(
        id="cmd-1",
        created_at_ms=1000,
        raw_text="停",
        normalized_text="停",
        intent="stop",
        target="none",
        confidence=1.0,
        priority=100,
        deadline_ms=250,
        interruptible=False,
        source=CommandSource.VOICE,
    )
    assert envelope.age_ms(1200) == 200
    assert not envelope.is_expired(1250)
    assert envelope.is_expired(1251)
    assert envelope.is_expired(999)
    assert envelope.source is CommandSource.VOICE

    with pytest.raises(ValidationError):
        CommandEnvelope(
            id="cmd-2",
            created_at_ms=1000,
            raw_text="停",
            normalized_text="停",
            intent="stop",
            target="none",
            confidence=1.0,
            priority=101,
            deadline_ms=250,
        )
    with pytest.raises(ValidationError):
        CommandEnvelope(
            id="cmd-3",
            created_at_ms=1000,
            raw_text="停",
            normalized_text="停",
            intent="stop",
            target="none",
            confidence=1.5,
            priority=100,
            deadline_ms=250,
        )
