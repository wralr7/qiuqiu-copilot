"""Deterministic local Chinese command-intent parser.

This module is pure Python: no LLM, no audio device, no network. It loads the
curated command table from ``knowledge/commands.zh.yaml`` and turns one text
utterance into an immutable ``IntentDecision``.

Resolution order (first match wins):

1. ``stop`` aliases anywhere in the normalized utterance (highest priority).
2. Pinyin stop matches (exact syllable windows and whole-utterance 1-edit
   near-homophones) preempt every non-stop match.
3. Exact alias matches; any collision between intents is ambiguous.
4. Longest substring match (aliases of at least two characters); a tie between
   different intents is ambiguous.
5. Optional pinyin fallback when ``pypinyin`` is available (or a custom key
   function is injected): tone-less syllable-string equality, plus a
   conservative whole-utterance 1-edit fuzzy match for multi-syllable aliases.

Low confidence, unknown text and ambiguity never execute: they return
``ignored`` or ``clarification``. Research-only commands are reported as not
verified unless a supplied ``TechniqueLibrary`` marks the mapped technique
executable for the exact game version and mode. Non-stop pinyin/fuzzy matches
never execute without explicit confirmation and cannot bypass the YAML
``confirmation_required`` or ``research_only`` gates; single-character pinyin
matches always require confirmation.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from qiuqiu.skills.spec import TechniqueLibrary
from qiuqiu.world.models import Role

__all__ = [
    "INTENT_TECHNIQUE_MAP",
    "CommandCatalog",
    "CommandIntentSpec",
    "CommandValidationError",
    "IntentDecision",
    "IntentParser",
    "IntentStatus",
    "PinyinKeyFn",
    "RoleSession",
    "RoleSwitchEvent",
    "normalize_command_text",
]

PinyinKeyFn = Callable[[str], str]


def _edit_distance(left: str, right: str) -> int:
    """Levenshtein distance between two short pinyin strings."""
    if left == right:
        return 0
    if len(left) < len(right):
        left, right = right, left
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for i, lc in enumerate(left, start=1):
        current = [i]
        for j, rc in enumerate(right, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (lc != rc),
                )
            )
        previous = current
    return previous[-1]


def _pinyin_rime(syllable: str) -> str:
    """Best-effort rime extraction for tone-less pinyin syllables.

    Handles orthographic ``y``/``w`` glides (``wo`` -> ``uo``) so that
    near-homophones like ``huo``/``wo`` share a rime, while unrelated endings
    such as ``le``/``lang`` stay distinct.
    """
    s = syllable.lower()
    if not s:
        return ""
    if s.startswith(("zh", "ch", "sh")):
        return s[2:]
    if s[0] == "w":
        return "u" + s[1:]
    if s[0] == "y":
        rest = s[1:]
        if not rest:
            return "i"
        if rest.startswith("u"):
            return "ü" + rest[1:]
        return "i" + rest
    if s[0] in "bpmfdtnlgkhjqxrzcs":
        return s[1:]
    return s


def _syllable_confusable(left: str, right: str) -> bool:
    if left == right:
        return True
    if _edit_distance(left, right) <= 1:
        return True
    left_rime = _pinyin_rime(left)
    right_rime = _pinyin_rime(right)
    return bool(left_rime) and left_rime == right_rime


def _fuzzy_pinyin_match(
    left: tuple[str, ...], right: tuple[str, ...]
) -> bool:
    """Same syllable count, exactly one confusable differing syllable."""
    if not left or len(left) != len(right):
        return False
    diffs = [(a, b) for a, b in zip(left, right) if a != b]
    if len(diffs) != 1:
        return False
    return _syllable_confusable(*diffs[0])


def _fragment_confusable(left: str, right: str) -> bool:
    """Stricter single-syllable confusion used only for stop fragments."""
    if left == right:
        return True
    return _pinyin_rime(left) == _pinyin_rime(right) and _edit_distance(left, right) <= 1


def _fold_exact_repetition(text: str) -> str | None:
    """Fold a whole utterance that is one short phrase repeated 2-4 times.

    Only exact tandem repetition of the entire normalized utterance is
    folded; substrings are never rewritten. The longest repeat count (shortest
    base) is preferred, e.g. ``全喂我全喂我`` -> ``全喂我`` and ``扯扯`` -> ``扯``.
    """
    n = len(text)
    if n < 2:
        return None
    for base_len in range(1, min(n // 2, 16) + 1):
        if n % base_len != 0:
            continue
        count = n // base_len
        if not 2 <= count <= 4:
            continue
        base = text[:base_len]
        if base * count == text:
            return base
    return None


_PINYIN_CONFIDENCE = 0.8
_PINYIN_FUZZY_CONFIDENCE = 0.75
_STOP_FRAGMENT_CONFIDENCE = 0.7


def normalize_command_text(text: str) -> str:
    """NFKC-normalize, lowercase and drop whitespace/punctuation/symbols."""
    if not isinstance(text, str):
        return ""
    normalized = unicodedata.normalize("NFKC", text).lower()
    return "".join(ch for ch in normalized if ch.isalnum())


def _default_knowledge_path(filename: str) -> Path:
    repo_candidate = Path(__file__).resolve().parents[3] / "knowledge" / filename
    if repo_candidate.is_file():
        return repo_candidate
    cwd_candidate = Path.cwd() / "knowledge" / filename
    if cwd_candidate.is_file():
        return cwd_candidate
    raise FileNotFoundError(f"knowledge file not found: {filename}")


def _load_pypinyin_key() -> PinyinKeyFn | None:
    try:
        from pypinyin import lazy_pinyin
    except ImportError:  # optional dependency: absence simply disables fallback
        return None

    def _key(text: str) -> str:
        return " ".join(lazy_pinyin(text))

    return _key


class CommandValidationError(ValueError):
    """Raised when the command knowledge file violates the parser contract."""


class CommandIntentSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    priority: int = Field(ge=0, le=100)
    aliases: list[str] = Field(min_length=1)
    target: str = Field(min_length=1)
    confirmation_required: bool
    execution_status: str = Field(pattern=r"^(project_rule|planned|research_only)$")
    description: str = Field(min_length=1)
    ambiguity: str | None = None

    @field_validator("aliases")
    @classmethod
    def _validate_aliases(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("aliases must contain non-empty strings")
            norm = normalize_command_text(value)
            if not norm:
                raise ValueError(f"alias has no searchable characters: {value!r}")
            normalized.append(norm)
        if len(set(normalized)) != len(normalized):
            raise ValueError("aliases must be unique after normalization")
        return values


class CommandCatalog:
    """Validated command table loaded from ``commands.zh.yaml``."""

    def __init__(
        self,
        intents: list[CommandIntentSpec] | tuple[CommandIntentSpec, ...],
        *,
        version: int | str | None = None,
        updated: str | None = None,
        ambiguity_policy: dict[str, str] | None = None,
    ) -> None:
        if not intents:
            raise CommandValidationError("command catalog must not be empty")
        by_id: dict[str, CommandIntentSpec] = {}
        for spec in intents:
            if spec.id in by_id:
                raise CommandValidationError(f"duplicate command intent id: {spec.id}")
            by_id[spec.id] = spec
        stop = by_id.get("stop")
        if stop is None:
            raise CommandValidationError("command catalog must define a stop intent")
        others = [spec for spec in intents if spec.id != "stop"]
        if any(spec.priority >= stop.priority for spec in others):
            raise CommandValidationError("stop must have strictly highest priority")
        self._by_id = by_id
        self.version = version
        self.updated = updated
        self.ambiguity_policy = dict(ambiguity_policy or {})

    def __len__(self) -> int:
        return len(self._by_id)

    def __iter__(self) -> Iterator[CommandIntentSpec]:
        return iter(self._by_id.values())

    def get(self, intent_id: str) -> CommandIntentSpec | None:
        return self._by_id.get(intent_id)

    @property
    def stop(self) -> CommandIntentSpec:
        return self._by_id["stop"]

    def all(self) -> tuple[CommandIntentSpec, ...]:
        return tuple(self._by_id.values())

    @classmethod
    def from_yaml(cls, path: str | Path | None = None) -> CommandCatalog:
        source = Path(path) if path is not None else _default_knowledge_path("commands.zh.yaml")
        try:
            raw = yaml.safe_load(source.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise CommandValidationError(f"invalid YAML in {source}: {exc}") from exc
        if not isinstance(raw, dict):
            raise CommandValidationError(f"command file must be a mapping: {source}")
        items = raw.get("intents")
        if not isinstance(items, list) or not items:
            raise CommandValidationError("command file must contain a non-empty intents list")
        specs: list[CommandIntentSpec] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise CommandValidationError(f"intent at index {index} must be a mapping")
            try:
                specs.append(CommandIntentSpec.model_validate(item))
            except ValidationError as exc:
                raise CommandValidationError(f"invalid intent at index {index}: {exc}") from exc
        raw_policy = raw.get("ambiguity_policy")
        if isinstance(raw_policy, dict):
            policy = {str(key): str(value) for key, value in raw_policy.items()}
        else:
            policy = {}
        updated = raw.get("updated")
        return cls(
            specs,
            version=raw.get("version"),
            updated=str(updated) if updated is not None else None,
            ambiguity_policy=policy,
        )


class IntentStatus(str, Enum):
    MATCHED = "matched"
    CLARIFICATION = "clarification"
    IGNORED = "ignored"


class IntentDecision(BaseModel):
    """Immutable parse result; only explainable local fields, no side effects."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    status: IntentStatus
    intent_id: str | None = None
    priority: int = Field(default=0, ge=0, le=100)
    raw_text: str
    normalized_text: str
    target: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    matched_alias: str | None = None
    match_kind: str | None = None
    requires_confirmation: bool = False
    confirmation_prompt: str | None = None
    executable: bool = False
    reason: str
    response_text: str | None = None
    execution_status: str | None = None
    technique_id: str | None = None
    technique_verified: bool | None = None
    role: Role | None = None
    candidate_intents: list[str] = Field(default_factory=list)

    @property
    def is_stop(self) -> bool:
        return self.intent_id == "stop" and self.status is IntentStatus.MATCHED


