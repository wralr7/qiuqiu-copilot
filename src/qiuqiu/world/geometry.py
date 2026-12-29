"""Finite, fail-closed screen-space geometry primitives.

Coordinate convention for normalized screen coordinates: the origin is the
top-left corner, +x points right and +y points down (the usual mobile-screen
pixel layout). Angles are reported in degrees clockwise from +x in [0, 360).

Every helper rejects NaN/Inf and non-numeric input. Out-of-range screen points
and zero-length vectors raise instead of being silently clamped or guessed.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

__all__ = [
    "DegenerateVectorError",
    "GeometryError",
    "NonFiniteNumberError",
    "NormalizedPoint",
    "Vec2",
    "angle_between_deg",
    "angle_deg",
    "distance",
    "ensure_finite",
    "normalize_screen_point",
    "relative_vector",
]

_MIN_MAGNITUDE = 1e-12


class GeometryError(ValueError):
    """Base error for invalid geometry input."""


class NonFiniteNumberError(GeometryError):
    """Raised when a coordinate or scalar is not a finite real number."""


class DegenerateVectorError(GeometryError):
    """Raised when a direction is undefined for a zero-length vector."""


def ensure_finite(value: Any, name: str = "value") -> float:
    """Return ``value`` as a finite float or raise ``NonFiniteNumberError``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NonFiniteNumberError(f"{name} must be a real number, got {type(value).__name__}")
    result = float(value)
    if not math.isfinite(result):
        raise NonFiniteNumberError(f"{name} must be finite, got {result!r}")
    return result


class Vec2(BaseModel):
    """Immutable finite 2D vector in screen or normalized screen space."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    x: float
    y: float

    @field_validator("x", "y", mode="before")
    @classmethod
    def _finite_components(cls, value: Any, info: Any) -> float:
        return ensure_finite(value, info.field_name)

    @property
    def magnitude(self) -> float:
        return ensure_finite(math.hypot(self.x, self.y), "magnitude")

    def normalized(self) -> Vec2:
        magnitude = self.magnitude
        if magnitude <= _MIN_MAGNITUDE:
            raise DegenerateVectorError("cannot normalize a zero-length vector")
        return Vec2(x=self.x / magnitude, y=self.y / magnitude)

    def dot(self, other: Vec2) -> float:
        return ensure_finite(self.x * other.x + self.y * other.y, "dot product")


class NormalizedPoint(BaseModel):
    """Immutable point in normalized screen coordinates, each axis in [0, 1]."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    x: float
    y: float

    @field_validator("x", "y", mode="before")
    @classmethod
    def _unit_component(cls, value: Any, info: Any) -> float:
        number = ensure_finite(value, info.field_name)
        if number < 0.0 or number > 1.0:
            raise GeometryError(f"{info.field_name} must be within [0, 1], got {number}")
        return number


def relative_vector(target: Vec2, origin: Vec2) -> Vec2:
    """Return the vector from ``origin`` to ``target``."""
    return Vec2(
        x=ensure_finite(target.x - origin.x, "dx"),
        y=ensure_finite(target.y - origin.y, "dy"),
    )


def distance(a: Vec2, b: Vec2) -> float:
    """Euclidean distance between two points/vectors."""
    return ensure_finite(math.hypot(b.x - a.x, b.y - a.y), "distance")


def angle_deg(vector: Vec2) -> float:
    """Direction of ``vector`` in degrees clockwise from +x, in [0, 360)."""
    if vector.magnitude <= _MIN_MAGNITUDE:
        raise DegenerateVectorError("angle is undefined for a zero-length vector")
    degrees = math.degrees(math.atan2(vector.y, vector.x)) % 360.0
    if degrees == 360.0:
        degrees = 0.0
    return ensure_finite(degrees, "angle_deg")


def angle_between_deg(a: Vec2, b: Vec2) -> float:
    """Smallest unsigned angle between two directions, in [0, 180]."""
    unit_a = a.normalized()
    unit_b = b.normalized()
    cosine = max(-1.0, min(1.0, unit_a.dot(unit_b)))
    return ensure_finite(math.degrees(math.acos(cosine)), "angle_between_deg")


def normalize_screen_point(
    x_px: float,
    y_px: float,
    width: float,
    height: float,
) -> NormalizedPoint:
    """Normalize a pixel coordinate into [0, 1] x [0, 1].

    The pixel point must lie inside the screen bounds; out-of-range input is
    rejected rather than clamped.
    """
    x = ensure_finite(x_px, "x_px")
    y = ensure_finite(y_px, "y_px")
    w = ensure_finite(width, "width")
    h = ensure_finite(height, "height")
    if w <= 0.0 or h <= 0.0:
        raise GeometryError("screen width and height must be positive")
    if x < 0.0 or x > w or y < 0.0 or y > h:
        raise GeometryError("screen point lies outside the screen bounds")
    return NormalizedPoint(x=x / w, y=y / h)
