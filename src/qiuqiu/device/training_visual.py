"""Fail-closed visual checks for the fixed 1920x1080 spore-split tutorial.

Only measured QiuQiuCleanE0 / runtime 19.7.3(83001217) layouts are supported.
The detector never treats elapsed time or a sent touch as success: it accepts a
round only from a fixed-ROI golden ``操作成功！`` banner (rounds 1/2) or a
completion page with a large golden ``训练完成`` title, central green badge and
bottom green return button (round 3). Anything in the gray zone is
``UNCERTAIN`` and therefore fails closed.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import Enum

import numpy as np

__all__ = [
    "EXPECTED_FRAME_HEIGHT",
    "EXPECTED_FRAME_WIDTH",
    "TrainingVisualError",
    "TrainingVisualOutcome",
    "TrainingVisualResult",
    "accepted_for_round",
    "classify_training_frame",
    "parse_screencap_raw",
]

EXPECTED_FRAME_WIDTH = 1920
EXPECTED_FRAME_HEIGHT = 1080

# Fixed ROIs measured on the M3F/QiuQiuCleanE0 1920x1080 captures.
_TOP_X0, _TOP_Y0, _TOP_X1, _TOP_Y1 = 280, 130, 1500, 340
_BADGE_X0, _BADGE_Y0, _BADGE_X1, _BADGE_Y1 = 760, 380, 1160, 740
_BUTTON_X0, _BUTTON_Y0, _BUTTON_X1, _BUTTON_Y1 = 760, 890, 1160, 1040

SUCCESS_MIN_GOLD_PIXELS = 1500
SUCCESS_MIN_WIDTH = 250
SUCCESS_MAX_WIDTH = 700
SUCCESS_MIN_HEIGHT = 30
SUCCESS_MAX_HEIGHT = 140
SUCCESS_MIN_ASPECT = 2.5
SUCCESS_MIN_FILL = 0.04
SUCCESS_MIN_ROW_MAX = 80

COMPLETION_MIN_GOLD_PIXELS = 20000
COMPLETION_MIN_WIDTH = 700
COMPLETION_MIN_HEIGHT = 100
COMPLETION_MIN_BADGE_PIXELS = 15000
COMPLETION_MIN_BUTTON_PIXELS = 15000

READY_MAX_GOLD_PIXELS = 1000
READY_MIN_BRIGHT_PIXELS = 1000
NO_RESULT_MAX_GOLD_PIXELS = 100
NO_RESULT_MAX_BRIGHT_PIXELS = 500


class TrainingVisualError(ValueError):
    """Raised when a screenshot cannot be converted to the fixed RGB layout."""


class TrainingVisualOutcome(str, Enum):
    SUCCESS_TOAST = "success_toast"
    COMPLETION = "completion"
    TRAINING_READY = "training_ready"
    NO_RESULT = "no_result"
    UNCERTAIN = "uncertain"
    INVALID = "invalid"


@dataclass(frozen=True)
class TrainingVisualResult:
    """Deterministic rule result with explicit confidence and metrics."""

    outcome: TrainingVisualOutcome
    confidence: str
    reasons: tuple[str, ...]
    metrics: dict[str, int | float]

    @property
    def confident(self) -> bool:
        return self.confidence == "high"


def _invalid(reason: str) -> TrainingVisualResult:
    return TrainingVisualResult(
        outcome=TrainingVisualOutcome.INVALID,
        confidence="none",
        reasons=(reason,),
        metrics={},
    )


def _bbox_metrics(mask: np.ndarray) -> tuple[int, int, int, int, float]:
    ys, xs = np.where(mask)
    pixels = len(xs)
    if pixels == 0:
        return 0, 0, 0, 0, 0.0
    width = int(xs.max() - xs.min() + 1)
    height = int(ys.max() - ys.min() + 1)
    row_max = int(mask.sum(axis=1).max())
    fill = float(pixels / (width * height))
    return pixels, width, height, row_max, fill


def classify_training_frame(frame: np.ndarray) -> TrainingVisualResult:
    """Classify one RGB frame using fixed-layout colour + structure checks."""

    array = np.asarray(frame)
    if array.ndim != 3 or array.shape != (
        EXPECTED_FRAME_HEIGHT,
        EXPECTED_FRAME_WIDTH,
        3,
    ):
        return _invalid(
            "frame must have shape "
            f"({EXPECTED_FRAME_HEIGHT}, {EXPECTED_FRAME_WIDTH}, 3), got {array.shape}"
        )
    if array.dtype != np.uint8:
        return _invalid(f"frame dtype must be uint8, got {array.dtype}")

    rgb = array.astype(np.int16, copy=False)
    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]

    top = (slice(_TOP_Y0, _TOP_Y1), slice(_TOP_X0, _TOP_X1))
    top_red, top_green, top_blue = red[top], green[top], blue[top]
    gold = (
        (top_red >= 200)
        & (top_green >= 150)
        & (top_blue <= 190)
        & ((top_red - top_blue) >= 55)
        & ((top_green - top_blue) >= 20)
    )
    bright = (
        (top_red >= 135)
        & (top_green >= 145)
        & (top_blue >= 145)
        & (~gold)
    )
    (
        gold_pixels,
        gold_width,
        gold_height,
        gold_row_max,
        gold_fill,
    ) = _bbox_metrics(gold)
    bright_pixels = int(bright.sum())

    green_mask = (green >= 120) & ((green - red) >= 25) & ((green - blue) >= 10)
    green_badge_pixels = int(
        green_mask[
            _BADGE_Y0:_BADGE_Y1,
            _BADGE_X0:_BADGE_X1,
        ].sum()
    )
    green_button_pixels = int(
        green_mask[
            _BUTTON_Y0:_BUTTON_Y1,
            _BUTTON_X0:_BUTTON_X1,
        ].sum()
    )

    metrics: dict[str, int | float] = {
        "gold_pixels": gold_pixels,
        "gold_bbox_width": gold_width,
        "gold_bbox_height": gold_height,
        "gold_row_max": gold_row_max,
        "gold_bbox_fill": round(gold_fill, 4),
        "bright_text_pixels": bright_pixels,
        "green_badge_pixels": green_badge_pixels,
        "green_button_pixels": green_button_pixels,
    }

    completion_ok = (
        gold_pixels >= COMPLETION_MIN_GOLD_PIXELS
        and gold_width >= COMPLETION_MIN_WIDTH
        and gold_height >= COMPLETION_MIN_HEIGHT
        and green_badge_pixels >= COMPLETION_MIN_BADGE_PIXELS
        and green_button_pixels >= COMPLETION_MIN_BUTTON_PIXELS
    )
    if completion_ok:
        return TrainingVisualResult(
            outcome=TrainingVisualOutcome.COMPLETION,
            confidence="high",
            reasons=(
                "large golden completion title matched",
                "central green badge and bottom green return button matched",
            ),
            metrics=metrics,
        )

    aspect = gold_width / gold_height if gold_height else 0.0
    toast_ok = (
        gold_pixels >= SUCCESS_MIN_GOLD_PIXELS
        and SUCCESS_MIN_WIDTH <= gold_width <= SUCCESS_MAX_WIDTH
        and SUCCESS_MIN_HEIGHT <= gold_height <= SUCCESS_MAX_HEIGHT
        and aspect >= SUCCESS_MIN_ASPECT
        and gold_fill >= SUCCESS_MIN_FILL
        and gold_row_max >= SUCCESS_MIN_ROW_MAX
    )
    if toast_ok:
        return TrainingVisualResult(
            outcome=TrainingVisualOutcome.SUCCESS_TOAST,
            confidence="high",
            reasons=(
                "golden top banner matched signed success-toast geometry",
                "completion badge/button layout did not match",
            ),
            metrics=metrics,
        )

    completion_like = (
        green_badge_pixels >= COMPLETION_MIN_BADGE_PIXELS
        or green_button_pixels >= COMPLETION_MIN_BUTTON_PIXELS
    )
    if (
        gold_pixels < READY_MAX_GOLD_PIXELS
        and bright_pixels >= READY_MIN_BRIGHT_PIXELS
        and not completion_like
    ):
        ready_reason = (
            f"bright top instructional/next-round pixels {bright_pixels} "
            f">= {READY_MIN_BRIGHT_PIXELS}"
        )
        return TrainingVisualResult(
            outcome=TrainingVisualOutcome.TRAINING_READY,
            confidence="high",
            reasons=(
                ready_reason,
                "no golden result banner or completion badge/button",
            ),
            metrics=metrics,
        )

    if (
        gold_pixels < NO_RESULT_MAX_GOLD_PIXELS
        and bright_pixels < NO_RESULT_MAX_BRIGHT_PIXELS
        and not completion_like
    ):
        return TrainingVisualResult(
            outcome=TrainingVisualOutcome.NO_RESULT,
            confidence="high",
            reasons=(
                "no golden result banner and no instructional text in top ROI",
                "do not verify success from this frame",
            ),
            metrics=metrics,
        )

    reasons: list[str] = []
    if gold_pixels < SUCCESS_MIN_GOLD_PIXELS:
        reasons.append(
            f"gold pixels {gold_pixels} < toast threshold {SUCCESS_MIN_GOLD_PIXELS}"
        )
    else:
        reasons.append(
            "gold candidate failed banner geometry: "
            f"width={gold_width}, height={gold_height}, aspect={aspect:.2f}, "
            f"fill={gold_fill:.3f}, row_max={gold_row_max}"
        )
    if not completion_ok:
        reasons.append(
            "completion layout incomplete: "
            f"gold={gold_pixels}/{COMPLETION_MIN_GOLD_PIXELS}, "
            f"width={gold_width}/{COMPLETION_MIN_WIDTH}, "
            f"height={gold_height}/{COMPLETION_MIN_HEIGHT}, "
            f"badge={green_badge_pixels}/{COMPLETION_MIN_BADGE_PIXELS}, "
            f"button={green_button_pixels}/{COMPLETION_MIN_BUTTON_PIXELS}"
        )
    return TrainingVisualResult(
        outcome=TrainingVisualOutcome.UNCERTAIN,
        confidence="none",
        reasons=tuple(reasons),
        metrics=metrics,
    )


def accepted_for_round(result: TrainingVisualResult, round_number: int) -> bool:
    """Map a confident visual outcome to the macro's 1/2/3 round contract."""

    if round_number < 1:
        return False
    if round_number >= 3:
        return result.outcome is TrainingVisualOutcome.COMPLETION
    return result.outcome is TrainingVisualOutcome.SUCCESS_TOAST


