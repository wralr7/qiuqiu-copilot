import math

import pytest
from pydantic import ValidationError

from qiuqiu.world.geometry import (
    DegenerateVectorError,
    GeometryError,
    NonFiniteNumberError,
    NormalizedPoint,
    Vec2,
    angle_between_deg,
    angle_deg,
    distance,
    ensure_finite,
    normalize_screen_point,
    relative_vector,
)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_ensure_finite_rejects_non_finite(value: float) -> None:
    with pytest.raises(NonFiniteNumberError):
        ensure_finite(value)


@pytest.mark.parametrize("value", [True, False, "1", None, [1]])
def test_ensure_finite_rejects_non_numbers(value: object) -> None:
    with pytest.raises(NonFiniteNumberError):
        ensure_finite(value)


def test_ensure_finite_accepts_finite_numbers() -> None:
    assert ensure_finite(3) == 3.0
    assert isinstance(ensure_finite(3), float)
    assert ensure_finite(1.5) == 1.5


@pytest.mark.parametrize("x", [float("nan"), float("inf"), float("-inf"), True])
def test_vec2_rejects_invalid_components(x: object) -> None:
    with pytest.raises(ValidationError):
        Vec2(x=x, y=0.0)  # type: ignore[arg-type]


def test_relative_vector_and_distance() -> None:
    origin = Vec2(x=0.0, y=0.0)
    target = Vec2(x=3.0, y=4.0)
    delta = relative_vector(target, origin)
    assert delta == Vec2(x=3.0, y=4.0)
    assert delta.magnitude == pytest.approx(5.0)
    assert distance(origin, target) == pytest.approx(5.0)
    assert distance(Vec2(x=-1.0, y=2.0), Vec2(x=2.0, y=-2.0)) == pytest.approx(5.0)


def test_normalized_vector_and_zero_vector_rejection() -> None:
    unit = Vec2(x=3.0, y=4.0).normalized()
    assert unit.x == pytest.approx(0.6)
    assert unit.y == pytest.approx(0.8)
    assert unit.magnitude == pytest.approx(1.0)
    with pytest.raises(DegenerateVectorError):
        Vec2(x=0.0, y=0.0).normalized()


@pytest.mark.parametrize(
    ("vector", "expected"),
    [
        (Vec2(x=1.0, y=0.0), 0.0),
        (Vec2(x=0.0, y=1.0), 90.0),
        (Vec2(x=-1.0, y=0.0), 180.0),
        (Vec2(x=0.0, y=-1.0), 270.0),
        (Vec2(x=1.0, y=1.0), 45.0),
    ],
)
def test_angle_deg_uses_screen_axes_clockwise(vector: Vec2, expected: float) -> None:
    assert angle_deg(vector) == pytest.approx(expected)


def test_angle_deg_rejects_zero_vector() -> None:
    with pytest.raises(DegenerateVectorError):
        angle_deg(Vec2(x=0.0, y=0.0))


def test_angle_between_deg() -> None:
    assert angle_between_deg(Vec2(x=1.0, y=0.0), Vec2(x=0.0, y=1.0)) == pytest.approx(90.0)
    assert angle_between_deg(Vec2(x=1.0, y=0.0), Vec2(x=-1.0, y=0.0)) == pytest.approx(180.0)
    assert angle_between_deg(Vec2(x=1.0, y=0.0), Vec2(x=1.0, y=0.0)) == pytest.approx(0.0)
    with pytest.raises(DegenerateVectorError):
        angle_between_deg(Vec2(x=0.0, y=0.0), Vec2(x=1.0, y=0.0))


def test_normalize_screen_point_inside_and_edges() -> None:
    center = normalize_screen_point(610.0, 1356.0, 1220.0, 2712.0)
    assert center.x == pytest.approx(0.5)
    assert center.y == pytest.approx(0.5)
    assert normalize_screen_point(0.0, 0.0, 1220.0, 2712.0) == NormalizedPoint(x=0.0, y=0.0)
    assert normalize_screen_point(1220.0, 2712.0, 1220.0, 2712.0) == NormalizedPoint(
        x=1.0, y=1.0
    )


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ((-1.0, 0.0, 1220.0, 2712.0), GeometryError),
        ((1221.0, 0.0, 1220.0, 2712.0), GeometryError),
        ((0.0, 2713.0, 1220.0, 2712.0), GeometryError),
        ((0.0, 0.0, 0.0, 2712.0), GeometryError),
        ((0.0, 0.0, 1220.0, -1.0), GeometryError),
        ((math.nan, 0.0, 1220.0, 2712.0), NonFiniteNumberError),
        ((0.0, 0.0, math.inf, 2712.0), NonFiniteNumberError),
    ],
)
def test_normalize_screen_point_rejects_bad_input(
    args: tuple[float, float, float, float], error: type[Exception]
) -> None:
    with pytest.raises(error):
        normalize_screen_point(*args)


@pytest.mark.parametrize("point", [(-0.1, 0.5), (1.1, 0.5), (0.5, -0.1), (0.5, 1.01)])
def test_normalized_point_rejects_out_of_range(point: tuple[float, float]) -> None:
    with pytest.raises(ValidationError):
        NormalizedPoint(x=point[0], y=point[1])
