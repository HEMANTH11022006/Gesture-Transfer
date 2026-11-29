"""Unit tests for gesture recognition and mouse controller integration.

All tests use synthetic landmark coordinates (mocked/hardware-independent).
No camera hardware is required.
"""
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.state import State, StateMachine
from gesture.controller import GestureController
from gesture.debounce import GestureDebouncer
from gesture.gestures import classify_gesture

# Ensure gesturemouse modules can be imported
_pkg_dir = str(Path(__file__).resolve().parent.parent / "gesturemouse")
if _pkg_dir not in sys.path:
    sys.path.insert(0, _pkg_dir)

from gesture_config import LEFT_CLICK_DISTANCE, RIGHT_CLICK_DISTANCE
from gesture_detector import GestureDetector
from gesture_state import GestureState


def _make_dummy_landmark(x, y, z=0.0):
    return types.SimpleNamespace(x=x, y=y, z=z)


def _make_hand_landmarks(extended_fingers=(True, True, True, True), thumb_out=False):
    """Create a 21-landmark list matching MediaPipe Hand layout in normalized coords.

    TIP_PIP = ((8, 6), (12, 10), (16, 14), (20, 18))
    y grows downwards. If tip.y < pip.y - 0.03, finger is extended.
    """
    lms = [_make_dummy_landmark(0.5, 0.8) for _ in range(21)]
    # Wrist at (0.5, 0.8)
    lms[0] = _make_dummy_landmark(0.5, 0.8)

    # Thumb: 3 is joint, 4 is tip
    if thumb_out:
        lms[3] = _make_dummy_landmark(0.4, 0.7)
        lms[4] = _make_dummy_landmark(0.2, 0.6)  # dist to wrist ~ 0.36
    else:
        lms[3] = _make_dummy_landmark(0.48, 0.75)
        lms[4] = _make_dummy_landmark(0.49, 0.74)

    # Fingers: index(8,6), middle(12,10), ring(16,14), pinky(20,18)
    tips_pips = ((8, 6), (12, 10), (16, 14), (20, 18))
    for ext, (tip, pip) in zip(extended_fingers, tips_pips):
        if ext:
            lms[pip] = _make_dummy_landmark(0.5, 0.5)
            lms[tip] = _make_dummy_landmark(0.5, 0.3)   # tip < pip - 0.03
        else:
            lms[pip] = _make_dummy_landmark(0.5, 0.5)
            lms[tip] = _make_dummy_landmark(0.5, 0.6)   # folded down

    return lms


# ------------------------------------------------------------------ Gestures Tests
def test_classify_open_palm():
    """All 4 main fingers extended -> OPEN_PALM."""
    lms = _make_hand_landmarks(extended_fingers=(True, True, True, True), thumb_out=True)
    assert classify_gesture(lms) == "OPEN_PALM"


def test_classify_fist():
    """All 4 main fingers folded, thumb tucked -> FIST."""
    lms = _make_hand_landmarks(extended_fingers=(False, False, False, False), thumb_out=False)
    assert classify_gesture(lms) == "FIST"


def test_classify_thumb():
    """All 4 main fingers folded, thumb extended -> THUMB."""
    lms = _make_hand_landmarks(extended_fingers=(False, False, False, False), thumb_out=True)
    assert classify_gesture(lms) == "THUMB"


def test_classify_ambiguous():
    """Only index extended -> None (not a transfer command)."""
    lms = _make_hand_landmarks(extended_fingers=(True, False, False, False), thumb_out=False)
    assert classify_gesture(lms) is None


# ---------------------------------------------------------- Controller Tests
def test_controller_thumb_triggers_file_select():
    """In DEVICE_CONNECTED on sender, THUMB triggers on_select_file."""
    debouncer = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    on_select = MagicMock()
    on_log = MagicMock()

    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=MagicMock(), on_cancel=MagicMock(),
        on_log=on_log, on_select_file=on_select
    )

    controller.handle("THUMB", sm.current)
    assert on_select.called
    assert any("SELECT FILE" in call[0][0] for call in on_log.call_args_list)


