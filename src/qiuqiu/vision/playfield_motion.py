"""Conservative offline global playfield translation estimator (M6D).

Scope and guarantees:

* Pure offline/read-only vision helper for 1920x1080 / 0-rotation clean-E0
  frames. No device/ADB/network/LLM/decoder/action access; it does not modify
  input frames and returns only an immutable numeric estimate.
* Two consecutive BGR frames are reduced to grayscale inside a configurable
  safe crop (default excludes the top-right minimap, top-left shield/mic
  region, top status area, right/bottom edges and bottom-right buttons),
  downsampled by area averaging, Hann-windowed and compared with numpy FFT
  phase correlation. The correlation peak gives ``(dx, dy)`` in *full-
  resolution pixels* with 3-point parabolic sub-pixel refinement.
* **Sign convention:** ``dx_px > 0`` / ``dy_px > 0`` means the background
  content moved right / down from the previous frame to the current frame
  (screen origin top-left, +x right, +y down). When a camera follows the
  player, background motion is often opposite to the character's motion; this
  module never detects the player/ball and never claims absolute character or
  camera displacement. ``claim_scope = "background_translation_only"``.
* Fail-closed (``valid=False``, displacement/direction fields ``None``,
  ``confidence=0``, explicit reason): invalid/unsupported frame, invalid
  timestamp, low texture/contrast, low peak/second-peak confidence, low
  absolute peak, displacement beyond the configured search range, or a scene
  change / low aligned similarity / large aligned difference (result overlay,
  loading/queue switch, white flash, unrelated frame). Zero displacement is
  valid only when all texture/contrast/peak/confidence/similarity gates pass;
  otherwise it is rejected rather than guessed.
* Optional ``PlayfieldMotionEstimator`` enforces strictly increasing optional
  integer timestamps across calls. The pure function is stateless. Optional
  ``MotionGate`` combines this estimator with M6B ``MatchStateObservation``:
  only two high-confidence ``IN_MATCH_HUD`` endpoints with a valid estimate
  yield ``usable=True`` (evidence only; never an action).

Calibration is based on one short real M6A run3 match (single-player
极限大逃杀 迷雾危机, clean E0 1920x1080, one skin/theme) and synthetic
textures; it is not a general camera/character motion model.
"""

from __future__ import annotations

import math
import time
from enum import Enum
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from qiuqiu.vision.match_state import (
    MatchStateConfig,
    MatchStateObservation,
    MatchUiState,
)

__all__ = [
    "DISPLACEMENT_CONVENTION",
    "EXPECTED_HEIGHT",
    "EXPECTED_WIDTH",
    "MotionEstimate",
    "MotionGate",
    "MotionGateReason",
    "MotionGateResult",
    "MotionReason",
    "PlayfieldMotionConfig",
    "PlayfieldMotionEstimator",
    "estimate_playfield_motion",
]

EXPECTED_WIDTH = 1920
EXPECTED_HEIGHT = 1080
DISPLACEMENT_CONVENTION = (
    "dx_px/dy_px = background content displacement from previous to current "
    "frame in full-resolution pixels: +dx right, +dy down (origin top-left); "
    "camera-follow motion may be opposite to character motion."
)

_DIRECTION_LABELS: tuple[str, ...] = (
    "右",
    "右下",
    "下",
    "左下",
    "左",
    "左上",
    "上",
    "右上",
)


class MotionReason(str, Enum):
    """Explicit valid/invalid reason for a motion estimate."""

    OK = "ok"
    INVALID_FRAME = "invalid_frame"
    UNSUPPORTED_FRAME_GEOMETRY = "unsupported_frame_geometry"
    INVALID_TIMESTAMP = "invalid_timestamp"
    TIMESTAMP_NON_MONOTONIC = "timestamp_non_monotonic"
    LOW_TEXTURE = "low_texture"
    LOW_CONTRAST = "low_contrast"
    LOW_CORRELATION = "low_correlation"
    LOW_PEAK_CORRELATION = "low_peak_correlation"
    DISPLACEMENT_OUT_OF_RANGE = "displacement_out_of_range"
    SCENE_CHANGE = "scene_change_or_low_similarity"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite_number(value: Any) -> float:
    if not _is_number(value):
        raise ValueError("must be a finite number")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("must be a finite number")
    return converted


