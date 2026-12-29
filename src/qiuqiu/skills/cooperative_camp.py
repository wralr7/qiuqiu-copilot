"""Offline multi-pointer executor for the verified cooperative-camp tutorials.

SCOPE BOUNDARY: this module encodes only the two cooperative tutorials measured
in the QiuQiuCleanE0 training camp (LDPlayer 9.1.40, 1920x1080, runtime
``19.7.3(83001217)``):

* ``直线四分中合`` (``line_four_part``)
* ``四方四分中合`` (``four_way_four_part``)

They are training-camp teaching recipes, **not** match techniques. The module
does not update ``knowledge/techniques.yaml``, does not access a device or
emulator, and must only be used by future explicitly authorized training-camp
integration/replay tests. Profiles are validated fail-closed against the
recorded M3H coordinates, timings, statuses and verification lists.

The executor is deterministic and offline: the caller injects a coordinate
level ``TrainingInputBackend``, a millisecond clock, a wait function and an
explicit per-round ``verify_hook``. No real ``time.sleep`` is called. Pointer 1
drives the joystick / stop tap; pointer 2 presses the split button while
pointer 1 stays held, exercising two simultaneous touches. Cancellation,
timeouts, backend/wait/verify exceptions and failed verification all abort the
macro and release input through the shared ``StopLatch`` (``stop_all`` is
retried only when the previous release failed).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import yaml

from qiuqiu.skills.safety import AbortReason, StopLatch
from qiuqiu.skills.training_camp import (
    TrainingInputBackend,
    TutorialEvent,
    TutorialState,
)

__all__ = [
    "COOPERATIVE_TUTORIAL_IDS",
    "DEFAULT_TRAINING_PROFILE",
    "EXPECTED_RUNTIME_VERSION",
    "EXPECTED_SCREEN_HEIGHT",
    "EXPECTED_SCREEN_WIDTH",
    "FOUR_WAY_TUTORIAL_ID",
    "LINE_TUTORIAL_ID",
    "CooperativeCampMacro",
    "CooperativeRecipe",
    "CooperativeRecipeError",
    "CooperativeRoundResult",
    "CooperativeStep",
    "FourWayFourPartMacro",
    "FourWayFourPartRecipe",
    "LineFourPartMacro",
    "LineFourPartRecipe",
    "build_four_way_round_plan",
    "build_line_round_plan",
    "build_round_plan",
    "load_cooperative_recipes",
]

EXPECTED_RUNTIME_VERSION = "19.7.3(83001217)"
EXPECTED_SCREEN_WIDTH = 1920
EXPECTED_SCREEN_HEIGHT = 1080
LINE_TUTORIAL_ID = "line_four_part"
FOUR_WAY_TUTORIAL_ID = "four_way_four_part"
COOPERATIVE_TUTORIAL_IDS = (LINE_TUTORIAL_ID, FOUR_WAY_TUTORIAL_ID)
DEFAULT_TRAINING_PROFILE = (
    Path(__file__).resolve().parents[3]
    / "knowledge"
    / "profiles"
    / "ldplayer-clean-19.7.3.yaml"
)

REQUIRED_ROUNDS = 3
REQUIRED_SPLIT_CLICKS = 8
REQUIRED_SPLIT_GAP_MS = 170
REQUIRED_MOVE_LEAD_MS = 80
REQUIRED_SPLIT_DOWN_MS = 80
REQUIRED_STOP_DOWN_MS = 60
REQUIRED_JOYSTICK_START = (500, 800)
REQUIRED_JOYSTICK_RIGHT = (620, 800)
REQUIRED_SPLIT_POINT = (1827, 973)
REQUIRED_STOP_POINT = (320, 880)
REQUIRED_LINE_STARTS = 2
REQUIRED_LINE_HOLD_MS = 250
REQUIRED_LINE_HOLD_AFTER_SPLIT_MS = 120
REQUIRED_LINE_START_GAP_MS = 350
REQUIRED_LINE_POST_STOP_WAIT_MS = 350
REQUIRED_FOUR_ARC_POINTS = ((610, 840), (580, 880), (540, 905), (500, 920))
REQUIRED_FOUR_SETTLE_RANGE_MS = (350, 650)
DEFAULT_FOUR_SETTLE_MS = 650
REQUIRED_FOUR_HOLD_BEFORE_ROTATE_MS = 1200
REQUIRED_FOUR_ARC_STEP_MS = 50
REQUIRED_FOUR_PRE_SECOND_SPLIT_WAIT_MS = 250
REQUIRED_FOUR_POST_SECOND_SPLIT_WAIT_MS = 650
REQUIRED_FOUR_POST_STOP_WAIT_MS = 400
MAX_POINTER_ID = (1 << 63) - 1
_TERMINAL_STATES = frozenset({TutorialState.TUTORIAL_DONE, TutorialState.ABORTED})


class CooperativeRecipeError(ValueError):
    """Raised when an M3H cooperative recipe or profile fails a fail-closed gate."""


@dataclass(frozen=True)
class CooperativeStep:
    """One scheduled touch action inside a round (offset relative to round start)."""

    offset_ms: int
    action: str
    pointer_id: int
    x: int | None = None
    y: int | None = None
    label: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.offset_ms, bool) or not isinstance(self.offset_ms, int):
            raise CooperativeRecipeError("step offset_ms must be an integer")
        if self.offset_ms < 0:
            raise CooperativeRecipeError("step offset_ms must be non-negative")
        if self.action not in {"down", "move", "up"}:
            raise CooperativeRecipeError(f"invalid step action: {self.action!r}")
        if (
            isinstance(self.pointer_id, bool)
            or not isinstance(self.pointer_id, int)
            or not (0 <= self.pointer_id <= MAX_POINTER_ID)
        ):
            raise CooperativeRecipeError("step pointer_id must be a non-negative integer")
        if self.action in {"down", "move"}:
            if self.x is None or self.y is None:
                raise CooperativeRecipeError(
                    f"step {self.label!r} requires x/y coordinates"
                )
            if (
                isinstance(self.x, bool)
                or isinstance(self.y, bool)
                or not isinstance(self.x, int)
                or not isinstance(self.y, int)
                or not (0 <= self.x < EXPECTED_SCREEN_WIDTH)
                or not (0 <= self.y < EXPECTED_SCREEN_HEIGHT)
            ):
                raise CooperativeRecipeError(
                    f"step {self.label!r} point ({self.x}, {self.y}) outside "
                    f"{EXPECTED_SCREEN_WIDTH}x{EXPECTED_SCREEN_HEIGHT}"
                )
        elif self.x is not None or self.y is not None:
            raise CooperativeRecipeError("step up must not carry coordinates")


@dataclass(frozen=True)
class CooperativeRoundResult:
    """Verified-recipe round summary passed to the explicit verify hook."""

    tutorial_id: str
    card_name: str
    round_number: int
    total_rounds: int
    round_start_ms: int
    round_end_ms: int
    action_count: int
    setup_split_down_ms: tuple[int, ...]
    stop_tap_down_ms: int
    stop_tap_up_ms: int
    stream_first_down_ms: int
    stream_last_up_ms: int

    @property
    def round_duration_ms(self) -> int:
        return self.round_end_ms - self.round_start_ms

    @property
    def stream_duration_ms(self) -> int:
        return self.stream_last_up_ms - self.stream_first_down_ms


def _require(condition: bool, message: str, errors: list[str]) -> None:
    if not condition:
        errors.append(message)


def _require_point(
    value: Any,
    expected: tuple[int, int],
    name: str,
    errors: list[str],
) -> None:
    if (
        not isinstance(value, tuple)
        or len(value) != 2
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        errors.append(f"{name} must be a pair of integers")
        return
    _require(value == expected, f"{name} must be {expected}", errors)


def _require_positive_int(value: Any, name: str, errors: list[str]) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        errors.append(f"{name} must be a positive integer")


@dataclass(frozen=True)
class LineFourPartRecipe:
    """Validated immutable recipe for the 直线四分中合 training tutorial."""

    tutorial_id: str
    card_name: str
    runtime_version: str
    screen_width: int
    screen_height: int
    joystick_start: tuple[int, int]
    joystick_right: tuple[int, int]
    split_point: tuple[int, int]
    stop_point: tuple[int, int]
    starts: int
    move_lead_ms: int
    hold_ms: int
    split_down_ms: int
    hold_after_split_ms: int
    start_gap_ms: int
    stop_down_ms: int
    post_stop_wait_ms: int
    split_click_count: int
    split_gap_ms: int
    rounds: int

    def __post_init__(self) -> None:
        errors: list[str] = []
        _require(self.tutorial_id == LINE_TUTORIAL_ID, f"tutorial_id must be {LINE_TUTORIAL_ID}", errors)
        _require(self.card_name == "直线四分中合", "card_name must be 直线四分中合", errors)
        _require(
            self.runtime_version == EXPECTED_RUNTIME_VERSION,
            f"runtime_version must be {EXPECTED_RUNTIME_VERSION}",
            errors,
        )
        _require(
            self.screen_width == EXPECTED_SCREEN_WIDTH
            and self.screen_height == EXPECTED_SCREEN_HEIGHT,
            f"screen size must be {EXPECTED_SCREEN_WIDTH}x{EXPECTED_SCREEN_HEIGHT}",
            errors,
        )
        _require_point(
            self.joystick_start, REQUIRED_JOYSTICK_START, "joystick_start", errors
        )
        _require_point(
            self.joystick_right, REQUIRED_JOYSTICK_RIGHT, "joystick_right", errors
        )
        _require_point(self.split_point, REQUIRED_SPLIT_POINT, "split_point", errors)
        _require_point(self.stop_point, REQUIRED_STOP_POINT, "stop_point", errors)
        _require(self.starts == REQUIRED_LINE_STARTS, f"starts must be {REQUIRED_LINE_STARTS}", errors)
        _require(
            self.move_lead_ms == REQUIRED_MOVE_LEAD_MS,
            f"move_lead_ms must be {REQUIRED_MOVE_LEAD_MS}",
            errors,
        )
        _require(
            self.hold_ms == REQUIRED_LINE_HOLD_MS,
            f"hold_ms must be {REQUIRED_LINE_HOLD_MS}",
            errors,
        )
        _require(
            self.split_down_ms == REQUIRED_SPLIT_DOWN_MS,
            f"split_down_ms must be {REQUIRED_SPLIT_DOWN_MS}",
            errors,
        )
        _require(
            self.hold_after_split_ms == REQUIRED_LINE_HOLD_AFTER_SPLIT_MS,
            f"hold_after_split_ms must be {REQUIRED_LINE_HOLD_AFTER_SPLIT_MS}",
            errors,
        )
        _require(
            self.start_gap_ms == REQUIRED_LINE_START_GAP_MS,
            f"start_gap_ms must be {REQUIRED_LINE_START_GAP_MS}",
            errors,
        )
        _require(
            self.stop_down_ms == REQUIRED_STOP_DOWN_MS,
            f"stop_down_ms must be {REQUIRED_STOP_DOWN_MS}",
            errors,
        )
        _require(
            self.post_stop_wait_ms == REQUIRED_LINE_POST_STOP_WAIT_MS,
            f"post_stop_wait_ms must be {REQUIRED_LINE_POST_STOP_WAIT_MS}",
            errors,
        )
        _require(
            self.split_click_count == REQUIRED_SPLIT_CLICKS,
            f"split_click_count must be {REQUIRED_SPLIT_CLICKS}",
            errors,
        )
        _require(
            self.split_gap_ms == REQUIRED_SPLIT_GAP_MS,
            f"split_gap_ms must be {REQUIRED_SPLIT_GAP_MS}",
            errors,
        )
        _require(self.rounds == REQUIRED_ROUNDS, f"rounds must be {REQUIRED_ROUNDS}", errors)
        _require_positive_int(self.move_lead_ms, "move_lead_ms", errors)
        if errors:
            raise CooperativeRecipeError("; ".join(errors))

    @property
    def round_duration_ms(self) -> int:
        cycle = (
            self.move_lead_ms
            + self.hold_ms
            + self.split_down_ms
            + self.hold_after_split_ms
            + self.start_gap_ms
        )
        stop_tap_end = self.starts * cycle + self.stop_down_ms
        stream_end = (
            (self.split_click_count - 1) * (self.split_down_ms + self.split_gap_ms)
            + self.split_down_ms
        )
        return stop_tap_end + self.post_stop_wait_ms + stream_end

    @classmethod
    def from_profile(cls, path: str | Path | None = None) -> LineFourPartRecipe:
        """Load and strictly validate the M3H line four-part recipe."""
        line, _four = load_cooperative_recipes(path)
        return line


@dataclass(frozen=True)
class FourWayFourPartRecipe:
    """Validated immutable recipe for the 四方四分中合 training tutorial."""

    tutorial_id: str
    card_name: str
    runtime_version: str
    screen_width: int
    screen_height: int
    joystick_start: tuple[int, int]
    joystick_right: tuple[int, int]
    arc_points: tuple[tuple[int, int], ...]
    split_point: tuple[int, int]
    stop_point: tuple[int, int]
    move_lead_ms: int
    offset_settle_ms: int
    split_down_ms: int
    hold_before_rotate_ms: int
    arc_step_ms: int
    pre_second_split_wait_ms: int
    post_second_split_wait_ms: int
    stop_down_ms: int
    post_stop_wait_ms: int
    split_click_count: int
    split_gap_ms: int
    rounds: int

    def __post_init__(self) -> None:
        errors: list[str] = []
        _require(
            self.tutorial_id == FOUR_WAY_TUTORIAL_ID,
            f"tutorial_id must be {FOUR_WAY_TUTORIAL_ID}",
            errors,
        )
        _require(self.card_name == "四方四分中合", "card_name must be 四方四分中合", errors)
        _require(
            self.runtime_version == EXPECTED_RUNTIME_VERSION,
            f"runtime_version must be {EXPECTED_RUNTIME_VERSION}",
            errors,
        )
        _require(
            self.screen_width == EXPECTED_SCREEN_WIDTH
            and self.screen_height == EXPECTED_SCREEN_HEIGHT,
            f"screen size must be {EXPECTED_SCREEN_WIDTH}x{EXPECTED_SCREEN_HEIGHT}",
            errors,
        )
        _require_point(
            self.joystick_start, REQUIRED_JOYSTICK_START, "joystick_start", errors
        )
        _require_point(
            self.joystick_right, REQUIRED_JOYSTICK_RIGHT, "joystick_right", errors
        )
        _require_point(self.split_point, REQUIRED_SPLIT_POINT, "split_point", errors)
        _require_point(self.stop_point, REQUIRED_STOP_POINT, "stop_point", errors)
        if (
            not isinstance(self.arc_points, tuple)
            or any(
                not isinstance(point, tuple)
                or len(point) != 2
                or any(isinstance(item, bool) or not isinstance(item, int) for item in point)
                for point in self.arc_points
            )
        ):
            errors.append("arc_points must be a tuple of integer pairs")
        else:
            _require(
                self.arc_points == REQUIRED_FOUR_ARC_POINTS,
                f"arc_points must be {REQUIRED_FOUR_ARC_POINTS}",
                errors,
            )
        _require(
            self.move_lead_ms == REQUIRED_MOVE_LEAD_MS,
            f"move_lead_ms must be {REQUIRED_MOVE_LEAD_MS}",
            errors,
        )
        low, high = REQUIRED_FOUR_SETTLE_RANGE_MS
        if (
            isinstance(self.offset_settle_ms, bool)
            or not isinstance(self.offset_settle_ms, int)
            or not (low <= self.offset_settle_ms <= high)
        ):
            errors.append(
                f"offset_settle_ms must be within [{low}, {high}] (reset/transition takes 0.65s)"
            )
        _require(
            self.split_down_ms == REQUIRED_SPLIT_DOWN_MS,
            f"split_down_ms must be {REQUIRED_SPLIT_DOWN_MS}",
            errors,
        )
        _require(
            self.hold_before_rotate_ms == REQUIRED_FOUR_HOLD_BEFORE_ROTATE_MS,
            f"hold_before_rotate_ms must be {REQUIRED_FOUR_HOLD_BEFORE_ROTATE_MS}",
            errors,
        )
        _require(
            self.arc_step_ms == REQUIRED_FOUR_ARC_STEP_MS,
            f"arc_step_ms must be {REQUIRED_FOUR_ARC_STEP_MS}",
            errors,
        )
        _require(
            self.pre_second_split_wait_ms == REQUIRED_FOUR_PRE_SECOND_SPLIT_WAIT_MS,
            f"pre_second_split_wait_ms must be {REQUIRED_FOUR_PRE_SECOND_SPLIT_WAIT_MS}",
            errors,
        )
        _require(
            self.post_second_split_wait_ms == REQUIRED_FOUR_POST_SECOND_SPLIT_WAIT_MS,
            f"post_second_split_wait_ms must be {REQUIRED_FOUR_POST_SECOND_SPLIT_WAIT_MS}",
            errors,
        )
        _require(
            self.stop_down_ms == REQUIRED_STOP_DOWN_MS,
            f"stop_down_ms must be {REQUIRED_STOP_DOWN_MS}",
            errors,
        )
        _require(
            self.post_stop_wait_ms == REQUIRED_FOUR_POST_STOP_WAIT_MS,
            f"post_stop_wait_ms must be {REQUIRED_FOUR_POST_STOP_WAIT_MS}",
            errors,
        )
        _require(
            self.split_click_count == REQUIRED_SPLIT_CLICKS,
            f"split_click_count must be {REQUIRED_SPLIT_CLICKS}",
            errors,
        )
        _require(
            self.split_gap_ms == REQUIRED_SPLIT_GAP_MS,
            f"split_gap_ms must be {REQUIRED_SPLIT_GAP_MS}",
            errors,
        )
        _require(self.rounds == REQUIRED_ROUNDS, f"rounds must be {REQUIRED_ROUNDS}", errors)
        if errors:
            raise CooperativeRecipeError("; ".join(errors))

    @property
    def round_duration_ms(self) -> int:
        split1_down = self.move_lead_ms + self.offset_settle_ms
        split1_up = split1_down + self.split_down_ms
        arc_start = split1_up + self.hold_before_rotate_ms
        last_arc = arc_start + (len(self.arc_points) - 1) * self.arc_step_ms
        split2_down = last_arc + self.pre_second_split_wait_ms
        split2_up = split2_down + self.split_down_ms
        hold_release = split2_up + self.post_second_split_wait_ms
        stop_up = hold_release + self.stop_down_ms
        stream_end = (
            (self.split_click_count - 1) * (self.split_down_ms + self.split_gap_ms)
            + self.split_down_ms
        )
        return stop_up + self.post_stop_wait_ms + stream_end

    @classmethod
    def from_profile(cls, path: str | Path | None = None) -> FourWayFourPartRecipe:
        """Load and strictly validate the M3H four-way four-part recipe."""
        _line, four = load_cooperative_recipes(path)
        return four


CooperativeRecipe = LineFourPartRecipe | FourWayFourPartRecipe


def _int_pair(value: Any, name: str) -> tuple[int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise CooperativeRecipeError(f"{name} must be a pair of integers")
    items: list[int] = []
    for item in value:
        if isinstance(item, bool):
            raise CooperativeRecipeError(f"{name} must be a pair of integers")
        if isinstance(item, int):
            items.append(item)
        elif isinstance(item, str) and item.isdigit():
            items.append(int(item))
        else:
            raise CooperativeRecipeError(f"{name} must be a pair of integers")
    return items[0], items[1]


def _sec_to_ms(text: str, name: str, errors: list[str]) -> int | None:
    try:
        return round(float(text) * 1000)
    except (TypeError, ValueError):
        errors.append(f"{name} must be a decimal number of seconds")
        return None


def _entry_lines(entry: dict[str, Any], key: str, errors: list[str]) -> list[str]:
    value = entry.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        errors.append(f"{key} must be a list of strings")
        return []
    return list(value)


def _step_line(lines: list[str], prefix: str, tutorial_key: str, errors: list[str]) -> str:
    for line in lines:
        if line.startswith(prefix):
            return line
    errors.append(f"{tutorial_key} missing {prefix} recipe text")
    return ""


def _parse_common_entry_fields(
    entry: dict[str, Any],
    tutorial_key: str,
    card_name: str,
    runtime_token: str,
    errors: list[str],
) -> None:
    _require(entry.get("card_name") == card_name, f"{tutorial_key} card_name must be {card_name}", errors)
    _require(entry.get("status") == "completed", f"{tutorial_key} status must be completed", errors)
    _require(
        entry.get("evidence_level") == "tested",
        f"{tutorial_key} evidence_level must be tested",
        errors,
    )
    versions = entry.get("verified_for_version")
    _require(
        isinstance(versions, list) and runtime_token in versions,
        f"{tutorial_key}.verified_for_version must include the runtime version",
        errors,
    )
    target = entry.get("target_text_observed")
    _require(
        isinstance(target, str)
        and f"完成{card_name}3次" in target
        and all(token in target for token in ("0/3", "1/3", "2/3", "3/3")),
        f"{tutorial_key} target_text_observed must show 0/3→3/3 completion",
        errors,
    )
    _require(
        entry.get("completion_text_observed") == "训练完成",
        f"{tutorial_key} completion_text_observed must be 训练完成",
        errors,
    )
    _require(
        entry.get("completion_badge_observed") == card_name,
        f"{tutorial_key} completion_badge_observed must be {card_name}",
        errors,
    )
    steps = entry.get("tutorial_steps_observed")
    _require(
        isinstance(steps, list)
        and len(steps) == 3
        and all(isinstance(step, str) for step in steps),
        f"{tutorial_key} tutorial_steps_observed must contain three steps",
        errors,
    )


def _parse_line_entry(
    entry: dict[str, Any],
    tutorial_key: str,
    errors: list[str],
) -> dict[str, Any]:
    controls_text = "\n".join(_entry_lines(entry, "controls", errors))
    recipe_lines = _entry_lines(entry, "recipe_verified", errors)
    step1 = _step_line(recipe_lines, "步骤1", tutorial_key, errors)
    step2 = _step_line(recipe_lines, "步骤2", tutorial_key, errors)
    step3 = _step_line(recipe_lines, "步骤3", tutorial_key, errors)
    parsed: dict[str, Any] = {
        "joystick_start": REQUIRED_JOYSTICK_START,
        "joystick_right": REQUIRED_JOYSTICK_RIGHT,
        "split_point": REQUIRED_SPLIT_POINT,
        "stop_point": REQUIRED_STOP_POINT,
    }

    split_ctrl = re.search(
        r"分身按钮：\((\d+),(\d+)\)[^\n]*?DOWN\s*(\d+)ms→UP", controls_text
    )
    if split_ctrl is None:
        errors.append(f"{tutorial_key} controls missing split button coordinates/timing")
    else:
        parsed["split_point"] = _int_pair(split_ctrl.groups()[:2], "split_point")
        _require(
            parsed["split_point"] == REQUIRED_SPLIT_POINT
            and int(split_ctrl.group(3)) == REQUIRED_SPLIT_DOWN_MS,
            f"{tutorial_key} split button must be (1827,973) DOWN 80ms→UP",
            errors,
        )

    joystick_ctrl = re.search(
        r"摇杆：按下点\s*\((\d+),(\d+)\)[^\n]*?右拖到\s*\((\d+),(\d+)\)",
        controls_text,
    )
    if joystick_ctrl is None:
        errors.append(f"{tutorial_key} controls missing joystick start/right coordinates")
    else:
        parsed["joystick_start"] = _int_pair(joystick_ctrl.groups()[:2], "joystick_start")
        parsed["joystick_right"] = _int_pair(joystick_ctrl.groups()[2:4], "joystick_right")
        _require(
            parsed["joystick_start"] == REQUIRED_JOYSTICK_START
            and parsed["joystick_right"] == REQUIRED_JOYSTICK_RIGHT,
            f"{tutorial_key} joystick must be (500,800)→(620,800)",
            errors,
        )

    stop_ctrl = re.search(
        r"停球：轻点摇杆区\s*\((\d+),(\d+)\)[^\n]*?DOWN\s*(\d+)ms→UP",
        controls_text,
    )
    if stop_ctrl is None:
        errors.append(f"{tutorial_key} controls missing stop tap coordinates/timing")
    else:
        parsed["stop_point"] = _int_pair(stop_ctrl.groups()[:2], "stop_point")
        _require(
            parsed["stop_point"] == REQUIRED_STOP_POINT
            and int(stop_ctrl.group(3)) == REQUIRED_STOP_DOWN_MS,
            f"{tutorial_key} stop tap must be (320,880) DOWN 60ms→UP",
            errors,
        )

    _require("两次独立起手" in step1, f"{tutorial_key} step1 must require two independent starts", errors)
    start_match = re.search(
        r"重复(\d+)次：DOWN\((\d+),(\d+)\)→(\d+)ms→MOVE\((\d+),(\d+)\)→"
        r"保持(\d+)ms→指针2在\((\d+),(\d+)\)\s*DOWN(\d+)ms/UP→"
        r"指针1保持约(\d+)ms后抬起→等待(\d+)ms",
        step1,
    )
    if start_match is None:
        errors.append(
            f"{tutorial_key} step1 missing exact two-start offset/split/hold/gap timings"
        )
    else:
        (
            starts_raw,
            sx_raw,
            sy_raw,
            lead_raw,
            rx_raw,
            ry_raw,
            hold_raw,
            spx_raw,
            spy_raw,
            split_down_raw,
            after_raw,
            gap_raw,
        ) = start_match.groups()
        expected = {
            "starts": (int(starts_raw), REQUIRED_LINE_STARTS),
            "aim_start": ((int(sx_raw), int(sy_raw)), REQUIRED_JOYSTICK_START),
            "lead": (int(lead_raw), REQUIRED_MOVE_LEAD_MS),
            "aim_right": ((int(rx_raw), int(ry_raw)), REQUIRED_JOYSTICK_RIGHT),
            "hold": (int(hold_raw), REQUIRED_LINE_HOLD_MS),
            "split": ((int(spx_raw), int(spy_raw)), REQUIRED_SPLIT_POINT),
            "split_down": (int(split_down_raw), REQUIRED_SPLIT_DOWN_MS),
            "hold_after": (int(after_raw), REQUIRED_LINE_HOLD_AFTER_SPLIT_MS),
            "start_gap": (int(gap_raw), REQUIRED_LINE_START_GAP_MS),
        }
        for label, (actual, wanted) in expected.items():
            _require(
                actual == wanted,
                f"{tutorial_key} step1 {label} must be {wanted}, got {actual}",
                errors,
            )
        parsed["move_lead_ms"] = int(lead_raw)
        parsed["hold_ms"] = int(hold_raw)
        parsed["split_down_ms"] = int(split_down_raw)
        parsed["hold_after_split_ms"] = int(after_raw)
        parsed["start_gap_ms"] = int(gap_raw)

    stop_step = re.search(
        r"步骤2：轻点\s*\((\d+),(\d+)\)\s*(\d+)ms\s*不拖动停球，等待约(\d+\.\d+)s",
        step2,
    )
    if stop_step is None:
        errors.append(f"{tutorial_key} step2 missing stop tap / post-stop wait")
    else:
        stop_point = _int_pair(stop_step.groups()[:2], "stop_point")
        stop_down = int(stop_step.group(3))
        post_stop = _sec_to_ms(stop_step.group(4), "post_stop_wait", errors)
        _require(
            stop_point == REQUIRED_STOP_POINT and stop_down == REQUIRED_STOP_DOWN_MS,
            f"{tutorial_key} step2 stop tap must be (320,880) 60ms",
            errors,
        )
        _require(
            post_stop == REQUIRED_LINE_POST_STOP_WAIT_MS,
            f"{tutorial_key} step2 post-stop wait must be 350ms",
            errors,
        )
        parsed["stop_point"] = stop_point
        parsed["stop_down_ms"] = stop_down
        parsed["post_stop_wait_ms"] = post_stop
    _require(
        "连续分身或吐孢子完成直线四分中合" in step2,
        f"{tutorial_key} step2 must mention step3 直线四分中合 prompt",
        errors,
    )

    _require("不碰摇杆" in step3, f"{tutorial_key} step3 must not touch the joystick", errors)
    stream_match = re.search(
        r"在\s*\((\d+),(\d+)\)\s*连点分裂(\d+)次[（(]每次\s*DOWN(\d+)ms/UP[，、]间隔(\d+)ms",
        step3,
    )
    if stream_match is None:
        errors.append(f"{tutorial_key} step3 missing split stream coordinates/count/gap")
    else:
        point = _int_pair(stream_match.groups()[:2], "stream_split_point")
        count = int(stream_match.group(3))
        down_ms = int(stream_match.group(4))
        gap_ms = int(stream_match.group(5))
        _require(point == REQUIRED_SPLIT_POINT, f"{tutorial_key} step3 split point must be (1827,973)", errors)
        _require(
            count == REQUIRED_SPLIT_CLICKS,
            f"{tutorial_key} step3 split count must be {REQUIRED_SPLIT_CLICKS}",
            errors,
        )
        _require(
            down_ms == REQUIRED_SPLIT_DOWN_MS,
            f"{tutorial_key} step3 split down must be {REQUIRED_SPLIT_DOWN_MS}ms",
            errors,
        )
        _require(
            gap_ms == REQUIRED_SPLIT_GAP_MS,
            f"{tutorial_key} step3 split gap must be {REQUIRED_SPLIT_GAP_MS}ms",
            errors,
        )
        parsed["split_click_count"] = count
        parsed["split_gap_ms"] = gap_ms
        parsed["stream_split_point"] = point
    _require("操作成功" in step3, f"{tutorial_key} step3 missing success observation text", errors)
    return parsed


def _parse_four_entry(
    entry: dict[str, Any],
    tutorial_key: str,
    errors: list[str],
) -> dict[str, Any]:
    controls_text = "\n".join(_entry_lines(entry, "controls", errors))
    recipe_lines = _entry_lines(entry, "recipe_verified", errors)
    entry_text = "\n".join(recipe_lines)
    step1 = _step_line(recipe_lines, "步骤1", tutorial_key, errors)
    step2 = _step_line(recipe_lines, "步骤2", tutorial_key, errors)
    step3 = _step_line(recipe_lines, "步骤3", tutorial_key, errors)
    parsed: dict[str, Any] = {
        "joystick_start": REQUIRED_JOYSTICK_START,
        "joystick_right": REQUIRED_JOYSTICK_RIGHT,
        "arc_points": REQUIRED_FOUR_ARC_POINTS,
        "split_point": REQUIRED_SPLIT_POINT,
        "stop_point": REQUIRED_STOP_POINT,
    }

    split_ctrl = re.search(
        r"分身按钮：\((\d+),(\d+)\)[^\n]*?DOWN\s*(\d+)ms→UP", controls_text
    )
    if split_ctrl is None:
        errors.append(f"{tutorial_key} controls missing split button coordinates/timing")
    else:
        parsed["split_point"] = _int_pair(split_ctrl.groups()[:2], "split_point")
        _require(
            parsed["split_point"] == REQUIRED_SPLIT_POINT
            and int(split_ctrl.group(3)) == REQUIRED_SPLIT_DOWN_MS,
            f"{tutorial_key} split button must be (1827,973) DOWN 80ms→UP",
            errors,
        )

    joystick_ctrl = re.search(
        r"摇杆：按下点\s*\((\d+),(\d+)\)[^\n]*?右拖到\s*\((\d+),(\d+)\)[^\n]*?"
        r"滑到向下\s*\((\d+),(\d+)\)",
        controls_text,
    )
    if joystick_ctrl is None:
        errors.append(f"{tutorial_key} controls missing joystick start/right/down coordinates")
    else:
        parsed["joystick_start"] = _int_pair(joystick_ctrl.groups()[:2], "joystick_start")
        parsed["joystick_right"] = _int_pair(joystick_ctrl.groups()[2:4], "joystick_right")
        joystick_down = _int_pair(joystick_ctrl.groups()[4:6], "joystick_down")
        _require(
            parsed["joystick_start"] == REQUIRED_JOYSTICK_START
            and parsed["joystick_right"] == REQUIRED_JOYSTICK_RIGHT
            and joystick_down == REQUIRED_FOUR_ARC_POINTS[-1],
            f"{tutorial_key} joystick must be (500,800)→(620,800)→(500,920)",
            errors,
        )

    stop_ctrl = re.search(
        r"停球：\s*\((\d+),(\d+)\)[^\n]*?DOWN\s*(\d+)ms→UP", controls_text
    )
    if stop_ctrl is None:
        errors.append(f"{tutorial_key} controls missing stop tap coordinates/timing")
    else:
        parsed["stop_point"] = _int_pair(stop_ctrl.groups()[:2], "stop_point")
        _require(
            parsed["stop_point"] == REQUIRED_STOP_POINT
            and int(stop_ctrl.group(3)) == REQUIRED_STOP_DOWN_MS,
            f"{tutorial_key} stop tap must be (320,880) DOWN 60ms→UP",
            errors,
        )

    _require("第一段水平向右" in step1, f"{tutorial_key} step1 must record rightward first direction", errors)
    _require("顺时针旋转90°" in step1, f"{tutorial_key} step1 must record clockwise 90° rotation", errors)
    _require("分身角度错误" in step1, f"{tutorial_key} step1 must record angle-error guard", errors)
    initial = re.search(
        r"DOWN\((\d+),(\d+)\)→(\d+)ms→MOVE\((\d+),(\d+)\)", step1
    )
    if initial is None:
        errors.append(f"{tutorial_key} step1 missing initial joystick down/move timings")
    else:
        sx, sy, lead, rx, ry = (int(initial.group(i)) for i in range(1, 6))
        _require(
            (sx, sy) == REQUIRED_JOYSTICK_START
            and lead == REQUIRED_MOVE_LEAD_MS
            and (rx, ry) == REQUIRED_JOYSTICK_RIGHT,
            f"{tutorial_key} step1 initial gesture must be (500,800)→80ms→(620,800)",
            errors,
        )
        parsed["move_lead_ms"] = lead

    settle = re.search(r"稳定等待≥(\d+\.\d+)s（[^）]*?建议(\d+\.\d+)s）", step1)
    if settle is None:
        errors.append(f"{tutorial_key} step1 missing steady-wait range")
    else:
        low_ms = _sec_to_ms(settle.group(1), "settle_low", errors)
        suggest_ms = _sec_to_ms(settle.group(2), "settle_suggest", errors)
        _require(
            low_ms == REQUIRED_FOUR_SETTLE_RANGE_MS[0],
            f"{tutorial_key} step1 steady wait lower bound must be 350ms",
            errors,
        )
        _require(
            suggest_ms is not None and 350 <= suggest_ms <= 650,
            f"{tutorial_key} step1 suggested steady wait must be within 0.35–0.65s",
            errors,
        )
        _require("0.65s" in entry_text, f"{tutorial_key} missing recorded 0.65s reset-state settle", errors)
        parsed["offset_settle_ms"] = DEFAULT_FOUR_SETTLE_MS

    split1 = re.search(r"指针2分裂点击\s*DOWN(\d+)ms/UP", step1)
    if split1 is None:
        errors.append(f"{tutorial_key} step1 missing first split tap timing")
    else:
        _require(
            int(split1.group(1)) == REQUIRED_SPLIT_DOWN_MS,
            f"{tutorial_key} first split must be DOWN 80ms/UP",
            errors,
        )
    hold = re.search(r"保持指针1并等待约(\d+\.\d+)s", step1)
    if hold is None:
        errors.append(f"{tutorial_key} step1 missing 1.2s hold before rotation")
    else:
        hold_ms = _sec_to_ms(hold.group(1), "hold_before_rotate", errors)
        _require(
            hold_ms == REQUIRED_FOUR_HOLD_BEFORE_ROTATE_MS,
            f"{tutorial_key} step1 hold before rotate must be 1200ms",
            errors,
        )
        parsed["hold_before_rotate_ms"] = hold_ms

    arc = re.search(r"沿弧线\s*(.*?)（每步(\d+)ms）", step1)
    if arc is None:
        errors.append(f"{tutorial_key} step1 missing arc moves")
    else:
        arc_points = tuple(
            (int(x), int(y)) for x, y in re.findall(r"\((\d+),(\d+)\)", arc.group(1))
        )
        arc_step = int(arc.group(2))
        _require(
            arc_points == REQUIRED_FOUR_ARC_POINTS,
            f"{tutorial_key} step1 arc points must be {REQUIRED_FOUR_ARC_POINTS}",
            errors,
        )
        _require(
            arc_step == REQUIRED_FOUR_ARC_STEP_MS,
            f"{tutorial_key} step1 arc step must be 50ms",
            errors,
        )
        parsed["arc_points"] = arc_points
        parsed["arc_step_ms"] = arc_step

    pre_split2 = re.search(
        r"→等待(\d+\.\d+)s→指针2第二次分裂\s*DOWN(\d+)ms/UP", step1
    )
    if pre_split2 is None:
        errors.append(f"{tutorial_key} step1 missing wait/second split timing")
    else:
        pre_wait = _sec_to_ms(pre_split2.group(1), "pre_second_split_wait", errors)
        _require(
            pre_wait == REQUIRED_FOUR_PRE_SECOND_SPLIT_WAIT_MS,
            f"{tutorial_key} step1 wait before second split must be 250ms",
            errors,
        )
        _require(
            int(pre_split2.group(2)) == REQUIRED_SPLIT_DOWN_MS,
            f"{tutorial_key} second split must be DOWN 80ms/UP",
            errors,
        )
        parsed["pre_second_split_wait_ms"] = pre_wait
        parsed["split_down_ms"] = REQUIRED_SPLIT_DOWN_MS

    post_split2 = re.search(
        r"指针2第二次分裂\s*DOWN\d+ms/UP→等待约(\d+\.\d+)s", step1
    )
    if post_split2 is None:
        errors.append(f"{tutorial_key} step1 missing post-second-split wait")
    else:
        post_wait = _sec_to_ms(post_split2.group(1), "post_second_split_wait", errors)
        _require(
            post_wait == REQUIRED_FOUR_POST_SECOND_SPLIT_WAIT_MS,
            f"{tutorial_key} step1 post-second-split wait must be 650ms",
            errors,
        )
        parsed["post_second_split_wait_ms"] = post_wait

    _require("点击摇杆停球" in step1, f"{tutorial_key} step1 must end at stop-tap step", errors)

    stop_step = re.search(
        r"步骤2：轻点\s*\((\d+),(\d+)\)\s*(\d+)ms\s*不拖动停球，等待约(\d+\.\d+)s",
        step2,
    )
    if stop_step is None:
        errors.append(f"{tutorial_key} step2 missing stop tap / post-stop wait")
    else:
        stop_point = _int_pair(stop_step.groups()[:2], "stop_point")
        stop_down = int(stop_step.group(3))
        post_stop = _sec_to_ms(stop_step.group(4), "post_stop_wait", errors)
        _require(
            stop_point == REQUIRED_STOP_POINT and stop_down == REQUIRED_STOP_DOWN_MS,
            f"{tutorial_key} step2 stop tap must be (320,880) 60ms",
            errors,
        )
        _require(
            post_stop == REQUIRED_FOUR_POST_STOP_WAIT_MS,
            f"{tutorial_key} step2 post-stop wait must be 400ms",
            errors,
        )
        parsed["stop_point"] = stop_point
        parsed["stop_down_ms"] = stop_down
        parsed["post_stop_wait_ms"] = post_stop
    _require(
        "连续分身或吐孢子完成四方四分中合" in step2,
        f"{tutorial_key} step2 must mention step3 四方四分中合 prompt",
        errors,
    )

    _require("不碰摇杆" in step3, f"{tutorial_key} step3 must not touch the joystick", errors)
    stream_match = re.search(
        r"在\s*\((\d+),(\d+)\)\s*连点分裂(\d+)次[（(]DOWN(\d+)ms/UP[，、]间隔(\d+)ms",
        step3,
    )
    if stream_match is None:
        errors.append(f"{tutorial_key} step3 missing split stream coordinates/count/gap")
    else:
        point = _int_pair(stream_match.groups()[:2], "stream_split_point")
        count = int(stream_match.group(3))
        down_ms = int(stream_match.group(4))
        gap_ms = int(stream_match.group(5))
        _require(point == REQUIRED_SPLIT_POINT, f"{tutorial_key} step3 split point must be (1827,973)", errors)
        _require(
            count == REQUIRED_SPLIT_CLICKS,
            f"{tutorial_key} step3 split count must be {REQUIRED_SPLIT_CLICKS}",
            errors,
        )
        _require(
            down_ms == REQUIRED_SPLIT_DOWN_MS,
            f"{tutorial_key} step3 split down must be {REQUIRED_SPLIT_DOWN_MS}ms",
            errors,
        )
        _require(
            gap_ms == REQUIRED_SPLIT_GAP_MS,
            f"{tutorial_key} step3 split gap must be {REQUIRED_SPLIT_GAP_MS}ms",
            errors,
        )
        parsed["split_click_count"] = count
        parsed["split_gap_ms"] = gap_ms
        parsed["stream_split_point"] = point
    _require("操作成功" in step3, f"{tutorial_key} step3 missing success observation text", errors)
    return parsed


def _verified_for(entry: Any, runtime_token: str) -> bool:
    if not isinstance(entry, dict):
        return False
    versions = entry.get("verified_for_version")
    return isinstance(versions, list) and runtime_token in versions


def load_cooperative_recipes(
    path: str | Path | None = None,
) -> tuple[LineFourPartRecipe, FourWayFourPartRecipe]:
    """Load and strictly validate both M3H cooperative tutorial recipes."""
    source = Path(path) if path is not None else DEFAULT_TRAINING_PROFILE
    if not source.is_file():
        raise CooperativeRecipeError(f"training profile not found: {source}")
    try:
        doc = yaml.safe_load(source.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CooperativeRecipeError(f"could not read training profile {source}: {exc}") from exc
    if not isinstance(doc, dict):
        raise CooperativeRecipeError("training profile must be a mapping")

    errors: list[str] = []
    runtime_version = doc.get("runtime_version")
    _require(
        runtime_version == EXPECTED_RUNTIME_VERSION,
        f"runtime_version must equal {EXPECTED_RUNTIME_VERSION}",
        errors,
    )
    runtime_token = (
        runtime_version if isinstance(runtime_version, str) else EXPECTED_RUNTIME_VERSION
    )
    scope = doc.get("scope")
    _require(
        isinstance(scope, str)
        and "技战室" in scope
        and "非匹配" in scope
        and "非真实对局" in scope,
        "scope must be the 技战室 tutorial and explicitly exclude match/real-game use",
        errors,
    )

    environment = doc.get("environment")
    if not isinstance(environment, dict):
        errors.append("environment must be a mapping")
        environment = {}
    _require(environment.get("orientation") == "landscape", "orientation must be landscape", errors)
    _require(
        environment.get("screen_width") == EXPECTED_SCREEN_WIDTH
        and environment.get("screen_height") == EXPECTED_SCREEN_HEIGHT,
        f"screen size must be {EXPECTED_SCREEN_WIDTH}x{EXPECTED_SCREEN_HEIGHT}",
        errors,
    )
    _require(
        _verified_for(environment, runtime_token),
        "environment.verified_for_version must include the runtime version",
        errors,
    )

    mapping = doc.get("video_to_input_mapping")
    if not isinstance(mapping, dict):
        errors.append("video_to_input_mapping must be a mapping")
        mapping = {}
    _require(
        mapping.get("video_width") == EXPECTED_SCREEN_WIDTH
        and mapping.get("video_height") == EXPECTED_SCREEN_HEIGHT,
        "video dimensions must match the 1920x1080 screen",
        errors,
    )
    _require(
        mapping.get("quarter_turns_clockwise_to_screen") == 0,
        "video_to_input_mapping quarter turns must be 0",
        errors,
    )
    _require(
        mapping.get("frame_center_to_screen") == [960, 540]
        and mapping.get("screen_center_to_frame") == [960, 540],
        "video/input center mapping must be 1:1 at (960, 540)",
        errors,
    )
    _require(
        _verified_for(mapping, runtime_token),
        "video_to_input_mapping.verified_for_version must include the runtime version",
        errors,
    )

    tutorials = doc.get("training_tutorials_m3h")
    if not isinstance(tutorials, dict):
        errors.append("training_tutorials_m3h must be a mapping")
        tutorials = {}
    m3h_scope = tutorials.get("scope")
    _require(
        isinstance(m3h_scope, str)
        and "技战室" in m3h_scope
        and "未匹配" in m3h_scope
        and "未进真实对局" in m3h_scope
        and runtime_token in m3h_scope,
        "training_tutorials_m3h.scope must be the 技战室 training state, exclude "
        "match/real game and name the runtime version",
        errors,
    )

    entries: dict[str, dict[str, Any]] = {}
    for key, card_name in (
        (LINE_TUTORIAL_ID, "直线四分中合"),
        (FOUR_WAY_TUTORIAL_ID, "四方四分中合"),
    ):
        entry = tutorials.get(key)
        if not isinstance(entry, dict):
            errors.append(f"training_tutorials_m3h.{key} missing")
            entry = {}
        entries[key] = entry
        _parse_common_entry_fields(entry, key, card_name, runtime_token, errors)

    line_parsed = _parse_line_entry(entries[LINE_TUTORIAL_ID], LINE_TUTORIAL_ID, errors)
    four_parsed = _parse_four_entry(entries[FOUR_WAY_TUTORIAL_ID], FOUR_WAY_TUTORIAL_ID, errors)

    if errors:
        raise CooperativeRecipeError("; ".join(errors))

    try:
        line = LineFourPartRecipe(
            tutorial_id=LINE_TUTORIAL_ID,
            card_name="直线四分中合",
            runtime_version=runtime_token,
            screen_width=EXPECTED_SCREEN_WIDTH,
            screen_height=EXPECTED_SCREEN_HEIGHT,
            joystick_start=line_parsed["joystick_start"],
            joystick_right=line_parsed["joystick_right"],
            split_point=line_parsed["split_point"],
            stop_point=line_parsed["stop_point"],
            starts=REQUIRED_LINE_STARTS,
            move_lead_ms=line_parsed["move_lead_ms"],
            hold_ms=line_parsed["hold_ms"],
            split_down_ms=line_parsed["split_down_ms"],
            hold_after_split_ms=line_parsed["hold_after_split_ms"],
            start_gap_ms=line_parsed["start_gap_ms"],
            stop_down_ms=line_parsed["stop_down_ms"],
            post_stop_wait_ms=line_parsed["post_stop_wait_ms"],
            split_click_count=line_parsed["split_click_count"],
            split_gap_ms=line_parsed["split_gap_ms"],
            rounds=REQUIRED_ROUNDS,
        )
        four = FourWayFourPartRecipe(
            tutorial_id=FOUR_WAY_TUTORIAL_ID,
            card_name="四方四分中合",
            runtime_version=runtime_token,
            screen_width=EXPECTED_SCREEN_WIDTH,
            screen_height=EXPECTED_SCREEN_HEIGHT,
            joystick_start=four_parsed["joystick_start"],
            joystick_right=four_parsed["joystick_right"],
            arc_points=four_parsed["arc_points"],
            split_point=four_parsed["split_point"],
            stop_point=four_parsed["stop_point"],
            move_lead_ms=four_parsed["move_lead_ms"],
            offset_settle_ms=four_parsed["offset_settle_ms"],
            split_down_ms=four_parsed["split_down_ms"],
            hold_before_rotate_ms=four_parsed["hold_before_rotate_ms"],
            arc_step_ms=four_parsed["arc_step_ms"],
            pre_second_split_wait_ms=four_parsed["pre_second_split_wait_ms"],
            post_second_split_wait_ms=four_parsed["post_second_split_wait_ms"],
            stop_down_ms=four_parsed["stop_down_ms"],
            post_stop_wait_ms=four_parsed["post_stop_wait_ms"],
            split_click_count=four_parsed["split_click_count"],
            split_gap_ms=four_parsed["split_gap_ms"],
            rounds=REQUIRED_ROUNDS,
        )
    except (CooperativeRecipeError, TypeError, ValueError) as exc:
        if isinstance(exc, CooperativeRecipeError):
            raise
        raise CooperativeRecipeError(str(exc)) from exc
    return line, four


def _validate_pointer_ids(joystick_pointer_id: Any, split_pointer_id: Any) -> None:
    for name, value in (
        ("joystick_pointer_id", joystick_pointer_id),
        ("split_pointer_id", split_pointer_id),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not (0 <= value <= MAX_POINTER_ID)
        ):
            raise CooperativeRecipeError(f"{name} must be a non-negative integer")
    if joystick_pointer_id == split_pointer_id:
        raise CooperativeRecipeError("joystick and split pointer ids must differ")


def build_line_round_plan(
    recipe: LineFourPartRecipe,
    *,
    joystick_pointer_id: int = 1,
    split_pointer_id: int = 2,
) -> tuple[CooperativeStep, ...]:
    """Build the deterministic per-round touch schedule for 直线四分中合."""
    if not isinstance(recipe, LineFourPartRecipe):
        raise TypeError("recipe must be a LineFourPartRecipe")
    _validate_pointer_ids(joystick_pointer_id, split_pointer_id)

    steps: list[CooperativeStep] = []
    cycle_start = 0
    for start_index in range(1, recipe.starts + 1):
        prefix = f"setup_start{start_index}"
        steps.append(
            CooperativeStep(
                cycle_start,
                "down",
                joystick_pointer_id,
                *recipe.joystick_start,
                f"{prefix}_aim_down",
            )
        )
        steps.append(
            CooperativeStep(
                cycle_start + recipe.move_lead_ms,
                "move",
                joystick_pointer_id,
                *recipe.joystick_right,
                f"{prefix}_aim_move",
            )
        )
        split_down = cycle_start + recipe.move_lead_ms + recipe.hold_ms
        steps.append(
            CooperativeStep(
                split_down,
                "down",
                split_pointer_id,
                *recipe.split_point,
                f"{prefix}_split_down",
            )
        )
        split_up = split_down + recipe.split_down_ms
        steps.append(
            CooperativeStep(
                split_up, "up", split_pointer_id, label=f"{prefix}_split_up"
            )
        )
        aim_up = split_up + recipe.hold_after_split_ms
        steps.append(
            CooperativeStep(aim_up, "up", joystick_pointer_id, label=f"{prefix}_aim_up")
        )
        cycle_start = aim_up + recipe.start_gap_ms

    stop_down = cycle_start
    steps.append(
        CooperativeStep(
            stop_down, "down", joystick_pointer_id, *recipe.stop_point, "stop_down"
        )
    )
    stop_up = stop_down + recipe.stop_down_ms
    steps.append(
        CooperativeStep(stop_up, "up", joystick_pointer_id, label="stop_up")
    )
    stream_start = stop_up + recipe.post_stop_wait_ms
    for click_index in range(1, recipe.split_click_count + 1):
        down = stream_start + (click_index - 1) * (recipe.split_down_ms + recipe.split_gap_ms)
        up = down + recipe.split_down_ms
        steps.append(
            CooperativeStep(
                down,
                "down",
                split_pointer_id,
                *recipe.split_point,
                f"stream_{click_index}_split_down",
            )
        )
        steps.append(
            CooperativeStep(
                up, "up", split_pointer_id, label=f"stream_{click_index}_split_up"
            )
        )
    return tuple(steps)


def build_four_way_round_plan(
    recipe: FourWayFourPartRecipe,
    *,
    joystick_pointer_id: int = 1,
    split_pointer_id: int = 2,
) -> tuple[CooperativeStep, ...]:
    """Build the deterministic per-round touch schedule for 四方四分中合."""
    if not isinstance(recipe, FourWayFourPartRecipe):
        raise TypeError("recipe must be a FourWayFourPartRecipe")
    _validate_pointer_ids(joystick_pointer_id, split_pointer_id)

    steps: list[CooperativeStep] = [
        CooperativeStep(
            0, "down", joystick_pointer_id, *recipe.joystick_start, "offset_down"
        ),
        CooperativeStep(
            recipe.move_lead_ms,
            "move",
            joystick_pointer_id,
            *recipe.joystick_right,
            "offset_move",
        ),
    ]
    split1_down = recipe.move_lead_ms + recipe.offset_settle_ms
    steps.append(
        CooperativeStep(
            split1_down,
            "down",
            split_pointer_id,
            *recipe.split_point,
            "setup_split1_down",
        )
    )
    split1_up = split1_down + recipe.split_down_ms
    steps.append(
        CooperativeStep(split1_up, "up", split_pointer_id, label="setup_split1_up")
    )
    arc_start = split1_up + recipe.hold_before_rotate_ms
    for index, point in enumerate(recipe.arc_points, start=1):
        steps.append(
            CooperativeStep(
                arc_start + (index - 1) * recipe.arc_step_ms,
                "move",
                joystick_pointer_id,
                point[0],
                point[1],
                f"arc_move_{index}",
            )
        )
    last_arc = arc_start + (len(recipe.arc_points) - 1) * recipe.arc_step_ms
    split2_down = last_arc + recipe.pre_second_split_wait_ms
    steps.append(
        CooperativeStep(
            split2_down,
            "down",
            split_pointer_id,
            *recipe.split_point,
            "setup_split2_down",
        )
    )
    split2_up = split2_down + recipe.split_down_ms
    steps.append(
        CooperativeStep(split2_up, "up", split_pointer_id, label="setup_split2_up")
    )
    release = split2_up + recipe.post_second_split_wait_ms
    steps.append(
        CooperativeStep(release, "up", joystick_pointer_id, label="aim_release")
    )
    # The profile records no extra gap between releasing the joystick and the
    # stop tap; the two events are ordered at the same timestamp.
    stop_down = release
    steps.append(
        CooperativeStep(
            stop_down, "down", joystick_pointer_id, *recipe.stop_point, "stop_down"
        )
    )
    stop_up = stop_down + recipe.stop_down_ms
    steps.append(
        CooperativeStep(stop_up, "up", joystick_pointer_id, label="stop_up")
    )
    stream_start = stop_up + recipe.post_stop_wait_ms
    for click_index in range(1, recipe.split_click_count + 1):
        down = stream_start + (click_index - 1) * (recipe.split_down_ms + recipe.split_gap_ms)
        up = down + recipe.split_down_ms
        steps.append(
            CooperativeStep(
                down,
                "down",
                split_pointer_id,
                *recipe.split_point,
                f"stream_{click_index}_split_down",
            )
        )
        steps.append(
            CooperativeStep(
                up, "up", split_pointer_id, label=f"stream_{click_index}_split_up"
            )
        )
    return tuple(steps)


def build_round_plan(
    recipe: CooperativeRecipe,
    *,
    joystick_pointer_id: int = 1,
    split_pointer_id: int = 2,
) -> tuple[CooperativeStep, ...]:
    """Dispatch to the matching tutorial schedule builder."""
    if isinstance(recipe, LineFourPartRecipe):
        return build_line_round_plan(
            recipe,
            joystick_pointer_id=joystick_pointer_id,
            split_pointer_id=split_pointer_id,
        )
    if isinstance(recipe, FourWayFourPartRecipe):
        return build_four_way_round_plan(
            recipe,
            joystick_pointer_id=joystick_pointer_id,
            split_pointer_id=split_pointer_id,
        )
    raise TypeError("recipe must be a LineFourPartRecipe or FourWayFourPartRecipe")


VerifyHook = Callable[[CooperativeRoundResult], bool]
EventHook = Callable[[TutorialEvent], None]


class CooperativeCampMacro:
    """Deterministic, cancellable 3-round executor for M3H cooperative tutorials."""

    _expected_recipe_types: tuple[type[Any], ...] = (
        LineFourPartRecipe,
        FourWayFourPartRecipe,
    )

    def __init__(
        self,
        *,
        recipe: CooperativeRecipe,
        backend: TrainingInputBackend,
        clock: Callable[[], int],
        wait_ms: Callable[[int], None],
        verify_hook: VerifyHook,
        timeout_ms: int,
        joystick_pointer_id: int = 1,
        split_pointer_id: int = 2,
        on_event: EventHook | None = None,
    ) -> None:
        if not isinstance(recipe, self._expected_recipe_types):
            raise TypeError(
                f"recipe must be one of {[t.__name__ for t in self._expected_recipe_types]}"
            )
        if not callable(verify_hook):
            raise CooperativeRecipeError(
                "verify_hook is mandatory; TUTORIAL_DONE requires explicit verification"
            )
        if not callable(clock) or not callable(wait_ms):
            raise TypeError("clock and wait_ms must be callable")
        if (
            isinstance(timeout_ms, bool)
            or not isinstance(timeout_ms, int)
            or timeout_ms <= 0
        ):
            raise CooperativeRecipeError("timeout_ms must be a positive integer")
        for method_name in ("down", "move", "up", "stop_all"):
            if not callable(getattr(backend, method_name, None)):
                raise TypeError(
                    f"backend must implement {method_name}() for the cooperative macro"
                )
        if on_event is not None and not callable(on_event):
            raise TypeError("on_event must be callable or None")
        self._recipe = recipe
        self._backend = backend
        self._clock = clock
        self._wait_ms = wait_ms
        self._verify_hook = verify_hook
        self._timeout_ms = timeout_ms
        self._on_event = on_event
        self._steps = build_round_plan(
            recipe,
            joystick_pointer_id=joystick_pointer_id,
            split_pointer_id=split_pointer_id,
        )
        self._state = TutorialState.IDLE
        self._abort_reason: AbortReason | None = None
        self._abort_detail = ""
        self._stop_error: BaseException | None = None
        self._started_at_ms: int | None = None
        self._trace: list[TutorialEvent] = []
        self._verify_calls = 0
        self._rounds_verified = 0
        self._latch = StopLatch(backend)

    @property
    def recipe(self) -> CooperativeRecipe:
        return self._recipe

    @property
    def steps(self) -> tuple[CooperativeStep, ...]:
        return self._steps

    @property
    def state(self) -> TutorialState:
        return self._state

    @property
    def abort_reason(self) -> AbortReason | None:
        return self._abort_reason

    @property
    def abort_detail(self) -> str:
        return self._abort_detail

    @property
    def stop_error(self) -> BaseException | None:
        return self._stop_error

    @property
    def stop_calls(self) -> int:
        return self._latch.stop_calls

    @property
    def verify_calls(self) -> int:
        return self._verify_calls

    @property
    def rounds_verified(self) -> int:
        return self._rounds_verified

    @property
    def trace(self) -> tuple[TutorialEvent, ...]:
        return tuple(self._trace)

    @property
    def started_at_ms(self) -> int | None:
        return self._started_at_ms

    @property
    def deadline_at_ms(self) -> int | None:
        if self._started_at_ms is None:
            return None
        return self._started_at_ms + self._timeout_ms

    def _trace_event(
        self,
        *,
        timestamp_ms: int,
        round_number: int,
        kind: str,
        pointer_id: int | None = None,
        x: int | None = None,
        y: int | None = None,
        detail: str = "",
    ) -> None:
        event = TutorialEvent(
            timestamp_ms=timestamp_ms,
            round_number=round_number,
            kind=kind,
            pointer_id=pointer_id,
            x=x,
            y=y,
            detail=detail,
        )
        self._trace.append(event)
        if self._on_event is not None:
            self._on_event(event)

    def _read_clock(self) -> int:
        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, int):
            raise TypeError("clock must return integer milliseconds")
        return now

    def _release(self) -> bool:
        try:
            self._latch.trigger()
        except BaseException as exc:  # noqa: BLE001 - release failure is recorded
            self._stop_error = exc
            return False
        self._stop_error = None
        return True

    def _safe_now(self) -> int:
        try:
            return self._read_clock()
        except BaseException:  # noqa: BLE001 - trace timestamp fallback only
            return self._started_at_ms or 0

    def _abort(
        self,
        reason: AbortReason,
        detail: str = "",
        *,
        round_number: int = 0,
    ) -> TutorialState:
        if self._state not in _TERMINAL_STATES:
            self._abort_reason = reason
            self._abort_detail = detail
            self._state = TutorialState.ABORTED
            now = self._safe_now()
            self._trace_event(
                timestamp_ms=now,
                round_number=round_number,
                kind="abort",
                detail=f"{reason.value}: {detail}".strip(": "),
            )
        self._release()
        return self._state

    def stop(
        self,
        reason: AbortReason = AbortReason.CANCELLED,
        detail: str = "",
    ) -> bool:
        """Cancel immediately, release all input and stop future actions."""
        was_active = self._state not in _TERMINAL_STATES
        if was_active:
            self._abort(reason, detail)
        else:
            self._release()
        return was_active

    def _check_abort(self, round_number: int) -> bool:
        if self._state is TutorialState.ABORTED:
            return True
        now = self._read_clock()
        if self._started_at_ms is None:
            return False
        elapsed = now - self._started_at_ms
        if elapsed < 0:
            raise ValueError("clock moved backwards during cooperative macro")
        if elapsed > self._timeout_ms:
            self._abort(
                AbortReason.TIMEOUT,
                f"elapsed_ms={elapsed}",
                round_number=round_number,
            )
            return True
        return False

    def _wait(self, duration_ms: int, *, round_number: int) -> None:
        if duration_ms <= 0:
            return
        if self._check_abort(round_number):
            return
        self._trace_event(
            timestamp_ms=self._read_clock(),
            round_number=round_number,
            kind="wait",
            detail=f"{duration_ms}ms",
        )
        self._wait_ms(duration_ms)
        if self._check_abort(round_number):
            return

    def _dispatch(self, step: CooperativeStep, *, round_number: int, now: int) -> None:
        if step.action == "down":
            assert step.x is not None and step.y is not None
            self._backend.down(step.pointer_id, step.x, step.y)
            self._trace_event(
                timestamp_ms=now,
                round_number=round_number,
                kind="down",
                pointer_id=step.pointer_id,
                x=step.x,
                y=step.y,
                detail=step.label,
            )
        elif step.action == "move":
            assert step.x is not None and step.y is not None
            self._backend.move(step.pointer_id, step.x, step.y)
            self._trace_event(
                timestamp_ms=now,
                round_number=round_number,
                kind="move",
                pointer_id=step.pointer_id,
                x=step.x,
                y=step.y,
                detail=step.label,
            )
        else:
            self._backend.up(step.pointer_id)
            self._trace_event(
                timestamp_ms=now,
                round_number=round_number,
                kind="up",
                pointer_id=step.pointer_id,
                detail=step.label,
            )

    def _build_round_result(
        self,
        round_number: int,
        round_start: int,
        round_end: int,
    ) -> CooperativeRoundResult:
        steps = self._steps
        setup_splits = tuple(
            round_start + step.offset_ms
            for step in steps
            if step.label.startswith("setup_")
            and "split" in step.label
            and step.label.endswith("_down")
        )
        stop_down = next(step for step in steps if step.label == "stop_down")
        stop_up = next(step for step in steps if step.label == "stop_up")
        stream_first = next(step for step in steps if step.label == "stream_1_split_down")
        stream_last = next(
            step
            for step in steps
            if step.label == f"stream_{self._recipe.split_click_count}_split_up"
        )
        return CooperativeRoundResult(
            tutorial_id=self._recipe.tutorial_id,
            card_name=self._recipe.card_name,
            round_number=round_number,
            total_rounds=self._recipe.rounds,
            round_start_ms=round_start,
            round_end_ms=round_end,
            action_count=len(steps),
            setup_split_down_ms=setup_splits,
            stop_tap_down_ms=round_start + stop_down.offset_ms,
            stop_tap_up_ms=round_start + stop_up.offset_ms,
            stream_first_down_ms=round_start + stream_first.offset_ms,
            stream_last_up_ms=round_start + stream_last.offset_ms,
        )

    def _execute_round(self, round_number: int) -> bool:
        round_start = self._read_clock()
        if self._check_abort(round_number):
            return False
        for step in self._steps:
            if self._check_abort(round_number):
                return False
            target_ms = round_start + step.offset_ms
            now = self._read_clock()
            delay = target_ms - now
            if delay > 0:
                self._wait(delay, round_number=round_number)
                if self._check_abort(round_number):
                    return False
                now = self._read_clock()
                if now < target_ms:
                    raise RuntimeError(
                        f"wait_ms returned early: clock {now}ms < scheduled {target_ms}ms"
                    )
            self._check_abort(round_number)
            self._dispatch(step, round_number=round_number, now=now)
            if self._check_abort(round_number):
                return False

        round_end = self._read_clock()
        result = self._build_round_result(round_number, round_start, round_end)
        self._state = TutorialState.VERIFYING
        self._trace_event(
            timestamp_ms=round_end,
            round_number=round_number,
            kind="verify_start",
            detail="awaiting explicit verify result",
        )
        self._verify_calls += 1
        verified = self._verify_hook(result)
        if self._state is TutorialState.ABORTED:
            return False
        if self._check_abort(round_number):
            return False
        if not isinstance(verified, bool):
            raise TypeError("verify_hook must return a bool")
        if not verified:
            self._trace_event(
                timestamp_ms=self._read_clock(),
                round_number=round_number,
                kind="verify_failed",
                detail="verify_hook returned False",
            )
            self._abort(
                AbortReason.VERIFICATION_FAILED,
                f"round {round_number} was not verified",
                round_number=round_number,
            )
            return False
        self._rounds_verified += 1
        self._trace_event(
            timestamp_ms=self._read_clock(),
            round_number=round_number,
            kind="verified",
            detail=f"round {round_number}/{self._recipe.rounds}",
        )
        self._state = TutorialState.RUNNING
        return True

    def _complete(self, round_number: int) -> TutorialState:
        if not self._release():
            self._abort(
                AbortReason.EXCEPTION,
                f"stop_all failed at completion: {self._stop_error}",
                round_number=round_number,
            )
            return self._state
        self._state = TutorialState.TUTORIAL_DONE
        self._trace_event(
            timestamp_ms=self._read_clock(),
            round_number=round_number,
            kind="TUTORIAL_DONE",
            detail=f"{self._rounds_verified}/{self._recipe.rounds} rounds verified",
        )
        return self._state

    def run(self) -> TutorialState:
        """Execute the 3-round cooperative recipe; explicit verification gates done."""
        if self._state in _TERMINAL_STATES:
            return self._state
        if self._state is not TutorialState.IDLE:
            raise RuntimeError(
                f"cooperative macro already started in state {self._state.value}"
            )
        try:
            self._started_at_ms = self._read_clock()
            self._state = TutorialState.RUNNING
            for round_number in range(1, self._recipe.rounds + 1):
                if self._check_abort(round_number):
                    return self._state
                if not self._execute_round(round_number):
                    return self._state
                if round_number == self._recipe.rounds:
                    return self._complete(round_number)
            raise RuntimeError("unreachable: cooperative loop ended without completion")
        except BaseException as exc:
            if self._state not in _TERMINAL_STATES:
                now = self._safe_now()
                self._abort_reason = AbortReason.EXCEPTION
                self._abort_detail = f"{type(exc).__name__}: {exc}"
                self._state = TutorialState.ABORTED
                self._trace_event(
                    timestamp_ms=now,
                    round_number=min(
                        self._verify_calls + 1, self._recipe.rounds
                    ),
                    kind="abort",
                    detail=f"exception: {type(exc).__name__}: {exc}",
                )
            self._release()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._state not in _TERMINAL_STATES:
            self.stop(AbortReason.CANCELLED, "context exit")


class LineFourPartMacro(CooperativeCampMacro):
    """Macro specialisation restricted to the 直线四分中合 recipe."""

    _expected_recipe_types = (LineFourPartRecipe,)


class FourWayFourPartMacro(CooperativeCampMacro):
    """Macro specialisation restricted to the 四方四分中合 recipe."""

    _expected_recipe_types = (FourWayFourPartRecipe,)
