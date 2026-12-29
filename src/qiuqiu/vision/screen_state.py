"""Conservative offline screen-state baseline.

``ScreenObservation`` is a page-level visual observation keyed by a frame
timestamp. It is deliberately separate from ``WorldSnapshot``: this baseline
never fabricates entities, cells, coordinates, ``entity_uid`` or a game profile.
``ui_state`` is a conservative mapping from the recognized page:

* ``lobby`` -> ``GameUiState.LOBBY``
* ``modes`` / ``rules`` / ``settings`` / ``training_tab`` -> ``GameUiState.MENU``
* ``unknown`` -> ``GameUiState.UNKNOWN``

The classifier is an explainable color/layout rule baseline for clean E0
landscape screenshots (1920x1080 family). It rejects unsupported frame
geometry, requires margins above every threshold, and returns ``unknown`` for
no match, ambiguity or low confidence. It never reports ``alive``/``dead``/
``spectator`` because no in-match evidence exists yet.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Any, Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field

from qiuqiu.world.models import GameUiState

__all__ = [
    "BASELINE_VERSION",
    "DEFAULT_MIN_CONFIDENCE",
    "MAX_ASPECT_RATIO",
    "MIN_ASPECT_RATIO",
    "MIN_FRAME_HEIGHT",
    "MIN_FRAME_WIDTH",
    "ConservativeScreenStateClassifier",
    "ScreenObservation",
    "ScreenPage",
    "ScreenStateProvider",
    "ui_state_for_page",
]

BgrImage = NDArray[np.uint8]

BASELINE_VERSION = "m3c-color-layout-v1"
DEFAULT_MIN_CONFIDENCE = 0.60
MIN_FRAME_WIDTH = 640
MIN_FRAME_HEIGHT = 360
# 16:9 = 1.777...; the clean E0 baseline is landscape only.
MIN_ASPECT_RATIO = 1.68
MAX_ASPECT_RATIO = 1.87

# --- Explainable feature thresholds (all values measured on 0..1 RGB) ---
_SETTINGS_CREAM_MIN = 0.40
_SETTINGS_CENTER_CREAM_MIN = 0.60
_LOBBY_WARM_MIN = 0.35
_LOBBY_MEAN_RED_MIN = 0.45
_LOBBY_PALE_MAX = 0.12
_RULES_NAVY_MIN = 0.12
_RULES_CENTER_PALE_MIN = 0.55
_TAB_TEAL_MIN = 0.35
_TAB_MAX_MIN = 0.30
_TAB_DOMINANCE_MIN = 0.15
_TAB_NAVY_MAX = 0.12

# Region boxes are normalized (x0, x1, y0, y1) in the E0 landscape layout.
_CENTER_BOX = (0.20, 0.80, 0.22, 0.80)
_TAB_BOXES: dict[str, tuple[float, float, float, float]] = {
    "left": (0.10, 0.21, 0.025, 0.105),
    "middle": (0.23, 0.33, 0.025, 0.105),
    "right": (0.35, 0.47, 0.025, 0.105),
}

# Exact uint8/int16 equivalents of the explainable thresholds above. They
# were derived from the original float32 normalized comparisons and verified
# to produce identical masks/features on real and synthetic frames:
#   max > 0.72 -> max >= 184; max > 0.65 -> max >= 166;
#   max < 0.40 -> max <= 101 (float32(102)/255 == 0.40 is not < 0.40);
#   red/green > 0.30 -> >= 77; blue > 0.15 -> >= 39;
#   spread < 0.18 -> spread <= 45; spread < 0.25 -> spread <= 63;
#   a > b + 0.04 -> a-b >= 11; a > b + 0.03 -> a-b >= 8;
#   a > b + 0.06 -> a-b >= 16; a > b + 0.15 -> a-b >= 39;
#   a > b + 0.08 -> a-b >= 21.
_CHUNK_ROWS = 48
_BRIGHT_MAX_U8 = 184
_PALE_SPREAD_MAX_U8 = 45
_TAB_MAX_U8 = 166
_TAB_SPREAD_MAX_U8 = 63
_DARK_MAX_U8 = 101
_WARM_MIN_R_U8 = 77
_TEAL_MIN_G_U8 = 77
_NAVY_MIN_B_U8 = 39
_CREAM_RB_MIN = 11
_CREAM_GB_MIN = 8
_WARM_RG_MIN = 16
_WARM_RB_MIN = 39
_TEAL_GR_MIN = 21
_TEAL_BR_MIN = 8
_NAVY_BR_MIN = 21


class ScreenPage(str, Enum):
    LOBBY = "lobby"
    MODES = "modes"
    RULES = "rules"
    SETTINGS = "settings"
    TRAINING_TAB = "training_tab"
    UNKNOWN = "unknown"


_PAGE_TO_UI_STATE: dict[ScreenPage, GameUiState] = {
    ScreenPage.LOBBY: GameUiState.LOBBY,
    ScreenPage.MODES: GameUiState.MENU,
    ScreenPage.RULES: GameUiState.MENU,
    ScreenPage.SETTINGS: GameUiState.MENU,
    ScreenPage.TRAINING_TAB: GameUiState.MENU,
    ScreenPage.UNKNOWN: GameUiState.UNKNOWN,
}


def ui_state_for_page(page: ScreenPage) -> GameUiState:
    """Map a recognized page to the coarse ``GameUiState`` vocabulary."""
    return _PAGE_TO_UI_STATE[page]


class ScreenObservation(BaseModel):
    """Immutable visual page observation; no entity/UID/coordinate claims."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    timestamp_ms: float = Field(ge=0.0)
    ui_state: GameUiState
    page: ScreenPage = ScreenPage.UNKNOWN
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: dict[str, Any] = Field(default_factory=dict)

    @property
    def timestamp(self) -> float:
        """Alias in milliseconds, for callers that name the field ``timestamp``."""
        return self.timestamp_ms

    @property
    def is_unknown(self) -> bool:
        return self.ui_state is GameUiState.UNKNOWN and self.page is ScreenPage.UNKNOWN


