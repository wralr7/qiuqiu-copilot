"""Conservative offline phone HUD/result/other classifier and gate (M6G).

Scope and safety:

* Offline/read-only vision helper for the physical phone's landscape
  ``2712x1220`` effective frame (scrcpy video is ``2712x1224`` with 2 rows of
  top and bottom padding; callers must crop rows ``[2, 1222)`` or use
  ``crop_phone_video_frame`` / ``observe_video_frame``; other geometries are
  rejected, never resized).
* It never accesses a device, emulator, ADB, network, socket, subprocess, LLM
  or action executor. It does not modify input frames and returns no raw
  image, UID, nickname, entity coordinates, mode, weight/score or rank.
* Fixed-region, explainable colour/layout rules were calibrated from the
  ignored M6F/M6I phone captures. Rule priority is fail-closed: death/revive/
  spectator overlay (M6J P0 fix) is checked first, then result/overlay, then
  HUD, because both overlays can leave the HUD minimap/shield/mic chrome
  visible underneath. Only a high-confidence ``IN_MATCH_HUD`` frame can open
  the HUD gate. Invalid geometry/frame/timestamp, low confidence, unknown,
  revive/death/spectator overlay, result/overlay, loading/menu and
  stale/future/duplicate/regressed-clock inputs are blocked.
* ``PhoneMatchStateGate.allowed=True`` is only a read-only HUD page-gate signal;
  it is not an action permission and produces no touch/key/action. The gate
  never caches a previous state/observation (only last-seen clock numbers for
  duplicate/regression checks).
* Calibrated on one real phone classic match/session and one result screenshot;
  this is not evidence of generalization to other modes, skins, themes,
  resolutions, rotations, runtime versions or late-game overlay variants.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Any, Protocol, runtime_checkable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "PHONE_HEIGHT",
    "PHONE_PAD_BOTTOM_ROWS",
    "PHONE_PAD_TOP_ROWS",
    "PHONE_VIDEO_HEIGHT",
    "PHONE_WIDTH",
    "PhoneFrameError",
    "PhoneMatchGateReason",
    "PhoneMatchGateResult",
    "PhoneMatchStateClassifier",
    "PhoneMatchStateConfig",
    "PhoneMatchStateGate",
    "PhoneMatchStateObservation",
    "PhoneMatchStateProvider",
    "PhoneMatchStateReason",
    "PhoneMatchUiState",
    "crop_phone_video_frame",
]

PHONE_WIDTH = 2712
PHONE_HEIGHT = 1220
PHONE_VIDEO_HEIGHT = 1224
PHONE_PAD_TOP_ROWS = 2
PHONE_PAD_BOTTOM_ROWS = 2

# Normalized-to-phone-frame pixel boxes (x0, x1, y0, y1) on the effective
# 2712x1220 landscape frame (top-left origin). These avoid the centre playfield
# and only read HUD/overlay chrome regions.
_MINIMAP_BOX = (2170, 2660, 90, 560)
_SHIELD_BOX = (80, 350, 20, 100)
_MIC_BOX = (110, 250, 110, 330)
_REMAIN_BOX = (2240, 2560, 10, 80)
_RESULT_PANEL_BOX = (420, 2100, 200, 930)
_RESULT_TITLE_BOX = (850, 1900, 40, 160)
_RESULT_RANK_BOX = (1050, 1700, 500, 740)
_LOADING_CENTER_BOX = (1050, 1700, 500, 740)
_REVIVE_TITLE_BOX = (400, 2100, 120, 480)
_REVIVE_SUBTEXT_BOX = (900, 1900, 330, 410)
_FULL_FRAME_STRIDE = 8


class PhoneFrameError(ValueError):
    """Explicit crop/geometry contract error for phone raw video frames."""


class PhoneMatchUiState(str, Enum):
    """Conservative phone match UI vocabulary."""

    IN_MATCH_HUD = "in_match_hud"
    RESULT_OR_OVERLAY = "result_or_overlay"
    REVIVE_OR_DEAD_OVERLAY = "revive_or_dead_overlay"
    LOADING_OR_MENU = "loading_or_menu"
    UNKNOWN = "unknown"


class PhoneMatchStateReason(str, Enum):
    """Reason for a phone match-state observation."""

    HUD_LAYOUT_MATCHED = "hud_layout_matched"
    RESULT_PANEL_MATCHED = "result_panel_matched"
    REVIVE_OR_DEAD_OVERLAY_MATCHED = "revive_or_dead_overlay_matched"
    QUEUE_OR_MENU_MATCHED = "queue_or_menu_matched"
    LOADING_SCREEN_MATCHED = "loading_screen_matched"
    NO_RULE_MATCHED = "no_rule_matched"
    LOW_CONFIDENCE = "low_confidence"
    INVALID_FRAME = "invalid_frame"
    UNSUPPORTED_FRAME_GEOMETRY = "unsupported_frame_geometry"
    INVALID_TIMESTAMP = "invalid_timestamp"


class PhoneMatchGateReason(str, Enum):
    """Fail-closed phone HUD gate decision reason."""

    OK = "ok"
    INVALID_INPUT = "invalid_input"
    INVALID_NOW_MS = "invalid_now_ms"
    INVALID_TIMESTAMP_MS = "invalid_timestamp_ms"
    DUPLICATE_TIMESTAMP = "duplicate_timestamp"
    TIMESTAMP_REGRESSION = "timestamp_regression"
    CLOCK_REGRESSION = "clock_regression"
    STALE = "stale"
    FUTURE = "future"
    UNSUPPORTED_FRAME_GEOMETRY = "unsupported_frame_geometry"
    LOW_CONFIDENCE = "low_confidence"
    UNKNOWN_MATCH_STATE = "unknown_match_state"
    NOT_IN_MATCH_HUD = "not_in_match_hud"
    CLASSIFIER_ERROR = "classifier_error"
    INVALID_OBSERVATION = "invalid_observation"
    OBSERVATION_MISMATCH = "observation_mismatch"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite_number(value: Any) -> float:
    if not _is_number(value):
        raise ValueError("must be a finite number")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("must be a finite number")
    return converted


def _valid_timestamp(value: Any) -> float | None:
    if not _is_number(value):
        return None
    converted = float(value)
    if not math.isfinite(converted) or converted < 0.0:
        return None
    return converted


def _threshold_ratio(value: float, threshold: float) -> float:
    if threshold <= 0.0:
        return math.inf
    return value / threshold


def _confidence_from_margin(margin: float) -> float:
    if not math.isfinite(margin):
        return 1.0
    if margin < 1.0:
        return 0.0
    return round(max(0.0, min(1.0, 1.0 - 0.5 / margin)), 6)


class PhoneMatchStateConfig(BaseModel):
    """Explicit configurable phone rule thresholds (all fractions in [0, 1])."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    min_confidence: float = 0.60
    min_result_panel_blue: float = 0.70
    min_result_title_white: float = 0.09
    min_result_rank_white: float = 0.03
    min_revive_title_green: float = 0.006
    min_revive_subtext_white: float = 0.02
    max_revive_bright_green: float = 0.48
    min_hud_minimap_green: float = 0.007
    min_hud_minimap_dark_green: float = 0.004
    min_hud_shield_white: float = 0.025
    min_hud_mic_white: float = 0.05
    min_hud_remain_white: float = 0.02
    min_other_bright_green: float = 0.48
    min_loading_dark: float = 0.78
    min_loading_center_white: float = 0.015
    max_loading_remain_white: float = 0.02
    max_loading_shield_white: float = 0.01

    @field_validator("*", mode="before")
    @classmethod
    def _convert_numbers(cls, value: Any) -> float:
        return _finite_number(value)

    @model_validator(mode="after")
    def _check_fractions(self) -> PhoneMatchStateConfig:
        for name in type(self).model_fields:
            value = getattr(self, name)
            if value < 0.0 or value > 1.0:
                raise ValueError(f"{name} must be within [0, 1]")
        return self


