"""Validate the M3E community settings knowledge against the oral notes and E0.

Checks:

* ``knowledge/settings.community.yaml`` parses with unique ids;
* every setting name/option/alias extracted from
  ``docs/research/user-settings-notes-2026-12-30.md`` is mapped, and all seven
  "竞技玩家常用起点" bullets plus the "不要照搬主播数值" caution are represented;
* every entry is ``evidence_level: community`` with empty
  ``verified_for_version`` and source ``USER-ORAL-SETTINGS-2026-12-30``;
* ``client_observation`` uses legal statuses and E0 labels observed in
  ``knowledge/profiles/e0-candidates.yaml``;
* the source id is registered in ``docs/research/source-register.md``.

Run from the repo root:

    .venv\\Scripts\\python.exe tools\\knowledge\\validate_settings.py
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
DEFAULT_SETTINGS_PATH = REPO_ROOT / "knowledge" / "settings.community.yaml"
DEFAULT_NOTES_PATH = REPO_ROOT / "docs" / "research" / "user-settings-notes-2026-12-30.md"
DEFAULT_PROFILE_PATH = REPO_ROOT / "knowledge" / "profiles" / "e0-candidates.yaml"
DEFAULT_SOURCE_REGISTER_PATH = REPO_ROOT / "docs" / "research" / "source-register.md"

SOURCE_ID = "USER-ORAL-SETTINGS-2026-12-30"
CATEGORIES = ("control", "display", "audio", "social", "recommendation")
OBSERVATION_STATUSES = ("matches", "name_differs", "not_observed", "device_specific")
REQUIRED_FIELDS = (
    "id",
    "canonical_name",
    "aliases",
    "category",
    "claimed_effect",
    "claimed_benefits",
    "cautions",
    "competitive_suggestion",
    "evidence_level",
    "verified_for_version",
    "source",
    "client_observation",
    "ambiguities",
)
SECTION_HEADINGS = ("操作设置", "画面与性能", "声音设置", "游戏与社交", "竞技玩家常用起点")
TABLE_SECTIONS = frozenset({"操作设置", "画面与性能"})
BULLET_SECTIONS = frozenset({"声音设置", "游戏与社交"})
CAUTION_ANCHOR = "不要直接照搬主播数值"
_ROW_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_SOURCE_ROW_RE = re.compile(r"^\|\s*([A-Za-z0-9][A-Za-z0-9_-]+)\s*\|", re.MULTILINE)


class SettingsValidationError(ValueError):
    """Raised when the settings glossary violates its contract."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


@dataclass(frozen=True)
class SettingsValidationReport:
    setting_count: int
    source_surface_count: int
    mapped_surface_count: int
    coverage: float
    missing_surfaces: tuple[str, ...]
    category_counts: dict[str, int]
    observation_counts: dict[str, int]
    competitive_start_count: int
    ambiguity_count: int


def _add_token(tokens: list[str], raw: str | None) -> None:
    token = (raw or "").strip().strip("` ")
    if not token or token in {"—", "-", "---", "设置项", "作用原理", "开启/调大的好处", "注意", "作用", "建议"}:
        return
    tokens.append(token)


def _split_table_head(head: str, tokens: list[str]) -> None:
    if "：" in head:
        name, rest = head.split("：", 1)
        _add_token(tokens, name)
        for part in re.split(r"[/、]", rest):
            _add_token(tokens, part)
    else:
        for part in re.split(r"[/、]", head):
            _add_token(tokens, part)


def extract_setting_surfaces(notes_text: str) -> list[str]:
    """Extract every setting item/option/alias surface from the oral notes."""
    tokens: list[str] = []
    section: str | None = None
    for raw_line in notes_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line in SECTION_HEADINGS:
            section = line
            continue
        if line.startswith("设置项"):
            continue
        if section in TABLE_SECTIONS:
            head = line.split(" ", 1)[0]
            _split_table_head(head, tokens)
        elif section in BULLET_SECTIONS and line.startswith("- ") and "：" in line:
            left = line[2:].split("：", 1)[0]
            for part in re.split(r"[/、]", left):
                _add_token(tokens, part)
    return list(dict.fromkeys(tokens))


