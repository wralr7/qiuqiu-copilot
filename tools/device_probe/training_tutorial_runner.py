"""Continuous triangle-side-merge / rotation-merge tutorial runner (emulator only).

The runner keeps the scrcpy control session open and performs vision analysis
inside the same process so step-1 -> step-2 has no multi-second analysis gap.
It injects only the verified training controls: joystick pointer 1,
split/stop taps, and pointer release; it never enters matchmaking or real
matches.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.device import (
    AdbClient,
    ScrcpySession,
    ScrcpyTouchController,
    TrainingSceneGuard,
    read_scrcpy_version,
)

SCREEN_WIDTH = 1920
SCREEN_HEIGHT = 1080
JOYSTICK_BASE = (500, 800)
SPLIT_BUTTON = (1827, 973)
STOP_BUTTON = (320, 880)
HANDSHAKE_ASSET = (
    Path(__file__).resolve().parent / "assets" / "teammate_handshake_gray.b64"
)
HANDSHAKE_SHAPE = (42, 50)


class TutorialRunAbort(RuntimeError):
    """Structured abort with completed stage details."""

    def __init__(self, code: str, detail: str, evidence: dict[str, Any] | None = None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.evidence = evidence or {}


def wrap_angle(angle_deg: float) -> float:
    value = (float(angle_deg) + 180.0) % 360.0 - 180.0
    if value == -180.0:
        return 180.0
    return value


def compute_endpoint(
    radius_px: float,
    angle_deg: float,
    *,
    origin: tuple[int, int] = JOYSTICK_BASE,
) -> tuple[int, int]:
    rad = math.radians(float(angle_deg))
    x = round(origin[0] + float(radius_px) * math.cos(rad))
    y = round(origin[1] + float(radius_px) * math.sin(rad))
    x = max(1, min(SCREEN_WIDTH - 2, x))
    y = max(1, min(SCREEN_HEIGHT - 2, y))
    return x, y


def angle_between(
    source: tuple[float, float], target: tuple[float, float]
) -> float:
    return wrap_angle(
        math.degrees(math.atan2(target[1] - source[1], target[0] - source[0]))
    )


def side_angle_for_triangle(target_angle_deg: float) -> float:
    return wrap_angle(target_angle_deg + 45.0)


def rotation_segment_angles(target_angle_deg: float) -> list[float]:
    return [wrap_angle(target_angle_deg + 45.0 * i) for i in range(3)]


def count_matches(expected: int, count: int) -> bool:
    if expected == 8:
        # One leaf can be occluded by an overlapping face/name; a missed
        # split leaves 4, so >=6 distinguishes 8 cells from a missed split.
        return count >= 6
    return count == expected


def is_single_player_ball(frame: dict[str, Any]) -> bool:
    """A stable tutorial round-start cell (ignore arrow/confetti leaves)."""
    orange = frame.get("orange")
    if orange is None:
        return False
    x0, y0, x1, y1 = orange["bbox"]
    width = x1 - x0
    height = y1 - y0
    return (
        width >= 240
        and height >= 240
        and orange["orange_pixels_downsampled"] >= 10000
    )


def _load_handshake_template() -> np.ndarray:
    raw = base64.b64decode(HANDSHAKE_ASSET.read_bytes())
    array = np.frombuffer(raw, dtype=np.uint8).astype(np.float64)
    if array.size != HANDSHAKE_SHAPE[0] * HANDSHAKE_SHAPE[1]:
        raise ValueError("invalid handshake template asset size")
    return array.reshape(HANDSHAKE_SHAPE)


HANDSHAKE_TEMPLATE = _load_handshake_template()


def _components(mask: np.ndarray, min_area: int) -> list[dict[str, Any]]:
    height, width = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    results: list[dict[str, Any]] = []
    for y, x in zip(*np.where(mask)):
        if seen[y, x]:
            continue
        stack = [(int(y), int(x))]
        seen[y, x] = True
        xs: list[int] = []
        ys: list[int] = []
        while stack:
            yy, xx = stack.pop()
            xs.append(xx)
            ys.append(yy)
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = yy + dy, xx + dx
                if (
                    0 <= ny < height
                    and 0 <= nx < width
                    and mask[ny, nx]
                    and not seen[ny, nx]
                ):
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if len(xs) < min_area:
            continue
        results.append(
            {
                "area": len(xs),
                "cx": float(np.mean(xs)),
                "cy": float(np.mean(ys)),
                "x0": int(min(xs)),
                "x1": int(max(xs)),
                "y0": int(min(ys)),
                "y1": int(max(ys)),
                "w": int(max(xs) - min(xs) + 1),
                "h": int(max(ys) - min(ys) + 1),
            }
        )
    results.sort(key=lambda item: -item["area"])
    return results


def detect_orange_geometry(rgb: np.ndarray) -> dict[str, Any] | None:
    """Approximate player cluster center from orange mask bounding box."""
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        return None
    down = rgb[::2, ::2].astype(np.int32)
    red, green, blue = down[:, :, 0], down[:, :, 1], down[:, :, 2]
    mask = (
        (red > 150)
        & (green > 60)
        & (green < 220)
        & (blue < 130)
        & ((red - blue) > 60)
        & ((red - green) > 20)
    )
    roi = np.zeros_like(mask, dtype=bool)
    roi[100:425, 150:800] = True
    mask &= roi
    comps = [c for c in _components(mask, 400)]
    if not comps:
        return None
    xs0 = min(c["x0"] for c in comps) * 2
    ys0 = min(c["y0"] for c in comps) * 2
    xs1 = max(c["x1"] for c in comps) * 2
    ys1 = max(c["y1"] for c in comps) * 2
    return {
        "center": [round((xs0 + xs1) / 2.0, 1), round((ys0 + ys1) / 2.0, 1)],
        "bbox": [xs0, ys0, xs1, ys1],
        "components": len(comps),
        "orange_pixels_downsampled": int(sum(c["area"] for c in comps)),
    }


def detect_leaves(rgb: np.ndarray) -> list[dict[str, Any]]:
    """Count leaf blobs; one leaf per orange player cell (occlusion possible)."""
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        return []
    arr = rgb.astype(np.int32)
    red, green, blue = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mask = (
        (green > 80)
        & (green > red - 15)
        & ((green - blue) > 35)
        & (red > 40)
        & (red < 235)
        & (blue < 150)
    )
    roi = np.zeros_like(mask, dtype=bool)
    roi[240:850, 300:1600] = True
    mask &= roi
    leaves: list[dict[str, Any]] = []
    for comp in _components(mask, 60):
        aspect = comp["w"] / max(comp["h"], 1)
        if (
            60 <= comp["area"] <= 1800
            and 12 <= comp["w"] <= 100
            and 6 <= comp["h"] <= 50
            and 1.75 <= aspect <= 3.3
        ):
            leaves.append(
                {
                    "area": comp["area"],
                    "center": [round(comp["cx"], 1), round(comp["cy"], 1)],
                    "width": comp["w"],
                    "height": comp["h"],
                }
            )
    return leaves


def _to_gray(rgb: np.ndarray) -> np.ndarray:
    return (
        0.299 * rgb[:, :, 0].astype(np.float64)
        + 0.587 * rgb[:, :, 1].astype(np.float64)
        + 0.114 * rgb[:, :, 2].astype(np.float64)
    )


def _ncc_map(image: np.ndarray, template: np.ndarray) -> np.ndarray:
    height, width = image.shape
    th, tw = template.shape
    t0 = template - template.mean()
    shape = (height, width)
    corr = np.fft.irfft2(
        np.fft.rfft2(image, shape) * np.conj(np.fft.rfft2(t0, shape)),
        shape,
    )[: height - th + 1, : width - tw + 1]
    ii = np.pad(image, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    ii2 = np.pad(image * image, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    total = (
        ii[th:, tw:] - ii[:-th, tw:] - ii[th:, :-tw] + ii[:-th, :-tw]
    )
    total2 = (
        ii2[th:, tw:] - ii2[:-th, tw:] - ii2[th:, :-tw] + ii2[:-th, :-tw]
    )
    count = th * tw
    variance = np.maximum(total2 - total * total / count, 1e-6)
    denom = np.sqrt(variance * float(np.sum(t0 * t0)))
    return corr / np.maximum(denom, 1e-9)


def find_handshake_icon(rgb: np.ndarray) -> tuple[tuple[float, float] | None, float]:
    gray = _to_gray(rgb)
    x0, x1, y0, y1 = 300, 1600, 200, 850
    roi = gray[y0:y1, x0:x1]
    ncc = _ncc_map(roi, HANDSHAKE_TEMPLATE)
    idx = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
    score = float(ncc[idx])
    th, tw = HANDSHAKE_TEMPLATE.shape
    center = (float(idx[1] + x0 + tw / 2.0), float(idx[0] + y0 + th / 2.0))
    return center, score


def _convolve_same(image: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    height, width = image.shape
    kh, kw = kernel.shape
    pad_h, pad_w = kh // 2, kw // 2
    shape = (height + kh - 1, width + kw - 1)
    out = np.fft.irfft2(
        np.fft.rfft2(image, shape) * np.fft.rfft2(kernel, shape), shape
    )
    return out[pad_h : pad_h + height, pad_w : pad_w + width]


def refine_teammate_center(
    rgb: np.ndarray,
    icon_center: tuple[float, float],
) -> tuple[tuple[float, float], float]:
    gray = _to_gray(rgb)
    cx0, cy0 = round(icon_center[0]), round(icon_center[1])
    margin = 170
    x0 = max(0, cx0 - margin)
    x1 = min(gray.shape[1], cx0 + margin)
    y0 = max(0, cy0 - margin)
    y1 = min(gray.shape[0], cy0 + margin)
    roi = gray[y0:y1, x0:x1]
    height, width = roi.shape
    yy, xx = np.mgrid[0:height, 0:width]
    valid = np.hypot(xx - (cx0 - x0), yy - (cy0 - y0)) <= 70.0
    best_score = -1e18
    best_center = (float(cx0), float(cy0))
    for radius in range(50, 81, 5):
        ksize = 2 * radius + 45
        half = ksize // 2
        ky, kx = np.mgrid[-half : half + 1, -half : half + 1]
        dist = np.hypot(kx, ky)
        kernel_in = (dist <= radius).astype(np.float64)
        kernel_ann = ((dist > radius + 6) & (dist <= radius + 22)).astype(
            np.float64
        )
        inside = _convolve_same(roi, kernel_in) / kernel_in.sum()
        annulus = _convolve_same(roi, kernel_ann) / kernel_ann.sum()
        score = np.where(valid, inside - 0.7 * annulus, -1e18)
        idx = np.unravel_index(int(np.argmax(score)), score.shape)
        value = float(score[idx])
        if value > best_score:
            best_score = value
            best_center = (float(idx[1] + x0), float(idx[0] + y0))
    return best_center, best_score


def analyze_frame(rgb: np.ndarray) -> dict[str, Any]:
    orange = detect_orange_geometry(rgb)
    leaves = detect_leaves(rgb)
    icon_center, icon_score = find_handshake_icon(rgb)
    teammate_center = None
    teammate_score = None
    if icon_center is not None and icon_score >= 0.55:
        teammate_center, teammate_score = refine_teammate_center(rgb, icon_center)
    return {
        "orange": orange,
        "leaves": leaves,
        "leaf_count": len(leaves),
        "icon_center": list(icon_center) if icon_center else None,
        "icon_score": round(icon_score, 4),
        "teammate_center": list(teammate_center) if teammate_center else None,
        "teammate_score": (
            round(teammate_score, 2) if teammate_score is not None else None
        ),
    }


class ContinuousTutorialRunner:
    def __init__(
        self,
        adb: AdbClient,
        *,
        scrcpy_dir: str,
        artifact_dir: str,
        technique: str,
        radius_px: float,
        step2_radius_px: float = 90.0,
        rounds: int = 3,
    ) -> None:
        self.adb = adb
        self.scrcpy_dir = scrcpy_dir
        self.out = Path(artifact_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self.technique = technique
        self.radius_px = float(radius_px)
        self.step2_radius_px = float(step2_radius_px)
        self.rounds = int(rounds)
        self.started = time.monotonic()
        self.events: list[dict[str, Any]] = []
        self.round_reports: list[dict[str, Any]] = []
        self.guard = TrainingSceneGuard(adb, training_confirmed=True)
        self.guard.verify()
        self._guard_checked = time.monotonic()

    def elapsed_ms(self) -> float:
        return round((time.monotonic() - self.started) * 1000.0, 2)

    def event(self, stage: str, **details: Any) -> None:
        self.events.append(
            {"stage": stage, "elapsed_ms": self.elapsed_ms(), **details}
        )

    def verify_scene(self, stage: str) -> None:
        # Guard verifies foreground/package; avoid reading its internal cache
        # assumptions and keep calls bounded in the hot path.
        self.guard.verify()
        self._guard_checked = time.monotonic()
        self.event(stage, guard_ok=True)

    def capture(self, name: str) -> tuple[np.ndarray, str]:
        path = self.out / name
        self.adb.screencap_png(path)
        rgb = np.asarray(Image.open(path).convert("RGB"))
        return rgb, str(path)

    def _tap(self, controller: ScrcpyTouchController, pointer: int, xy: tuple[int, int], ms: float) -> None:
        controller.down(pointer, xy[0], xy[1])
        time.sleep(ms / 1000.0)
        controller.up(pointer)

    def _split_click(
        self,
        controller: ScrcpyTouchController,
        *,
        count: int = 1,
        gap_ms: float = 170.0,
    ) -> None:
        for index in range(count):
            self._tap(controller, 2, SPLIT_BUTTON, 80.0)
            if index + 1 < count:
                time.sleep(gap_ms / 1000.0)

    def _joy_split(
        self,
        controller: ScrcpyTouchController,
        *,
        angle_deg: float,
        radius_px: float,
        hold_ms: float = 650.0,
        post_hold_ms: float = 400.0,
    ) -> tuple[int, int]:
        endpoint = compute_endpoint(radius_px, angle_deg)
        t0 = time.monotonic()
        controller.down(1, JOYSTICK_BASE[0], JOYSTICK_BASE[1])
        controller.move(1, endpoint[0], endpoint[1])
        time.sleep(hold_ms / 1000.0)
        controller.down(2, SPLIT_BUTTON[0], SPLIT_BUTTON[1])
        time.sleep(0.08)
        controller.up(2)
        time.sleep(post_hold_ms / 1000.0)
        controller.up(1)
        self.event(
            "joy_split",
            angle_deg=round(wrap_angle(angle_deg), 2),
            radius_px=round(float(radius_px), 2),
            endpoint=list(endpoint),
            hold_ms=round(hold_ms, 1),
            post_hold_ms=round(post_hold_ms, 1),
            split_down_ms=80.0,
            duration_ms=round((time.monotonic() - t0) * 1000.0, 1),
        )
        return endpoint

    def _round_ready_analysis(
        self,
        name: str,
        *,
        timeout_s: float = 8.0,
    ) -> tuple[np.ndarray, dict[str, Any], str]:
        deadline = time.monotonic() + timeout_s
        last: dict[str, Any] | None = None
        path = str(self.out / name)
        while time.monotonic() < deadline:
            rgb, path = self.capture(name)
            frame = analyze_frame(rgb)
            last = frame
            if (
                is_single_player_ball(frame)
                and frame["teammate_center"] is not None
                and frame["icon_score"] >= 0.55
            ):
                return rgb, frame, path
            time.sleep(0.2)
        raise TutorialRunAbort(
            "round_ready_timeout",
            f"did not observe single player cell + teammate within {timeout_s}s",
            {"last_frame": last, "screenshot": path},
        )

    def _angle_from_frame(self, frame: dict[str, Any]) -> tuple[float, dict[str, Any]]:
        orange = frame.get("orange")
        teammate = frame.get("teammate_center")
        if orange is None or teammate is None:
            raise TutorialRunAbort(
                "geometry_missing",
                "orange player geometry or teammate center is missing",
                {"frame": frame},
            )
        player_center = tuple(orange["center"])
        teammate_point = tuple(teammate)
        angle = angle_between(player_center, teammate_point)  # type: ignore[arg-type]
        return angle, {
            "player_center": list(player_center),
            "teammate_center": list(teammate_point),
            "target_angle_deg": round(angle, 2),
            "orange_bbox": orange["bbox"],
            "leaf_count": frame["leaf_count"],
            "icon_score": frame["icon_score"],
            "teammate_score": frame["teammate_score"],
        }

    def _wait_round_outcome(
        self,
        *,
        round_no: int,
        final_round: bool,
        timeout_s: float = 6.0,
    ) -> tuple[str, dict[str, Any], str]:
        deadline = time.monotonic() + timeout_s
        last_frame: dict[str, Any] | None = None
        screenshot = str(self.out / f"round{round_no}_after.png")
        while time.monotonic() < deadline:
            rgb, screenshot = self.capture(f"round{round_no}_after.png")
            frame = analyze_frame(rgb)
            last_frame = frame
            if is_single_player_ball(frame):
                if not final_round:
                    return "next_round", frame, screenshot
                return "reset_after_final", frame, screenshot
            if frame["leaf_count"] == 0 and frame["orange"] is None:
                time.sleep(0.45)
                rgb2, screenshot = self.capture(f"round{round_no}_after.png")
                frame2 = analyze_frame(rgb2)
                if frame2["leaf_count"] == 0 and frame2["orange"] is None:
                    return "completion_candidate", frame2, screenshot
            time.sleep(0.25)
        raise TutorialRunAbort(
            "round_not_reset_or_completed",
            f"after step2 no single-cell reset/completion within {timeout_s}s",
            {"round": round_no, "last_frame": last_frame, "screenshot": screenshot},
        )

    def _run_triangle_round(
        self,
        controller: ScrcpyTouchController,
        *,
        round_no: int,
    ) -> dict[str, Any]:
        round_report: dict[str, Any] = {
            "round": round_no,
            "technique": "triangle_side_merge",
            "radius_px": self.radius_px,
            "step2_radius_px": self.step2_radius_px,
        }
        _, frame, _ = self._round_ready_analysis(f"round{round_no}_start.png")
        target_angle, geometry = self._angle_from_frame(frame)
        round_report["start_geometry"] = geometry
        side_angle = side_angle_for_triangle(target_angle)
        round_report["side_angle_deg"] = round(side_angle, 2)
        self.event(
            "round_start",
            round=round_no,
            target_angle=round(target_angle, 2),
            side_angle=round(side_angle, 2),
            frame=geometry,
        )
        self.verify_scene(f"round{round_no}_before_step1")
        # Step 1: two independent side splits.
        self._joy_split(
            controller,
            angle_deg=side_angle,
            radius_px=self.radius_px,
            hold_ms=650.0,
            post_hold_ms=400.0,
        )
        split1_started = time.monotonic()
        rgb1, _ = self.capture(f"round{round_no}_split1.png")
        frame1 = analyze_frame(rgb1)
        count1 = frame1["leaf_count"]
        round_report["split1"] = {"leaf_count": count1, "frame": frame1}
        if not count_matches(2, count1):
            time.sleep(0.15)
            rgb1, _ = self.capture(f"round{round_no}_split1.png")
            frame1 = analyze_frame(rgb1)
            count1 = frame1["leaf_count"]
            round_report["split1_retry_check"] = {"leaf_count": count1, "frame": frame1}
        if not count_matches(2, count1):
            raise TutorialRunAbort(
                "triangle_split1_not_2",
                f"expected 2 cells after first side split, observed {count1}",
                {"round": round_no, "round_report": round_report},
            )
        # Keep the proven 1.2s independent-start spacing; analysis time counts.
        remaining = 1.2 - (time.monotonic() - split1_started)
        if remaining > 0:
            time.sleep(remaining)
        self._joy_split(
            controller,
            angle_deg=side_angle,
            radius_px=self.radius_px,
            hold_ms=650.0,
            post_hold_ms=400.0,
        )
        split2_started = time.monotonic()
        rgb2, _ = self.capture(f"round{round_no}_split2.png")
        frame2 = analyze_frame(rgb2)
        count2 = frame2["leaf_count"]
        round_report["split2"] = {"leaf_count": count2, "frame": frame2}
        if not count_matches(4, count2):
            time.sleep(0.15)
            rgb2, _ = self.capture(f"round{round_no}_split2.png")
            frame2 = analyze_frame(rgb2)
            count2 = frame2["leaf_count"]
            round_report["split2_retry_check"] = {"leaf_count": count2, "frame": frame2}
        if not count_matches(4, count2):
            raise TutorialRunAbort(
                "triangle_split2_not_4",
                f"expected 4 cells after second side split, observed {count2}",
                {"round": round_no, "round_report": round_report},
            )
        # Step 2 immediately from the same screenshot: recompute current
        # teammate direction and pull toward teammate with small radius.
        target2, geometry2 = self._angle_from_frame(frame2)
        round_report["step2_geometry"] = geometry2
        step2_endpoint = compute_endpoint(self.step2_radius_px, target2)
        round_report["step2_endpoint"] = list(step2_endpoint)
        round_report["step2_start_delay_ms"] = round(
            (time.monotonic() - split2_started) * 1000.0, 1
        )
        self.event(
            "triangle_step2_start",
            round=round_no,
            target_angle=round(target2, 2),
            endpoint=list(step2_endpoint),
            delay_since_split2_up_ms=round(
                (time.monotonic() - split2_started) * 1000.0, 1
            ),
        )
        controller.down(1, JOYSTICK_BASE[0], JOYSTICK_BASE[1])
        controller.move(1, step2_endpoint[0], step2_endpoint[1])
        time.sleep(0.45)
        self._split_click(controller, count=10, gap_ms=170.0)
        time.sleep(0.3)
        self.capture(f"round{round_no}_step2_during.png")
        controller.up(1)
        time.sleep(0.6)
        self.capture(f"round{round_no}_step2_after.png")
        round_report["step2_duration_ms"] = round(
            (time.monotonic() - split2_started) * 1000.0, 1
        )
        return round_report

    def _run_rotation_round(
        self,
        controller: ScrcpyTouchController,
        *,
        round_no: int,
    ) -> dict[str, Any]:
        round_report: dict[str, Any] = {
            "round": round_no,
            "technique": "rotation_merge",
            "radius_px": self.radius_px,
        }
        _, frame, _ = self._round_ready_analysis(f"round{round_no}_start.png")
        target_angle, geometry = self._angle_from_frame(frame)
        round_report["start_geometry"] = geometry
        angles = rotation_segment_angles(target_angle)
        round_report["segment_angles_deg"] = [
            round(value, 2) for value in angles
        ]
        self.event(
            "round_start",
            round=round_no,
            target_angle=round(target_angle, 2),
            segment_angles=[round(v, 2) for v in angles],
            frame=geometry,
        )
        self.verify_scene(f"round{round_no}_before_step1")
        endpoints = [compute_endpoint(self.radius_px, angle) for angle in angles]
        round_report["segment_endpoints"] = [list(p) for p in endpoints]
        expected_counts = [2, 4, 8]
        retries = 0
        controller.down(1, JOYSTICK_BASE[0], JOYSTICK_BASE[1])
        try:
            for index, (angle, endpoint) in enumerate(zip(angles, endpoints)):
                controller.move(1, endpoint[0], endpoint[1])
                time.sleep(0.55)
                controller.down(2, SPLIT_BUTTON[0], SPLIT_BUTTON[1])
                time.sleep(0.08)
                controller.up(2)
                split_time = time.monotonic()
                # Quick in-script leaf count while joystick still held.
                time.sleep(0.18)
                rgb, _ = self.capture(f"round{round_no}_split{index + 1}.png")
                observed = analyze_frame(rgb)["leaf_count"]
                if not count_matches(expected_counts[index], observed):
                    time.sleep(0.15)
                    rgb, _ = self.capture(
                        f"round{round_no}_split{index + 1}.png"
                    )
                    observed = analyze_frame(rgb)["leaf_count"]
                retried = False
                if not count_matches(expected_counts[index], observed) and retries < 3:
                    retried = True
                    retries += 1
                    self.event(
                        "rotation_split_retry",
                        round=round_no,
                        segment=index + 1,
                        observed=observed,
                        expected=expected_counts[index],
                    )
                    time.sleep(0.25)
                    controller.down(2, SPLIT_BUTTON[0], SPLIT_BUTTON[1])
                    time.sleep(0.08)
                    controller.up(2)
                    time.sleep(0.25)
                    rgb, _ = self.capture(
                        f"round{round_no}_split{index + 1}.png"
                    )
                    observed = analyze_frame(rgb)["leaf_count"]
                round_report[f"split{index + 1}"] = {
                    "angle_deg": round(angle, 2),
                    "endpoint": list(endpoint),
                    "expected_count": expected_counts[index],
                    "observed_leaf_count": observed,
                    "retried": retried,
                }
                if not count_matches(expected_counts[index], observed):
                    raise TutorialRunAbort(
                        f"rotation_split{index + 1}_count",
                        f"expected {expected_counts[index]} cells, observed {observed}",
                        {"round": round_no, "round_report": round_report},
                    )
                if index < 2:
                    # Match proven ~0.55s post-split interval; detection time
                    # counts toward it.
                    remaining = 0.55 - (time.monotonic() - split_time)
                    if remaining > 0:
                        time.sleep(remaining)
            # Wait ~0.6s after third split, then release the held joystick.
            time.sleep(0.6)
            self.capture(f"round{round_no}_step1_ready.png")
        finally:
            controller.up(1)
        time.sleep(0.8)
        self.capture(f"round{round_no}_step1_after.png")
        # Step 2: tap the joystick to stop, wait ~0.55s, then 8 split taps.
        self._tap(controller, 1, STOP_BUTTON, 60.0)
        time.sleep(0.55)
        self.capture(f"round{round_no}_stop_after.png")
        stop_time = time.monotonic()
        self._split_click(controller, count=8, gap_ms=170.0)
        round_report["step2"] = {
            "stop_tap": list(STOP_BUTTON),
            "stop_tap_ms": 60.0,
            "split_clicks": 8,
            "split_down_ms": 80.0,
            "split_gap_ms": 170.0,
            "step2_elapsed_ms": round(
                (time.monotonic() - stop_time) * 1000.0, 1
            ),
        }
        time.sleep(0.6)
        self.capture(f"round{round_no}_rapid_after.png")
        return round_report

    def run(self) -> dict[str, Any]:
        report: dict[str, Any] = {
            "status": "running",
            "technique": self.technique,
            "radius_px": self.radius_px,
            "step2_radius_px": self.step2_radius_px,
            "attempts_requested": self.rounds,
            "attempts_finished": 0,
            "round_reports": self.round_reports,
            "events": self.events,
        }
        version = read_scrcpy_version(self.scrcpy_dir)
        controller: ScrcpyTouchController | None = None
        session: ScrcpySession | None = None
        try:
            session = ScrcpySession.start(
                self.adb,
                self.scrcpy_dir,
                version=version,
                video=False,
                control=True,
            )
            if session.control_socket is None:
                raise TutorialRunAbort("no_control_socket", "scrcpy control socket absent")
            controller = ScrcpyTouchController(
                session.control_socket, SCREEN_WIDTH, SCREEN_HEIGHT
            )
            for round_no in range(1, self.rounds + 1):
                final_round = round_no == self.rounds
                round_report: dict[str, Any] | None = None
                try:
                    if self.technique == "triangle":
                        round_report = self._run_triangle_round(
                            controller, round_no=round_no
                        )
                    else:
                        round_report = self._run_rotation_round(
                            controller, round_no=round_no
                        )
                    outcome, frame, shot = self._wait_round_outcome(
                        round_no=round_no, final_round=final_round
                    )
                    round_report["outcome"] = outcome
                    round_report["outcome_frame"] = frame
                    round_report["outcome_screenshot"] = shot
                    self.round_reports.append(round_report)
                    self.event(
                        "round_outcome",
                        round=round_no,
                        outcome=outcome,
                        leaf_count=frame["leaf_count"],
                    )
                    if outcome == "completion_candidate":
                        report["attempts_finished"] = round_no
                        report["status"] = "completion_page_candidate"
                        break
                    report["attempts_finished"] = round_no
                except TutorialRunAbort as exc:
                    self.round_reports.append(
                        round_report
                        if round_report is not None
                        else {
                            "round": round_no,
                            "technique": self.technique,
                            "abort_code": exc.code,
                        }
                    )
                    raise
            else:
                if report["status"] == "running":
                    report["status"] = "attempts_finished_next_round_observed"
        except TutorialRunAbort as exc:
            report["status"] = f"aborted_{exc.code}"
            report["abort_code"] = exc.code
            report["abort_detail"] = exc.detail
            report["abort_evidence"] = exc.evidence
        except Exception as exc:  # noqa: BLE001 - report and always clean up
            report["status"] = "aborted_exception"
            report["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            cleanup_issues: list[str] = []
            if controller is not None:
                try:
                    report["active_pointer_ids_after"] = list(
                        controller.active_pointer_ids
                    )
                    controller.close()
                except Exception as exc:  # noqa: BLE001
                    cleanup_issues.append(f"controller: {type(exc).__name__}: {exc}")
                time.sleep(0.35)
            if session is not None:
                try:
                    session.close()
                except Exception as exc:  # noqa: BLE001
                    cleanup_issues.append(f"session: {type(exc).__name__}: {exc}")
            report["cleanup_issues"] = cleanup_issues
            report["elapsed_s"] = round(time.monotonic() - self.started, 3)
            report["finished_at_local"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", default="emulator-5556")
    parser.add_argument("--scrcpy-dir", default="ops/local/tools/scrcpy-3.3.4")
    parser.add_argument("--artifact-dir", default="artifacts/m3s")
    parser.add_argument("--radius", type=float, default=90.0)
    parser.add_argument("--step2-radius", type=float, default=90.0)
    parser.add_argument("--rounds", type=int, default=3)
    sub = parser.add_subparsers(dest="technique", required=True)
    sub.add_parser("triangle", help="triangle side merge tutorial")
    sub.add_parser("rotation", help="rotation merge tutorial")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    adb = AdbClient(args.adb)
    adb.select_device(args.serial)
    runner = ContinuousTutorialRunner(
        adb,
        scrcpy_dir=args.scrcpy_dir,
        artifact_dir=args.artifact_dir,
        technique=args.technique,
        radius_px=args.radius,
        step2_radius_px=args.step2_radius,
        rounds=args.rounds,
    )
    report = runner.run()
    report_path = Path(args.artifact_dir) / "run_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in {
        "completion_page_candidate",
        "attempts_finished_next_round_observed",
    } and not report.get("cleanup_issues") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error": f"{type(exc).__name__}: {exc}"}))
        raise SystemExit(1) from exc
