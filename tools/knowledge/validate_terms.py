"""Validate the M3D community glossary against the user oral notes.

Deterministic checks:

* ``knowledge/community-terms.yaml`` parses and has unique term ids;
* every surface name/alias/slang extracted from
  ``docs/research/user-oral-notes-2026-12-30.md`` (pipe tables, bullet lists and
  the four memory-framework lines) is mapped by exactly one normalized term;
* each term is ``evidence_level: community``, has empty
  ``verified_for_version``, references ``USER-ORAL-2026-12-30`` and has a list
  of explicit ``ambiguities``;
* every ``related_technique_ids`` entry exists in ``knowledge/techniques.yaml``;
* every technique source id is registered in ``docs/research/source-register.md``.

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\knowledge\\validate_terms.py
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TERMS_PATH = REPO_ROOT / "knowledge" / "community-terms.yaml"
DEFAULT_NOTES_PATH = REPO_ROOT / "docs" / "research" / "user-oral-notes-2026-12-30.md"
DEFAULT_TECHNIQUES_PATH = REPO_ROOT / "knowledge" / "techniques.yaml"
DEFAULT_SOURCE_REGISTER_PATH = REPO_ROOT / "docs" / "research" / "source-register.md"

SOURCE_ID = "USER-ORAL-2026-12-30"
CATEGORIES = ("mechanism", "finisher", "spatial", "mindset", "control")
ACTION_CATEGORIES = frozenset({"mechanism", "finisher", "spatial"})
FRAMEWORK_LABELS = frozenset({"基础功", "终结技", "空间技", "心理战"})
ANNOTATIONS = frozenset({"最主流", "老说法"})
REQUIRED_TERM_FIELDS = (
    "id",
    "canonical_name",
    "aliases",
    "category",
    "summary",
    "related_technique_ids",
    "evidence_level",
    "verified_for_version",
    "source",
    "ambiguities",
)
_TERM_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_SOURCE_ROW_RE = re.compile(r"^\|\s*([A-Za-z0-9][A-Za-z0-9_-]+)\s*\|", re.MULTILINE)
_MOTHER_SCALE_RE = re.compile(r"(?:二|四|八|十六)分母")


class TermValidationError(ValueError):
    """Raised when the glossary or its source coverage is invalid."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


@dataclass(frozen=True)
class TermValidationReport:
    term_count: int
    source_surface_count: int
    mapped_surface_count: int
    coverage: float
    missing_surfaces: tuple[str, ...]
    extra_alias_count: int
    category_counts: dict[str, int]
    ambiguity_count: int
    technique_count: int


def _add_token(tokens: list[str], raw: str | None) -> None:
    token = (raw or "").strip().strip("` ")
    if not token or token in {"—", "-", "---", "名称", "ID"}:
        return
    tokens.append(token)


def _split_table_tokens(value: str, tokens: list[str]) -> None:
    value = value.strip()
    if not value or value in {"—", "-"}:
        return
    match = re.match(r"^([^（(]+)[（(]([^）)]+)[）)]$", value)
    if match:
        _add_token(tokens, match.group(1))
        inner = match.group(2).strip()
        if inner not in ANNOTATIONS:
            _add_token(tokens, inner)
        return
    for part in re.split(r"[、/，,]", value):
        _add_token(tokens, part)


def extract_source_terms(notes_text: str) -> list[str]:
    """Extract every name/alias/slang surface from the oral notes deterministically."""
    tokens: list[str] = []
    for raw_line in notes_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "|" in line:
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if (
                len(cells) >= 3
                and cells[0] not in {"名称", ""}
                and not set(cells[0]) <= set("-: ")
            ):
                _split_table_tokens(cells[0], tokens)
                _split_table_tokens(cells[1], tokens)
            continue
        if line.startswith("- ") and "：" in line:
            left, right = line[2:].split("：", 1)
            left = left.strip()
            if left in FRAMEWORK_LABELS:
                _add_token(tokens, left)
                for part in re.split(r"[、/]", right):
                    _add_token(tokens, part)
            else:
                for part in re.split(r"[、/]", left):
                    _add_token(tokens, part)
    for match in _MOTHER_SCALE_RE.finditer(notes_text):
        _add_token(tokens, match.group(0))
    return list(dict.fromkeys(tokens))


def _registered_source_ids(source_register_text: str) -> set[str]:
    ids = {match.group(1) for match in _SOURCE_ROW_RE.finditer(source_register_text)}
    ids.discard("ID")
    return ids