def parse_screencap_raw(data: bytes) -> np.ndarray:
    """Decode ``adb exec-out screencap`` raw RGBA/BGRA bytes to RGB."""

    if len(data) < 12:
        raise TrainingVisualError("raw screencap is shorter than its 12-byte header")
    width, height, pixel_format = struct.unpack_from("<III", data, 0)
    if width != EXPECTED_FRAME_WIDTH or height != EXPECTED_FRAME_HEIGHT:
        raise TrainingVisualError(
            f"raw screencap is {width}x{height}, expected "
            f"{EXPECTED_FRAME_WIDTH}x{EXPECTED_FRAME_HEIGHT}"
        )
    if pixel_format not in (1, 5):
        raise TrainingVisualError(
            f"unsupported raw screencap pixel format {pixel_format}"
        )
    expected_bytes = 12 + width * height * 4
    if len(data) < expected_bytes:
        raise TrainingVisualError(
            f"raw screencap truncated: {len(data)} < {expected_bytes} bytes"
        )
    pixels = np.frombuffer(
        data,
        dtype=np.uint8,
        count=width * height * 4,
        offset=12,
    ).reshape(height, width, 4)
    if pixel_format == 1:  # RGBA_8888
        rgb = pixels[:, :, :3]
    else:  # BGRA_8888
        rgb = pixels[:, :, [2, 1, 0]]
    return np.ascontiguousarray(rgb)
