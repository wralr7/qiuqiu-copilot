from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from qiuqiu.vision.screen_state import (
    BASELINE_VERSION,
    ConservativeScreenStateClassifier,
    ScreenObservation,
    ScreenPage,
    ScreenStateProvider,
    ui_state_for_page,
)
from qiuqiu.world.models import GameUiState

WIDTH = 640
HEIGHT = 360
IGNORED_E0_DIR = Path(r"D:\QiuQiuCopilot-wt-device\artifacts\m2d")


def rgb_to_bgr(rgb: tuple[float, float, float]) -> tuple[int, int, int]:
    red, green, blue = rgb
    return round(blue * 255), round(green * 255), round(red * 255)


def make_frame(
    rgb: tuple[float, float, float],
    *,
    width: int = WIDTH,
    height: int = HEIGHT,
) -> np.ndarray:
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[:, :] = rgb_to_bgr(rgb)
    return frame


def paint(
    frame: np.ndarray,
    rgb: tuple[float, float, float],
    *,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
) -> None:
    height, width = frame.shape[:2]
    left, right = round(x0 * width), round(x1 * width)
    top, bottom = round(y0 * height), round(y1 * height)
    frame[top:bottom, left:right] = rgb_to_bgr(rgb)


def make_lobby() -> np.ndarray:
    return make_frame((0.80, 0.40, 0.20))


def make_settings() -> np.ndarray:
    return make_frame((0.80, 0.82, 0.65))


def make_modes() -> np.ndarray:
    frame = make_frame((0.35, 0.72, 0.68))
    paint(frame, (0.95, 0.93, 0.78), x0=0.11, x1=0.20, y0=0.03, y1=0.10)
    return frame


def make_training_tab() -> np.ndarray:
    frame = make_frame((0.35, 0.72, 0.68))
    paint(frame, (0.95, 0.93, 0.78), x0=0.36, x1=0.46, y0=0.03, y1=0.10)
    return frame


def make_rules() -> np.ndarray:
    frame = make_frame((0.05, 0.10, 0.35))
    paint(frame, (0.85, 0.95, 0.85), x0=0.25, x1=0.75, y0=0.25, y1=0.75)
    return frame


def make_unknown() -> np.ndarray:
    return make_frame((0.55, 0.55, 0.55))


def make_borderline_lobby() -> np.ndarray:
    frame = make_frame((0.50, 0.50, 0.50))
    paint(frame, (0.80, 0.40, 0.20), x0=0.0, x1=0.60, y0=0.0, y1=0.60)
    return frame


@pytest.fixture(scope="module")
def classifier() -> ConservativeScreenStateClassifier:
    return ConservativeScreenStateClassifier()


def test_provider_protocol_and_page_mapping(
    classifier: ConservativeScreenStateClassifier,
) -> None:
    assert isinstance(classifier, ScreenStateProvider)
    assert ui_state_for_page(ScreenPage.LOBBY) is GameUiState.LOBBY
    assert ui_state_for_page(ScreenPage.MODES) is GameUiState.MENU
    assert ui_state_for_page(ScreenPage.RULES) is GameUiState.MENU
    assert ui_state_for_page(ScreenPage.SETTINGS) is GameUiState.MENU
    assert ui_state_for_page(ScreenPage.TRAINING_TAB) is GameUiState.MENU
    assert ui_state_for_page(ScreenPage.UNKNOWN) is GameUiState.UNKNOWN


@pytest.mark.parametrize(
    ("factory", "expected_page", "expected_ui"),
    [
        (make_lobby, ScreenPage.LOBBY, GameUiState.LOBBY),
        (make_modes, ScreenPage.MODES, GameUiState.MENU),
        (make_rules, ScreenPage.RULES, GameUiState.MENU),
        (make_settings, ScreenPage.SETTINGS, GameUiState.MENU),
        (make_training_tab, ScreenPage.TRAINING_TAB, GameUiState.MENU),
    ],
)
def test_synthetic_pages_classify_with_evidence(
    classifier: ConservativeScreenStateClassifier,
    factory,
    expected_page: ScreenPage,
    expected_ui: GameUiState,
) -> None:
    observation = classifier.observe(factory(), 123.5)
    assert isinstance(observation, ScreenObservation)
    assert observation.timestamp_ms == 123.5
    assert observation.timestamp == 123.5
    assert observation.page is expected_page
    assert observation.ui_state is expected_ui
    assert observation.confidence >= 0.60
    assert observation.is_unknown is False
    assert observation.evidence["reason"] == "rule_matched"
    assert observation.evidence["baseline_version"] == BASELINE_VERSION
    assert "features" in observation.evidence
    assert "matched_rule" in observation.evidence
    assert "margins" in observation.evidence


def test_unknown_frame_fails_closed(classifier: ConservativeScreenStateClassifier) -> None:
    observation = classifier.observe(make_unknown(), 0.0)
    assert observation.page is ScreenPage.UNKNOWN
    assert observation.ui_state is GameUiState.UNKNOWN
    assert observation.confidence == 0.0
    assert observation.is_unknown is True
    assert observation.evidence["reason"] == "no_rule_matched"
    assert observation.ui_state not in {
        GameUiState.ALIVE,
        GameUiState.DEAD,
        GameUiState.SPECTATOR,
    }


