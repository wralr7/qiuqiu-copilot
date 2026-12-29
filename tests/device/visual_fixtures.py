"""Procedural frames for detector tests; no captured user screenshots."""

from __future__ import annotations

import numpy as np

WIDTH = 1920
HEIGHT = 1080

GOLD = (250, 210, 70)
GREEN = (80, 220, 130)
BRIGHT = (235, 245, 250)
BACKGROUND = (10, 12, 28)


def _frame() -> np.ndarray:
    frame = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
    frame[:, :] = BACKGROUND
    return frame


def _bars(
    frame: np.ndarray,
    *,
    x0: int,
    y0: int,
    width: int,
    height: int,
    count: int,
    step: int,
    color: tuple[int, int, int],
) -> None:
    for index in range(count):
        start = x0 + index * step
        frame[y0 : y0 + height, start : start + width] = color


def success_frame() -> np.ndarray:
    frame = _frame()
    _bars(
        frame,
        x0=650,
        y0=185,
        width=28,
        height=68,
        count=6,
        step=55,
        color=GOLD,
    )
    return frame


def completion_frame() -> np.ndarray:
    frame = _frame()
    _bars(
        frame,
        x0=520,
        y0=155,
        width=65,
        height=130,
        count=8,
        step=100,
        color=GOLD,
    )
    frame[430:700, 820:1100] = GREEN
    frame[910:1010, 800:1120] = GREEN
    return frame


def ready_frame() -> np.ndarray:
    frame = _frame()
    _bars(
        frame,
        x0=560,
        y0=170,
        width=45,
        height=70,
        count=8,
        step=85,
        color=BRIGHT,
    )
    return frame


def no_result_frame() -> np.ndarray:
    frame = _frame()
    frame[220:226, 1000:1006] = GOLD
    return frame


def uncertain_frame() -> np.ndarray:
    frame = _frame()
    frame[200:240, 800:815] = GOLD
    return frame
