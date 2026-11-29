"""Regression tests for Priority 1: Mouse click accuracy and state machine.

Tests:
1. Left-click recognition with synthetic landmarks.
2. Right-click recognition with synthetic landmarks.
3. No click for ambiguous gestures.
4. Exactly one click for sustained pinch gesture (no repeat click per frame).
5. A second click occurs only after release and a new pinch.
6. Drag state engages upon sustained pinch hold and releases cleanly without extra click.
7. Scrolling never triggers click or right click.
8. Tracking loss releases any held mouse button without stuck states.
"""
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_pkg_dir = str(Path(__file__).resolve().parent.parent / "gesturemouse")
if _pkg_dir not in sys.path:
    sys.path.insert(0, _pkg_dir)

from gesture_config import (
    CLICK_STABLE_FRAMES,
    DRAG_HOLD_TIME,
    LEFT_CLICK_DISTANCE,
    RELEASE_STABLE_FRAMES,
    RIGHT_CLICK_DISTANCE,
    RIGHT_CLICK_STABLE_FRAMES,
)
from gesture_detector import GestureDetector
from gesture_state import GestureState
from mouse_controller import MouseController, MouseStateMachine


def _pixel_landmarks(index_up=True, middle_up=False, ring_up=False, pinky_up=False,
                     thumb_index_dist=100, thumb_middle_dist=100, index_middle_dist=100):
    """Build 21 (x, y) coordinates in pixel space (640x480)."""
    px = [(300, 400)] * 21
    # 0: wrist
    px[0] = (300, 400)
    # 3: thumb joint, 4: thumb tip
    px[3] = (250, 300)
    px[4] = (200, 300)

    # Index (tip=8, pip=6)
    px[6] = (300, 250)
    px[8] = (300, 150) if index_up else (300, 320)

    # Middle (tip=12, pip=10)
    px[10] = (350, 250)
    px[12] = (350, 150) if middle_up else (350, 320)

    # Ring (tip=16, pip=14)
    px[14] = (400, 250)
    px[16] = (400, 150) if ring_up else (400, 320)

    # Pinky (tip=20, pip=18)
    px[18] = (450, 250)
    px[20] = (450, 150) if pinky_up else (450, 320)

    # Override tip positions for target distances
    if thumb_index_dist < 50:
        px[4] = (px[8][0] - thumb_index_dist, px[8][1])
    elif thumb_middle_dist < 50:
        px[4] = (px[12][0] - thumb_middle_dist, px[12][1])

    if index_middle_dist < 50:
        px[12] = (px[8][0] + index_middle_dist, px[8][1])

    return px


def test_left_click_recognition_synthetic():
    """Thumb + index pinched (< LEFT_CLICK_DISTANCE) detects LEFT_CLICK."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=True, thumb_index_dist=20)
    action = gdet.detect(px)
    assert action["state"] == GestureState.LEFT_CLICK


def test_right_click_recognition_synthetic():
    """Index + middle touching while ring/pinky down detects RIGHT_CLICK."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=True, middle_up=True, ring_up=False, pinky_up=False,
                          index_middle_dist=20, thumb_index_dist=80, thumb_middle_dist=80)
    action = gdet.detect(px)
    assert action["state"] == GestureState.RIGHT_CLICK


def test_ambiguous_gesture_no_click():
    """Open hand or all fingers up does NOT trigger LEFT_CLICK or RIGHT_CLICK."""
    gdet = GestureDetector()
    # All 4 fingers up -> scroll, not click
    px = _pixel_landmarks(index_up=True, middle_up=True, ring_up=True, pinky_up=True,
                          thumb_index_dist=80)
    action = gdet.detect(px)
    assert action["state"] != GestureState.LEFT_CLICK
    assert action["state"] != GestureState.RIGHT_CLICK