def extract_competitive_start(notes_text: str) -> list[tuple[str, str]]:
    """Extract the seven (source_label, suggested_value) competitive-start bullets."""
    items: list[tuple[str, str]] = []
    in_section = False
    for raw_line in notes_text.splitlines():
        line = raw_line.strip()
        if line == "竞技玩家常用起点":
            in_section = True
            continue
        if not line:
            continue
        if in_section and line.startswith("- ") and "：" in line:
            label, value = line[2:].split("：", 1)
            items.append((label.strip(), value.strip()))
        elif in_section and items and not line.startswith("- "):
            break
    return items


def extract_start_caution(notes_text: str) -> str:
    for raw_line in notes_text.splitlines():
        line = raw_line.strip()
        if CAUTION_ANCHOR in line:
            return line
    return ""


def _registered_source_ids(source_register_text: str) -> set[str]:
    ids = {match.group(1) for match in _SOURCE_ROW_RE.finditer(source_register_text)}
    ids.discard("ID")
    return ids


def _e0_observed_labels(profile_doc: Any) -> set[str]:
    labels: set[str] = set()
    if not isinstance(profile_doc, dict):
        return labels
    baseline = profile_doc.get("clean_emulator_baseline")
    if not isinstance(baseline, dict):
        return labels
    operation = baseline.get("official_operation_settings")
    if isinstance(operation, dict):
        for entry in operation.get("entries", []) or []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if isinstance(name, str) and name.strip():
                labels.add(name)
            extra = entry.get("extra_button")
            if isinstance(extra, str) and extra.strip():
                labels.add(extra)
    game = baseline.get("official_game_settings_defaults")
    if isinstance(game, dict):
        values = game.get("values")
        if isinstance(values, dict):
            labels.update(str(key) for key in values)
    # The clean E0 doc labels this game setting without the boolean suffix.
    labels.add("允许观战留言")
    return labels