@dataclass(frozen=True)
class RoleSwitchEvent:
    from_role: Role
    to_role: Role
    intent_id: str | None
    raw_text: str


class RoleSession:
    """Tracks explicit behavior-role switches; never changes account identity."""

    def __init__(self, initial_role: Role = Role.SOLO_ASSIST) -> None:
        self._role = initial_role
        self._history: list[RoleSwitchEvent] = []

    @property
    def current(self) -> Role:
        return self._role

    @property
    def history(self) -> tuple[RoleSwitchEvent, ...]:
        return tuple(self._history)

    def apply(self, decision: IntentDecision) -> Role:
        if (
            decision.status is IntentStatus.MATCHED
            and decision.executable
            and decision.role is not None
        ):
            self._history.append(
                RoleSwitchEvent(
                    from_role=self._role,
                    to_role=decision.role,
                    intent_id=decision.intent_id,
                    raw_text=decision.raw_text,
                )
            )
            self._role = decision.role
        return self._role


# Direct intent -> technique card mapping. Intents without a verified card are
# deliberately left unmapped (fail closed).
INTENT_TECHNIQUE_MAP: dict[str, str] = {
    "split_attack": "split",
    "center_spit": "center_spit",
    "straight_four_center_merge": "straight_four_center_merge",
    "four_way_center_merge": "four_way_center_merge",
    "eight_part_center_merge": "eight_part_center_merge",
    "triangle_side_merge": "triangle_side_merge",
    "four_quarter_hook": "four_quarter_hook",
    "outer_wrap": "outer_wrap",
    "bow_arrow": "bow_arrow",
}