def test_state_machine_sustained_pinch_single_click():
    """Sustained pinch triggers exactly one left-click, not one per frame."""
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    action = {"state": GestureState.LEFT_CLICK, "x": 300, "y": 200}

    # Frame 1: debounce stage
    label1 = sm.update(action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 0

    # Frame 2: reaches CLICK_STABLE_FRAMES -> triggers single click
    label2 = sm.update(action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 1
    assert "CLICK" in label2

    # Frames 3..10: sustained pinch before DRAG_HOLD_TIME threshold
    for _ in range(8):
        sm.update(action, mock_mouse, 640, 480)
    # Must STILL be exactly 1 click
    assert mock_mouse.left_click.call_count == 1


def test_second_click_only_after_release_and_new_pinch():
    """A second click requires full release frames followed by a new pinch."""
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    pinch_action = {"state": GestureState.LEFT_CLICK, "x": 300, "y": 200}
    release_action = {"state": GestureState.MOVE, "x": 300, "y": 200}

    # 1. First pinch: triggers 1 click
    for _ in range(CLICK_STABLE_FRAMES):
        sm.update(pinch_action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 1

    # 2. Release for RELEASE_STABLE_FRAMES frames to rearm
    for _ in range(RELEASE_STABLE_FRAMES):
        sm.update(release_action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 1  # No extra clicks

    # 3. New pinch: triggers second click
    for _ in range(CLICK_STABLE_FRAMES):
        sm.update(pinch_action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 2


def test_drag_hold_and_release_without_extra_click():
    """Holding pinch beyond DRAG_HOLD_TIME transitions to DRAG.

    Releasing the drag lifts the mouse and does NOT cause a second click.
    """
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    pinch_action = {"state": GestureState.LEFT_CLICK, "x": 300, "y": 200}

    # Trigger click
    for _ in range(CLICK_STABLE_FRAMES):
        sm.update(pinch_action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 1

    # Mock time elapsed past DRAG_HOLD_TIME
    sm.pinch_start_time = time.monotonic() - (DRAG_HOLD_TIME + 0.1)
    label = sm.update(pinch_action, mock_mouse, 640, 480)
    assert mock_mouse.start_drag.call_count == 1
    assert "DRAG" in label

    # When release occurs during drag
    mock_mouse.dragging = True
    release_action = {"state": GestureState.MOVE, "x": 350, "y": 250}
    for _ in range(RELEASE_STABLE_FRAMES):
        sm.update(release_action, mock_mouse, 640, 480)

    # stop_drag called once, and no new click fired
    assert mock_mouse.stop_drag.call_count == 1
    assert mock_mouse.left_click.call_count == 1


def test_scrolling_never_triggers_click():
    """Scrolling pose updates scroll and never invokes click or right_click."""
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    scroll_action = {"state": GestureState.SCROLL, "y": 150}
    for _ in range(10):
        sm.update(scroll_action, mock_mouse, 640, 480)

    assert mock_mouse.left_click.call_count == 0
    assert mock_mouse.right_click.call_count == 0
    assert mock_mouse.scroll.call_count >= 1


def test_right_click_stable_frames_single_event():
    """Right click requires RIGHT_CLICK_STABLE_FRAMES and fires exactly once."""
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    rc_action = {"state": GestureState.RIGHT_CLICK, "x": 300, "y": 200}

    # First frame
    sm.update(rc_action, mock_mouse, 640, 480)
    assert mock_mouse.right_click.call_count == 0

    # Stable frame reached
    sm.update(rc_action, mock_mouse, 640, 480)
    assert mock_mouse.right_click.call_count == 1

    # Sustained frames do not repeat
    for _ in range(5):
        sm.update(rc_action, mock_mouse, 640, 480)
    assert mock_mouse.right_click.call_count == 1


def test_tracking_loss_resets_and_releases_buttons():
    """MouseController.reset_tracking resets filters and stops any active drag."""
    with patch("pyautogui.mouseUp") as mock_up:
        mouse = MouseController()
        mouse.dragging = True
        mouse.reset_tracking()
        assert not mouse.dragging
        assert mock_up.called
        assert mouse.has_prev is False


def test_pinch_stabilizes_cursor_prevents_drift():
    """When cursor is stabilized during a pinch, move() calls are ignored to prevent drift."""
    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.moveTo") as mock_move:
            mc = MouseController()
            # Initial move to target position
            mc.move(300, 240, 640, 480)
            target_x, target_y = mc.prev_x, mc.prev_y
            assert mc.has_prev is True
            initial_call_count = mock_move.call_count

            # Stabilize cursor as pinch begins
            mc.stabilize_cursor()
            assert mc.cursor_frozen is True
            assert mc.frozen_x == target_x
            assert mc.frozen_y == target_y

            # Finger twitch/drift occurs during pinch
            mc.move(380, 290, 640, 480)
            # Move should have been blocked; cursor stays at target
            assert mock_move.call_count == initial_call_count
            assert mc.prev_x == target_x
            assert mc.prev_y == target_y

            # Separation of fingers unfreezes cursor
            mc.unfreeze_cursor()
            assert mc.cursor_frozen is False

            # Subsequent move operates smoothly without jumps
            mc.move(380, 290, 640, 480)
            assert mock_move.call_count > initial_call_count


def test_state_machine_pinch_calls_stabilize_and_unfreeze():
    """MouseStateMachine locks cursor on pinch start and unfreezes on release."""
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    pinch_action = {"state": GestureState.LEFT_CLICK, "x": 300, "y": 200}
    release_action = {"state": GestureState.MOVE, "x": 300, "y": 200}

    # Frame 1: Pinch begins -> stabilize_cursor must be called
    sm.update(pinch_action, mock_mouse, 640, 480)
    mock_mouse.stabilize_cursor.assert_called_once()
    assert mock_mouse.left_click.call_count == 0

    # Frame 2: Reaches CLICK_STABLE_FRAMES -> single left_click
    sm.update(pinch_action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 1

    # Frame 3: Sustained pinch does not trigger duplicate click or duplicate stabilize
    sm.update(pinch_action, mock_mouse, 640, 480)
    assert mock_mouse.left_click.call_count == 1
    assert mock_mouse.stabilize_cursor.call_count == 1

    # Release gesture -> unfreeze_cursor must be called
    sm.update(release_action, mock_mouse, 640, 480)
    mock_mouse.unfreeze_cursor.assert_called_once()


def test_scroll_mode_freezes_cursor_and_unfreezes_on_exit():
    """Entering scroll mode stabilizes the cursor and exiting unfreezes and resets scroll."""
    sm = MouseStateMachine()
    mock_mouse = MagicMock(spec=MouseController)
    mock_mouse.dragging = False

    scroll_action = {"state": GestureState.SCROLL, "y": 200.0}
    move_action = {"state": GestureState.MOVE, "x": 300.0, "y": 200.0}

    # Frame 1 of scroll: must stabilize cursor so pointer doesn't drift
    sm.update(scroll_action, mock_mouse, 640, 480)
    mock_mouse.stabilize_cursor.assert_called_once()
    assert mock_mouse.scroll.call_count == 0

    # Frame 2: scroll active
    sm.update(scroll_action, mock_mouse, 640, 480)
    assert mock_mouse.scroll.call_count == 1

    # Frame 3: exit scroll mode -> unfreeze and reset scroll
    sm.update(move_action, mock_mouse, 640, 480)
    mock_mouse.unfreeze_cursor.assert_called_once()
    mock_mouse.reset_scroll.assert_called_once()


def test_increased_scroll_response_comparison():
    """New scroll parameters start on smaller movements and produce higher speed than legacy values."""
    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.scroll") as mock_scroll_new:
            # Controller with new tuned settings (threshold=4, speed=6)
            mc_new = MouseController(scroll_speed=6, scroll_threshold=4)
            mc_new.scroll(250.0)  # anchor

            # Movement delta = 6px (exceeds threshold 4)
            mc_new.scroll(244.0)
            mock_scroll_new.assert_called_once()
            clicks_new = mock_scroll_new.call_args[0][0]
            assert clicks_new > 0

        with patch("pyautogui.scroll") as mock_scroll_old:
            # Controller with legacy settings (threshold=8, speed=2)
            mc_old = MouseController(scroll_speed=2, scroll_threshold=8)
            mc_old.scroll(250.0)  # anchor

            # Same movement delta = 6px (below legacy threshold 8 -> ignored as jitter)
            mc_old.scroll(244.0)
            mock_scroll_old.assert_not_called()

            # Fast movement delta = 16px: compare output rate
            mock_scroll_old.reset_mock()
            mc_old.scroll(234.0)
            clicks_old = mock_scroll_old.call_args[0][0]

            with patch("pyautogui.scroll") as mock_scroll_fast:
                mc_new2 = MouseController(scroll_speed=6, scroll_threshold=4)
                mc_new2.scroll(250.0)
                mc_new2.scroll(234.0)
                clicks_fast_new = mock_scroll_fast.call_args[0][0]

            # New scroll speed produces significantly more clicks for responsive scrolling
            assert clicks_fast_new >= 2 * clicks_old

