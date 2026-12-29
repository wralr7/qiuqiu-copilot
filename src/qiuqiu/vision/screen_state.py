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


def _region_fraction(
    mask: NDArray[np.bool_],
    box: tuple[float, float, float, float],
) -> float:
    height, width = mask.shape
    x0, x1, y0, y1 = box
    left = max(0, min(width, round(x0 * width)))
    right = max(0, min(width, round(x1 * width)))
    top = max(0, min(height, round(y0 * height)))
    bottom = max(0, min(height, round(y1 * height)))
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
        # Convert BGR uint8 to normalized RGB floats. Pixel colour semantics are
        # expressed in RGB below; array channels are b, g, r in memory order.
        pixels = image.astype(np.float32) / 255.0
        blue = pixels[..., 0]
        green = pixels[..., 1]
        red = pixels[..., 2]

        max_channel = np.maximum(np.maximum(red, green), blue)
        min_channel = np.minimum(np.minimum(red, green), blue)
        spread = max_channel - min_channel

        bright = max_channel > 0.72
        low_sat = spread < 0.18
        pale = bright & low_sat
        cream = pale & (red > blue + 0.04) & (green > blue + 0.03)
        warm = (red > green + 0.06) & (red > blue + 0.15) & (red > 0.30)
        teal = (green > red + 0.08) & (blue > red + 0.03) & (green > 0.30)
        navy = (blue > red + 0.08) & (max_channel < 0.40) & (blue > 0.15)
        tab_pale = (max_channel > 0.65) & (spread < 0.25)

        tab_fractions = {
            name: _round(_region_fraction(tab_pale, box))
            for name, box in _TAB_BOXES.items()
        }
        return {
            "mean_rgb": {
                "r": _round(float(red.mean())),
                "g": _round(float(green.mean())),
                "b": _round(float(blue.mean())),
            },
            "bright_fraction": _round(float(bright.mean())),
            "pale_fraction": _round(float(pale.mean())),
            "cream_fraction": _round(float(cream.mean())),
            "center_pale_fraction": _round(_region_fraction(pale, _CENTER_BOX)),
            "center_cream_fraction": _round(_region_fraction(cream, _CENTER_BOX)),
            "warm_fraction": _round(float(warm.mean())),
            "teal_fraction": _round(float(teal.mean())),
            "navy_fraction": _round(float(navy.mean())),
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
