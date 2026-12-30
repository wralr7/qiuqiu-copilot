from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = REPO_ROOT / "tools" / "device_probe" / "training_tutorial_runner.py"


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "training_tutorial_runner_test", TOOL_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load training_tutorial_runner tool")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_geometry_math_and_expected_counts() -> None:
    module = _load_tool()
    assert module.wrap_angle(0.0) == 0.0
    assert module.wrap_angle(180.0) == 180.0
    assert module.wrap_angle(-180.0) == 180.0
    assert module.wrap_angle(225.0) == -135.0
    assert module.side_angle_for_triangle(-174.0) == -129.0
    assert module.rotation_segment_angles(-135.0) == [-135.0, -90.0, -45.0]

    endpoint = module.compute_endpoint(90.0, -90.0)
    assert endpoint == (500, 710)
    endpoint = module.compute_endpoint(100.0, 0.0)
    assert endpoint == (600, 800)
    assert module.count_matches(2, 2)
    assert module.count_matches(4, 4)
    assert module.count_matches(8, 7)
    assert module.count_matches(8, 6)
    assert not module.count_matches(8, 4)
    assert not module.count_matches(4, 2)


def _synthetic_frame() -> np.ndarray:
    image = Image.new("RGB", (1920, 1080), (10, 10, 25))
    draw = ImageDraw.Draw(image)
    for cx in (800, 960):
        draw.ellipse((cx - 60, 440, cx + 60, 560), fill=(240, 140, 30))
        draw.ellipse((cx - 14, 455, cx + 14, 469), fill=(190, 210, 30))
    return np.asarray(image)


def test_orange_and_leaf_detection_on_synthetic_frame() -> None:
    module = _load_tool()
    frame = _synthetic_frame()
    orange = module.detect_orange_geometry(frame)
    assert orange is not None
    assert abs(orange["center"][0] - 880.0) <= 3.0
    assert abs(orange["center"][1] - 500.0) <= 3.0
    leaves = module.detect_leaves(frame)
    assert len(leaves) == 2
    centers = sorted(item["center"][0] for item in leaves)
    assert abs(centers[0] - 800.0) <= 2.0
    assert abs(centers[1] - 960.0) <= 2.0


def test_single_player_ball_requires_large_stable_cell() -> None:
    module = _load_tool()
    assert not module.is_single_player_ball(module.analyze_frame(_synthetic_frame()))
    image = Image.new("RGB", (1920, 1080), (10, 10, 25))
    draw = ImageDraw.Draw(image)
    draw.ellipse((800, 380, 1120, 700), fill=(240, 140, 30))
    frame = module.analyze_frame(np.asarray(image))
    assert module.is_single_player_ball(frame)


def test_handshake_icon_template_matching() -> None:
    module = _load_tool()
    template = module.HANDSHAKE_TEMPLATE
    assert template.shape == (42, 50)
    gray = np.full((1080, 1920), 18.0)
    top = 300
    left = 600
    gray[top : top + 42, left : left + 50] = template
    frame = np.stack([gray, gray, gray], axis=2).astype(np.uint8)
    center, score = module.find_handshake_icon(frame)
    assert center is not None
    assert score > 0.99
    assert abs(center[0] - 625.0) <= 1.0
    assert abs(center[1] - 321.0) <= 1.0