class PhoneMatchStateObservation(BaseModel):
    """Immutable phone match-state observation with explainable features."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    timestamp_ms: float = Field(ge=0.0)
    state: PhoneMatchUiState
    confidence: float = Field(ge=0.0, le=1.0)
    reason: PhoneMatchStateReason
    evidence: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_known(self) -> bool:
        return self.state is not PhoneMatchUiState.UNKNOWN

    @property
    def is_in_match_hud(self) -> bool:
        return self.state is PhoneMatchUiState.IN_MATCH_HUD


@runtime_checkable
class PhoneMatchStateProvider(Protocol):
    """Provider contract for phone frame-to-state classification."""

    def observe(
        self, frame_bgr: Any, timestamp_ms: float
    ) -> PhoneMatchStateObservation: ...


def crop_phone_video_frame(frame_bgr: Any) -> np.ndarray:
    """Crop a raw 2712x1224 scrcpy frame to effective rows [2, 1222).

    The returned array is a read-only-by-convention view with shape
    ``(1220, 2712, 3)`` (HxWx3 BGR uint8). Non-2712x1224 inputs raise
    ``PhoneFrameError``; nothing is resized or padded.
    """

    if (
        not isinstance(frame_bgr, np.ndarray)
        or frame_bgr.dtype != np.uint8
        or frame_bgr.ndim != 3
        or frame_bgr.shape[2] != 3
    ):
        raise PhoneFrameError("frame_bgr must be a uint8 HxWx3 BGR numpy array")
    if frame_bgr.shape[0] != PHONE_VIDEO_HEIGHT or frame_bgr.shape[1] != PHONE_WIDTH:
        raise PhoneFrameError(
            "raw phone video frame must be 2712x1224 (HxW) before cropping"
        )
    start = PHONE_PAD_TOP_ROWS
    return frame_bgr[start : start + PHONE_HEIGHT]


def _white_fraction(
    frame_bgr: np.ndarray,
    box: tuple[int, int, int, int],
    *,
    min_level: int,
) -> float:
    x0, x1, y0, y1 = box
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (blue >= min_level) & (green >= min_level) & (red >= min_level)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _minimap_green_fraction(frame_bgr: np.ndarray) -> float:
    x0, x1, y0, y1 = _MINIMAP_BOX
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (green >= 110) & ((green - red) >= 35) & ((green - blue) >= 35)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _minimap_dark_green_fraction(frame_bgr: np.ndarray) -> float:
    x0, x1, y0, y1 = _MINIMAP_BOX
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (
        (green >= 35)
        & (green < 140)
        & ((green - red) >= 12)
        & ((green - blue) >= 12)
    )
    return float(np.count_nonzero(mask)) / float(mask.size)


def _result_panel_blue_fraction(frame_bgr: np.ndarray) -> float:
    x0, x1, y0, y1 = _RESULT_PANEL_BOX
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (blue >= 70) & ((blue - red) >= 25) & ((blue - green) >= 5)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _revive_title_green_fraction(frame_bgr: np.ndarray) -> float:
    x0, x1, y0, y1 = _REVIVE_TITLE_BOX
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (green >= 150) & ((green - red) >= 70) & ((green - blue) >= 60)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _full_frame_fractions(frame_bgr: np.ndarray) -> tuple[float, float]:
    sample = frame_bgr[::_FULL_FRAME_STRIDE, ::_FULL_FRAME_STRIDE].astype(np.int16)
    blue = sample[..., 0]
    green = sample[..., 1]
    red = sample[..., 2]
    bright_mask = (green >= 120) & ((green - red) >= 25) & ((green - blue) >= 5)
    dark_mask = green < 70
    total = float(bright_mask.size)
    return (
        float(np.count_nonzero(bright_mask)) / total,
        float(np.count_nonzero(dark_mask)) / total,
    )


def _extract_features(frame_bgr: np.ndarray) -> dict[str, float]:
    bright_green, dark = _full_frame_fractions(frame_bgr)
    return {
        "minimap_green_fraction": _minimap_green_fraction(frame_bgr),
        "minimap_dark_green_fraction": _minimap_dark_green_fraction(frame_bgr),
        "shield_white_fraction": _white_fraction(
            frame_bgr, _SHIELD_BOX, min_level=170
        ),
        "mic_white_fraction": _white_fraction(frame_bgr, _MIC_BOX, min_level=170),
        "remain_white_fraction": _white_fraction(
            frame_bgr, _REMAIN_BOX, min_level=150
        ),
        "result_panel_blue_fraction": _result_panel_blue_fraction(frame_bgr),
        "result_title_white_fraction": _white_fraction(
            frame_bgr, _RESULT_TITLE_BOX, min_level=180
        ),
        "result_rank_bright_fraction": _white_fraction(
            frame_bgr, _RESULT_RANK_BOX, min_level=150
        ),
        "revive_title_green_fraction": _revive_title_green_fraction(frame_bgr),
        "revive_subtext_white_fraction": _white_fraction(
            frame_bgr, _REVIVE_SUBTEXT_BOX, min_level=200
        ),
        "loading_center_white_fraction": _white_fraction(
            frame_bgr, _LOADING_CENTER_BOX, min_level=170
        ),
        "full_bright_green_fraction": bright_green,
        "full_dark_fraction": dark,
    }


def _rounded_evidence(features: dict[str, float]) -> dict[str, float]:
    return {key: round(float(value), 4) for key, value in features.items()}


class PhoneMatchStateClassifier:
    """Fixed-region conservative rule classifier for 2712x1220 phone frames."""

    def __init__(
        self,
        config: PhoneMatchStateConfig | None = None,
        *,
        min_confidence: float | None = None,
    ) -> None:
        if config is None:
            resolved = PhoneMatchStateConfig()
        elif isinstance(config, PhoneMatchStateConfig):
            resolved = config
        else:
            raise TypeError("config must be a PhoneMatchStateConfig or None")
        if min_confidence is not None:
            payload = resolved.model_dump()
            payload["min_confidence"] = min_confidence
            resolved = PhoneMatchStateConfig.model_validate(payload)
        self._config = resolved

    @property
    def config(self) -> PhoneMatchStateConfig:
        return self._config

    @staticmethod
    def _unknown(
        timestamp_ms: float,
        reason: PhoneMatchStateReason,
        evidence: dict[str, Any],
    ) -> PhoneMatchStateObservation:
        return PhoneMatchStateObservation(
            timestamp_ms=timestamp_ms,
            state=PhoneMatchUiState.UNKNOWN,
            confidence=0.0,
            reason=reason,
            evidence=evidence,
        )

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> PhoneMatchStateObservation:
        """Classify one effective 2712x1220 BGR frame; failures fail closed."""

        valid_timestamp = _valid_timestamp(timestamp_ms)
        if not isinstance(frame_bgr, np.ndarray):
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                PhoneMatchStateReason.INVALID_FRAME,
                {"detail": "frame_bgr must be a numpy.ndarray"},
            )
        if (
            frame_bgr.dtype != np.uint8
            or frame_bgr.ndim != 3
            or frame_bgr.shape[2] != 3
        ):
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                PhoneMatchStateReason.INVALID_FRAME,
                {
                    "frame_shape": [int(part) for part in frame_bgr.shape],
                    "frame_dtype": str(frame_bgr.dtype),
                },
            )
        if frame_bgr.shape[0] != PHONE_HEIGHT or frame_bgr.shape[1] != PHONE_WIDTH:
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY,
                {
                    "frame_shape": [
                        int(frame_bgr.shape[0]),
                        int(frame_bgr.shape[1]),
                    ]
                },
            )
        if valid_timestamp is None:
            return self._unknown(
                0.0,
                PhoneMatchStateReason.INVALID_TIMESTAMP,
                {"detail": "timestamp_ms must be a finite non-negative number"},
            )

        features = _extract_features(frame_bgr)
        config = self._config
        panel_blue = features["result_panel_blue_fraction"]
        title_white = features["result_title_white_fraction"]
        rank_bright = features["result_rank_bright_fraction"]
        revive_green = features["revive_title_green_fraction"]
        revive_subtext = features["revive_subtext_white_fraction"]
        mini_green = features["minimap_green_fraction"]
        mini_dark = features["minimap_dark_green_fraction"]
        shield = features["shield_white_fraction"]
        mic = features["mic_white_fraction"]
        remain = features["remain_white_fraction"]
        bright_green = features["full_bright_green_fraction"]
        dark = features["full_dark_fraction"]
        center_white = features["loading_center_white_fraction"]

        candidate: PhoneMatchUiState | None = None
        candidate_reason: PhoneMatchStateReason | None = None
        margin: float | None = None
        evidence = _rounded_evidence(features)

        # 1) Death / revive / spectator overlay first (M6J P0): the revive
        #    banner is drawn over the game while the HUD minimap/shield/mic
        #    remain visible, so it must be rejected before the HUD branch.
        if (
            revive_green >= config.min_revive_title_green
            and revive_subtext >= config.min_revive_subtext_white
            and bright_green < config.max_revive_bright_green
        ):
            candidate = PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY
            candidate_reason = (
                PhoneMatchStateReason.REVIVE_OR_DEAD_OVERLAY_MATCHED
            )
            margin = min(
                _threshold_ratio(
                    revive_green, config.min_revive_title_green
                ),
                _threshold_ratio(
                    revive_subtext, config.min_revive_subtext_white
                ),
            )

        # 2) Result/overlay next (can also overlap HUD chrome).
        if (
            candidate is None
            and
            panel_blue >= config.min_result_panel_blue
            and title_white >= config.min_result_title_white
            and rank_bright >= config.min_result_rank_white
        ):
            candidate = PhoneMatchUiState.RESULT_OR_OVERLAY
            candidate_reason = PhoneMatchStateReason.RESULT_PANEL_MATCHED
            margin = min(
                _threshold_ratio(panel_blue, config.min_result_panel_blue),
                _threshold_ratio(title_white, config.min_result_title_white),
                _threshold_ratio(rank_bright, config.min_result_rank_white),
            )

        # 3) Live HUD: minimap green + dark-green interior + shield/mic/remain.
        if candidate is None and (
            mini_green >= config.min_hud_minimap_green
            and mini_dark >= config.min_hud_minimap_dark_green
            and shield >= config.min_hud_shield_white
            and mic >= config.min_hud_mic_white
            and remain >= config.min_hud_remain_white
        ):
            candidate = PhoneMatchUiState.IN_MATCH_HUD
            candidate_reason = PhoneMatchStateReason.HUD_LAYOUT_MATCHED
            margin = min(
                _threshold_ratio(mini_green, config.min_hud_minimap_green),
                _threshold_ratio(mini_dark, config.min_hud_minimap_dark_green),
                _threshold_ratio(shield, config.min_hud_shield_white),
                _threshold_ratio(mic, config.min_hud_mic_white),
                _threshold_ratio(remain, config.min_hud_remain_white),
            )

        # 4) Full-screen bright green queue/matching screen.
        if candidate is None and bright_green >= config.min_other_bright_green:
            candidate = PhoneMatchUiState.LOADING_OR_MENU
            candidate_reason = PhoneMatchStateReason.QUEUE_OR_MENU_MATCHED
            margin = _threshold_ratio(
                bright_green, config.min_other_bright_green
            )

        # 5) Dark loading screen with white centre spinner/text and no HUD
        #    chrome (negative guards keep HUD frames out of this branch).
        if (
            candidate is None
            and dark >= config.min_loading_dark
            and center_white >= config.min_loading_center_white
            and remain <= config.max_loading_remain_white
            and shield <= config.max_loading_shield_white
        ):
            candidate = PhoneMatchUiState.LOADING_OR_MENU
            candidate_reason = PhoneMatchStateReason.LOADING_SCREEN_MATCHED
            margin = min(
                _threshold_ratio(dark, config.min_loading_dark),
                _threshold_ratio(center_white, config.min_loading_center_white),
            )

        if candidate is None or candidate_reason is None or margin is None:
            return self._unknown(
                valid_timestamp,
                PhoneMatchStateReason.NO_RULE_MATCHED,
                evidence,
            )

        confidence = _confidence_from_margin(margin)
        if confidence < config.min_confidence:
            evidence["candidate_state"] = candidate.value
            return self._unknown(
                valid_timestamp,
                PhoneMatchStateReason.LOW_CONFIDENCE,
                evidence,
            )

        return PhoneMatchStateObservation(
            timestamp_ms=valid_timestamp,
            state=candidate,
            confidence=confidence,
            reason=candidate_reason,
            evidence=evidence,
        )

    def observe_video_frame(
        self, frame_bgr: Any, timestamp_ms: float
    ) -> PhoneMatchStateObservation:
        """Crop a raw 2712x1224 scrcpy frame (rows 2..1221) and classify it."""

        valid_timestamp = _valid_timestamp(timestamp_ms)
        if not isinstance(frame_bgr, np.ndarray):
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                PhoneMatchStateReason.INVALID_FRAME,
                {"detail": "frame_bgr must be a numpy.ndarray"},
            )
        if (
            frame_bgr.dtype != np.uint8
            or frame_bgr.ndim != 3
            or frame_bgr.shape[2] != 3
        ):
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                PhoneMatchStateReason.INVALID_FRAME,
                {
                    "frame_shape": [int(part) for part in frame_bgr.shape],
                    "frame_dtype": str(frame_bgr.dtype),
                },
            )
        if frame_bgr.shape[0] != PHONE_VIDEO_HEIGHT or frame_bgr.shape[1] != PHONE_WIDTH:
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY,
                {
                    "frame_shape": [
                        int(frame_bgr.shape[0]),
                        int(frame_bgr.shape[1]),
                    ]
                },
            )
        effective = frame_bgr[
            PHONE_PAD_TOP_ROWS : PHONE_PAD_TOP_ROWS + PHONE_HEIGHT
        ]
        return self.observe(effective, timestamp_ms)


class PhoneMatchGateResult(BaseModel):
    """Fail-closed phone HUD gate result; ``allowed`` is a gate signal only."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    allowed: bool = False
    state: PhoneMatchUiState = PhoneMatchUiState.UNKNOWN
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: PhoneMatchGateReason = PhoneMatchGateReason.INVALID_INPUT
    timestamp_ms: float | None = Field(default=None, ge=0.0)
    frame_age_ms: float | None = None
    observation: PhoneMatchStateObservation | None = None

    @property
    def hud_gate_open(self) -> bool:
        return self.allowed


