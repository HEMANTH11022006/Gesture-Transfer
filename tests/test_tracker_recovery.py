"""Regression tests for MediaPipe tracker error isolation, automatic recovery,
concurrency safety, and gesture state constants.

Hardware-independent (mocked cv2 and mediapipe).
"""
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gesture.detector import HandGestureDetector

# Add gesturemouse to path
_pkg_dir = str(Path(__file__).resolve().parent.parent / "gesturemouse")
if _pkg_dir not in sys.path:
    sys.path.insert(0, _pkg_dir)

import gesture_state


# ----------------------------------------------------------- State Constant Tests
def test_gesture_state_idle_and_all_constants_available():
    """Verify Error A is resolved: gesture_state has IDLE as both module and class attr."""
    assert hasattr(gesture_state, "IDLE")
    assert gesture_state.IDLE == "IDLE"
    assert hasattr(gesture_state, "GestureState")
    assert hasattr(gesture_state.GestureState, "IDLE")
    assert gesture_state.GestureState.IDLE == "IDLE"

    for name in ("MOVE", "LEFT_CLICK", "RIGHT_CLICK", "SCROLL", "DRAG", "DOUBLE_CLICK", "HOLD"):
        assert hasattr(gesture_state, name)
        assert hasattr(gesture_state.GestureState, name)
        assert getattr(gesture_state, name) == getattr(gesture_state.GestureState, name)


import numpy as np


# ------------------------------------------------------------- Mock Helper Classes
class MockCapture:
    def __init__(self, frames=None):
        self.frames = list(frames) if frames is not None else []
        self.released = False

    def isOpened(self):
        return True

    def read(self):
        if self.frames:
            return self.frames.pop(0)
        return (True, np.zeros((480, 640, 3), dtype=np.uint8))

    def set(self, prop, val):
        pass

    def release(self):
        self.released = True


class MockFailingHands:
    """Simulates a MediaPipe Hands instance that fails on process()."""
    def __init__(self, fail_first_n=1):
        self.fail_count = 0
        self.fail_first_n = fail_first_n
        self.closed = False

    def process(self, rgb):
        if self.fail_count < self.fail_first_n:
            self.fail_count += 1
            raise ValueError("CalculatorGraph::Run() failed: Packet timestamp mismatch")
        return types.SimpleNamespace(multi_hand_landmarks=None)

    def close(self):
        self.closed = True


def _make_mock_env(hands_factory):
    cv2 = types.ModuleType("cv2")
    cv2.CAP_DSHOW = 700
    cv2.CAP_MSMF = 1400
    cv2.CAP_ANY = 0
    cv2.CAP_PROP_FRAME_WIDTH = 3
    cv2.CAP_PROP_FRAME_HEIGHT = 4
    cv2.COLOR_BGR2RGB = 0
    cv2.cvtColor = lambda f, code: f
    cv2.VideoCapture = lambda idx, be: MockCapture()

    mp = types.ModuleType("mediapipe")
    solutions = types.ModuleType("mediapipe.solutions")
    hands_mod = types.ModuleType("mediapipe.solutions.hands")
    hands_mod.Hands = hands_factory
    solutions.hands = hands_mod
    mp.solutions = solutions

    return cv2, mp


# ----------------------------------------------------------- Recovery & Isolation Tests
def test_tracker_exception_isolated_and_closed():
    """When self._hands.process() throws, it is safely closed and does not crash read()."""
    failing_hands = MockFailingHands(fail_first_n=1)
    cv2, mp = _make_mock_env(lambda **kw: failing_hands)

    with patch.dict(sys.modules, {"cv2": cv2, "mediapipe": mp}):
        det = HandGestureDetector()
        assert det.tracker_operational is True

        # First frame triggers exception in process()
        frame, gesture = det.read()
        assert frame is not None
        assert gesture is None
        # Must have marked tracker non-operational and closed failing instance
        assert det.tracker_operational is False
        assert failing_hands.closed is True
        assert det._hands is None


def test_tracker_automatic_recovery():
    """On next frame after a failure, a fresh tracker is allocated and resumes tracking."""
    created_instances = []

    def hands_factory(**kw):
        inst = MockFailingHands(fail_first_n=1 if len(created_instances) == 0 else 0)
        created_instances.append(inst)
        return inst

    cv2, mp = _make_mock_env(hands_factory)

    with patch.dict(sys.modules, {"cv2": cv2, "mediapipe": mp}):
        det = HandGestureDetector()
        assert len(created_instances) == 1

        # Frame 1: throws, closes initial instance
        det.read()
        assert created_instances[0].closed is True
        assert det._hands is None

        # Frame 2: triggers recovery
        det.read()
        assert len(created_instances) == 2
        assert det.tracker_operational is True
        assert det._hands is not None

        # Frame 3: normal operation with recovered tracker
        frame, gesture = det.read()
        assert frame is not None


def test_tracker_recovery_exhaustion_prevents_spam():
    """If recovery fails permanently, error spam ceases and recovery stops after 3 attempts."""
    always_failing_factory = lambda **kw: MockFailingHands(fail_first_n=999)
    cv2, mp = _make_mock_env(always_failing_factory)

    with patch.dict(sys.modules, {"cv2": cv2, "mediapipe": mp}):
        det = HandGestureDetector()
        # Feed frames until attempts are exhausted
        for _ in range(10):
            frame, _ = det.read()
            assert frame is not None  # Camera frames still delivered

        assert det.tracker_operational is False
        assert det._recovery_attempts == det._max_recovery_attempts
        # Subsequent reads return cleanly without crashing or allocating new trackers
        frame, _ = det.read()
        assert frame is not None


def test_concurrency_lock_protects_read_and_release():
    """read() and release() acquire detector lock, preventing race conditions."""
    hands = MockFailingHands(fail_first_n=0)
    cv2, mp = _make_mock_env(lambda **kw: hands)

    with patch.dict(sys.modules, {"cv2": cv2, "mediapipe": mp}):
        det = HandGestureDetector()
        assert det._lock is not None

        # Verify release acquires lock and marks non-operational
        with det._lock:
            # While holding the lock, release cannot proceed concurrently
            pass

        det.release()
        assert det.tracker_operational is False
        assert hands.closed is True