def validate_settings_documents(
    settings_doc: Any,
    notes_text: str,
    profile_doc: Any,
    source_register_text: str,
) -> SettingsValidationReport:
    """Validate loaded YAML/notes contents and return a coverage report."""
    errors: list[str] = []
    if not isinstance(settings_doc, dict):
        raise SettingsValidationError(["settings.community.yaml must be a mapping"])
    if settings_doc.get("source_id") != SOURCE_ID:
        errors.append(f"top-level source_id must be {SOURCE_ID}")
    entries = settings_doc.get("settings")
    if not isinstance(entries, list) or not entries:
        raise SettingsValidationError(
            ["settings.community.yaml must contain a non-empty settings list"]
        )

    registered_sources = _registered_source_ids(source_register_text)
    if SOURCE_ID not in registered_sources:
        errors.append(f"source register does not contain {SOURCE_ID}")
    e0_labels = _e0_observed_labels(profile_doc)

    seen_ids: set[str] = set()
    surface_owners: dict[str, list[str]] = {}
    category_counts = {category: 0 for category in CATEGORIES}
    observation_counts = {status: 0 for status in OBSERVATION_STATUSES}
    ambiguity_count = 0
    by_id: dict[str, dict[str, Any]] = {}

    for index, entry in enumerate(entries):
        label = f"setting[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{label} must be a mapping")
            continue
        missing = [field for field in REQUIRED_FIELDS if field not in entry]
        if missing:
            errors.append(f"{label} missing required fields: {missing}")
            continue
        entry_id = entry["id"]
        if not isinstance(entry_id, str) or not _ROW_ID_RE.match(entry_id):
            errors.append(f"{label} has invalid id {entry_id!r}")
            continue
        label = entry_id
        if entry_id in seen_ids:
            errors.append(f"duplicate setting id: {entry_id}")
            continue
        seen_ids.add(entry_id)
        by_id[entry_id] = entry

        canonical = entry["canonical_name"]
        aliases = entry["aliases"]
        if not isinstance(canonical, str) or not canonical.strip():
            errors.append(f"{label} canonical_name must be a non-empty string")
            canonical = ""
        if not isinstance(aliases, list) or any(
            not isinstance(alias, str) or not alias.strip() for alias in aliases
        ):
            errors.append(f"{label} aliases must be a list of non-empty strings")
            aliases = []
        surfaces = [canonical, *aliases] if canonical else list(aliases)
        local_seen: set[str] = set()
        for surface in surfaces:
            surface = surface.strip()
            if not surface:
                continue
            if surface in local_seen:
                errors.append(f"{label} repeats surface {surface!r}")
                continue
            local_seen.add(surface)
            surface_owners.setdefault(surface, []).append(entry_id)

        category = entry["category"]
        if category not in CATEGORIES:
            errors.append(f"{label} invalid category {category!r}")
        else:
            category_counts[category] += 1

        if not isinstance(entry["claimed_effect"], str) or not entry["claimed_effect"].strip():
            errors.append(f"{label} claimed_effect must be a non-empty string")
        for list_field in ("claimed_benefits", "cautions"):
            value = entry[list_field]
            if not isinstance(value, list) or not value or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                errors.append(f"{label} {list_field} must be a non-empty list of strings")
        suggestion = entry["competitive_suggestion"]
        if suggestion is not None and (not isinstance(suggestion, str) or not suggestion.strip()):
            errors.append(f"{label} competitive_suggestion must be null or a non-empty string")
        if entry["evidence_level"] != "community":
            errors.append(f"{label} evidence_level must be community")
        if entry["verified_for_version"] != []:
            errors.append(f"{label} verified_for_version must be empty")
        if entry["source"] != SOURCE_ID:
            errors.append(f"{label} source must be {SOURCE_ID}")
        ambiguities = entry["ambiguities"]
        if not isinstance(ambiguities, list) or not ambiguities or any(
            not isinstance(item, str) or not item.strip() for item in ambiguities
        ):
            errors.append(f"{label} ambiguities must be a non-empty list of strings")
            ambiguities = []
        ambiguity_count += len(ambiguities)

        observation = entry["client_observation"]
        if not isinstance(observation, dict):
            errors.append(f"{label} client_observation must be a mapping")
            continue
        for key in ("status", "e0_label", "e0_default", "notes"):
            if key not in observation:
                errors.append(f"{label} client_observation missing {key}")
        status = observation.get("status")
        if status not in OBSERVATION_STATUSES:
            errors.append(f"{label} invalid client_observation.status {status!r}")
            continue
        observation_counts[status] += 1
        notes = observation.get("notes")
        if not isinstance(notes, str) or not notes.strip():
            errors.append(f"{label} client_observation.notes must be non-empty")
        e0_label = observation.get("e0_label")
        if status in {"matches", "name_differs"}:
            if not isinstance(e0_label, str) or e0_label not in e0_labels:
                errors.append(f"{label} e0_label {e0_label!r} is not an E0 observed label")
            if status == "matches" and e0_label not in {canonical, *aliases}:
                errors.append(f"{label} matches status requires e0_label in canonical/aliases")
        elif e0_label is not None:
            errors.append(f"{label} {status} must have e0_label=null")
        if status in {"not_observed", "device_specific"} and observation.get("e0_default") is not None:
            errors.append(f"{label} {status} must have e0_default=null")

    for surface, owners in surface_owners.items():
        if len(owners) > 1:
            errors.append(f"setting surface {surface!r} mapped by multiple settings: {owners}")

    mapped_surfaces = set(surface_owners)
    source_surfaces = extract_setting_surfaces(notes_text)
    missing_surfaces = [surface for surface in source_surfaces if surface not in mapped_surfaces]
    if missing_surfaces:
        errors.append(f"unmapped setting surfaces: {missing_surfaces}")

    start_items = settings_doc.get("competitive_start")
    expected_start = extract_competitive_start(notes_text)
    if not isinstance(start_items, list) or not start_items:
        errors.append("competitive_start must be a non-empty list")
    else:
        expected_pairs = [(label, value) for label, value in expected_start]
        observed_pairs: list[tuple[str, str]] = []
        for index, item in enumerate(start_items):
            if not isinstance(item, dict):
                errors.append(f"competitive_start[{index}] must be a mapping")
                continue
            source_label = item.get("source_label")
            suggested = item.get("suggested_value")
            setting_ids = item.get("setting_ids")
            if not isinstance(source_label, str) or not source_label.strip():
                errors.append(f"competitive_start[{index}] source_label must be non-empty")
                continue
            if not isinstance(suggested, str) or not suggested.strip():
                errors.append(f"competitive_start[{index}] suggested_value must be non-empty")
                continue
            observed_pairs.append((source_label, suggested))
            if not isinstance(setting_ids, list) or not setting_ids or any(
                not isinstance(setting_id, str) for setting_id in setting_ids
            ):
                errors.append(f"competitive_start[{index}] setting_ids must be a non-empty list")
                continue
            for setting_id in setting_ids:
                target = by_id.get(setting_id)
                if target is None:
                    errors.append(
                        f"competitive_start[{index}] references unknown setting id {setting_id!r}"
                    )
                elif target.get("competitive_suggestion") != suggested:
                    errors.append(
                        f"competitive_start[{index}] value {suggested!r} differs from "
                        f"{setting_id}.competitive_suggestion"
                    )
        if observed_pairs != expected_pairs:
            errors.append(
                "competitive_start bullets must match the oral notes exactly: "
                f"expected {expected_pairs}, got {observed_pairs}"
            )

    caution = settings_doc.get("competitive_start_caution")
    expected_caution = extract_start_caution(notes_text)
    if not isinstance(caution, str) or caution.strip() != expected_caution:
        errors.append("competitive_start_caution must preserve the oral notes caution verbatim")

    if errors:
        raise SettingsValidationError(errors)

    matched = sum(1 for surface in source_surfaces if surface in mapped_surfaces)
    return SettingsValidationReport(
        setting_count=len(entries),
        source_surface_count=len(source_surfaces),
        mapped_surface_count=len(mapped_surfaces),
        coverage=matched / len(source_surfaces) if source_surfaces else 0.0,
        missing_surfaces=tuple(missing_surfaces),
        category_counts=category_counts,
        observation_counts=observation_counts,
        competitive_start_count=len(start_items),
        ambiguity_count=ambiguity_count,
    )