def _blocked_gate(
    reason: PhoneMatchGateReason,
    *,
    timestamp_ms: float | None = None,
    frame_age_ms: float | None = None,
) -> PhoneMatchGateResult:
    return PhoneMatchGateResult(
        allowed=False,
        state=PhoneMatchUiState.UNKNOWN,
        confidence=0.0,
        reason=reason,
        timestamp_ms=timestamp_ms,
        frame_age_ms=frame_age_ms,
        observation=None,
    )


class PhoneMatchStateGate:
    """Read-only fail-closed gate for phone HUD state (never emits actions)."""

    def __init__(
        self,
        *,
        config: PhoneMatchStateConfig | None = None,
        max_age_ms: int = 500,
        classifier: PhoneMatchStateProvider | None = None,
    ) -> None:
        if config is None:
            resolved = PhoneMatchStateConfig()
        elif isinstance(config, PhoneMatchStateConfig):
            resolved = config
        else:
            raise TypeError("config must be a PhoneMatchStateConfig or None")
        if type(max_age_ms) is not int or max_age_ms < 0:
            raise ValueError("max_age_ms must be an integer >= 0")
        if classifier is None:
            classifier = PhoneMatchStateClassifier(resolved)
        elif not callable(getattr(classifier, "observe", None)):
            raise TypeError(
                "classifier must implement observe(frame_bgr, timestamp_ms)"
            )
        self._config = resolved
        self._max_age_ms = max_age_ms
        self._classifier = classifier
        self._last_timestamp_ms: float | None = None
        self._last_now_ms: float | None = None

    @property
    def config(self) -> PhoneMatchStateConfig:
        return self._config

    @property
    def max_age_ms(self) -> int:
        return self._max_age_ms

    def reset(self) -> None:
        """Reset clock monotonicity bookkeeping (never caches any state)."""

        self._last_timestamp_ms = None
        self._last_now_ms = None

    def _prepare_clock(
        self,
        timestamp_ms: Any,
        now_ms: float,
    ) -> tuple[float | None, float | None, PhoneMatchGateResult | None]:
        timestamp = _valid_timestamp(timestamp_ms)
        if timestamp is None:
            return None, None, _blocked_gate(PhoneMatchGateReason.INVALID_TIMESTAMP_MS)
        age = now_ms - timestamp
        if self._last_timestamp_ms is not None:
            if math.isclose(
                timestamp,
                self._last_timestamp_ms,
                rel_tol=0.0,
                abs_tol=1e-6,
            ):
                return (
                    timestamp,
                    age,
                    _blocked_gate(
                        PhoneMatchGateReason.DUPLICATE_TIMESTAMP,
                        timestamp_ms=timestamp,
                        frame_age_ms=age,
                    ),
                )
            if timestamp < self._last_timestamp_ms:
                return (
                    timestamp,
                    age,
                    _blocked_gate(
                        PhoneMatchGateReason.TIMESTAMP_REGRESSION,
                        timestamp_ms=timestamp,
                        frame_age_ms=age,
                    ),
                )
        if self._last_now_ms is not None and now_ms < self._last_now_ms:
            return (
                timestamp,
                age,
                _blocked_gate(
                    PhoneMatchGateReason.CLOCK_REGRESSION,
                    timestamp_ms=timestamp,
                    frame_age_ms=age,
                ),
            )
        # Advance clock bookkeeping for every structurally valid monotonic call;
        # no observation/state is stored or reused.
        self._last_timestamp_ms = timestamp
        self._last_now_ms = now_ms
        if age < 0.0:
            return (
                timestamp,
                age,
                _blocked_gate(
                    PhoneMatchGateReason.FUTURE,
                    timestamp_ms=timestamp,
                    frame_age_ms=age,
                ),
            )
        if age > float(self._max_age_ms):
            return (
                timestamp,
                age,
                _blocked_gate(
                    PhoneMatchGateReason.STALE,
                    timestamp_ms=timestamp,
                    frame_age_ms=age,
                ),
            )
        return timestamp, age, None

    def evaluate_observation(
        self,
        observation: PhoneMatchStateObservation,
        *,
        now_ms: float,
    ) -> PhoneMatchGateResult:
        """Gate one explicit phone observation + local ``now_ms``."""

        now = _valid_timestamp(now_ms)
        if now is None:
            return _blocked_gate(PhoneMatchGateReason.INVALID_NOW_MS)
        if not isinstance(observation, PhoneMatchStateObservation):
            return _blocked_gate(PhoneMatchGateReason.INVALID_OBSERVATION)
        timestamp, age, failure = self._prepare_clock(
            observation.timestamp_ms, now
        )
        if failure is not None:
            return failure
        assert timestamp is not None and age is not None
        return self._gate_observation(observation, timestamp, age)

    def evaluate_frame(
        self,
        frame_bgr: Any,
        *,
        timestamp_ms: float,
        now_ms: float,
    ) -> PhoneMatchGateResult:
        """Classify one effective 2712x1220 frame then gate it."""

        now = _valid_timestamp(now_ms)
        if now is None:
            return _blocked_gate(PhoneMatchGateReason.INVALID_NOW_MS)
        timestamp, age, failure = self._prepare_clock(timestamp_ms, now)
        if failure is not None:
            return failure
        assert timestamp is not None and age is not None
        return self._classify_and_gate(frame_bgr, timestamp, age)

    def evaluate_video_frame(
        self,
        frame_bgr: Any,
        *,
        timestamp_ms: float,
        now_ms: float,
    ) -> PhoneMatchGateResult:
        """Crop one raw 2712x1224 scrcpy frame (rows 2..1221) then gate it."""

        now = _valid_timestamp(now_ms)
        if now is None:
            return _blocked_gate(PhoneMatchGateReason.INVALID_NOW_MS)
        timestamp, age, failure = self._prepare_clock(timestamp_ms, now)
        if failure is not None:
            return failure
        assert timestamp is not None and age is not None
        try:
            effective = crop_phone_video_frame(frame_bgr)
        except PhoneFrameError:
            return _blocked_gate(
                PhoneMatchGateReason.UNSUPPORTED_FRAME_GEOMETRY,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return self._classify_and_gate(effective, timestamp, age)

    def _classify_and_gate(
        self,
        frame_bgr: Any,
        timestamp: float,
        age: float,
    ) -> PhoneMatchGateResult:
        try:
            observation = self._classifier.observe(frame_bgr, timestamp)
        except Exception:  # noqa: BLE001 - classifier failures fail closed
            return _blocked_gate(
                PhoneMatchGateReason.CLASSIFIER_ERROR,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if not isinstance(observation, PhoneMatchStateObservation):
            return _blocked_gate(
                PhoneMatchGateReason.INVALID_OBSERVATION,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if not math.isclose(
            float(observation.timestamp_ms),
            timestamp,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            return _blocked_gate(
                PhoneMatchGateReason.OBSERVATION_MISMATCH,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return self._gate_observation(observation, timestamp, age)

    def _gate_observation(
        self,
        observation: PhoneMatchStateObservation,
        timestamp: float,
        age: float,
    ) -> PhoneMatchGateResult:
        if observation.reason is PhoneMatchStateReason.UNSUPPORTED_FRAME_GEOMETRY:
            return _blocked_gate(
                PhoneMatchGateReason.UNSUPPORTED_FRAME_GEOMETRY,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.reason is PhoneMatchStateReason.LOW_CONFIDENCE:
            return _blocked_gate(
                PhoneMatchGateReason.LOW_CONFIDENCE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.state is PhoneMatchUiState.UNKNOWN:
            return _blocked_gate(
                PhoneMatchGateReason.UNKNOWN_MATCH_STATE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.state is not PhoneMatchUiState.IN_MATCH_HUD:
            return _blocked_gate(
                PhoneMatchGateReason.NOT_IN_MATCH_HUD,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.confidence < self._config.min_confidence:
            return _blocked_gate(
                PhoneMatchGateReason.LOW_CONFIDENCE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.reason is not PhoneMatchStateReason.HUD_LAYOUT_MATCHED:
            return _blocked_gate(
                PhoneMatchGateReason.UNKNOWN_MATCH_STATE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return PhoneMatchGateResult(
            allowed=True,
            state=PhoneMatchUiState.IN_MATCH_HUD,
            confidence=observation.confidence,
            reason=PhoneMatchGateReason.OK,
            timestamp_ms=timestamp,
            frame_age_ms=age,
            observation=observation,
        )
