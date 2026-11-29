"""Unit tests for hand recognition accuracy, smoothness, hysteresis, and UI layout.

All tests use synthetic/mock coordinates (hardware-independent).
No camera hardware required.
"""
import math
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure gesturemouse and project modules are importable
_root = Path(__file__).resolve().parent.parent
_pkg_dir = str(_root / "gesturemouse")
if _pkg_dir not in sys.path:
    sys.path.insert(0, _pkg_dir)

from gesture_config import (
    LEFT_CLICK_DISTANCE,
    RIGHT_CLICK_DISTANCE,
    PINCH_ENTER_RATIO,
    PINCH_RELEASE_RATIO,
)
from gesture_detector import GestureDetector
from gesture_state import GestureState
from mouse_controller import LowPassFilter, MouseController, OneEuroFilter
from config import settings


def _make_pt(x, y):
    return (float(x), float(y))


def _make_mock_landmark(x, y, z=0.0):
    return types.SimpleNamespace(x=float(x), y=float(y), z=float(z))


# -----------------------------------------------------------------------------
# 1. OneEuroFilter & Cursor Smoothing Tests
# -----------------------------------------------------------------------------
def test_one_euro_filter_initial_seed_no_jump():
    """Initial sample must initialize filter without jumping from 0."""
    filt = OneEuroFilter(min_cutoff=1.2, beta=0.05)
    first_val = filt.filter(500.0, t=1.0)
    assert first_val == 500.0


def test_one_euro_filter_jitter_suppression():
    """Stationary or slow hand hovering must tightly suppress landmark jitter."""
    filt = OneEuroFilter(min_cutoff=1.0, beta=0.05)
    base = 400.0
    filt.filter(base, t=0.0)

    # Alternate +/- 1.5 pixels at 30 fps
    results = []
    for i in range(1, 20):
        t = i * 0.0333
        noisy = base + (1.5 if i % 2 == 0 else -1.5)
        out = filt.filter(noisy, t=t)
        results.append(out)

    # Filtered output variation must be much smaller than the 3.0px peak-to-peak noise
    max_dev = max(abs(r - base) for r in results[-10:])
    assert max_dev < 0.6, f"Expected jitter suppression < 0.6px, got {max_dev}"


def test_one_euro_filter_fast_movement_responsiveness():
    """Fast movement must dynamically increase cutoff to follow target with minimal lag."""
    filt = OneEuroFilter(min_cutoff=1.0, beta=0.05)
    filt.filter(100.0, t=0.0)

    # Rapid sweep: 60 pixels per frame (1800 px/sec)
    out = None
    for i in range(1, 10):
        t = i * 0.0333
        target = 100.0 + i * 60.0
        out = filt.filter(target, t=t)

    # Last target is 640.0; filtered output should be close (> 600.0)
    assert out > 590.0, f"Expected fast tracking > 590.0, got {out}"


def test_one_euro_filter_reset_on_tracking_loss():
    """When tracking is lost and re-acquired, reset() prevents a jump towards old positions."""
    filt = OneEuroFilter(min_cutoff=1.0, beta=0.05)
    filt.filter(100.0, t=1.0)
    filt.filter(105.0, t=1.033)

    # Hand lost
    filt.reset()

    # Hand reappears at far corner (e.g. 800.0)
    reacquired = filt.filter(800.0, t=3.0)
    assert reacquired == 800.0, f"Expected immediate reacquisition without crawling, got {reacquired}"


# -----------------------------------------------------------------------------
# 2. MouseController & Screen Clamping Tests
# -----------------------------------------------------------------------------
def test_mouse_controller_clamping_and_bounds():
    """Mapped cursor coordinates must strictly stay within screen bounds [0, screen-1]."""
    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.moveTo") as mock_move:
            mc = MouseController()
            assert mc.screen_w == 1920 and mc.screen_h == 1080

            # Test movement beyond margins
            mc.move(-100, -100, 640, 480)
            mock_move.assert_called()
            x1, y1 = mock_move.call_args[0]
            assert 0 <= x1 <= 1919
            assert 0 <= y1 <= 1079

            # Test movement far past right-bottom
            mc.move(1000, 1000, 640, 480)
            x2, y2 = mock_move.call_args[0]
            assert 0 <= x2 <= 1919
            assert 0 <= y2 <= 1079


def test_mouse_controller_reset_tracking_releases_buttons():
    """reset_tracking must unpress buttons and stop dragging to prevent stuck states."""
    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.mouseUp") as mock_up:
            mc = MouseController()
            mc.dragging = True
            mc.left_pressed = True
            mc.right_pressed = True
            mc.click_count = 2

            mc.reset_tracking()

            assert mc.dragging is False
            assert mc.left_pressed is False
            assert mc.right_pressed is False
            assert mc.click_count == 0
            assert mock_up.called


