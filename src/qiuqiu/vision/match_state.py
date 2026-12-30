"""Conservative real-match HUD / result / other state classifier (M6B).

Scope and safety:

* Offline/read-only vision helper only; it never accesses a device, emulator,
  ADB, network, socket, subprocess, LLM or action executor.
* Fixed-region, explainable color/layout rules derived from the ignored M6A
  run3 real-match frames (1920x1080 / 0 rotation, clean E0 runtime). No model
  weights, no image decoding here, no raw image is retained or returned.
* Rule priority is fail-closed: result/overlay is checked before HUD because
  the M6A result overlay still shows the HUD background underneath. Only a
  high-confidence ``IN_MATCH_HUD`` frame can open the HUD gate; stale, future,
  rejected, unknown, low-confidence, result/overlay and menu/loading frames
  become ``UNKNOWN`` / blocked. The gate produces a boolean/result only and
  never sends input or creates actions.
* One short real match (single-player 极限大逃杀, one skin/theme) is the only
  calibration sample; this is not evidence of generalization to other modes,
  skins, themes, resolutions or runtime versions.

M6A feature observations (all 1774 decoded frames, recorder-relative):
HUD frames show a bright green minimap border rectangle (x≈1514-1903,
y≈82-471) around a dark-green interior, plus top-left shield/mic regions;
queue screens are bright green across the full frame with a non-dark
interior; result overlay/stable screens show a large white title band at
top-center (and gold rank text in the stable panel), while HUD's white title
band is tiny. Thresholds are deliberately conservative; see the M6B bench
JSON and workstream document for measured distributions.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Any, Protocol, runtime_checkable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from qiuqiu.vision.live_state import LiveFrameReason, LiveVisionFrameResult
from qiuqiu.vision.screen_state import ScreenObservation, ScreenPage
from qiuqiu.world.models import GameUiState

__all__ = [
    "EXPECTED_HEIGHT",
    "EXPECTED_WIDTH",
    "ConservativeMatchStateClassifier",
    "MatchGateReason",
    "MatchStateConfig",
    "MatchStateGate",
    "MatchStateGateResult",
    "MatchStateObservation",
    "MatchStateProvider",
    "MatchStateReason",
    "MatchUiState",
]

EXPECTED_WIDTH = 1920
EXPECTED_HEIGHT = 1080

# Fixed absolute-pixel regions for 1920x1080 / 0 rotation M6A/E0 frames.
# Boxes are (x0, x1, y0, y1); all are half-open slices [y0:y1, x0:x1].
_TOP_BAND = (300, 1650, 20, 160)
_RANK_GOLD_BOX = (1120, 1480, 260, 400)
_MINIMAP_BORDER_BOXES: tuple[tuple[int, int, int, int], ...] = (
    (1510, 1908, 80, 90),  # top border strip
    (1510, 1908, 465, 475),  # bottom border strip
    (1510, 1520, 80, 475),  # left border strip
    (1895, 1906, 80, 475),  # right border strip
)
_MINIMAP_INTERIOR_BOX = (1540, 1870, 105, 450)
_SHIELD_BOX = (25, 300, 15, 75)
_MIC_BOX = (50, 200, 130, 270)


class MatchUiState(str, Enum):
    """Conservative match UI vocabulary."""

    IN_MATCH_HUD = "in_match_hud"
    RESULT_OR_OVERLAY = "result_or_overlay"
    LOADING_OR_MENU = "loading_or_menu"
    UNKNOWN = "unknown"


class MatchStateReason(str, Enum):
    """Reason for a match-state observation."""

    HUD_LAYOUT_MATCHED = "hud_layout_matched"
    RESULT_PANEL_MATCHED = "result_panel_matched"
    QUEUE_OR_MENU_MATCHED = "queue_or_menu_matched"
    NO_RULE_MATCHED = "no_rule_matched"
    LOW_CONFIDENCE = "low_confidence"
    INVALID_FRAME = "invalid_frame"
    UNSUPPORTED_FRAME_GEOMETRY = "unsupported_frame_geometry"
    INVALID_TIMESTAMP = "invalid_timestamp"


class MatchGateReason(str, Enum):
    """Fail-closed gate decision reason."""

    OK = "ok"
    INVALID_INPUT = "invalid_input"
    INVALID_NOW_MS = "invalid_now_ms"
    INVALID_TIMESTAMP_MS = "invalid_timestamp_ms"
    UPSTREAM_REJECTED = "upstream_rejected"
    UPSTREAM_STALE = "upstream_stale"
    UPSTREAM_FUTURE = "upstream_future"
    UPSTREAM_OBSERVATION_UNKNOWN = "upstream_observation_unknown"
    UPSTREAM_OBSERVATION_LOW_CONFIDENCE = "upstream_observation_low_confidence"
    UPSTREAM_TIMESTAMP_MISMATCH = "upstream_timestamp_mismatch"
    STALE = "stale"
    FUTURE = "future"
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


class MatchStateConfig(BaseModel):
    """Explicit configurable rule thresholds (all fractions in [0, 1])."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    min_confidence: float = 0.60
    min_hud_border_green: float = 0.25
    min_hud_interior_dark_green: float = 0.50
    min_hud_shield_white: float = 0.02
    min_hud_mic_white: float = 0.05
    min_result_title_white: float = 0.12
    min_result_gold: float = 0.005
    min_result_dark_green: float = 0.50
    min_other_full_green: float = 0.50

    @field_validator("*", mode="before")
    @classmethod
    def _convert_numbers(cls, value: Any) -> float:
        return _finite_number(value)

    @model_validator(mode="after")
    def _check_fractions(self) -> MatchStateConfig:
        for name in type(self).model_fields:
            value = getattr(self, name)
            if value < 0.0 or value > 1.0:
                raise ValueError(f"{name} must be within [0, 1]")
        return self