def test_low_confidence_and_strict_threshold_fail_closed(
    classifier: ConservativeScreenStateClassifier,
) -> None:
    observation = classifier.observe(make_borderline_lobby(), 10.0)
    assert observation.page is ScreenPage.UNKNOWN
    assert observation.ui_state is GameUiState.UNKNOWN
    assert 0.0 < observation.confidence < 0.60
    assert observation.evidence["reason"] == "below_confidence_threshold"
    assert observation.evidence["best_candidate"] == "lobby"

    strict = ConservativeScreenStateClassifier(min_confidence=0.99)
    strong = strict.observe(make_lobby(), 10.0)
    assert strong.page is ScreenPage.UNKNOWN
    assert strong.ui_state is GameUiState.UNKNOWN
    assert strong.evidence["reason"] == "below_confidence_threshold"
    assert strong.confidence < 0.99


@pytest.mark.parametrize(
    "bad_frame",
    [
        None,
        "not-an-image",
        np.zeros((10, 10), dtype=np.uint8),
        np.zeros((HEIGHT, WIDTH, 4), dtype=np.uint8),
        np.zeros((HEIGHT, WIDTH, 3), dtype=np.float32),
    ],
)
def test_invalid_frames_return_unknown(
    classifier: ConservativeScreenStateClassifier, bad_frame
) -> None:
    observation = classifier.observe(bad_frame, 0.0)
    assert observation.page is ScreenPage.UNKNOWN
    assert observation.ui_state is GameUiState.UNKNOWN
    assert observation.confidence == 0.0
    assert observation.evidence["reason"] == "invalid_frame"


@pytest.mark.parametrize(
    "frame",
    [
        np.zeros((640, 360, 3), dtype=np.uint8),
        np.zeros((180, 320, 3), dtype=np.uint8),
        np.zeros((540, 1110, 3), dtype=np.uint8),
    ],
)
def test_unsupported_frame_geometry_returns_unknown(
    classifier: ConservativeScreenStateClassifier, frame: np.ndarray
) -> None:
    observation = classifier.observe(frame, 0.0)
    assert observation.page is ScreenPage.UNKNOWN
    assert observation.ui_state is GameUiState.UNKNOWN
    assert observation.confidence == 0.0
    assert observation.evidence["reason"] == "unsupported_frame_geometry"


@pytest.mark.parametrize("bad_timestamp", [-1.0, float("nan"), float("inf")])
def test_numeric_invalid_timestamps_raise_value_error(
    classifier: ConservativeScreenStateClassifier, bad_timestamp
) -> None:
    with pytest.raises(ValueError, match="timestamp_ms"):
        classifier.observe(make_lobby(), bad_timestamp)


@pytest.mark.parametrize("bad_timestamp", [True, "0", None])
def test_wrong_type_timestamps_raise_type_error(
    classifier: ConservativeScreenStateClassifier, bad_timestamp
) -> None:
    with pytest.raises(TypeError, match="timestamp_ms"):
        classifier.observe(make_lobby(), bad_timestamp)


@pytest.mark.parametrize("bad_confidence", [-0.1, 1.1, float("nan"), True, "0.5"])
def test_invalid_min_confidence_rejected(bad_confidence) -> None:
    with pytest.raises(ValueError, match="min_confidence"):
        ConservativeScreenStateClassifier(min_confidence=bad_confidence)


def test_ignored_e0_smoke_split_if_present(
    classifier: ConservativeScreenStateClassifier,
) -> None:
    """Smoke-only evaluation on ignored clean E0 screenshots; skipped if absent."""
    if not IGNORED_E0_DIR.is_dir():
        pytest.skip(
            f"ignored clean E0 screenshot directory absent: {IGNORED_E0_DIR}"
        )
    av = pytest.importorskip("av")

    train = {
        "lobby": ["49_back_lobby.png"],
        "modes": ["23_mode_menu_no_popup.png"],
        "rules": ["36_star_escape_rules.png"],
        "settings": [
            "51_default_game_settings.png",
            "52_default_game_settings_top.png",
            "59_default_operation_top.png",
        ],
        "training_tab": [],
        "unknown": ["01_launch.png", "14_after_clear.png"],
    }
    held_out = {
        "lobby": ["07_lobby_after_close.png", "50_lobby_menu.png"],
        "modes": ["45_after_return.png", "46_peak_tab.png"],
        "rules": [],
        "training_tab": ["47_training_tab.png"],
        "settings": [
            "53_game_settings_scroll1.png",
            "60_default_operation_scroll1.png",
            "58_game_settings_end.png",
        ],
        "unknown": [
            "04_after_install_wait.png",
            "22_mode_menu_clean.png",
            "24_all_modes.png",
            "35_star_escape_detail.png",
            "18_lobby_clean.png",
            "20_crop_label2.png",
            "51_crop_version.png",
        ],
    }

    for split_name, split in (("train", train), ("held_out", held_out)):
        total = 0
        correct = 0
        for label, names in split.items():
            for name in names:
                image_path = IGNORED_E0_DIR / name
                if not image_path.is_file():
                    pytest.skip(f"ignored screenshot missing: {image_path}")
                with av.open(str(image_path)) as container:
                    frame_bgr = None
                    for frame in container.decode(video=0):
                        frame_bgr = frame.to_ndarray(format="bgr24")
                        break
                assert frame_bgr is not None
                observation = classifier.observe(frame_bgr, 0.0)
                total += 1
                correct += int(observation.page.value == label)
                assert observation.ui_state is not GameUiState.ALIVE
        assert total > 0
        assert correct == total, f"{split_name}: {correct}/{total}"