# -----------------------------------------------------------------------------
# 3. Scale-Invariant Geometry & Pinch Hysteresis Tests
# -----------------------------------------------------------------------------
def _build_landmarks_with_scale(palm_distance=150.0, thumb_index_distance=20.0):
    """Build 21 landmarks with defined palm scale and thumb-index distance."""
    # Wrist at (300, 400)
    wrist = (300.0, 400.0)
    # Middle MCP at (300, 400 - palm_distance)
    middle_mcp = (300.0, 400.0 - palm_distance)
    lms = [wrist] * 21
    lms[0] = wrist
    lms[9] = middle_mcp

    # Index finger extended: PIP=(300, 250), TIP=(300, 150)
    lms[6] = (300.0, 250.0)
    lms[8] = (300.0, 150.0)

    # Thumb: PIP=(250, 300), TIP near index tip
    lms[3] = (250.0, 300.0)
    lms[4] = (lms[8][0] - thumb_index_distance, lms[8][1])

    # Other fingers folded down
    for pip, tip in ((10, 12), (14, 16), (18, 20)):
        lms[pip] = (350.0, 250.0)
        lms[tip] = (350.0, 320.0)

    return lms


def test_pinch_hysteresis_stable_drag():
    """Pinch must enter at < enter threshold and remain active until release threshold."""
    gdet = GestureDetector()
    # 1. Close pinch: dist = 25px (< 35px) -> triggers LEFT_CLICK
    lms_pinch = _build_landmarks_with_scale(thumb_index_distance=25.0)
    action1 = gdet.detect(lms_pinch)
    assert action1["state"] == GestureState.LEFT_CLICK
    assert gdet._pinching is True

    # 2. Hand relaxes slightly during drag: dist = 40px (> 35px, but < 45.5px release threshold)
    # Without hysteresis this would accidentally release and drop the drag!
    lms_held = _build_landmarks_with_scale(thumb_index_distance=40.0)
    action2 = gdet.detect(lms_held)
    assert action2["state"] == GestureState.LEFT_CLICK
    assert gdet._pinching is True

    # 3. Intentional release: dist = 55px (> 45.5px release threshold)
    lms_released = _build_landmarks_with_scale(thumb_index_distance=55.0)
    action3 = gdet.detect(lms_released)
    assert action3["state"] != GestureState.LEFT_CLICK
    assert gdet._pinching is False


def test_gesture_detector_reset_on_lost_hand():
    """Resetting GestureDetector clears internal pinch hysteresis state."""
    gdet = GestureDetector()
    lms_pinch = _build_landmarks_with_scale(thumb_index_distance=25.0)
    gdet.detect(lms_pinch)
    assert gdet._pinching is True

    gdet.reset()
    assert gdet._pinching is False


def test_scale_invariant_normalized_coordinates():
    """Gestures in normalized [0, 1] coordinates must work identically to pixel coordinates."""
    gdet = GestureDetector()
    # Normalized coords (wrist at 0.5, 0.8; middle MCP at 0.5, 0.5 -> palm = 0.3)
    lms_norm = [_make_mock_landmark(0.5, 0.8) for _ in range(21)]
    lms_norm[0] = _make_mock_landmark(0.5, 0.8)
    lms_norm[9] = _make_mock_landmark(0.5, 0.5)

    # Index extended
    lms_norm[6] = _make_mock_landmark(0.5, 0.45)
    lms_norm[8] = _make_mock_landmark(0.5, 0.25)
    # Thumb close to index: dist = 0.05 (palm * 0.16 < enter ratio 0.30)
    lms_norm[3] = _make_mock_landmark(0.48, 0.35)
    lms_norm[4] = _make_mock_landmark(0.53, 0.25)

    action = gdet.detect(lms_norm)
    assert action["state"] == GestureState.LEFT_CLICK


# -----------------------------------------------------------------------------
# 4. Preview Resizing & Aspect Ratio Tests
# -----------------------------------------------------------------------------
def test_preview_dimensions_preserve_aspect_ratio():
    """Configured preview dimensions must exactly preserve camera 4:3 aspect ratio."""
    cam_ratio = settings.CAMERA_WIDTH / settings.CAMERA_HEIGHT
    preview_ratio = settings.PREVIEW_WIDTH / settings.PREVIEW_HEIGHT
    assert math.isclose(cam_ratio, preview_ratio, rel_tol=1e-3), \
        f"Preview aspect ratio {preview_ratio} differs from camera {cam_ratio}"
    assert settings.PREVIEW_HEIGHT <= 300, "Preview height must be <= 300px to prevent control cropping"