def _load_technique_ids(techniques_doc: Any) -> list[str]:
    if not isinstance(techniques_doc, dict):
        raise TermValidationError(["techniques.yaml must be a mapping"])
    techniques = techniques_doc.get("techniques")
    if not isinstance(techniques, list) or not techniques:
        raise TermValidationError(["techniques.yaml must contain a non-empty techniques list"])
    ids: list[str] = []
    seen: set[str] = set()
    for index, spec in enumerate(techniques):
        if not isinstance(spec, dict) or not isinstance(spec.get("id"), str):
            raise TermValidationError([f"technique at index {index} has no string id"])
        technique_id = spec["id"]
        if technique_id in seen:
            raise TermValidationError([f"duplicate technique id: {technique_id}"])
        seen.add(technique_id)
        ids.append(technique_id)
    return ids


def validate_documents(
    terms_doc: Any,
    notes_text: str,
    techniques_doc: Any,
    source_register_text: str,
) -> TermValidationReport:
    """Validate loaded YAML/notes contents and return a coverage report."""
    errors: list[str] = []
    if not isinstance(terms_doc, dict):
        raise TermValidationError(["community-terms.yaml must be a mapping"])
    if terms_doc.get("source_id") != SOURCE_ID:
        errors.append(f"top-level source_id must be {SOURCE_ID}")
    terms = terms_doc.get("terms")
    if not isinstance(terms, list) or not terms:
        raise TermValidationError(["community-terms.yaml must contain a non-empty terms list"])

    try:
        technique_ids = _load_technique_ids(techniques_doc)
    except TermValidationError as exc:
        errors.extend(exc.errors)
        technique_ids = []
    technique_id_set = set(technique_ids)
    registered_sources = _registered_source_ids(source_register_text)
    if SOURCE_ID not in registered_sources:
        errors.append(f"source register does not contain {SOURCE_ID}")

    for spec in techniques_doc.get("techniques", []) if isinstance(techniques_doc, dict) else []:
        if not isinstance(spec, dict):
            continue
        for source in spec.get("sources", []) or []:
            if source not in registered_sources:
                errors.append(f"technique {spec.get('id')} references unregistered source {source}")
        if spec.get("verified_for_version"):
            errors.append(f"technique {spec.get('id')} has non-empty verified_for_version")

    seen_ids: set[str] = set()
    surface_to_terms: dict[str, list[str]] = {}
    category_counts: dict[str, int] = {category: 0 for category in CATEGORIES}
    ambiguity_count = 0
    related_ids_used: set[str] = set()

    for index, term in enumerate(terms):
        label = f"term[{index}]"
        if not isinstance(term, dict):
            errors.append(f"{label} must be a mapping")
            continue
        missing_fields = [field for field in REQUIRED_TERM_FIELDS if field not in term]
        if missing_fields:
            errors.append(f"{label} missing required fields: {missing_fields}")
            continue
        term_id = term["id"]
        label = str(term_id)
        if not isinstance(term_id, str) or not _TERM_ID_RE.match(term_id):
            errors.append(f"{label} has invalid id")
        elif term_id in seen_ids:
            errors.append(f"duplicate term id: {term_id}")
        seen_ids.add(str(term_id))

        canonical = term["canonical_name"]
        aliases = term["aliases"]
        if not isinstance(canonical, str) or not canonical.strip():
            errors.append(f"{label} canonical_name must be a non-empty string")
        if not isinstance(aliases, list) or any(
            not isinstance(alias, str) or not alias.strip() for alias in aliases
        ):
            errors.append(f"{label} aliases must be a list of non-empty strings")
            aliases = []

        surfaces = [canonical] + list(aliases) if isinstance(canonical, str) else list(aliases)
        seen_surfaces: set[str] = set()
        for surface in surfaces:
            surface = surface.strip()
            if not surface:
                continue
            if surface in seen_surfaces:
                errors.append(f"{label} repeats surface {surface!r}")
                continue
            seen_surfaces.add(surface)
            surface_to_terms.setdefault(surface, []).append(str(term_id))

        category = term["category"]
        if category not in CATEGORIES:
            errors.append(f"{label} has invalid category {category!r}")
        else:
            category_counts[category] += 1
        if not isinstance(term["summary"], str) or not term["summary"].strip():
            errors.append(f"{label} summary must be a non-empty string")
        related = term["related_technique_ids"]
        if not isinstance(related, list) or any(
            not isinstance(item, str) or not item for item in related
        ):
            errors.append(f"{label} related_technique_ids must be a list of strings")
            related = []
        if len(set(related)) != len(related):
            errors.append(f"{label} related_technique_ids contains duplicates")
        if category in ACTION_CATEGORIES and not related:
            errors.append(f"{label} action term must reference at least one technique card")
        for technique_id in related:
            related_ids_used.add(technique_id)
            if technique_id not in technique_id_set:
                errors.append(f"{label} references unknown technique id {technique_id!r}")
        if term["evidence_level"] != "community":
            errors.append(f"{label} evidence_level must be community")
        if term["verified_for_version"] != []:
            errors.append(f"{label} verified_for_version must be empty")
        if term["source"] != SOURCE_ID:
            errors.append(f"{label} source must be {SOURCE_ID}")
        ambiguities = term["ambiguities"]
        if not isinstance(ambiguities, list) or any(
            not isinstance(item, str) or not item.strip() for item in ambiguities
        ):
            errors.append(f"{label} ambiguities must be a list of non-empty strings")
            ambiguities = []
        ambiguity_count += len(ambiguities)

    for surface, owners in surface_to_terms.items():
        if len(owners) > 1:
            errors.append(f"surface {surface!r} is mapped by multiple terms: {owners}")

    mapped_surfaces = set(surface_to_terms)
    source_surfaces = extract_source_terms(notes_text)
    missing_surfaces = [surface for surface in source_surfaces if surface not in mapped_surfaces]
    if missing_surfaces:
        errors.append(f"unmapped source surfaces: {missing_surfaces}")

    framework = terms_doc.get("memory_framework")
    if not isinstance(framework, list) or not framework:
        errors.append("memory_framework must be a non-empty list")
    else:
        for index, entry in enumerate(framework):
            if not isinstance(entry, dict):
                errors.append(f"memory_framework[{index}] must be a mapping")
                continue
            name = entry.get("name")
            category = entry.get("category")
            items = entry.get("items")
            if name not in mapped_surfaces:
                errors.append(f"memory_framework[{index}] name {name!r} is not a mapped term")
            if category not in CATEGORIES:
                errors.append(f"memory_framework[{index}] has invalid category {category!r}")
            if not isinstance(items, list) or not items:
                errors.append(f"memory_framework[{index}] items must be a non-empty list")
                continue
            for item in items:
                if item not in mapped_surfaces:
                    errors.append(
                        f"memory_framework[{index}] item {item!r} is not a mapped term"
                    )

    if errors:
        raise TermValidationError(errors)

    matched = sum(1 for surface in source_surfaces if surface in mapped_surfaces)
    return TermValidationReport(
        term_count=len(terms),
        source_surface_count=len(source_surfaces),
        mapped_surface_count=len(mapped_surfaces),
        coverage=matched / len(source_surfaces) if source_surfaces else 0.0,
        missing_surfaces=tuple(missing_surfaces),
        extra_alias_count=len(mapped_surfaces - set(source_surfaces)),
        category_counts=category_counts,
        ambiguity_count=ambiguity_count,
        technique_count=len(technique_ids),
    )


