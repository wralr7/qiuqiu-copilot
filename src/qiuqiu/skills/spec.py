"""Technique specifications loaded from ``knowledge/techniques.yaml``.

The specification layer is deliberately fail-closed: a technique can execute
only when it is explicitly verified for the requested game version and mode,
has tested evidence, and carries complete non-unknown phases, preconditions,
timings and success criteria. Missing data never defaults to executable.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from qiuqiu.world.models import Role

__all__ = [
    "EXECUTABLE_EVIDENCE_LEVELS",
    "EvidenceLevel",
    "TechniqueLibrary",
    "TechniquePhase",
    "TechniqueSpec",
    "TechniqueValidationError",
    "load_techniques",
]

_EXECUTION_EVIDENCE_LEVELS = frozenset({"tested"})


class EvidenceLevel(str, Enum):
    OFFICIAL = "official"
    COMMUNITY = "community"
    HISTORICAL = "historical"
    TESTED = "tested"
    HYPOTHESIS = "hypothesis"


EXECUTABLE_EVIDENCE_LEVELS: frozenset[EvidenceLevel] = frozenset(
    level for level in EvidenceLevel if level.value in _EXECUTION_EVIDENCE_LEVELS
)


class TechniqueValidationError(ValueError):
    """Raised when a technique knowledge file violates the spec contract."""


def _default_knowledge_path(filename: str) -> Path:
    repo_candidate = Path(__file__).resolve().parents[3] / "knowledge" / filename
    if repo_candidate.is_file():
        return repo_candidate
    cwd_candidate = Path.cwd() / "knowledge" / filename
    if cwd_candidate.is_file():
        return cwd_candidate
    raise FileNotFoundError(f"knowledge file not found: {filename}")


def _contains_unknown(value: str) -> bool:
    return "unknown" in value.lower()


class TechniquePhase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    step: str = Field(min_length=1)
    detail: str = Field(min_length=1)


class TechniqueSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    evidence_level: EvidenceLevel
    verified_for_version: list[str] = Field(default_factory=list)
    modes: list[str] = Field(default_factory=list)
    roles: list[Role] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    phases: list[TechniquePhase] = Field(default_factory=list)
    timings: dict[str, Any] = Field(default_factory=dict)
    success: list[str] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    sources: list[str] = Field(min_length=1)
    open_questions: list[str] = Field(default_factory=list)

    @field_validator("aliases")
    @classmethod
    def _non_empty_aliases(cls, values: list[str]) -> list[str]:
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("aliases must contain non-empty strings")
        # Knowledge cards may repeat an alias; callers deduplicate safely.
        return values

    @field_validator("verified_for_version", "modes", "preconditions", "success")
    @classmethod
    def _non_empty_strings(cls, values: list[str], info: Any) -> list[str]:
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{info.field_name} must contain non-empty strings")
        if len(set(values)) != len(values):
            raise ValueError(f"{info.field_name} must not contain duplicates")
        return values

    @field_validator("open_questions")
    @classmethod
    def _optional_strings(cls, values: list[str]) -> list[str]:
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("open_questions must contain non-empty strings")
        return values

    @model_validator(mode="after")
    def _validate_sources_and_timings_keys(self) -> TechniqueSpec:
        if not self.sources:
            raise ValueError("sources must not be empty")
        for source in self.sources:
            if not isinstance(source, str) or not source.strip():
                raise ValueError("sources must contain non-empty strings")
        if len(set(self.sources)) != len(self.sources):
            raise ValueError("sources must not contain duplicates")
        for key in self.timings:
            if not isinstance(key, str) or not key.strip():
                raise ValueError("timings keys must be non-empty strings")
        return self

    def _timing_blockers(self) -> list[str]:
        if not self.timings:
            return ["no_timings"]
        for value in self.timings.values():
            if value is None or isinstance(value, bool):
                return ["invalid_timings"]
            if isinstance(value, (int, float)):
                number = float(value)
                if not math.isfinite(number) or number < 0.0:
                    return ["invalid_timings"]
                continue
            if isinstance(value, str):
                if _contains_unknown(value):
                    return ["unresolved_unknown_in_timings"]
                try:
                    number = float(value)
                except ValueError:
                    return ["invalid_timings"]
                if not math.isfinite(number) or number < 0.0:
                    return ["invalid_timings"]
                continue
            return ["invalid_timings"]
        return []

    def execution_blockers(self, version: str | None, mode: str | None) -> list[str]:
        """Return every reason this technique must not execute right now."""
        blockers: list[str] = []

        if not isinstance(version, str) or not version.strip() or _contains_unknown(version):
            blockers.append("version_unknown")
        elif version not in self.verified_for_version:
            blockers.append("version_not_verified")

        if not isinstance(mode, str) or not mode.strip() or _contains_unknown(mode):
            blockers.append("mode_unknown")
        elif mode not in self.modes:
            blockers.append("mode_not_verified")

        if self.evidence_level not in EXECUTABLE_EVIDENCE_LEVELS:
            blockers.append("insufficient_evidence")

        if not self.phases:
            blockers.append("no_phases")
        elif any(_contains_unknown(f"{phase.step} {phase.detail}") for phase in self.phases):
            blockers.append("unresolved_unknown_in_phases")

        if not self.preconditions:
            blockers.append("no_preconditions")
        elif any(_contains_unknown(item) for item in self.preconditions):
            blockers.append("unresolved_unknown_in_preconditions")

        blockers.extend(self._timing_blockers())

        if not self.success:
            blockers.append("no_success_criteria")
        elif any(_contains_unknown(item) for item in self.success):
            blockers.append("unresolved_unknown_in_success")

        return blockers

    def is_executable_for(self, version: str | None, mode: str | None) -> bool:
        """True only when all execution gates pass for ``version`` and ``mode``."""
        return not self.execution_blockers(version, mode)


class TechniqueLibrary:
    """Validated, id-indexed collection of technique specs."""

    def __init__(
        self,
        techniques: Sequence[TechniqueSpec],
        *,
        version: int | str | None = None,
        updated: str | None = None,
    ) -> None:
        by_id: dict[str, TechniqueSpec] = {}
        for spec in techniques:
            if spec.id in by_id:
                raise TechniqueValidationError(f"duplicate technique id: {spec.id}")
            by_id[spec.id] = spec
        self._by_id = by_id
        self.version = version
        self.updated = updated

    def __len__(self) -> int:
        return len(self._by_id)

    def __iter__(self) -> Iterator[TechniqueSpec]:
        return iter(self._by_id.values())

    def __contains__(self, technique_id: object) -> bool:
        return technique_id in self._by_id

    def get(self, technique_id: str) -> TechniqueSpec | None:
        return self._by_id.get(technique_id)

    def require(self, technique_id: str) -> TechniqueSpec:
        try:
            return self._by_id[technique_id]
        except KeyError as exc:
            raise KeyError(f"unknown technique id: {technique_id}") from exc

    def all(self) -> tuple[TechniqueSpec, ...]:
        return tuple(self._by_id.values())

    def is_executable_for(self, technique_id: str, version: str | None, mode: str | None) -> bool:
        spec = self.get(technique_id)
        return bool(spec is not None and spec.is_executable_for(version, mode))

    @classmethod
    def from_yaml(cls, path: str | Path | None = None) -> TechniqueLibrary:
        source = Path(path) if path is not None else _default_knowledge_path("techniques.yaml")
        try:
            raw = yaml.safe_load(source.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise TechniqueValidationError(f"invalid YAML in {source}: {exc}") from exc
        if not isinstance(raw, dict):
            raise TechniqueValidationError(f"technique file must be a mapping: {source}")
        items = raw.get("techniques")
        if not isinstance(items, list) or not items:
            raise TechniqueValidationError("technique file must contain a non-empty techniques list")

        specs: list[TechniqueSpec] = []
        seen_ids: set[str] = set()
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise TechniqueValidationError(f"technique at index {index} must be a mapping")
            try:
                spec = TechniqueSpec.model_validate(item)
            except ValidationError as exc:
                raise TechniqueValidationError(
                    f"invalid technique at index {index}: {exc}"
                ) from exc
            if spec.id in seen_ids:
                raise TechniqueValidationError(f"duplicate technique id: {spec.id}")
            seen_ids.add(spec.id)
            specs.append(spec)

        updated = raw.get("updated")
        return cls(
            specs,
            version=raw.get("version"),
            updated=str(updated) if updated is not None else None,
        )


def load_techniques(path: str | Path | None = None) -> TechniqueLibrary:
    """Load and validate the knowledge technique catalog."""
    return TechniqueLibrary.from_yaml(path)