def _raw_crop_bounds(
    safe_crop: tuple[float, float, float, float],
) -> tuple[int, int, int, int]:
    x0_f, x1_f, y0_f, y1_f = safe_crop
    x0 = round(x0_f * EXPECTED_WIDTH)
    x1 = round(x1_f * EXPECTED_WIDTH)
    y0 = round(y0_f * EXPECTED_HEIGHT)
    y1 = round(y1_f * EXPECTED_HEIGHT)
    return x0, x1, y0, y1


class PlayfieldMotionConfig(BaseModel):
    """Explicit safe crop and fail-closed thresholds for motion estimation."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    safe_crop: tuple[float, float, float, float] = (0.20, 0.78, 0.10, 0.88)
    downsample_factor: int = 4
    min_texture_std: float = 8.0
    min_contrast_range: float = 15.0
    min_confidence: float = 0.60
    min_peak_correlation: float = 0.10
    min_aligned_similarity: float = 0.90
    max_aligned_mean_abs_diff: float = 12.0
    max_displacement_px: float = 64.0
    zero_motion_epsilon_px: float = 0.10

    @field_validator("safe_crop", mode="before")
    @classmethod
    def _validate_crop(cls, value: Any) -> tuple[float, float, float, float]:
        if not isinstance(value, (tuple, list)) or len(value) != 4:
            raise ValueError("safe_crop must be four numbers (x0, x1, y0, y1)")
        converted: list[float] = []
        for item in value:
            if not _is_number(item):
                raise ValueError("safe_crop entries must be finite numbers")
            number = float(item)
            if not math.isfinite(number):
                raise ValueError("safe_crop entries must be finite numbers")
            converted.append(number)
        return converted[0], converted[1], converted[2], converted[3]

    @field_validator("downsample_factor", mode="before")
    @classmethod
    def _validate_factor_type(cls, value: Any) -> int:
        if type(value) is not int:
            raise ValueError("downsample_factor must be an integer")
        return value

    @field_validator(
        "min_texture_std",
        "min_contrast_range",
        "min_confidence",
        "min_peak_correlation",
        "min_aligned_similarity",
        "max_aligned_mean_abs_diff",
        "max_displacement_px",
        "zero_motion_epsilon_px",
        mode="before",
    )
    @classmethod
    def _validate_number_types(cls, value: Any) -> float:
        return _finite_number(value)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> PlayfieldMotionConfig:
        x0, x1, y0, y1 = self.safe_crop
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise ValueError(
                "safe_crop must satisfy 0<=x0<x1<=1 and 0<=y0<y1<=1"
            )
        if self.downsample_factor < 1 or self.downsample_factor > 8:
            raise ValueError("downsample_factor must be within [1, 8]")
        if self.min_texture_std <= 0.0 or self.min_texture_std > 255.0:
            raise ValueError("min_texture_std must be within (0, 255]")
        if self.min_contrast_range <= 0.0 or self.min_contrast_range > 255.0:
            raise ValueError("min_contrast_range must be within (0, 255]")
        if not 0.0 <= self.min_confidence <= 1.0:
            raise ValueError("min_confidence must be within [0, 1]")
        if not 0.0 <= self.min_peak_correlation <= 1.0:
            raise ValueError("min_peak_correlation must be within [0, 1]")
        if not 0.0 <= self.min_aligned_similarity <= 1.0:
            raise ValueError("min_aligned_similarity must be within [0, 1]")
        if self.max_aligned_mean_abs_diff <= 0.0:
            raise ValueError("max_aligned_mean_abs_diff must be > 0")
        if self.max_displacement_px <= 0.0:
            raise ValueError("max_displacement_px must be > 0")
        if self.zero_motion_epsilon_px < 0.0:
            raise ValueError("zero_motion_epsilon_px must be >= 0")
        if self.zero_motion_epsilon_px > self.max_displacement_px:
            raise ValueError(
                "zero_motion_epsilon_px must be <= max_displacement_px"
            )
        crop_x0, crop_x1, crop_y0, crop_y1 = _raw_crop_bounds(self.safe_crop)
        crop_width = crop_x1 - crop_x0
        crop_height = crop_y1 - crop_y0
        down_width = crop_width // self.downsample_factor
        down_height = crop_height // self.downsample_factor
        if down_width < 32 or down_height < 32:
            raise ValueError(
                "safe_crop is too small after downsampling (minimum 32x32)"
            )
        if self.max_displacement_px > 0.45 * min(crop_width, crop_height):
            raise ValueError("max_displacement_px exceeds the safe crop search range")
        return self


class MotionEstimate(BaseModel):
    """Immutable global-background translation estimate (no character claim)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    claim_scope: Literal["background_translation_only"] = (
        "background_translation_only"
    )
    valid: bool
    reason: MotionReason
    timestamp_ms: int | None = None
    dx_px: float | None = None
    dy_px: float | None = None
    magnitude_px: float | None = None
    direction_deg: float | None = None
    direction_label: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    elapsed_ms: float = Field(default=0.0, ge=0.0)
    evidence: dict[str, Any] = Field(default_factory=dict)