def test_controller_thumb_ignored_on_receiver():
    """Receiver ignores THUMB gesture."""
    debouncer = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    on_select = MagicMock()

    controller = GestureController(
        debouncer, sm, role="receiver",
        on_confirm=MagicMock(), on_cancel=MagicMock(),
        on_log=MagicMock(), on_select_file=on_select
    )

    controller.handle("THUMB", sm.current)
    assert not on_select.called


def test_controller_open_palm_confirms_only_when_waiting():
    debouncer = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    on_confirm = MagicMock()

    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=on_confirm, on_cancel=MagicMock(),
        on_log=MagicMock(), on_select_file=MagicMock()
    )

    # In DEVICE_CONNECTED (no file selected yet), open palm does NOT confirm
    controller.handle("OPEN_PALM", sm.current)
    assert not on_confirm.called

    # Move to WAITING_FOR_CONFIRMATION
    sm.transition(State.FILE_SELECTED)
    sm.transition(State.WAITING_FOR_CONFIRMATION)
    debouncer.update(None)  # release to rearm
    controller.handle("OPEN_PALM", sm.current)
    assert on_confirm.called


def test_controller_fist_cancels():
    debouncer = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    sm.transition(State.FILE_SELECTED)
    sm.transition(State.WAITING_FOR_CONFIRMATION)
    sm.transition(State.TRANSFERRING)
    on_cancel = MagicMock()

    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=MagicMock(), on_cancel=on_cancel,
        on_log=MagicMock(), on_select_file=MagicMock()
    )

    controller.handle("FIST", sm.current)
    assert on_cancel.called


# ---------------------------------------------------- Gesture Mouse Tests
def _pixel_landmarks(index_up=True, middle_up=False, ring_up=False, pinky_up=False,
                     thumb_index_dist=100, thumb_middle_dist=100, index_middle_dist=100):
    """Build 21 (x, y) coordinates in pixel space (640x480)."""
    px = [(300, 400)] * 21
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


def test_mouse_move_state():
    """Only index finger up -> GestureState.MOVE."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=True, middle_up=False, ring_up=False, pinky_up=False)
    action = gdet.detect(px)
    assert action["state"] == GestureState.MOVE
    assert action["x"] == px[8][0] and action["y"] == px[8][1]


def test_mouse_left_click_state():
    """Thumb + index pinched together (< LEFT_CLICK_DISTANCE) -> GestureState.LEFT_CLICK."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=True, thumb_index_dist=20)
    action = gdet.detect(px)
    assert action["state"] == GestureState.LEFT_CLICK


def test_mouse_right_click_thumb_middle():
    """Middle finger + thumb pinch (< RIGHT_CLICK_DISTANCE) -> GestureState.RIGHT_CLICK."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=False, middle_up=True, thumb_middle_dist=20, thumb_index_dist=80)
    action = gdet.detect(px)
    assert action["state"] == GestureState.RIGHT_CLICK


def test_mouse_right_click_index_middle():
    """Index + middle up close together (< RIGHT_CLICK_DISTANCE) -> GestureState.RIGHT_CLICK."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=True, middle_up=True, index_middle_dist=20, thumb_index_dist=80, thumb_middle_dist=80)
    action = gdet.detect(px)
    assert action["state"] == GestureState.RIGHT_CLICK


def test_mouse_scroll_state():
    """Index, middle, ring all up -> GestureState.SCROLL."""
    gdet = GestureDetector()
    px = _pixel_landmarks(index_up=True, middle_up=True, ring_up=True, pinky_up=False)
    action = gdet.detect(px)
    assert action["state"] == GestureState.SCROLL


def test_three_finger_scroll_direction():
    """Moving hand upward scrolls up (> 0); moving downward scrolls down (< 0)."""
    from unittest.mock import patch
    from mouse_controller import MouseController

    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.scroll") as mock_scroll:
            mc = MouseController()

            # Initial anchor frame
            mc.scroll(250.0)
            mock_scroll.assert_not_called()

            # Move upward (y decreases: 250 -> 210, delta > threshold)
            mc.scroll(210.0)
            mock_scroll.assert_called_once()
            call_clicks = mock_scroll.call_args[0][0]
            assert call_clicks > 0, f"Expected positive scroll clicks for upward movement, got {call_clicks}"

            # Reset mock and move downward (y increases: 210 -> 260, delta < -threshold)
            mock_scroll.reset_mock()
            mc.scroll(260.0)
            mock_scroll.assert_called_once()
            call_clicks = mock_scroll.call_args[0][0]
            assert call_clicks < 0, f"Expected negative scroll clicks for downward movement, got {call_clicks}"