class MatchStateObservation(BaseModel):
    """Immutable match-state observation with explainable feature summary."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    timestamp_ms: float = Field(ge=0.0)
    state: MatchUiState
    confidence: float = Field(ge=0.0, le=1.0)
    reason: MatchStateReason
    evidence: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_known(self) -> bool:
        return self.state is not MatchUiState.UNKNOWN

    @property
    def is_in_match_hud(self) -> bool:
        return self.state is MatchUiState.IN_MATCH_HUD


@runtime_checkable
class MatchStateProvider(Protocol):
    """Provider contract for frame-to-match-state classification."""

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> MatchStateObservation: ...


def _white_fraction(
    frame_bgr: np.ndarray,
    box: tuple[int, int, int, int],
    *,
    min_level: int,
    max_spread: int,
) -> float:
    x0, x1, y0, y1 = box
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    minimum = np.minimum(np.minimum(red, green), blue)
    maximum = np.maximum(np.maximum(red, green), blue)
    mask = (minimum >= min_level) & ((maximum - minimum) <= max_spread)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _minimap_border_green_fraction(frame_bgr: np.ndarray) -> float:
    green = 0
    total = 0
    for box in _MINIMAP_BORDER_BOXES:
        x0, x1, y0, y1 = box
        crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
        blue = crop[..., 0]
        green_channel = crop[..., 1]
        red = crop[..., 2]
        mask = (
            (green_channel >= 150)
            & ((green_channel - red) >= 60)
            & ((green_channel - blue) >= 60)
        )
        green += int(np.count_nonzero(mask))
        total += int(mask.size)
    return green / float(total) if total else 0.0


def _minimap_interior_dark_green_fraction(frame_bgr: np.ndarray) -> float:
    x0, x1, y0, y1 = _MINIMAP_INTERIOR_BOX
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (
        (green >= 30)
        & (green <= 100)
        & ((green - red) >= 4)
        & ((green - blue) >= 8)
    )
    return float(np.count_nonzero(mask)) / float(mask.size)


def _rank_gold_fraction(frame_bgr: np.ndarray) -> float:
    x0, x1, y0, y1 = _RANK_GOLD_BOX
    crop = frame_bgr[y0:y1, x0:x1].astype(np.int16)
    blue = crop[..., 0]
    green = crop[..., 1]
    red = crop[..., 2]
    mask = (
        (red >= 180)
        & (green >= 120)
        & (green <= 225)
        & (blue <= 110)
        & ((red - green) >= 30)
    )
    return float(np.count_nonzero(mask)) / float(mask.size)


def _full_frame_green_fraction(frame_bgr: np.ndarray) -> float:
    height, width = frame_bgr.shape[:2]
    green_count = 0
    total = height * width
    for y0 in range(0, height, 96):
        y1 = min(height, y0 + 96)
        crop = frame_bgr[y0:y1].astype(np.int16)
        blue = crop[..., 0]
        green = crop[..., 1]
        red = crop[..., 2]
        mask = (
            (green >= 150)
            & ((green - red) >= 40)
            & ((green - blue) >= 20)
        )
        green_count += int(np.count_nonzero(mask))
    return green_count / float(total) if total else 0.0


def _extract_features(frame_bgr: np.ndarray) -> dict[str, float]:
    return {
        "top_white_fraction": _white_fraction(
            frame_bgr, _TOP_BAND, min_level=200, max_spread=40
        ),
        "rank_gold_fraction": _rank_gold_fraction(frame_bgr),
        "minimap_border_green_fraction": _minimap_border_green_fraction(frame_bgr),
        "minimap_interior_dark_green_fraction": _minimap_interior_dark_green_fraction(
            frame_bgr
        ),
        "shield_white_fraction": _white_fraction(
            frame_bgr, _SHIELD_BOX, min_level=180, max_spread=80
        ),
        "mic_white_fraction": _white_fraction(
            frame_bgr, _MIC_BOX, min_level=180, max_spread=60
        ),
    }


def _rounded_evidence(features: dict[str, float]) -> dict[str, float]:
    return {key: round(float(value), 4) for key, value in features.items()}


def _valid_timestamp(timestamp_ms: Any) -> float | None:
    if not _is_number(timestamp_ms):
        return None
    value = float(timestamp_ms)
    if not math.isfinite(value) or value < 0.0:
        return None
    return value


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


class ConservativeMatchStateClassifier:
    """Fixed-region conservative rule classifier for 1920x1080 E0 frames."""

    def __init__(
        self,
        config: MatchStateConfig | None = None,
        *,
        min_confidence: float | None = None,
    ) -> None:
        if config is None:
            resolved = MatchStateConfig()
        elif isinstance(config, MatchStateConfig):
            resolved = config
        else:
            raise TypeError("config must be a MatchStateConfig or None")
        if min_confidence is not None:
            payload = resolved.model_dump()
            payload["min_confidence"] = min_confidence
            resolved = MatchStateConfig.model_validate(payload)
        self._config = resolved

    @property
    def config(self) -> MatchStateConfig:
        return self._config

    @staticmethod
    def _unknown(
        timestamp_ms: float,
        reason: MatchStateReason,
        evidence: dict[str, Any],
    ) -> MatchStateObservation:
        return MatchStateObservation(
            timestamp_ms=timestamp_ms,
            state=MatchUiState.UNKNOWN,
            confidence=0.0,
            reason=reason,
            evidence=evidence,
        )

    def observe(self, frame_bgr: Any, timestamp_ms: float) -> MatchStateObservation:
        """Classify one BGR frame; invalid/unsupported/low-confidence -> UNKNOWN."""

        valid_timestamp = _valid_timestamp(timestamp_ms)
        if not isinstance(frame_bgr, np.ndarray):
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                MatchStateReason.INVALID_FRAME,
                {"detail": "frame_bgr must be a numpy.ndarray"},
            )
        if (
            frame_bgr.dtype != np.uint8
            or frame_bgr.ndim != 3
            or frame_bgr.shape[2] != 3
        ):
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                MatchStateReason.INVALID_FRAME,
                {
                    "frame_shape": [int(part) for part in frame_bgr.shape],
                    "frame_dtype": str(frame_bgr.dtype),
                },
            )
        if frame_bgr.shape[0] != EXPECTED_HEIGHT or frame_bgr.shape[1] != EXPECTED_WIDTH:
            return self._unknown(
                0.0 if valid_timestamp is None else valid_timestamp,
                MatchStateReason.UNSUPPORTED_FRAME_GEOMETRY,
                {
                    "frame_shape": [int(frame_bgr.shape[0]), int(frame_bgr.shape[1])],
                },
            )
        if valid_timestamp is None:
            return self._unknown(
                0.0,
                MatchStateReason.INVALID_TIMESTAMP,
                {"detail": "timestamp_ms must be a finite non-negative number"},
            )

        features = _extract_features(frame_bgr)
        config = self._config
        top_white = features["top_white_fraction"]
        gold = features["rank_gold_fraction"]
        border = features["minimap_border_green_fraction"]
        dark_green = features["minimap_interior_dark_green_fraction"]
        shield = features["shield_white_fraction"]
        mic = features["mic_white_fraction"]

        candidate: MatchUiState | None = None
        margin: float | None = None
        evidence = _rounded_evidence(features)

        # 1) Result/overlay first: the result overlay is drawn over the HUD
        #    background and still contains the HUD minimap/shield features.
        if top_white >= config.min_result_title_white:
            result_ratios: list[float] = []
            top_ratio = _threshold_ratio(top_white, config.min_result_title_white)
            if gold >= config.min_result_gold:
                result_ratios.append(
                    min(
                        top_ratio,
                        _threshold_ratio(gold, config.min_result_gold),
                    )
                )
            if dark_green >= config.min_result_dark_green:
                result_ratios.append(
                    min(
                        top_ratio,
                        _threshold_ratio(dark_green, config.min_result_dark_green),
                    )
                )
            if result_ratios:
                candidate = MatchUiState.RESULT_OR_OVERLAY
                margin = max(result_ratios)

        # 2) Live HUD: bright minimap border + dark-green interior + shield/mic.
        if candidate is None and (
            border >= config.min_hud_border_green
            and dark_green >= config.min_hud_interior_dark_green
            and shield >= config.min_hud_shield_white
            and mic >= config.min_hud_mic_white
        ):
            candidate = MatchUiState.IN_MATCH_HUD
            margin = min(
                _threshold_ratio(border, config.min_hud_border_green),
                _threshold_ratio(dark_green, config.min_hud_interior_dark_green),
                _threshold_ratio(shield, config.min_hud_shield_white),
                _threshold_ratio(mic, config.min_hud_mic_white),
            )

        # 3) Full-screen green queue/menu signature (not HUD: interior is not
        #    dark green). Computed only when HUD/result rules did not match.
        if candidate is None:
            overall_green = _full_frame_green_fraction(frame_bgr)
            features["overall_green_fraction"] = overall_green
            evidence = _rounded_evidence(features)
            if overall_green >= config.min_other_full_green:
                candidate = MatchUiState.LOADING_OR_MENU
                margin = _threshold_ratio(overall_green, config.min_other_full_green)

        if candidate is None or margin is None:
            return self._unknown(
                valid_timestamp,
                MatchStateReason.NO_RULE_MATCHED,
                evidence,
            )

        confidence = _confidence_from_margin(margin)
        if confidence < config.min_confidence:
            evidence["candidate_state"] = candidate.value
            return self._unknown(
                valid_timestamp,
                MatchStateReason.LOW_CONFIDENCE,
                evidence,
            )

        reason = {
            MatchUiState.IN_MATCH_HUD: MatchStateReason.HUD_LAYOUT_MATCHED,
            MatchUiState.RESULT_OR_OVERLAY: MatchStateReason.RESULT_PANEL_MATCHED,
            MatchUiState.LOADING_OR_MENU: MatchStateReason.QUEUE_OR_MENU_MATCHED,
        }[candidate]
        return MatchStateObservation(
            timestamp_ms=valid_timestamp,
            state=candidate,
            confidence=confidence,
            reason=reason,
            evidence=evidence,
        )


class MatchStateGateResult(BaseModel):
    """Fail-closed HUD gate result; ``allowed`` is a gate signal only."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    allowed: bool = False
    state: MatchUiState = MatchUiState.UNKNOWN
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: MatchGateReason = MatchGateReason.INVALID_INPUT
    timestamp_ms: float | None = Field(default=None, ge=0.0)
    frame_age_ms: float | None = None
    observation: MatchStateObservation | None = None

    @property
    def hud_gate_open(self) -> bool:
        return self.allowed