def _invalid_estimate(
    reason: MotionReason,
    *,
    timestamp_ms: int | None,
    started: float,
    evidence: dict[str, Any] | None = None,
) -> MotionEstimate:
    elapsed = max(0.0, (time.perf_counter() - started) * 1000.0)
    return MotionEstimate(
        valid=False,
        reason=reason,
        timestamp_ms=timestamp_ms,
        dx_px=None,
        dy_px=None,
        magnitude_px=None,
        direction_deg=None,
        direction_label=None,
        confidence=0.0,
        elapsed_ms=round(elapsed, 3),
        evidence=evidence or {},
    )


def _frame_layout_error(frame: Any) -> MotionReason | None:
    if not isinstance(frame, np.ndarray):
        return MotionReason.INVALID_FRAME
    if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
        return MotionReason.INVALID_FRAME
    if frame.shape[0] != EXPECTED_HEIGHT or frame.shape[1] != EXPECTED_WIDTH:
        return MotionReason.UNSUPPORTED_FRAME_GEOMETRY
    return None


def _preprocess(
    frame_bgr: np.ndarray,
    config: PlayfieldMotionConfig,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    x0, x1, y0, y1 = _raw_crop_bounds(config.safe_crop)
    factor = config.downsample_factor
    width = ((x1 - x0) // factor) * factor
    height = ((y1 - y0) // factor) * factor
    crop = frame_bgr[y0 : y0 + height, x0 : x0 + width]
    blue = crop[..., 0].astype(np.float32)
    green = crop[..., 1].astype(np.float32)
    red = crop[..., 2].astype(np.float32)
    gray = 0.299 * red + 0.587 * green + 0.114 * blue
    down = gray.reshape(
        height // factor, factor, width // factor, factor
    ).mean(axis=(1, 3))
    return down.astype(np.float32), (x0, x0 + width, y0, y0 + height)


def _texture_metrics(gray: np.ndarray) -> tuple[float, float]:
    std = float(gray.std())
    low, high = np.percentile(gray, [5.0, 95.0])
    return std, float(high - low)


def _parabolic_offset(values: tuple[float, float, float]) -> float:
    denominator = values[0] - 2.0 * values[1] + values[2]
    if abs(denominator) < 1e-12:
        return 0.0
    offset = 0.5 * (values[0] - values[2]) / denominator
    return max(-0.5, min(0.5, float(offset)))


def _phase_correlation(
    prev: np.ndarray,
    curr: np.ndarray,
    factor: int,
) -> tuple[float, float, int, int, float, float, float]:
    height, width = prev.shape
    window = np.outer(np.hanning(height), np.hanning(width)).astype(np.float32)
    prepared_prev = (prev - float(prev.mean())) * window
    prepared_curr = (curr - float(curr.mean())) * window
    fft_prev = np.fft.rfft2(prepared_prev)
    fft_curr = np.fft.rfft2(prepared_curr)
    cross = fft_curr * np.conj(fft_prev)
    cross /= np.abs(cross) + 1e-9
    cross[0, 0] = 0.0
    corr = np.fft.irfft2(cross, s=prev.shape)

    peak_y, peak_x = np.unravel_index(int(np.argmax(corr)), corr.shape)
    peak_value = float(corr[peak_y, peak_x])

    mask = np.ones(corr.shape, dtype=bool)
    for offset_y in range(-2, 3):
        row = (peak_y + offset_y) % height
        for offset_x in range(-2, 3):
            mask[row, (peak_x + offset_x) % width] = False
    second_peak = float(corr[mask].max()) if bool(mask.any()) else 0.0

    signed_y = int(peak_y) if peak_y <= height // 2 else int(peak_y) - height
    signed_x = int(peak_x) if peak_x <= width // 2 else int(peak_x) - width
    offset_x = _parabolic_offset(
        (
            float(corr[peak_y, (peak_x - 1) % width]),
            peak_value,
            float(corr[peak_y, (peak_x + 1) % width]),
        )
    )
    offset_y = _parabolic_offset(
        (
            float(corr[(peak_y - 1) % height, peak_x]),
            peak_value,
            float(corr[(peak_y + 1) % height, peak_x]),
        )
    )
    dx = (signed_x + offset_x) * factor
    dy = (signed_y + offset_y) * factor
    confidence = (
        max(0.0, min(1.0, 1.0 - second_peak / peak_value))
        if peak_value > 0.0
        else 0.0
    )
    return dx, dy, signed_x, signed_y, peak_value, second_peak, confidence


def _aligned_metrics(
    prev: np.ndarray,
    curr: np.ndarray,
    shift_x: int,
    shift_y: int,
) -> tuple[float, float, float]:
    height, width = prev.shape
    prev_y0 = max(0, -shift_y)
    prev_y1 = height - max(0, shift_y)
    curr_y0 = max(0, shift_y)
    curr_y1 = height - max(0, -shift_y)
    prev_x0 = max(0, -shift_x)
    prev_x1 = width - max(0, shift_x)
    curr_x0 = max(0, shift_x)
    curr_x1 = width - max(0, -shift_x)
    if prev_y1 <= prev_y0 or prev_x1 <= prev_x0:
        return 0.0, 255.0, 0.0
    aligned_prev = prev[prev_y0:prev_y1, prev_x0:prev_x1]
    aligned_curr = curr[curr_y0:curr_y1, curr_x0:curr_x1]
    if aligned_prev.size == 0 or aligned_curr.size == 0:
        return 0.0, 255.0, 0.0
    overlap_fraction = float(aligned_prev.size) / float(prev.size)
    std_prev = float(aligned_prev.std())
    std_curr = float(aligned_curr.std())
    if std_prev <= 1e-9 or std_curr <= 1e-9:
        similarity = 0.0
    else:
        similarity = float(
            np.corrcoef(aligned_prev.ravel(), aligned_curr.ravel())[0, 1]
        )
        if not math.isfinite(similarity):
            similarity = 0.0
    mean_abs_diff = float(np.abs(aligned_prev - aligned_curr).mean())
    return similarity, mean_abs_diff, overlap_fraction


def _direction_label(dx: float, dy: float) -> str:
    angle = math.degrees(math.atan2(dy, dx)) % 360.0
    index = int(((angle + 22.5) % 360.0) // 45.0) % 8
    return _DIRECTION_LABELS[index]


def estimate_playfield_motion(
    prev_bgr: Any,
    curr_bgr: Any,
    timestamp_ms: int | None = None,
    config: PlayfieldMotionConfig | None = None,
) -> MotionEstimate:
    """Estimate background translation from ``prev_bgr`` to ``curr_bgr``.

    ``timestamp_ms`` is optional; when provided it must be a non-negative
    strict integer (not bool/float/string) and is stored verbatim. The pure
    function is stateless; use ``PlayfieldMotionEstimator`` for monotonic
    timestamp enforcement across calls. Invalid inputs fail closed.
    """

    started = time.perf_counter()
    if config is None:
        resolved = PlayfieldMotionConfig()
    elif isinstance(config, PlayfieldMotionConfig):
        resolved = config
    else:
        raise TypeError("config must be a PlayfieldMotionConfig or None")

    if timestamp_ms is not None and (type(timestamp_ms) is not int or timestamp_ms < 0):
        return _invalid_estimate(
            MotionReason.INVALID_TIMESTAMP,
            timestamp_ms=None,
            started=started,
            evidence={"timestamp_valid": False},
        )

    for label, frame in (("prev", prev_bgr), ("curr", curr_bgr)):
        layout_error = _frame_layout_error(frame)
        if layout_error is not None:
            return _invalid_estimate(
                layout_error,
                timestamp_ms=timestamp_ms,
                started=started,
                evidence={"invalid_side": label},
            )

    prev_gray, crop_box = _preprocess(prev_bgr, resolved)
    curr_gray, _ = _preprocess(curr_bgr, resolved)
    prev_std, prev_range = _texture_metrics(prev_gray)
    curr_std, curr_range = _texture_metrics(curr_gray)
    evidence: dict[str, Any] = {
        "crop_px": list(crop_box),
        "downsample_factor": resolved.downsample_factor,
        "downsampled_shape": [int(prev_gray.shape[0]), int(prev_gray.shape[1])],
        "texture_std_prev": round(prev_std, 3),
        "texture_std_curr": round(curr_std, 3),
        "contrast_range_prev": round(prev_range, 3),
        "contrast_range_curr": round(curr_range, 3),
    }

    if (
        prev_std < resolved.min_texture_std
        or curr_std < resolved.min_texture_std
    ):
        return _invalid_estimate(
            MotionReason.LOW_TEXTURE,
            timestamp_ms=timestamp_ms,
            started=started,
            evidence=evidence,
        )
    if (
        prev_range < resolved.min_contrast_range
        or curr_range < resolved.min_contrast_range
    ):
        return _invalid_estimate(
            MotionReason.LOW_CONTRAST,
            timestamp_ms=timestamp_ms,
            started=started,
            evidence=evidence,
        )

    (
        dx,
        dy,
        shift_x,
        shift_y,
        peak_value,
        second_peak,
        measured_confidence,
    ) = _phase_correlation(prev_gray, curr_gray, resolved.downsample_factor)
    evidence.update(
        {
            "peak_value": round(peak_value, 4),
            "second_peak_value": round(second_peak, 4),
            "peak_ratio": (
                round(peak_value / second_peak, 3)
                if second_peak > 1e-9
                else None
            ),
            "confidence_measured": round(measured_confidence, 4),
        }
    )

    if measured_confidence < resolved.min_confidence:
        return _invalid_estimate(
            MotionReason.LOW_CORRELATION,
            timestamp_ms=timestamp_ms,
            started=started,
            evidence=evidence,
        )
    if peak_value < resolved.min_peak_correlation:
        return _invalid_estimate(
            MotionReason.LOW_PEAK_CORRELATION,
            timestamp_ms=timestamp_ms,
            started=started,
            evidence=evidence,
        )
    magnitude = float(math.hypot(dx, dy))
    if magnitude > resolved.max_displacement_px:
        return _invalid_estimate(
            MotionReason.DISPLACEMENT_OUT_OF_RANGE,
            timestamp_ms=timestamp_ms,
            started=started,
            evidence=evidence,
        )

    similarity, mean_abs_diff, overlap_fraction = _aligned_metrics(
        prev_gray, curr_gray, shift_x, shift_y
    )
    evidence.update(
        {
            "aligned_similarity": round(similarity, 4),
            "aligned_mean_abs_diff": round(mean_abs_diff, 3),
            "overlap_fraction": round(overlap_fraction, 4),
        }
    )
    if (
        similarity < resolved.min_aligned_similarity
        or mean_abs_diff > resolved.max_aligned_mean_abs_diff
    ):
        return _invalid_estimate(
            MotionReason.SCENE_CHANGE,
            timestamp_ms=timestamp_ms,
            started=started,
            evidence=evidence,
        )

    if magnitude <= resolved.zero_motion_epsilon_px:
        out_dx = 0.0
        out_dy = 0.0
        out_magnitude = 0.0
        direction_deg = None
        direction_label = "静止"
    else:
        out_dx = round(dx, 2)
        out_dy = round(dy, 2)
        out_magnitude = round(magnitude, 2)
        direction_deg = round(math.degrees(math.atan2(dy, dx)) % 360.0, 2)
        direction_label = _direction_label(dx, dy)

    elapsed = max(0.0, (time.perf_counter() - started) * 1000.0)
    return MotionEstimate(
        valid=True,
        reason=MotionReason.OK,
        timestamp_ms=timestamp_ms,
        dx_px=out_dx,
        dy_px=out_dy,
        magnitude_px=out_magnitude,
        direction_deg=direction_deg,
        direction_label=direction_label,
        confidence=round(measured_confidence, 4),
        elapsed_ms=round(elapsed, 3),
        evidence=evidence,
    )


class PlayfieldMotionEstimator:
    """Stateful wrapper enforcing strictly increasing optional timestamps."""

    def __init__(self, config: PlayfieldMotionConfig | None = None) -> None:
        if config is None:
            resolved = PlayfieldMotionConfig()
        elif isinstance(config, PlayfieldMotionConfig):
            resolved = config
        else:
            raise TypeError("config must be a PlayfieldMotionConfig or None")
        self._config = resolved
        self._last_timestamp_ms: int | None = None

    @property
    def config(self) -> PlayfieldMotionConfig:
        return self._config

    @property
    def last_timestamp_ms(self) -> int | None:
        return self._last_timestamp_ms

    def estimate(
        self,
        prev_bgr: Any,
        curr_bgr: Any,
        timestamp_ms: int | None = None,
    ) -> MotionEstimate:
        started = time.perf_counter()
        if timestamp_ms is not None:
            if type(timestamp_ms) is not int or timestamp_ms < 0:
                return estimate_playfield_motion(
                    prev_bgr, curr_bgr, timestamp_ms, self._config
                )
            if (
                self._last_timestamp_ms is not None
                and timestamp_ms <= self._last_timestamp_ms
            ):
                elapsed = max(0.0, (time.perf_counter() - started) * 1000.0)
                return MotionEstimate(
                    valid=False,
                    reason=MotionReason.TIMESTAMP_NON_MONOTONIC,
                    timestamp_ms=timestamp_ms,
                    elapsed_ms=round(elapsed, 3),
                    evidence={
                        "last_timestamp_ms": self._last_timestamp_ms,
                    },
                )
            self._last_timestamp_ms = timestamp_ms
        return estimate_playfield_motion(
            prev_bgr, curr_bgr, timestamp_ms, self._config
        )


class MotionGateReason(str, Enum):
    """Fail-closed reason for combining M6B HUD state with motion evidence."""

    OK = "ok"
    PREV_NOT_HUD = "prev_not_hud"
    CURR_NOT_HUD = "curr_not_hud"
    HUD_LOW_CONFIDENCE = "hud_low_confidence"
    MOTION_INVALID = "motion_invalid"


class MotionGateResult(BaseModel):
    """Read-only motion evidence gate result; no action fields."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    usable: bool
    reason: MotionGateReason
    prev_hud_ok: bool
    curr_hud_ok: bool
    estimate: MotionEstimate | None = None


class MotionGate:
    """Only two high-confidence HUD endpoints + valid motion are usable."""

    def __init__(
        self,
        motion_config: PlayfieldMotionConfig | None = None,
        match_config: MatchStateConfig | None = None,
    ) -> None:
        if motion_config is None:
            resolved_motion = PlayfieldMotionConfig()
        elif isinstance(motion_config, PlayfieldMotionConfig):
            resolved_motion = motion_config
        else:
            raise TypeError(
                "motion_config must be a PlayfieldMotionConfig or None"
            )
        if match_config is None:
            resolved_match = MatchStateConfig()
        elif isinstance(match_config, MatchStateConfig):
            resolved_match = match_config
        else:
            raise TypeError("match_config must be a MatchStateConfig or None")
        self._motion_config = resolved_motion
        self._match_config = resolved_match

    @property
    def motion_config(self) -> PlayfieldMotionConfig:
        return self._motion_config

    @property
    def match_config(self) -> MatchStateConfig:
        return self._match_config

    def evaluate(
        self,
        prev_bgr: Any,
        curr_bgr: Any,
        *,
        prev_hud: MatchStateObservation,
        curr_hud: MatchStateObservation,
        timestamp_ms: int | None = None,
    ) -> MotionGateResult:
        prev_state_ok = (
            isinstance(prev_hud, MatchStateObservation)
            and prev_hud.state is MatchUiState.IN_MATCH_HUD
        )
        curr_state_ok = (
            isinstance(curr_hud, MatchStateObservation)
            and curr_hud.state is MatchUiState.IN_MATCH_HUD
        )
        prev_confidence_ok = (
            prev_state_ok
            and prev_hud.confidence >= self._match_config.min_confidence
        )
        curr_confidence_ok = (
            curr_state_ok
            and curr_hud.confidence >= self._match_config.min_confidence
        )
        if not prev_state_ok or not prev_confidence_ok:
            return MotionGateResult(
                usable=False,
                reason=(
                    MotionGateReason.PREV_NOT_HUD
                    if not prev_state_ok
                    else MotionGateReason.HUD_LOW_CONFIDENCE
                ),
                prev_hud_ok=False,
                curr_hud_ok=bool(curr_state_ok and curr_confidence_ok),
                estimate=None,
            )
        if not curr_state_ok or not curr_confidence_ok:
            return MotionGateResult(
                usable=False,
                reason=(
                    MotionGateReason.CURR_NOT_HUD
                    if not curr_state_ok
                    else MotionGateReason.HUD_LOW_CONFIDENCE
                ),
                prev_hud_ok=True,
                curr_hud_ok=False,
                estimate=None,
            )
        estimate = estimate_playfield_motion(
            prev_bgr,
            curr_bgr,
            timestamp_ms,
            self._motion_config,
        )
        if not estimate.valid:
            return MotionGateResult(
                usable=False,
                reason=MotionGateReason.MOTION_INVALID,
                prev_hud_ok=True,
                curr_hud_ok=True,
                estimate=estimate,
            )
        return MotionGateResult(
            usable=True,
            reason=MotionGateReason.OK,
            prev_hud_ok=True,
            curr_hud_ok=True,
            estimate=estimate,
        )