def test_three_finger_scroll_jitter_threshold():
    """Small movement below SCROLL_THRESHOLD does not trigger scroll."""
    from unittest.mock import patch
    from mouse_controller import MouseController

    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.scroll") as mock_scroll:
            mc = MouseController()
            mc.scroll(250.0)

            # Minor landmark jitter (+/- 2 pixels)
            for jitter_y in [251.0, 249.5, 252.0, 250.5]:
                mc.scroll(jitter_y)

            mock_scroll.assert_not_called()


def test_three_finger_scroll_stable_activation_and_immediate_stop():
    """Scrolling requires stable frames to activate and stops immediately on gesture change."""
    from mouse_controller import MouseStateMachine

    sm = MouseStateMachine()
    mock_mouse = MagicMock()

    scroll_action = {"state": GestureState.SCROLL, "y": 200.0}
    move_action = {"state": GestureState.MOVE, "x": 300.0, "y": 200.0}

    # Frame 1: Pending stability check
    res1 = sm.update(scroll_action, mock_mouse, 640, 480)
    assert mock_mouse.scroll.call_count == 0

    # Frame 2: Confirmed stable gesture -> scroll active
    res2 = sm.update(scroll_action, mock_mouse, 640, 480)
    assert mock_mouse.scroll.call_count == 1
    assert res2 == "SCROLL"

    # Frame 3: Transition to MOVE -> scroll must stop immediately and reset
    sm.update(move_action, mock_mouse, 640, 480)
    mock_mouse.reset_scroll.assert_called_once()
    assert sm.scroll_frames == 0


def test_three_finger_pose_does_not_conflict_with_transfer():
    """Index, middle, and ring raised together does not trigger transfer gestures even if thumb extends."""
    lms = _make_hand_landmarks(extended_fingers=(True, True, True, False), thumb_out=False)
    assert classify_gesture(lms) is None

    # Even if thumb is detected as extended, pinky down prevents OPEN_PALM
    lms_thumb = _make_hand_landmarks(extended_fingers=(True, True, True, False), thumb_out=True)
    assert classify_gesture(lms_thumb) is None


def test_three_finger_scroll_right_hand_mirrored():
    """Right-hand in mirrored camera view (index MCP < pinky MCP) with folded thumb triggers SCROLL."""
    gdet = GestureDetector()
    # 21 landmarks in mirrored pixel space:
    px = [(300, 400)] * 21
    # Right hand: index MCP (5) at 270 < pinky MCP (17) at 370
    px[5] = (270, 300)
    px[17] = (370, 320)
    # Thumb joint 3 at 250, thumb tip 4 folded across palm towards pinky (x=280 > x=250)
    px[3] = (250, 360)
    px[4] = (280, 340)
    # Index, middle, ring up
    px[6] = (270, 250); px[8] = (270, 150)
    px[10] = (320, 240); px[12] = (320, 140)
    px[14] = (360, 250); px[16] = (360, 160)
    # Pinky down
    px[18] = (400, 300); px[20] = (400, 360)

    action = gdet.detect(px)
    assert action["state"] == GestureState.SCROLL
    assert action["y"] == 400.0


def test_mouse_controller_scroll_exception_safe():
    """pyautogui.scroll errors (like FailSafeException) are caught without crashing."""
    from unittest.mock import patch
    from mouse_controller import MouseController

    with patch("pyautogui.size", return_value=(1920, 1080)):
        with patch("pyautogui.scroll", side_effect=RuntimeError("FailSafe trigger")):
            mc = MouseController()
            mc.scroll(250.0)
            # Should not raise exception
            mc.scroll(200.0)