def validate_terms(
    *,
    terms_path: str | Path = DEFAULT_TERMS_PATH,
    notes_path: str | Path = DEFAULT_NOTES_PATH,
    techniques_path: str | Path = DEFAULT_TECHNIQUES_PATH,
    source_register_path: str | Path = DEFAULT_SOURCE_REGISTER_PATH,
) -> TermValidationReport:
    """Load the four files and validate the community glossary."""
    try:
        terms_doc = yaml.safe_load(Path(terms_path).read_text(encoding="utf-8"))
        notes_text = Path(notes_path).read_text(encoding="utf-8")
        techniques_doc = yaml.safe_load(Path(techniques_path).read_text(encoding="utf-8"))
        source_register_text = Path(source_register_path).read_text(encoding="utf-8")
    except (OSError, yaml.YAMLError) as exc:
        raise TermValidationError([f"could not read knowledge inputs: {exc}"]) from exc
    return validate_documents(terms_doc, notes_text, techniques_doc, source_register_text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terms", default=str(DEFAULT_TERMS_PATH))
    parser.add_argument("--notes", default=str(DEFAULT_NOTES_PATH))
    parser.add_argument("--techniques", default=str(DEFAULT_TECHNIQUES_PATH))
    parser.add_argument("--source-register", default=str(DEFAULT_SOURCE_REGISTER_PATH))
    args = parser.parse_args(argv)
    try:
        report = validate_terms(
            terms_path=args.terms,
            notes_path=args.notes,
            techniques_path=args.techniques,
            source_register_path=args.source_register,
        )
    except TermValidationError as exc:
        print("FAILED:")
        for error in exc.errors:
            print(f"  - {error}")
        return 1
    print(
        "OK: "
        f"{report.term_count} terms, "
        f"{report.mapped_surface_count - report.extra_alias_count}/{report.source_surface_count} "
        f"source surfaces mapped ({report.coverage:.0%}), "
        f"{report.extra_alias_count} extra aliases, "
        f"{report.ambiguity_count} ambiguity notes, "
        f"{report.technique_count} technique cards"
    )
    print(f"categories: {report.category_counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
