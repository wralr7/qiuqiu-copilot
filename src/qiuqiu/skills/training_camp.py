"""Offline executor for the verified training-camp "spore split" tutorial.

SCOPE BOUNDARY: this module encodes the QiuQiuCleanE0 (LDPlayer 9.1.40,
1920x1080, runtime 19.7.3(83001217)) training-camp/技战室 tutorial recipe
"吐孢子分身". It is **not** a match technique, does not update any
``knowledge/techniques.yaml`` verification state, does not access a device or
emulator, and must only be used by future explicitly authorized training-camp
integration/replay tests. The recipe loader rejects any profile whose runtime
version, scope, coordinates, tutorial completion flag or verification lists do
not match the measured recipe.

The executor is deterministic and offline: the caller injects a coordinate
level ``TrainingInputBackend``, a millisecond clock and a wait function. The
macro never imports or calls ``time.sleep``; the wait function is responsible
for yielding/scheduling until the requested delay has elapsed. Cancellation,
timeouts, backend/wait/verify exceptions and stop requests all release input
through the shared ``StopLatch`` (``stop_all`` is called once; failures are
recorded and retried on a later stop request).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self, runtime_checkable

import yaml

from qiuqiu.skills.safety import AbortReason, StopLatch

__all__ = [
    "DEFAULT_TRAINING_PROFILE",
    "EXPECTED_RUNTIME_VERSION",
    "EXPECTED_SCREEN_HEIGHT",
    "EXPECTED_SCREEN_WIDTH",
    "SporeSplitTutorialMacro",
    "SporeSplitTutorialRecipe",
    "TrainingInputBackend",
    "TrainingRecipeError",
    "TutorialEvent",
    "TutorialRoundResult",
    "TutorialState",
    "TutorialStep",
    "build_round_plan",
    "load_training_recipe",
]

EXPECTED_RUNTIME_VERSION = "19.7.3(83001217)"
EXPECTED_SCREEN_WIDTH = 1920
EXPECTED_SCREEN_HEIGHT = 1080
EXPECTED_AIM_START = (960, 777)
EXPECTED_AIM_END = (1382, 777)
EXPECTED_SPIT_POINT = (1700, 970)
EXPECTED_SPLIT_POINT = (1827, 973)
REQUIRED_ROUNDS = 3
REQUIRED_SPIT_COUNT = 3
REQUIRED_TAP_MS = 80
REQUIRED_SPIT_GAP_MS = 80
REQUIRED_POST_SPIT_WAIT_MS = 850
REQUIRED_MOVE_HOLD_MS = 400
REQUIRED_MOVE_LEAD_MS = 80
POST_MOVE_WAIT_RANGE_MS = (500, 600)
DEFAULT_POST_MOVE_WAIT_MS = 550

DEFAULT_TRAINING_PROFILE = (
    Path(__file__).resolve().parents[3]
    / "knowledge"
    / "profiles"
    / "ldplayer-clean-19.7.3.yaml"
)

class TrainingRecipeError(ValueError):
    """Raised when a training profile or recipe fails a fail-closed gate."""


@runtime_checkable
class TrainingInputBackend(Protocol):
    """Coordinate-level touch backend required by the verified tutorial recipe."""

    def down(self, pointer_id: int, x: int, y: int) -> None: ...

    def move(self, pointer_id: int, x: int, y: int) -> None: ...

    def up(self, pointer_id: int) -> None: ...

    def stop_all(self) -> None: ...


class TutorialState(str, Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    TUTORIAL_DONE = "TUTORIAL_DONE"
    ABORTED = "ABORTED"


_TERMINAL_STATES = frozenset({TutorialState.TUTORIAL_DONE, TutorialState.ABORTED})


@dataclass(frozen=True)
class TutorialStep:
    """One scheduled touch action inside a round (offset relative to round start)."""

    offset_ms: int
    action: str
    pointer_id: int
    x: int | None = None
    y: int | None = None
    label: str = ""

    def __post_init__(self) -> None:
        if self.offset_ms < 0:
            raise TrainingRecipeError("tutorial step offset_ms must be non-negative")
        if self.action not in {"down", "move", "up"}:
            raise TrainingRecipeError(f"invalid tutorial step action: {self.action!r}")
        if self.pointer_id < 0:
            raise TrainingRecipeError("tutorial step pointer_id must be non-negative")
        if self.action in {"down", "move"}:
            if self.x is None or self.y is None:
                raise TrainingRecipeError(
                    f"tutorial step {self.label!r} requires x/y coordinates"
                )
            if self.x < 0 or self.y < 0 or self.x >= EXPECTED_SCREEN_WIDTH or self.y >= EXPECTED_SCREEN_HEIGHT:
                raise TrainingRecipeError(
                    f"tutorial step {self.label!r} point ({self.x}, {self.y}) outside "
                    f"{EXPECTED_SCREEN_WIDTH}x{EXPECTED_SCREEN_HEIGHT}"
                )
        elif self.x is not None or self.y is not None:
            raise TrainingRecipeError("tutorial step up must not carry coordinates")


@dataclass(frozen=True)
class TutorialEvent:
    """Trace record for scheduling/verification/abort observations."""

    timestamp_ms: int
    round_number: int
    kind: str
    pointer_id: int | None = None
    x: int | None = None
    y: int | None = None
    detail: str = ""


@dataclass(frozen=True)
class TutorialRoundResult:
    """Verified-recipe round summary passed to the explicit verify hook."""

    round_number: int
    round_start_ms: int
    round_end_ms: int
    first_spit_down_ms: int
    split_up_ms: int
    action_count: int

    @property
    def first_spit_to_split_up_ms(self) -> int:
        return self.split_up_ms - self.first_spit_down_ms


def _int_pair(value: Any, name: str) -> tuple[int, int]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        raise TrainingRecipeError(f"{name} must be a pair of integers")
    return int(value[0]), int(value[1])


def _require(condition: bool, message: str, errors: list[str]) -> None:
    if not condition:
        errors.append(message)


def _verified_for(entry: Any, runtime_version: str) -> bool:
    if not isinstance(entry, dict):
        return False
    versions = entry.get("verified_for_version")
    return isinstance(versions, list) and runtime_version in versions


def _extract_int(pattern: str, text: str, name: str) -> int:
    match = re.search(pattern, text)
    if match is None:
        raise TrainingRecipeError(f"profile recipe text missing {name}")
    return int(match.group(1))


@dataclass(frozen=True)
class SporeSplitTutorialRecipe:
    """Validated coordinates and timing constants for the tutorial recipe.

    This recipe is training-camp-only; it is never applied to match play.
    """

    profile_id: str
    runtime_version: str
    screen_width: int
    screen_height: int
    aim_start: tuple[int, int]
    aim_end: tuple[int, int]
    spit_point: tuple[int, int]
    split_point: tuple[int, int]
    move_lead_ms: int = REQUIRED_MOVE_LEAD_MS
    move_hold_ms: int = REQUIRED_MOVE_HOLD_MS
    post_move_wait_ms: int = DEFAULT_POST_MOVE_WAIT_MS
    spit_count: int = REQUIRED_SPIT_COUNT
    spit_down_ms: int = REQUIRED_TAP_MS
    spit_gap_ms: int = REQUIRED_SPIT_GAP_MS
    post_spit_wait_ms: int = REQUIRED_POST_SPIT_WAIT_MS
    split_down_ms: int = REQUIRED_TAP_MS
    rounds: int = REQUIRED_ROUNDS

    def __post_init__(self) -> None:
        errors: list[str] = []
        _require(bool(self.profile_id.strip()), "profile_id must be non-empty", errors)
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
        if self.screen_width <= 0 or self.screen_height <= 0:
            errors.append("screen dimensions must be positive")
        for name in ("aim_start", "aim_end", "spit_point", "split_point"):
            point = getattr(self, name)
            if (
                not isinstance(point, tuple)
                or len(point) != 2
                or any(isinstance(item, bool) or not isinstance(item, int) for item in point)
            ):
                errors.append(f"{name} must be an integer coordinate pair")
                continue
            x, y = point
            if not (0 <= x < self.screen_width and 0 <= y < self.screen_height):
                errors.append(f"{name} ({x}, {y}) is outside the screen")
        if isinstance(self.aim_start, tuple) and isinstance(self.aim_end, tuple):
            _require(
                self.aim_start[1] == self.aim_end[1],
                "aim gesture must be horizontal (same y)",
                errors,
            )
            _require(
                self.aim_end[0] > self.aim_start[0],
                "aim gesture must move rightward",
                errors,
            )
        _require(
            self.aim_start == EXPECTED_AIM_START,
            f"aim_start must be {EXPECTED_AIM_START}",
            errors,
        )
        _require(
            self.aim_end == EXPECTED_AIM_END,
            f"aim_end must be {EXPECTED_AIM_END}",
            errors,
        )
        _require(
            self.spit_point == EXPECTED_SPIT_POINT,
            f"spit_point must be {EXPECTED_SPIT_POINT}",
            errors,
        )
        _require(
            self.split_point == EXPECTED_SPLIT_POINT,
            f"split_point must be {EXPECTED_SPLIT_POINT}",
            errors,
        )
        for name in (
            "move_lead_ms",
            "move_hold_ms",
            "post_move_wait_ms",
            "spit_count",
            "spit_down_ms",
            "spit_gap_ms",
            "post_spit_wait_ms",
            "split_down_ms",
            "rounds",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f"{name} must be an integer")
            elif value <= 0:
                errors.append(f"{name} must be positive")
        if isinstance(self.post_move_wait_ms, int) and not (
            POST_MOVE_WAIT_RANGE_MS[0] <= self.post_move_wait_ms <= POST_MOVE_WAIT_RANGE_MS[1]
        ):
            errors.append(
                "post_move_wait_ms must be within the verified 500-600ms range"
            )
        if self.move_lead_ms != REQUIRED_MOVE_LEAD_MS:
            errors.append(f"move_lead_ms must be {REQUIRED_MOVE_LEAD_MS}")
        if self.move_hold_ms != REQUIRED_MOVE_HOLD_MS:
            errors.append(f"move_hold_ms must be {REQUIRED_MOVE_HOLD_MS}")
        if self.spit_count != REQUIRED_SPIT_COUNT:
            errors.append(f"spit_count must be {REQUIRED_SPIT_COUNT}")
        if self.spit_down_ms != REQUIRED_TAP_MS or self.split_down_ms != REQUIRED_TAP_MS:
            errors.append(f"spit/split tap duration must be {REQUIRED_TAP_MS}ms")
        if self.spit_gap_ms != REQUIRED_SPIT_GAP_MS:
            errors.append(f"spit_gap_ms must be {REQUIRED_SPIT_GAP_MS}")
        if self.post_spit_wait_ms != REQUIRED_POST_SPIT_WAIT_MS:
            errors.append(f"post_spit_wait_ms must be {REQUIRED_POST_SPIT_WAIT_MS}")
        if self.rounds != REQUIRED_ROUNDS:
            errors.append(f"rounds must be {REQUIRED_ROUNDS}")
        if errors:
            raise TrainingRecipeError("; ".join(errors))

    @classmethod
    def from_profile(cls, path: str | Path | None = None) -> SporeSplitTutorialRecipe:
        """Load and strictly validate the verified M3F training profile."""
        source = Path(path) if path is not None else DEFAULT_TRAINING_PROFILE
        if not source.is_file():
            raise TrainingRecipeError(f"training profile not found: {source}")
        try:
            doc = yaml.safe_load(source.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise TrainingRecipeError(f"could not read training profile {source}: {exc}") from exc
        if not isinstance(doc, dict):
            raise TrainingRecipeError("training profile must be a mapping")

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
        profile_id = doc.get("profile_id")
        _require(isinstance(profile_id, str) and bool(profile_id.strip()), "profile_id missing", errors)

        environment = doc.get("environment")
        if not isinstance(environment, dict):
            errors.append("environment must be a mapping")
            environment = {}
        _require(environment.get("orientation") == "landscape", "orientation must be landscape", errors)
        screen_width = environment.get("screen_width")
        screen_height = environment.get("screen_height")
        _require(
            screen_width == EXPECTED_SCREEN_WIDTH and screen_height == EXPECTED_SCREEN_HEIGHT,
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

        scene = doc.get("training_scene")
        if not isinstance(scene, dict):
            errors.append("training_scene must be a mapping")
            scene = {}
        _require(scene.get("tutorial_completed") is True, "training_scene.tutorial_completed must be true", errors)
        _require(
            scene.get("scene_kind") == "吐孢子分身教学",
            "training_scene.scene_kind must be 吐孢子分身教学",
            errors,
        )
        _require(
            _verified_for(scene, runtime_token),
            "training_scene.verified_for_version must include the runtime version",
            errors,
        )
        _require(
            isinstance(scene.get("tutorial_completion_verified_for_version"), list)
            and runtime_token in scene.get("tutorial_completion_verified_for_version", []),
            "tutorial completion must be verified for the runtime version",
            errors,
        )
        target_text = scene.get("target_text_observed")
        _require(
            isinstance(target_text, str)
            and "完成吐孢子分身3次" in target_text
            and all(token in target_text for token in ("0/3", "1/3", "2/3", "3/3")),
            "target_text_observed must show the completed 0/3→3/3 progression",
            errors,
        )

        controls_raw = doc.get("controls")
        controls: dict[str, dict[str, Any]] = {}
        if isinstance(controls_raw, list):
            for item in controls_raw:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    controls[item["id"]] = item
        else:
            errors.append("controls must be a list")
        required_controls = ("spit_button", "split_button", "joystick_horizontal_aim")
        for control_id in required_controls:
            control = controls.get(control_id)
            if control is None:
                errors.append(f"control {control_id} missing")
                continue
            _require(
                control.get("base_resolution") == [EXPECTED_SCREEN_WIDTH, EXPECTED_SCREEN_HEIGHT],
                f"{control_id} base_resolution must be 1920x1080",
                errors,
            )
            _require(
                _verified_for(control, runtime_token),
                f"{control_id}.verified_for_version must include the runtime version",
                errors,
            )

        try:
            aim_start = _int_pair(
                controls.get("joystick_horizontal_aim", {}).get("start_pixel"),
                "joystick_horizontal_aim.start_pixel",
            )
            aim_end = _int_pair(
                controls.get("joystick_horizontal_aim", {}).get("end_pixel"),
                "joystick_horizontal_aim.end_pixel",
            )
            spit_point = _int_pair(
                controls.get("spit_button", {}).get("pixel_xy"),
                "spit_button.pixel_xy",
            )
            split_point = _int_pair(
                controls.get("split_button", {}).get("pixel_xy"),
                "split_button.pixel_xy",
            )
        except TrainingRecipeError as exc:
            errors.append(str(exc))
            aim_start = (0, 0)
            aim_end = (0, 0)
            spit_point = (0, 0)
            split_point = (0, 0)

        timings = doc.get("timings")
        if not isinstance(timings, dict):
            errors.append("timings must be a mapping")
            timings = {}
        _require(timings.get("spit_tap_ms") == REQUIRED_TAP_MS, "spit_tap_ms must be 80", errors)
        _require(timings.get("spit_verified") is True, "spit_verified must be true", errors)
        _require(
            isinstance(timings.get("spit_verified_for_version"), list)
            and runtime_token in timings.get("spit_verified_for_version", []),
            "spit_verified_for_version must include the runtime version",
            errors,
        )
        _require(timings.get("split_tap_ms") == REQUIRED_TAP_MS, "split_tap_ms must be 80", errors)
        _require(timings.get("split_trigger") == "release", "split_trigger must be release", errors)
        _require(timings.get("split_verified") is True, "split_verified must be true", errors)
        _require(
            isinstance(timings.get("split_verified_for_version"), list)
            and runtime_token in timings.get("split_verified_for_version", []),
            "split_verified_for_version must include the runtime version",
            errors,
        )
        recipe_doc = timings.get("tutorial_completion_recipe")
        if not isinstance(recipe_doc, dict):
            errors.append("timings.tutorial_completion_recipe missing")
            recipe_doc = {}
        _require(
            recipe_doc.get("evidence_level") == "tested",
            "tutorial_completion_recipe.evidence_level must be tested",
            errors,
        )
        _require(
            _verified_for(recipe_doc, runtime_token),
            "tutorial_completion_recipe.verified_for_version must include the runtime version",
            errors,
        )
        round_sequence = recipe_doc.get("round_sequence")
        if not isinstance(round_sequence, list) or not all(
            isinstance(item, str) for item in round_sequence
        ):
            errors.append("tutorial_completion_recipe.round_sequence must be a list of strings")
            round_sequence = []
        sequence_text = "\n".join(round_sequence)

        move_hold_ms = REQUIRED_MOVE_HOLD_MS
        post_move_wait_ms = DEFAULT_POST_MOVE_WAIT_MS
        spit_count = REQUIRED_SPIT_COUNT
        spit_gap_ms = REQUIRED_SPIT_GAP_MS
        post_spit_wait_ms = REQUIRED_POST_SPIT_WAIT_MS
        if sequence_text:
            try:
                move_hold_ms = _extract_int(r"保持(\d+)ms", sequence_text, "move hold 400ms")
                wait_match = re.search(r"等待约(\d+\.\d+)[–-](\d+\.\d+)s", sequence_text)
                if wait_match is None:
                    raise TrainingRecipeError("profile recipe text missing post-move wait range")
                low_ms = round(float(wait_match.group(1)) * 1000)
                high_ms = round(float(wait_match.group(2)) * 1000)
                if (low_ms, high_ms) != POST_MOVE_WAIT_RANGE_MS:
                    raise TrainingRecipeError(
                        f"post-move wait range must be {POST_MOVE_WAIT_RANGE_MS}, got {(low_ms, high_ms)}"
                    )
                post_move_wait_ms = (low_ms + high_ms) // 2
                spit_count = _extract_int(r"连续(\d+)次吐孢子", sequence_text, "spit count")
                spit_gap_ms = _extract_int(r"间隔(\d+)ms", sequence_text, "spit gap 80ms")
                post_match = re.search(r"后等待(\d+\.\d+)s", sequence_text)
                if post_match is None:
                    raise TrainingRecipeError("profile recipe text missing post-spit wait 0.85s")
                post_spit_wait_ms = round(float(post_match.group(1)) * 1000)
                if "DOWN 80ms → UP（抬起触发）" not in sequence_text:
                    raise TrainingRecipeError("profile recipe text missing split release trigger")
            except TrainingRecipeError as exc:
                errors.append(str(exc))

        aim_action_text = controls.get("joystick_horizontal_aim", {}).get("action_tested", "")
        move_lead_ms = REQUIRED_MOVE_LEAD_MS
        if isinstance(aim_action_text, str):
            match = re.search(r"down\s+(\d+)ms", aim_action_text)
            if match is not None:
                move_lead_ms = int(match.group(1))
            else:
                errors.append("joystick_horizontal_aim.action_tested missing down 80ms")
        else:
            errors.append("joystick_horizontal_aim.action_tested missing")

        if errors:
            raise TrainingRecipeError("; ".join(errors))

        try:
            return cls(
                profile_id=str(profile_id),
                runtime_version=str(runtime_version),
                screen_width=int(screen_width),
                screen_height=int(screen_height),
                aim_start=aim_start,
                aim_end=aim_end,
                spit_point=spit_point,
                split_point=split_point,
                move_lead_ms=move_lead_ms,
                move_hold_ms=move_hold_ms,
                post_move_wait_ms=post_move_wait_ms,
                spit_count=spit_count,
                spit_down_ms=int(timings["spit_tap_ms"]),
                spit_gap_ms=spit_gap_ms,
                post_spit_wait_ms=post_spit_wait_ms,
                split_down_ms=int(timings["split_tap_ms"]),
                rounds=REQUIRED_ROUNDS,
            )
        except (TrainingRecipeError, TypeError, ValueError) as exc:
            if isinstance(exc, TrainingRecipeError):
                raise
            raise TrainingRecipeError(str(exc)) from exc


def load_training_recipe(path: str | Path | None = None) -> SporeSplitTutorialRecipe:
    """Convenience wrapper around ``SporeSplitTutorialRecipe.from_profile``."""
    return SporeSplitTutorialRecipe.from_profile(path)


def build_round_plan(
    recipe: SporeSplitTutorialRecipe,
    *,
    pointer_id: int = 1,
) -> tuple[TutorialStep, ...]:
    """Build the deterministic per-round touch schedule from the recipe."""
    if isinstance(pointer_id, bool) or not isinstance(pointer_id, int) or pointer_id < 0:
        raise TrainingRecipeError("pointer_id must be a non-negative integer")
    steps: list[TutorialStep] = [
        TutorialStep(0, "down", pointer_id, recipe.aim_start[0], recipe.aim_start[1], "aim_start"),
        TutorialStep(
            recipe.move_lead_ms,
            "move",
            pointer_id,
            recipe.aim_end[0],
            recipe.aim_end[1],
            "aim_move",
        ),
        TutorialStep(
            recipe.move_lead_ms + recipe.move_hold_ms,
            "up",
            pointer_id,
            label="aim_up",
        ),
    ]
    first_spit_down = (
        recipe.move_lead_ms + recipe.move_hold_ms + recipe.post_move_wait_ms
    )
    for index in range(recipe.spit_count):
        down_at = first_spit_down + index * (recipe.spit_down_ms + recipe.spit_gap_ms)
        steps.append(
            TutorialStep(
                down_at,
                "down",
                pointer_id,
                recipe.spit_point[0],
                recipe.spit_point[1],
                f"spit_{index + 1}_down",
            )
        )
        steps.append(
            TutorialStep(
                down_at + recipe.spit_down_ms,
                "up",
                pointer_id,
                label=f"spit_{index + 1}_up",
            )
        )
    spit_segment_end = (
        first_spit_down
        + recipe.spit_count * (recipe.spit_down_ms + recipe.spit_gap_ms)
    )
    split_down_at = spit_segment_end + recipe.post_spit_wait_ms
    steps.append(
        TutorialStep(
            split_down_at,
            "down",
            pointer_id,
            recipe.split_point[0],
            recipe.split_point[1],
            "split_down",
        )
    )
    steps.append(
        TutorialStep(
            split_down_at + recipe.split_down_ms,
            "up",
            pointer_id,
            label="split_up",
        )
    )
    return tuple(steps)


VerifyHook = Callable[[TutorialRoundResult], bool]
EventHook = Callable[[TutorialEvent], None]


class SporeSplitTutorialMacro:
    """Deterministic, cancellable executor for the 3-round tutorial recipe."""

    def __init__(
        self,
        *,
        recipe: SporeSplitTutorialRecipe,
        backend: TrainingInputBackend,
        clock: Callable[[], int],
        wait_ms: Callable[[int], None],
        verify_hook: VerifyHook,
        timeout_ms: int,
        pointer_id: int = 1,
        on_event: EventHook | None = None,
    ) -> None:
        if not isinstance(recipe, SporeSplitTutorialRecipe):
            raise TypeError("recipe must be a SporeSplitTutorialRecipe")
        if not callable(verify_hook):
            raise TrainingRecipeError(
                "verify_hook is mandatory; TUTORIAL_DONE requires explicit verification"
            )
        if not callable(clock) or not callable(wait_ms):
            raise TypeError("clock and wait_ms must be callable")
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise TrainingRecipeError("timeout_ms must be a positive integer")
        if not hasattr(backend, "stop_all"):
            raise TypeError("backend must implement stop_all()")
        self._recipe = recipe
        self._backend = backend
        self._clock = clock
        self._wait_ms = wait_ms
        self._verify_hook = verify_hook
        self._timeout_ms = timeout_ms
        self._pointer_id = pointer_id
        self._on_event = on_event
        self._steps = build_round_plan(recipe, pointer_id=pointer_id)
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
    def recipe(self) -> SporeSplitTutorialRecipe:
        return self._recipe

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

    def _abort(self, reason: AbortReason, detail: str = "", *, round_number: int = 0) -> TutorialState:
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

    def _safe_now(self) -> int:
        try:
            return self._read_clock()
        except BaseException:  # noqa: BLE001 - trace timestamp fallback only
            return self._started_at_ms or 0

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
            raise ValueError("clock moved backwards during tutorial macro")
        if elapsed > self._timeout_ms:
            self._abort(AbortReason.TIMEOUT, f"elapsed_ms={elapsed}", round_number=round_number)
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

    def _dispatch(self, step: TutorialStep, *, round_number: int, now: int) -> None:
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
        first_spit = next(step for step in self._steps if step.label == "spit_1_down")
        split_up = next(step for step in self._steps if step.label == "split_up")
        result = TutorialRoundResult(
            round_number=round_number,
            round_start_ms=round_start,
            round_end_ms=round_end,
            first_spit_down_ms=round_start + first_spit.offset_ms,
            split_up_ms=round_start + split_up.offset_ms,
            action_count=len(self._steps),
        )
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
        """Execute the 3-round tutorial recipe; explicit verification gates done."""
        if self._state in _TERMINAL_STATES:
            return self._state
        if self._state is not TutorialState.IDLE:
            raise RuntimeError(f"tutorial macro already started in state {self._state.value}")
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
            raise RuntimeError("unreachable: tutorial loop ended without completion")
        except BaseException as exc:
            if self._state not in _TERMINAL_STATES:
                now = self._safe_now()
                self._abort_reason = AbortReason.EXCEPTION
                self._abort_detail = f"{type(exc).__name__}: {exc}"
                self._state = TutorialState.ABORTED
                self._trace_event(
                    timestamp_ms=now,
                    round_number=min(self._verify_calls + 1, self._recipe.rounds),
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