_AGGREGATE_TECHNIQUE_CHOICES: dict[str, tuple[str, ...]] = {
    "four_quarter_center_merge": (
        "straight_four_center_merge",
        "four_way_center_merge",
        "eight_part_center_merge",
        "triangle_side_merge",
    )
}

_ROLE_BY_INTENT: dict[str, Role] = {
    "switch_role_support": Role.SUPPORT,
    "switch_role_commander": Role.COMMANDER,
}

_ALIAS_CONFIRMATIONS: dict[tuple[str, str], str] = {
    ("switch_role_support", "你跟随"): "你是要我把行为角色切换为辅助，还是只跟着你？",
    ("switch_role_commander", "你带队"): "你是要我全权指挥，还是只负责带路？",
    ("retreat", "先走"): "是我先撤，还是全队一起撤？",
}

_INTENT_CONFIRMATIONS: dict[str, str] = {
    "follow": "跟随时保持多大间距？是否允许重叠？跟随不会自动合球。",
}


class IntentParser:
    """Loads the command table once and parses utterances deterministically."""

    def __init__(
        self,
        commands_path: str | Path | None = None,
        *,
        min_confidence: float = 0.75,
        enable_pinyin: bool = True,
        pinyin_key: PinyinKeyFn | None = None,
        enable_repeat_folding: bool = True,
        enable_stop_fragment_protection: bool = True,
    ) -> None:
        if (
            isinstance(min_confidence, bool)
            or not isinstance(min_confidence, (int, float))
            or not math.isfinite(float(min_confidence))
            or not 0.0 <= float(min_confidence) <= 1.0
        ):
            raise ValueError("min_confidence must be a finite number in [0, 1]")
        self._min_confidence = float(min_confidence)
        self._enable_repeat_folding = bool(enable_repeat_folding)
        self._enable_stop_fragment_protection = bool(
            enable_stop_fragment_protection
        )
        self._catalog = CommandCatalog.from_yaml(commands_path)

        self._aliases: list[tuple[CommandIntentSpec, str, str]] = []
        self._stop_aliases: list[tuple[CommandIntentSpec, str, str]] = []
        self._exact: dict[str, dict[str, tuple[CommandIntentSpec, str]]] = {}

        for spec in self._catalog:
            for raw_alias in spec.aliases:
                norm_alias = normalize_command_text(raw_alias)
                entry = (spec, raw_alias, norm_alias)
                self._aliases.append(entry)
                if spec.id == "stop":
                    self._stop_aliases.append(entry)
                self._exact.setdefault(norm_alias, {})[spec.id] = (spec, raw_alias)

        if not enable_pinyin:
            self._pinyin_key: PinyinKeyFn | None = None
        elif pinyin_key is not None:
            self._pinyin_key = pinyin_key
        else:
            self._pinyin_key = _load_pypinyin_key()

        self._pinyin_index: dict[
            str, list[tuple[CommandIntentSpec, str, str, str, tuple[str, ...]]]
        ] = {}
        self._pinyin_entries: list[
            tuple[CommandIntentSpec, str, str, str, tuple[str, ...]]
        ] = []
        if self._pinyin_key is not None:
            for spec, raw_alias, norm_alias in self._aliases:
                key = self._safe_pinyin_key(norm_alias)
                if key is None:
                    continue
                syllables = tuple(token for token in key.split() if token)
                entry = (spec, raw_alias, norm_alias, key, syllables)
                self._pinyin_entries.append(entry)
                self._pinyin_index.setdefault(key, []).append(entry)

    @property
    def catalog(self) -> CommandCatalog:
        return self._catalog

    @property
    def min_confidence(self) -> float:
        return self._min_confidence

    def _safe_pinyin_key(self, text: str) -> str | None:
        if self._pinyin_key is None:
            return None
        try:
            key = self._pinyin_key(text)
        except Exception:  # noqa: BLE001 - optional fallback must never break parsing
            return None
        if not isinstance(key, str) or not key.strip():
            return None
        return key.strip()

    def _match_stop(self, normalized: str) -> tuple[CommandIntentSpec, str, str] | None:
        matches = [
            entry for entry in self._stop_aliases if entry[2] in normalized
        ]
        if not matches:
            return None
        matches.sort(
            key=lambda entry: (
                0 if entry[2] == normalized else 1,
                -len(entry[2]),
                entry[2],
                entry[1],
            )
        )
        return matches[0]

    def _match_stop_pinyin(
        self, normalized: str
    ) -> tuple[CommandIntentSpec, str, str, str, float] | None:
        """Stop preempts on pinyin homophones / near-homophones anywhere.

        Exact syllable windows catch e.g. ``听一下`` -> ``停``; the whole
        utterance additionally allows one edit for near-homophones such as
        ``定`` -> ``停``. Stopping is fail-safe, so this path bypasses the
        confidence threshold like exact stop aliases do.
        """
        key = self._safe_pinyin_key(normalized)
        if key is None:
            return None
        syllables = tuple(token for token in key.split() if token)
        if not syllables:
            return None
        exact_hits: list[tuple[int, int, str, CommandIntentSpec, str]] = []
        fuzzy_hits: list[tuple[int, int, str, CommandIntentSpec, str]] = []
        for spec, raw_alias, norm_alias, _key, alias_syllables in self._pinyin_entries:
            if spec.id != "stop" or not alias_syllables:
                continue
            target = "".join(alias_syllables)
            width = len(alias_syllables)
            if width <= len(syllables):
                for start in range(len(syllables) - width + 1):
                    window = "".join(syllables[start : start + width])
                    if window == target:
                        exact_hits.append(
                            (0 if width == len(syllables) else 1, -width, raw_alias, spec, norm_alias)
                        )
            if width == len(syllables) and _fuzzy_pinyin_match(
                syllables, alias_syllables
            ):
                fuzzy_hits.append((1, -width, raw_alias, spec, norm_alias))
        if exact_hits:
            exact_hits.sort(key=lambda item: (item[0], item[1], item[2]))
            _, _, raw_alias, spec, norm_alias = exact_hits[0]
            return spec, raw_alias, norm_alias, "pinyin", _PINYIN_CONFIDENCE
        if fuzzy_hits:
            fuzzy_hits.sort(key=lambda item: (item[0], item[1], item[2]))
            _, _, raw_alias, spec, norm_alias = fuzzy_hits[0]
            return spec, raw_alias, norm_alias, "pinyin_fuzzy", _PINYIN_FUZZY_CONFIDENCE
        return None

    def _match_stop_fragment(
        self, normalized: str
    ) -> tuple[CommandIntentSpec, str] | None:
        """Single-character near-homophone of a stop alias's final syllable.

        This is stop-only protection for truncated ASR fragments (e.g.
        ``交`` from ``取消`` under noise): it can only return ``stop`` and is
        skipped when the character is an exact non-stop command alias.
        """
        if len(normalized) != 1:
            return None
        key = self._safe_pinyin_key(normalized)
        if key is None:
            return None
        syllables = [token for token in key.split() if token]
        if len(syllables) != 1:
            return None
        syllable = syllables[0]
        best: tuple[CommandIntentSpec, str] | None = None
        for spec, raw_alias, _norm_alias, _key, alias_syllables in self._pinyin_entries:
            if spec.id != "stop" or not alias_syllables:
                continue
            if not _fragment_confusable(syllable, alias_syllables[-1]):
                continue
            if best is None or raw_alias < best[1]:
                best = (spec, raw_alias)
        return best

    def _match_exact(self, normalized: str) -> list[tuple[CommandIntentSpec, str]]:
        return list(self._exact.get(normalized, {}).values())

    def _match_substring(self, normalized: str) -> list[tuple[CommandIntentSpec, str]]:
        best: dict[str, tuple[CommandIntentSpec, str, int]] = {}
        for spec, raw_alias, norm_alias in self._aliases:
            if spec.id == "stop" or len(norm_alias) < 2:
                continue
            if norm_alias not in normalized:
                continue
            length = len(norm_alias)
            current = best.get(spec.id)
            if (
                current is None
                or length > current[2]
                or (length == current[2] and raw_alias < current[1])
            ):
                best[spec.id] = (spec, raw_alias, length)
        if not best:
            return []
        longest = max(entry[2] for entry in best.values())
        return [(spec, alias) for spec, alias, length in best.values() if length == longest]

    def _collect_pinyin(
        self,
        entries: list[tuple[CommandIntentSpec, str, str, str, tuple[str, ...]]],
    ) -> list[tuple[CommandIntentSpec, str]]:
        best: dict[str, tuple[CommandIntentSpec, str]] = {}
        for spec, raw_alias, _norm_alias, _key, _syllables in entries:
            if spec.id == "stop":
                continue
            current = best.get(spec.id)
            if current is None or raw_alias < current[1]:
                best[spec.id] = (spec, raw_alias)
        return list(best.values())

    def _match_pinyin(
        self, normalized: str
    ) -> tuple[list[tuple[CommandIntentSpec, str]], str]:
        """Return non-stop pinyin matches and their match kind."""
        key = self._safe_pinyin_key(normalized)
        if key is None:
            return [], ""
        exact = self._collect_pinyin(self._pinyin_index.get(key, []))
        if exact:
            return exact, "pinyin"

        syllables = tuple(token for token in key.split() if token)
        if len(syllables) < 2:
            return [], ""
        fuzzy_entries = []
        for entry in self._pinyin_entries:
            spec, _raw_alias, _norm_alias, _key, alias_syllables = entry
            if spec.id == "stop" or len(alias_syllables) < 2:
                continue
            if _fuzzy_pinyin_match(syllables, alias_syllables):
                fuzzy_entries.append(entry)
        fuzzy = self._collect_pinyin(fuzzy_entries)
        if fuzzy:
            return fuzzy, "pinyin_fuzzy"
        return [], ""

    def _stop_decision(
        self,
        *,
        raw_text: str,
        normalized_text: str,
        matched_alias: str,
        match_kind: str,
        confidence: float,
    ) -> IntentDecision:
        spec = self._catalog.stop
        return IntentDecision(
            status=IntentStatus.MATCHED,
            intent_id="stop",
            priority=spec.priority,
            raw_text=raw_text,
            normalized_text=normalized_text,
            target=spec.target,
            confidence=confidence,
            matched_alias=matched_alias,
            match_kind=match_kind,
            requires_confirmation=False,
            executable=True,
            reason="stop_preempt",
            execution_status=spec.execution_status,
            candidate_intents=["stop"],
        )

    def _ignored(
        self,
        *,
        raw_text: str,
        normalized_text: str,
        reason: str,
        confidence: float = 0.0,
        candidate_intents: list[str] | None = None,
    ) -> IntentDecision:
        return IntentDecision(
            status=IntentStatus.IGNORED,
            intent_id=None,
            priority=0,
            raw_text=raw_text,
            normalized_text=normalized_text,
            confidence=confidence,
            reason=reason,
            candidate_intents=candidate_intents or [],
        )

    def _ambiguous_decision(
        self,
        *,
        raw_text: str,
        normalized_text: str,
        matches: list[tuple[CommandIntentSpec, str]],
        base_confidence: float,
        match_kind: str,
    ) -> IntentDecision:
        by_id: dict[str, tuple[CommandIntentSpec, str]] = {}
        for spec, alias in matches:
            by_id.setdefault(spec.id, (spec, alias))
        ordered = sorted(by_id.values(), key=lambda item: (-item[0].priority, item[0].id))
        ids = [spec.id for spec, _ in ordered]
        prompt = f"口令“{raw_text.strip() or raw_text}”可能对应多个意图：{'、'.join(ids)}，请确认。"
        return IntentDecision(
            status=IntentStatus.CLARIFICATION,
            intent_id=None,
            priority=ordered[0][0].priority,
            raw_text=raw_text,
            normalized_text=normalized_text,
            target=None,
            confidence=round(base_confidence * 0.5, 3),
            match_kind=match_kind,
            requires_confirmation=True,
            confirmation_prompt=prompt,
            executable=False,
            reason="ambiguous",
            response_text=prompt,
            candidate_intents=ids,
        )

    def _unique_decision(
        self,
        *,
        raw_text: str,
        normalized_text: str,
        spec: CommandIntentSpec,
        matched_alias: str,
        match_kind: str,
        base_confidence: float,
        techniques: TechniqueLibrary | None,
        game_version: str | None,
        mode: str | None,
    ) -> IntentDecision:
        aggregate_choices = _AGGREGATE_TECHNIQUE_CHOICES.get(spec.id)
        if aggregate_choices is not None:
            prompt = (
                f"口令“{raw_text.strip() or raw_text}”对应多种技巧，请先确认具体技术："
                f"{'、'.join(aggregate_choices)}。"
            )
            return IntentDecision(
                status=IntentStatus.CLARIFICATION,
                intent_id=spec.id,
                priority=spec.priority,
                raw_text=raw_text,
                normalized_text=normalized_text,
                target=spec.target,
                confidence=round(base_confidence * 0.5, 3),
                matched_alias=matched_alias,
                match_kind=match_kind,
                requires_confirmation=True,
                confirmation_prompt=prompt,
                executable=False,
                reason="technique_disambiguation_required",
                response_text=prompt,
                execution_status=spec.execution_status,
                candidate_intents=list(aggregate_choices),
            )

        technique_id = INTENT_TECHNIQUE_MAP.get(spec.id)
        technique_verified: bool | None = None
        technique_name: str | None = None
        if technique_id is not None:
            technique_verified = False
            if techniques is not None:
                technique_spec = techniques.get(technique_id)
                if technique_spec is not None:
                    technique_name = technique_spec.name
                    technique_verified = technique_spec.is_executable_for(game_version, mode)

        role = _ROLE_BY_INTENT.get(spec.id)
        policy_executable = False
        policy_reason = "ok"
        policy_message: str | None = None

        if spec.execution_status == "project_rule":
            policy_executable = True
        elif role is not None:
            policy_executable = True
            policy_reason = "role_switch"
        elif spec.execution_status == "research_only":
            if technique_id is None:
                policy_reason = "technique_not_mapped"
                policy_message = (
                    f"“{spec.aliases[0]}”对应的技巧尚未绑定已验证实现，当前只识别不执行。"
                )
            elif not technique_verified:
                policy_reason = "technique_not_verified"
                label = technique_name or technique_id
                version_label = (
                    game_version
                    if isinstance(game_version, str) and game_version.strip()
                    else "当前版本"
                )
                mode_label = (
                    mode if isinstance(mode, str) and mode.strip() else "当前模式"
                )
                policy_message = (
                    f"“{label}”尚未在 {version_label} / {mode_label} 验证，当前只识别不执行。"
                )
            else:
                policy_executable = True
                policy_reason = "ok"
        else:
            policy_reason = "planned_not_implemented"

        requires_confirmation = bool(spec.confirmation_required)
        confirmation_prompt: str | None = None
        alias_confirmation = _ALIAS_CONFIRMATIONS.get((spec.id, matched_alias))
        if alias_confirmation is not None:
            requires_confirmation = True
            confirmation_prompt = alias_confirmation
        intent_confirmation = _INTENT_CONFIRMATIONS.get(spec.id)
        if intent_confirmation is not None:
            requires_confirmation = True
            if confirmation_prompt is None:
                confirmation_prompt = intent_confirmation
        if requires_confirmation and confirmation_prompt is None:
            confirmation_prompt = (
                spec.ambiguity or f"请确认口令“{spec.aliases[0]}”的目标与方式。"
            )

        # Pinyin/fuzzy/repeat-folded matches are never allowed to execute
        # silently: they cannot bypass confirmation, research_only gates or
        # role-switch confirmation. Single-character pinyin matches and all
        # repeat-folded non-stop matches always require confirmation.
        is_repeat = match_kind.startswith("repeat_")
        if match_kind not in ("exact", "substring"):
            would_execute = policy_executable
            policy_executable = False
            if (
                would_execute
                or match_kind == "pinyin_fuzzy"
                or is_repeat
                or len(normalized_text) <= 1
            ):
                requires_confirmation = True
                if confirmation_prompt is None:
                    confirmation_prompt = (
                        f"语音归一化口令“{raw_text.strip() or raw_text}”匹配为"
                        f"“{spec.aliases[0]}”（{spec.id}），请确认是否按该意图处理。"
                    )

        if requires_confirmation:
            parts = [confirmation_prompt or f"请确认口令“{spec.aliases[0]}”的目标与方式。"]
            if policy_message is not None:
                parts.append(policy_message)
            response_text = " ".join(parts)
            return IntentDecision(
                status=IntentStatus.CLARIFICATION,
                intent_id=spec.id,
                priority=spec.priority,
                raw_text=raw_text,
                normalized_text=normalized_text,
                target=spec.target,
                confidence=base_confidence,
                matched_alias=matched_alias,
                match_kind=match_kind,
                requires_confirmation=True,
                confirmation_prompt=confirmation_prompt,
                executable=False,
                reason="confirmation_required",
                response_text=response_text,
                execution_status=spec.execution_status,
                technique_id=technique_id,
                technique_verified=technique_verified,
                role=role,
                candidate_intents=[spec.id],
            )

        return IntentDecision(
            status=IntentStatus.MATCHED,
            intent_id=spec.id,
            priority=spec.priority,
            raw_text=raw_text,
            normalized_text=normalized_text,
            target=spec.target,
            confidence=base_confidence,
            matched_alias=matched_alias,
            match_kind=match_kind,
            requires_confirmation=False,
            confirmation_prompt=None,
            executable=policy_executable,
            reason=policy_reason,
            response_text=None if policy_executable else policy_message,
            execution_status=spec.execution_status,
            technique_id=technique_id,
            technique_verified=technique_verified,
            role=role,
            candidate_intents=[spec.id],
        )

    def parse(
        self,
        text: str,
        *,
        techniques: TechniqueLibrary | None = None,
        game_version: str | None = None,
        mode: str | None = None,
    ) -> IntentDecision:
        """Parse one utterance without side effects."""
        raw_text = text if isinstance(text, str) else ""
        original_normalized = normalize_command_text(raw_text)
        if not original_normalized:
            return self._ignored(
                raw_text=raw_text, normalized_text=original_normalized, reason="empty"
            )
        folded_base = (
            _fold_exact_repetition(original_normalized)
            if self._enable_repeat_folding
            else None
        )
        repeat_folded = folded_base is not None
        matching = folded_base if repeat_folded else original_normalized

        def _kind(base: str) -> str:
            return f"repeat_{base}" if repeat_folded else base

        stop_match = self._match_stop(matching)
        if stop_match is not None:
            _, raw_alias, norm_alias = stop_match
            return self._stop_decision(
                raw_text=raw_text,
                normalized_text=original_normalized,
                matched_alias=raw_alias,
                match_kind=_kind("exact" if norm_alias == matching else "substring"),
                confidence=1.0,
            )

        stop_pinyin = self._match_stop_pinyin(matching)
        if stop_pinyin is not None:
            _spec, raw_alias, _norm_alias, stop_kind, stop_confidence = stop_pinyin
            return self._stop_decision(
                raw_text=raw_text,
                normalized_text=original_normalized,
                matched_alias=raw_alias,
                match_kind=_kind(stop_kind),
                confidence=stop_confidence,
            )

        if (
            self._enable_stop_fragment_protection
            and len(matching) == 1
            and not self._match_exact(matching)
        ):
            fragment = self._match_stop_fragment(matching)
            if fragment is not None:
                _spec, raw_alias = fragment
                return self._stop_decision(
                    raw_text=raw_text,
                    normalized_text=original_normalized,
                    matched_alias=raw_alias,
                    match_kind=_kind("stop_fragment"),
                    confidence=_STOP_FRAGMENT_CONFIDENCE,
                )

        matches = self._match_exact(matching)
        base_confidence = 1.0
        match_kind = "exact"
        if not matches:
            matches = self._match_substring(matching)
            base_confidence = 0.9
            match_kind = "substring"
        if matches:
            match_kind = _kind(match_kind)
            if len(matches) > 1:
                return self._ambiguous_decision(
                    raw_text=raw_text,
                    normalized_text=original_normalized,
                    matches=matches,
                    base_confidence=base_confidence,
                    match_kind=match_kind,
                )
            spec, raw_alias = matches[0]
            if base_confidence < self._min_confidence:
                return self._ignored(
                    raw_text=raw_text,
                    normalized_text=original_normalized,
                    reason="low_confidence",
                    confidence=base_confidence,
                    candidate_intents=[spec.id],
                )
            return self._unique_decision(
                raw_text=raw_text,
                normalized_text=original_normalized,
                spec=spec,
                matched_alias=raw_alias,
                match_kind=match_kind,
                base_confidence=base_confidence,
                techniques=techniques,
                game_version=game_version,
                mode=mode,
            )

        pinyin_matches, pinyin_kind = self._match_pinyin(matching)
        if not pinyin_matches:
            return self._ignored(
                raw_text=raw_text,
                normalized_text=original_normalized,
                reason="unknown",
            )

        pinyin_confidence = (
            _PINYIN_CONFIDENCE
            if pinyin_kind == "pinyin"
            else _PINYIN_FUZZY_CONFIDENCE
        )
        pinyin_match_kind = _kind(pinyin_kind)
        if pinyin_confidence < self._min_confidence:
            return self._ignored(
                raw_text=raw_text,
                normalized_text=original_normalized,
                reason="low_confidence",
                confidence=pinyin_confidence,
                candidate_intents=sorted({item[0].id for item in pinyin_matches}),
            )
        if len(pinyin_matches) > 1:
            return self._ambiguous_decision(
                raw_text=raw_text,
                normalized_text=original_normalized,
                matches=pinyin_matches,
                base_confidence=pinyin_confidence,
                match_kind=pinyin_match_kind,
            )
        spec, raw_alias = pinyin_matches[0]
        return self._unique_decision(
            raw_text=raw_text,
            normalized_text=original_normalized,
            spec=spec,
            matched_alias=raw_alias,
            match_kind=pinyin_match_kind,
            base_confidence=pinyin_confidence,
            techniques=techniques,
            game_version=game_version,
            mode=mode,
        )