def _blocked_gate(
    reason: MatchGateReason,
    *,
    timestamp_ms: float | None = None,
    frame_age_ms: float | None = None,
) -> MatchStateGateResult:
    return MatchStateGateResult(
        allowed=False,
        state=MatchUiState.UNKNOWN,
        confidence=0.0,
        reason=reason,
        timestamp_ms=timestamp_ms,
        frame_age_ms=frame_age_ms,
        observation=None,
    )


class MatchStateGate:
    """Read-only fail-closed gate for the HUD state (never emits actions)."""

    def __init__(
        self,
        *,
        config: MatchStateConfig | None = None,
        max_age_ms: int = 500,
        classifier: MatchStateProvider | None = None,
    ) -> None:
        if config is None:
            resolved = MatchStateConfig()
        elif isinstance(config, MatchStateConfig):
            resolved = config
        else:
            raise TypeError("config must be a MatchStateConfig or None")
        if type(max_age_ms) is not int or max_age_ms < 0:
            raise ValueError("max_age_ms must be an integer >= 0")
        if classifier is None:
            classifier = ConservativeMatchStateClassifier(resolved)
        elif not callable(getattr(classifier, "observe", None)):
            raise TypeError("classifier must implement observe(frame_bgr, timestamp_ms)")
        self._config = resolved
        self._max_age_ms = max_age_ms
        self._classifier = classifier

    @property
    def config(self) -> MatchStateConfig:
        return self._config

    @property
    def max_age_ms(self) -> int:
        return self._max_age_ms

    def evaluate(
        self,
        frame_bgr: Any,
        *,
        now_ms: float,
        timestamp_ms: float | None = None,
        live_result: LiveVisionFrameResult | None = None,
        observation: ScreenObservation | None = None,
    ) -> MatchStateGateResult:
        """Gate one frame from exactly one time/observation source.

        ``allowed=True`` requires: upstream accepted known observation (when
        provided), fresh timestamp (0 <= age <= max_age_ms), high-confidence
        match classification, and state exactly ``IN_MATCH_HUD``. Any failure
        returns UNKNOWN/blocked and never retains a prior known state.
        """

        if not _is_number(now_ms) or not math.isfinite(float(now_ms)) or float(now_ms) < 0:
            return _blocked_gate(MatchGateReason.INVALID_NOW_MS)
        now = float(now_ms)
        sources = sum(
            item is not None for item in (timestamp_ms, live_result, observation)
        )
        if sources != 1:
            return _blocked_gate(MatchGateReason.INVALID_INPUT)

        if live_result is not None:
            return self._evaluate_live(frame_bgr, live_result, now)
        if observation is not None:
            return self._evaluate_observation(frame_bgr, observation, now)
        return self._evaluate_timestamp(frame_bgr, timestamp_ms, now)

    def evaluate_live(
        self,
        live_result: LiveVisionFrameResult,
        frame_bgr: Any,
        *,
        now_ms: float,
    ) -> MatchStateGateResult:
        return self.evaluate(frame_bgr, now_ms=now_ms, live_result=live_result)

    def evaluate_observation(
        self,
        observation: ScreenObservation,
        frame_bgr: Any,
        *,
        now_ms: float,
    ) -> MatchStateGateResult:
        return self.evaluate(frame_bgr, now_ms=now_ms, observation=observation)

    def evaluate_frame(
        self,
        frame_bgr: Any,
        *,
        timestamp_ms: float,
        now_ms: float,
    ) -> MatchStateGateResult:
        return self.evaluate(frame_bgr, now_ms=now_ms, timestamp_ms=timestamp_ms)

    def _check_age(
        self, timestamp: float, now: float
    ) -> tuple[float, MatchGateReason | None]:
        age = now - timestamp
        if age < 0.0:
            return age, MatchGateReason.FUTURE
        if age > float(self._max_age_ms):
            return age, MatchGateReason.STALE
        return age, None

    def _evaluate_live(
        self,
        frame_bgr: Any,
        live_result: LiveVisionFrameResult,
        now: float,
    ) -> MatchStateGateResult:
        if not isinstance(live_result, LiveVisionFrameResult):
            return _blocked_gate(MatchGateReason.INVALID_INPUT)
        timestamp = _valid_timestamp(live_result.pts_ms)
        if timestamp is None:
            return _blocked_gate(MatchGateReason.INVALID_TIMESTAMP_MS)
        age, age_reason = self._check_age(timestamp, now)
        if live_result.accepted is not True or live_result.reason is not LiveFrameReason.OK:
            return _blocked_gate(
                MatchGateReason.UPSTREAM_REJECTED,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        observation = live_result.observation
        if not isinstance(observation, ScreenObservation):
            return _blocked_gate(
                MatchGateReason.UPSTREAM_OBSERVATION_UNKNOWN,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if (
            observation.is_unknown
            or observation.ui_state is GameUiState.UNKNOWN
            or observation.page is ScreenPage.UNKNOWN
        ):
            return _blocked_gate(
                MatchGateReason.UPSTREAM_OBSERVATION_UNKNOWN,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.confidence < self._config.min_confidence:
            return _blocked_gate(
                MatchGateReason.UPSTREAM_OBSERVATION_LOW_CONFIDENCE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if not math.isclose(
            float(observation.timestamp_ms), timestamp, rel_tol=0.0, abs_tol=1e-6
        ):
            return _blocked_gate(
                MatchGateReason.UPSTREAM_TIMESTAMP_MISMATCH,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        live_age = live_result.frame_age_ms
        if not _is_number(live_age) or not math.isfinite(float(live_age)):
            return _blocked_gate(
                MatchGateReason.UPSTREAM_REJECTED,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if float(live_age) < 0.0:
            return _blocked_gate(
                MatchGateReason.UPSTREAM_FUTURE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if float(live_age) > float(self._max_age_ms):
            return _blocked_gate(
                MatchGateReason.UPSTREAM_STALE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if age_reason is not None:
            return _blocked_gate(
                age_reason,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return self._classify_and_gate(frame_bgr, timestamp, age)

    def _evaluate_observation(
        self,
        frame_bgr: Any,
        observation: ScreenObservation,
        now: float,
    ) -> MatchStateGateResult:
        if not isinstance(observation, ScreenObservation):
            return _blocked_gate(MatchGateReason.INVALID_INPUT)
        timestamp = _valid_timestamp(observation.timestamp_ms)
        if timestamp is None:
            return _blocked_gate(MatchGateReason.INVALID_TIMESTAMP_MS)
        age, age_reason = self._check_age(timestamp, now)
        if (
            observation.is_unknown
            or observation.ui_state is GameUiState.UNKNOWN
            or observation.page is ScreenPage.UNKNOWN
        ):
            return _blocked_gate(
                MatchGateReason.UPSTREAM_OBSERVATION_UNKNOWN,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.confidence < self._config.min_confidence:
            return _blocked_gate(
                MatchGateReason.UPSTREAM_OBSERVATION_LOW_CONFIDENCE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if age_reason is not None:
            return _blocked_gate(
                age_reason,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return self._classify_and_gate(frame_bgr, timestamp, age)

    def _evaluate_timestamp(
        self,
        frame_bgr: Any,
        timestamp_ms: float | None,
        now: float,
    ) -> MatchStateGateResult:
        timestamp = _valid_timestamp(timestamp_ms)
        if timestamp is None:
            return _blocked_gate(MatchGateReason.INVALID_TIMESTAMP_MS)
        age, age_reason = self._check_age(timestamp, now)
        if age_reason is not None:
            return _blocked_gate(
                age_reason,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return self._classify_and_gate(frame_bgr, timestamp, age)

    def _classify_and_gate(
        self,
        frame_bgr: Any,
        timestamp: float,
        age: float,
    ) -> MatchStateGateResult:
        try:
            observation = self._classifier.observe(frame_bgr, timestamp)
        except Exception:  # noqa: BLE001 - classifier failures fail closed
            return _blocked_gate(
                MatchGateReason.CLASSIFIER_ERROR,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if not isinstance(observation, MatchStateObservation):
            return _blocked_gate(
                MatchGateReason.INVALID_OBSERVATION,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if not math.isclose(
            float(observation.timestamp_ms), timestamp, rel_tol=0.0, abs_tol=1e-6
        ):
            return _blocked_gate(
                MatchGateReason.OBSERVATION_MISMATCH,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.confidence < self._config.min_confidence:
            return _blocked_gate(
                MatchGateReason.LOW_CONFIDENCE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.state is MatchUiState.UNKNOWN:
            return _blocked_gate(
                MatchGateReason.UNKNOWN_MATCH_STATE,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        if observation.state is not MatchUiState.IN_MATCH_HUD:
            return _blocked_gate(
                MatchGateReason.NOT_IN_MATCH_HUD,
                timestamp_ms=timestamp,
                frame_age_ms=age,
            )
        return MatchStateGateResult(
            allowed=True,
            state=MatchUiState.IN_MATCH_HUD,
            confidence=observation.confidence,
            reason=MatchGateReason.OK,
            timestamp_ms=timestamp,
            frame_age_ms=age,
            observation=observation,
        )