@runtime_checkable
class ScreenStateProvider(Protocol):
    """Provider contract for frame-to-observation classification."""

    def observe(self, frame_bgr: BgrImage, timestamp_ms: float) -> ScreenObservation: ...


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _round(value: float) -> float:
    return round(float(value), 4)


def _box_bounds(
    height: int,
    width: int,
    box: tuple[float, float, float, float],
) -> tuple[int, int, int, int]:
    x0, x1, y0, y1 = box
    left = max(0, min(width, round(x0 * width)))
    right = max(0, min(width, round(x1 * width)))
    top = max(0, min(height, round(y0 * height)))
    bottom = max(0, min(height, round(y1 * height)))
    return top, bottom, left, right


def _region_fraction(
    mask: NDArray[np.bool_],
    box: tuple[float, float, float, float],
) -> float:
    height, width = mask.shape
    top, bottom, left, right = _box_bounds(height, width, box)
    region = mask[top:bottom, left:right]
    if region.size == 0:
        return 0.0
    return float(region.mean())


def _validate_timestamp(timestamp_ms: float) -> float:
    if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, (int, float)):
        raise TypeError("timestamp_ms must be a finite non-negative number")
    value = float(timestamp_ms)
    if not math.isfinite(value) or value < 0.0:
        raise ValueError("timestamp_ms must be a finite non-negative number")
    return value


