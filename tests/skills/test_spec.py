from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from qiuqiu.skills.spec import (
    EvidenceLevel,
    TechniqueLibrary,
    TechniquePhase,
    TechniqueSpec,
    TechniqueValidationError,
    load_techniques,
)
from qiuqiu.world.models import Role


def spec_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "id": "fixture_move",
        "name": "fixture technique",
        "aliases": ["夹具"],
        "evidence_level": "tested",
        "verified_for_version": ["19.6.0"],
        "modes": ["fixture_mode"],
        "roles": ["solo_assist"],
        "preconditions": ["fixture precondition"],
        "phases": [{"step": "fixture step", "detail": "fixture detail"}],
        "timings": {"stage_ms": 100},
        "success": ["fixture success"],
        "failures": ["fixture failure"],
        "sources": ["TEST-FIXTURE"],
        "open_questions": [],
    }
    data.update(overrides)
    return data


def make_spec(**overrides: object) -> TechniqueSpec:
    return TechniqueSpec.model_validate(spec_data(**overrides))


def test_real_technique_catalog_loads_and_all_gates_fail_closed() -> None:
    library = load_techniques()
    assert len(library) == 28
    ids = [spec.id for spec in library]
    assert len(ids) == len(set(ids))
    assert {"cross_spit", "spike_scatter"} <= set(ids)
    for spec in library:
        assert spec.sources
        assert spec.evidence_level in set(EvidenceLevel)
        assert spec.verified_for_version == []
        assert spec.is_executable_for("19.6.0", "team_fixture") is False
        assert spec.is_executable_for("19.6.0", "zone_fixture") is False
    assert library.is_executable_for("center_spit", "19.6.0", "team_fixture") is False
    assert library.is_executable_for("missing_id", "19.6.0", "team_fixture") is False


def test_hypothesis_card_reports_unresolved_unknown_blockers() -> None:
    library = load_techniques()
    hook = library.require("four_quarter_hook")
    assert hook.evidence_level is EvidenceLevel.HYPOTHESIS
    blockers = hook.execution_blockers("19.6.0", "team_fixture")
    assert "version_not_verified" in blockers
    assert "mode_not_verified" in blockers
    assert "insufficient_evidence" in blockers
    assert "unresolved_unknown_in_phases" in blockers
    assert "unresolved_unknown_in_preconditions" in blockers
    assert hook.is_executable_for("19.6.0", "team_fixture") is False


def test_complete_tested_fixture_spec_is_executable_for_exact_version_and_mode() -> None:
    spec = make_spec()
    assert spec.roles == [Role.SOLO_ASSIST]
    assert spec.execution_blockers("19.6.0", "fixture_mode") == []
    assert spec.is_executable_for("19.6.0", "fixture_mode") is True


@pytest.mark.parametrize(
    ("version", "mode", "blocker"),
    [
        ("19.6.1", "fixture_mode", "version_not_verified"),
        ("19.6.0", "other_mode", "mode_not_verified"),
        (None, "fixture_mode", "version_unknown"),
        ("", "fixture_mode", "version_unknown"),
        ("unknown", "fixture_mode", "version_unknown"),
        ("19.6.0", None, "mode_unknown"),
        ("19.6.0", "", "mode_unknown"),
        ("19.6.0", "unknown", "mode_unknown"),
    ],
)
def test_version_and_mode_gate(version: str | None, mode: str | None, blocker: str) -> None:
    spec = make_spec()
    blockers = spec.execution_blockers(version, mode)
    assert blocker in blockers
    assert spec.is_executable_for(version, mode) is False


@pytest.mark.parametrize(
    "level",
    ["official", "community", "historical", "hypothesis"],
)
def test_non_tested_evidence_is_never_executable_even_if_version_marked(level: str) -> None:
    spec = make_spec(evidence_level=level)
    blockers = spec.execution_blockers("19.6.0", "fixture_mode")
    assert "insufficient_evidence" in blockers
    assert spec.is_executable_for("19.6.0", "fixture_mode") is False


def test_tested_evidence_is_required_for_execution() -> None:
    spec = make_spec(evidence_level="tested")
    assert spec.is_executable_for("19.6.0", "fixture_mode") is True


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        (
            {"phases": [{"step": "s", "detail": "unknown；待测"}]},
            "unresolved_unknown_in_phases",
        ),
        ({"phases": []}, "no_phases"),
        ({"preconditions": ["unknown；待确认"]}, "unresolved_unknown_in_preconditions"),
        ({"preconditions": []}, "no_preconditions"),
        ({"timings": {}}, "no_timings"),
        ({"timings": {"stage_ms": None}}, "invalid_timings"),
        ({"timings": {"stage_ms": -1}}, "invalid_timings"),
        ({"timings": {"stage_ms": float("inf")}}, "invalid_timings"),
        ({"timings": {"stage_ms": "unknown"}}, "unresolved_unknown_in_timings"),
        ({"timings": {"stage_ms": "soon"}}, "invalid_timings"),
        ({"success": []}, "no_success_criteria"),
        ({"success": ["unknown; define later"]}, "unresolved_unknown_in_success"),
    ],
)
def test_incomplete_specs_are_blocked(overrides: dict[str, object], blocker: str) -> None:
    spec = make_spec(**overrides)
    blockers = spec.execution_blockers("19.6.0", "fixture_mode")
    assert blocker in blockers
    assert spec.is_executable_for("19.6.0", "fixture_mode") is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"sources": []},
        {"sources": ["  "]},
        {"sources": ["A", "A"]},
        {"evidence_level": "rumor"},
        {"id": "Bad-Id"},
        {"verified_for_version": ["19.6.0", "19.6.0"]},
        {"modes": ["fixture_mode", "fixture_mode"]},
        {"unexpected": "field"},
    ],
)
def test_technique_spec_rejects_invalid_fields(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_spec(**overrides)


def test_library_rejects_duplicate_ids_and_supports_lookup() -> None:
    spec = make_spec()
    with pytest.raises(TechniqueValidationError, match="duplicate technique id"):
        TechniqueLibrary([spec, spec])

    library = TechniqueLibrary([spec], version=2, updated="2026-12-30")
    assert len(library) == 1
    assert spec.id in library
    assert library.get(spec.id) is spec
    assert library.require(spec.id) is spec
    assert library.all() == (spec,)
    with pytest.raises(KeyError):
        library.require("missing")
    with pytest.raises(ValidationError):
        TechniqueSpec.model_validate(spec_data(sources=[]))
    assert TechniquePhase(step="s", detail="d").step == "s"


def test_yaml_loader_rejects_duplicate_ids_and_bad_evidence(tmp_path: Path) -> None:
    duplicate_path = tmp_path / "duplicate.yaml"
    duplicate_path.write_text(
        yaml.safe_dump(
            {
                "techniques": [
                    {
                        "id": "dup",
                        "name": "first",
                        "evidence_level": "community",
                        "sources": ["S1"],
                    },
                    {
                        "id": "dup",
                        "name": "second",
                        "evidence_level": "community",
                        "sources": ["S2"],
                    },
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    with pytest.raises(TechniqueValidationError, match="duplicate technique id"):
        TechniqueLibrary.from_yaml(duplicate_path)

    bad_evidence_path = tmp_path / "bad_evidence.yaml"
    bad_evidence_path.write_text(
        yaml.safe_dump(
            {
                "techniques": [
                    {
                        "id": "bad",
                        "name": "bad evidence",
                        "evidence_level": "rumor",
                        "sources": ["S1"],
                    }
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    with pytest.raises(TechniqueValidationError):
        TechniqueLibrary.from_yaml(bad_evidence_path)