def validate_settings(
    *,
    settings_path: str | Path = DEFAULT_SETTINGS_PATH,
    notes_path: str | Path = DEFAULT_NOTES_PATH,
    profile_path: str | Path = DEFAULT_PROFILE_PATH,
    source_register_path: str | Path = DEFAULT_SOURCE_REGISTER_PATH,
) -> SettingsValidationReport:
    """Load the four inputs and validate the settings knowledge file."""
    try:
        settings_doc = yaml.safe_load(Path(settings_path).read_text(encoding="utf-8"))
        notes_text = Path(notes_path).read_text(encoding="utf-8")
        profile_doc = yaml.safe_load(Path(profile_path).read_text(encoding="utf-8"))
        source_register_text = Path(source_register_path).read_text(encoding="utf-8")
    except (OSError, yaml.YAMLError) as exc:
        raise SettingsValidationError([f"could not read settings inputs: {exc}"]) from exc
    return validate_settings_documents(
        settings_doc, notes_text, profile_doc, source_register_text
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", default=str(DEFAULT_SETTINGS_PATH))
    parser.add_argument("--notes", default=str(DEFAULT_NOTES_PATH))
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE_PATH))
    parser.add_argument("--source-register", default=str(DEFAULT_SOURCE_REGISTER_PATH))
    args = parser.parse_args(argv)
    try:
        report = validate_settings(
            settings_path=args.settings,
            notes_path=args.notes,
            profile_path=args.profile,
            source_register_path=args.source_register,
        )
    except SettingsValidationError as exc:
        print("FAILED:")
        for error in exc.errors:
            print(f"  - {error}")
        return 1
    print(
        "OK: "
        f"{report.setting_count} settings, "
        f"{report.source_surface_count}/{report.source_surface_count} source surfaces mapped "
        f"({report.coverage:.0%}), "
        f"{report.competitive_start_count} competitive-start bullets, "
        f"{report.ambiguity_count} ambiguity notes"
    )
    print(f"categories: {report.category_counts}")
    print(f"client observations: {report.observation_counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