class ConservativeScreenStateClassifier:
    """Explainable color/layout rule classifier with fail-closed confidence."""

    def __init__(self, *, min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> None:
        if (
            isinstance(min_confidence, bool)
            or not isinstance(min_confidence, (int, float))
            or not math.isfinite(float(min_confidence))
            or not 0.0 <= float(min_confidence) <= 1.0
        ):
            raise ValueError("min_confidence must be a finite number in [0, 1]")
        self.min_confidence = float(min_confidence)

    def _unknown(
        self,
        timestamp_ms: float,
        confidence: float,
        evidence: dict[str, Any],
    ) -> ScreenObservation:
        return ScreenObservation(
            timestamp_ms=timestamp_ms,
            ui_state=GameUiState.UNKNOWN,
            page=ScreenPage.UNKNOWN,
            confidence=_clamp01(confidence),
            evidence=evidence,
        )

    @staticmethod
    def _extract_features(image: BgrImage) -> dict[str, Any]:
        # Exact integer implementation of the original float32 masks. Channel
        # semantics are RGB; memory order is BGR. Processing in row chunks keeps
        # temporaries small/cache-friendly without changing any feature or
        # threshold; no downsampling or approximation is used.
        height, width = image.shape[:2]
        total_pixels = height * width
        blue_image = image[..., 0]
        green_image = image[..., 1]
        red_image = image[..., 2]
        center_top, center_bottom, center_left, center_right = _box_bounds(
            height, width, _CENTER_BOX
        )
        tab_bounds = {
            name: _box_bounds(height, width, box) for name, box in _TAB_BOXES.items()
        }

        chunk_rows = min(_CHUNK_ROWS, height)
        # Per-chunk uint32 accumulation is safe for all practical frames; use
        # uint64 when a chunk could otherwise exceed 2**32 - 1.
        sum_dtype = np.uint32 if width * chunk_rows * 255 < (1 << 32) else np.uint64
        bright_count = pale_count = cream_count = 0
        warm_count = teal_count = navy_count = 0
        center_pale_count = center_cream_count = 0
        sum_red = sum_green = sum_blue = 0

        for top in range(0, height, chunk_rows):
            bottom = min(height, top + chunk_rows)
            red = red_image[top:bottom]
            green = green_image[top:bottom]
            blue = blue_image[top:bottom]
            max_channel = np.maximum(np.maximum(red, green), blue)
            min_channel = np.minimum(np.minimum(red, green), blue)
            spread = max_channel - min_channel
            bright = max_channel >= _BRIGHT_MAX_U8
            pale = bright & (spread <= _PALE_SPREAD_MAX_U8)
            red_blue = np.subtract(red, blue, dtype=np.int16)
            red_green = np.subtract(red, green, dtype=np.int16)
            # green - blue >= 8 <=> green > blue + 7. The uint8 add can wrap
            # only for blue >= 249 where red-blue >= 11 is impossible; the
            # pale & red_blue >= 11 guard makes wrapped values irrelevant.
            cream = (
                pale
                & (red_blue >= _CREAM_RB_MIN)
                & (green > (blue + (_CREAM_GB_MIN - 1)))
            )
            warm = (
                (red_green >= _WARM_RG_MIN)
                & (red_blue >= _WARM_RB_MIN)
                & (red >= _WARM_MIN_R_U8)
            )
            teal = (
                (red_green <= -_TEAL_GR_MIN)
                & (red_blue <= -_TEAL_BR_MIN)
                & (green >= _TEAL_MIN_G_U8)
            )
            navy = (
                (red_blue <= -_NAVY_BR_MIN)
                & (max_channel <= _DARK_MAX_U8)
                & (blue >= _NAVY_MIN_B_U8)
            )
            bright_count += int(np.count_nonzero(bright))
            pale_count += int(np.count_nonzero(pale))
            cream_count += int(np.count_nonzero(cream))
            warm_count += int(np.count_nonzero(warm))
            teal_count += int(np.count_nonzero(teal))
            navy_count += int(np.count_nonzero(navy))
            sum_red += int(red.sum(dtype=sum_dtype))
            sum_green += int(green.sum(dtype=sum_dtype))
            sum_blue += int(blue.sum(dtype=sum_dtype))

            row_start = max(center_top, top)
            row_end = min(center_bottom, bottom)
            if row_start < row_end:
                local_start = row_start - top
                local_end = row_end - top
                center_pale_count += int(
                    np.count_nonzero(
                        pale[local_start:local_end, center_left:center_right]
                    )
                )
                center_cream_count += int(
                    np.count_nonzero(
                        cream[local_start:local_end, center_left:center_right]
                    )
                )

        def fraction(count: int, denominator: int) -> float:
            return _round(count / denominator) if denominator > 0 else 0.0

        center_area = max(0, center_bottom - center_top) * max(
            0, center_right - center_left
        )
        tab_fractions: dict[str, float] = {}
        for name, (top, bottom, left, right) in tab_bounds.items():
            area = max(0, bottom - top) * max(0, right - left)
            if area <= 0:
                tab_fractions[name] = 0.0
                continue
            red = red_image[top:bottom, left:right]
            green = green_image[top:bottom, left:right]
            blue = blue_image[top:bottom, left:right]
            max_channel = np.maximum(np.maximum(red, green), blue)
            min_channel = np.minimum(np.minimum(red, green), blue)
            spread = max_channel - min_channel
            tab_pale = (max_channel >= _TAB_MAX_U8) & (
                spread <= _TAB_SPREAD_MAX_U8
            )
            tab_fractions[name] = _round(float(np.count_nonzero(tab_pale)) / area)

        return {
            "mean_rgb": {
                "r": _round(sum_red / (total_pixels * 255.0)),
                "g": _round(sum_green / (total_pixels * 255.0)),
                "b": _round(sum_blue / (total_pixels * 255.0)),
            },
            "bright_fraction": fraction(bright_count, total_pixels),
            "pale_fraction": fraction(pale_count, total_pixels),
            "cream_fraction": fraction(cream_count, total_pixels),
            "center_pale_fraction": fraction(center_pale_count, center_area),
            "center_cream_fraction": fraction(center_cream_count, center_area),
            "warm_fraction": fraction(warm_count, total_pixels),
            "teal_fraction": fraction(teal_count, total_pixels),
            "navy_fraction": fraction(navy_count, total_pixels),
            "tab_pill_fractions": tab_fractions,
        }

    def _build_candidates(
        self, features: dict[str, Any]
    ) -> list[dict[str, Any]]:
        candidates: list[dict[str, Any]] = []

        def add_candidate(
            page: ScreenPage,
            rule: str,
            margins: dict[str, float],
        ) -> None:
            min_margin = max(0.0, min(margins.values()))
            score = min(0.98, 0.55 + 0.42 * min_margin)
            candidates.append(
                {
                    "page": page,
                    "rule": rule,
                    "margins": {key: _round(value) for key, value in margins.items()},
                    "min_margin": _round(min_margin),
                    "score": _round(score),
                }
            )

        cream = features["cream_fraction"]
        center_cream = features["center_cream_fraction"]
        if cream >= _SETTINGS_CREAM_MIN and center_cream >= _SETTINGS_CENTER_CREAM_MIN:
            add_candidate(
                ScreenPage.SETTINGS,
                "settings_pale_cream_panel",
                {
                    "cream_fraction": (cream - _SETTINGS_CREAM_MIN) / 0.25,
                    "center_cream_fraction": (
                        center_cream - _SETTINGS_CENTER_CREAM_MIN
                    )
                    / 0.20,
                },
            )

        warm = features["warm_fraction"]
        mean_red = features["mean_rgb"]["r"]
        pale = features["pale_fraction"]
        if warm >= _LOBBY_WARM_MIN and mean_red >= _LOBBY_MEAN_RED_MIN and pale <= _LOBBY_PALE_MAX:
            add_candidate(
                ScreenPage.LOBBY,
                "lobby_warm_fireplace",
                {
                    "warm_fraction": (warm - _LOBBY_WARM_MIN) / 0.20,
                    "mean_red": (mean_red - _LOBBY_MEAN_RED_MIN) / 0.10,
                    "non_pale": (_LOBBY_PALE_MAX - pale) / 0.08,
                },
            )

        navy = features["navy_fraction"]
        center_pale = features["center_pale_fraction"]
        if navy >= _RULES_NAVY_MIN and center_pale >= _RULES_CENTER_PALE_MIN:
            add_candidate(
                ScreenPage.RULES,
                "rules_navy_with_center_panel",
                {
                    "navy_fraction": (navy - _RULES_NAVY_MIN) / 0.10,
                    "center_pale_fraction": (
                        center_pale - _RULES_CENTER_PALE_MIN
                    )
                    / 0.25,
                },
            )

        teal = features["teal_fraction"]
        tabs = features["tab_pill_fractions"]
        tab_values = sorted(
            (
                ("left", tabs["left"]),
                ("middle", tabs["middle"]),
                ("right", tabs["right"]),
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        tab_max = tab_values[0][1]
        tab_second = tab_values[1][1]
        dominance = tab_max - tab_second
        if (
            teal >= _TAB_TEAL_MIN
            and tab_max >= _TAB_MAX_MIN
            and dominance >= _TAB_DOMINANCE_MIN
            and navy <= _TAB_NAVY_MAX
        ):
            selected_tab = tab_values[0][0]
            page = (
                ScreenPage.TRAINING_TAB
                if selected_tab == "right"
                else ScreenPage.MODES
            )
            add_candidate(
                page,
                f"mode_menu_{selected_tab}_tab_pill",
                {
                    "teal_fraction": (teal - _TAB_TEAL_MIN) / 0.20,
                    "tab_max_fraction": (tab_max - _TAB_MAX_MIN) / 0.20,
                    "tab_dominance": (dominance - _TAB_DOMINANCE_MIN) / 0.20,
                    "non_navy": (_TAB_NAVY_MAX - navy) / 0.08,
                },
            )

        return candidates

    def observe(self, frame_bgr: BgrImage, timestamp_ms: float) -> ScreenObservation:
        """Classify one BGR frame; never guesses beyond the calibrated baseline."""
        timestamp = _validate_timestamp(timestamp_ms)

        if not isinstance(frame_bgr, np.ndarray):
            return self._unknown(
                timestamp,
                0.0,
                {"reason": "invalid_frame", "detail": "frame_bgr must be a numpy.ndarray"},
            )
        if frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            return self._unknown(
                timestamp,
                0.0,
                {
                    "reason": "invalid_frame",
                    "detail": f"expected HxWx3 BGR, got shape {frame_bgr.shape}",
                },
            )
        if frame_bgr.dtype != np.uint8:
            return self._unknown(
                timestamp,
                0.0,
                {
                    "reason": "invalid_frame",
                    "detail": f"expected uint8 BGR, got {frame_bgr.dtype}",
                },
            )
        height, width = frame_bgr.shape[:2]
        if width < 1 or height < 1:
            return self._unknown(
                timestamp,
                0.0,
                {"reason": "invalid_frame", "detail": "empty frame"},
            )

        aspect_ratio = width / height
        if (
            width < MIN_FRAME_WIDTH
            or height < MIN_FRAME_HEIGHT
            or not MIN_ASPECT_RATIO <= aspect_ratio <= MAX_ASPECT_RATIO
        ):
            return self._unknown(
                timestamp,
                0.0,
                {
                    "reason": "unsupported_frame_geometry",
                    "detail": (
                        "baseline is calibrated only for the clean E0 landscape "
                        "16:9 frame family"
                    ),
                    "width": int(width),
                    "height": int(height),
                    "aspect_ratio": _round(aspect_ratio),
                },
            )

        features = self._extract_features(frame_bgr)
        candidates = self._build_candidates(features)
        base_evidence: dict[str, Any] = {
            "baseline_version": BASELINE_VERSION,
            "min_confidence": self.min_confidence,
            "features": features,
        }

        if not candidates:
            return self._unknown(
                timestamp,
                0.0,
                {**base_evidence, "reason": "no_rule_matched"},
            )

        candidates.sort(key=lambda item: (-item["score"], item["page"].value))
        best = candidates[0]
        if len(candidates) > 1 and best["score"] - candidates[1]["score"] < 0.10:
            return self._unknown(
                timestamp,
                best["score"],
                {
                    **base_evidence,
                    "reason": "ambiguous_rules",
                    "candidates": [
                        {
                            "page": item["page"].value,
                            "rule": item["rule"],
                            "score": item["score"],
                        }
                        for item in candidates
                    ],
                },
            )

        if best["score"] < self.min_confidence:
            return self._unknown(
                timestamp,
                best["score"],
                {
                    **base_evidence,
                    "reason": "below_confidence_threshold",
                    "best_candidate": best["page"].value,
                    "matched_rule": best["rule"],
                    "margins": best["margins"],
                },
            )

        page = best["page"]
        return ScreenObservation(
            timestamp_ms=timestamp,
            ui_state=ui_state_for_page(page),
            page=page,
            confidence=best["score"],
            evidence={
                **base_evidence,
                "reason": "rule_matched",
                "matched_rule": best["rule"],
                "margins": best["margins"],
                "min_margin": best["min_margin"],
            },
        )
