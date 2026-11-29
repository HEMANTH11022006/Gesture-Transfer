"""Camera-init tests with faked cv2/mediapipe - no physical webcam required.

Distinguish clearly: these tests verify the detector's error handling and
resource cleanup. They do NOT prove a real camera works - run
`python tools/check_camera.py` on the actual machine for that.
"""
import sys
import types
from unittest.mock import patch

import pytest

from gesture.detector import HandGestureDetector, import_mediapipe


# ------------------------------------------------------------------ fakes
class FakeCapture:
    def __init__(self, opened=True, frames=None):
        self._opened = opened
        self.frames = list(frames) if frames is not None else [(True, object())]
        self.released = False

    def isOpened(self):
        return self._opened

    def read(self):
        if self.frames:
            return self.frames.pop(0)
        return (False, None)

    def set(self, prop, value):
        pass

    def release(self):
        self.released = True


class FakeHands:
    def __init__(self, **kwargs):
        self.closed = False

    def process(self, rgb):
        return types.SimpleNamespace(multi_hand_landmarks=None)

    def close(self):
        self.closed = True


def _fake_cv2(captures):
    """captures: list of FakeCapture, consumed one per VideoCapture call."""
    cv2 = types.ModuleType("cv2")
    cv2.CAP_DSHOW = 700
    cv2.CAP_MSMF = 1400
    cv2.CAP_ANY = 0
    cv2.CAP_PROP_FRAME_WIDTH = 3
    cv2.CAP_PROP_FRAME_HEIGHT = 4
    cv2.COLOR_BGR2RGB = 0
    queue = list(captures)

    def VideoCapture(index, backend=None):
        return queue.pop(0) if queue else FakeCapture(opened=False)

    cv2.VideoCapture = VideoCapture
    return cv2


def _fake_mediapipe(hands_error=False, missing_solutions=False):
    mp = types.ModuleType("mediapipe")
    mp.__version__ = "0.10.14-fake"
    if missing_solutions:
        return mp
    solutions = types.ModuleType("mediapipe.solutions")
    hands_mod = types.ModuleType("mediapipe.solutions.hands")

    def Hands(**kwargs):
        if hands_error:
            raise AttributeError("np.float_")
        return FakeHands(**kwargs)

    hands_mod.Hands = Hands
    solutions.hands = hands_mod
    mp.solutions = solutions
    return mp


def _make_detector(cv2, mp, **kwargs):
    with patch.dict(sys.modules, {"cv2": cv2, "mediapipe": mp}):
        return HandGestureDetector(**kwargs)


# ------------------------------------------------------------------ tests
def test_init_success_and_release():
    """Mocked: camera opens, frames flow, tracker loads, release cleans up."""
    cap = FakeCapture(frames=[(True, object()),   # probe frame at init
                              (True, object())])  # one read()
    det = _make_detector(_fake_cv2([cap]), _fake_mediapipe())
    frame, gesture = det.read()
    assert frame is not None and gesture is None
    det.release()
    assert cap.released and det._hands.closed


def test_missing_solutions_api_detected():
    """The exact sender error: module imports but has no 'solutions'."""
    mp = _fake_mediapipe(missing_solutions=True)
    with patch.dict(sys.modules, {"mediapipe": mp}):
        with pytest.raises(RuntimeError) as excinfo:
            import_mediapipe()
    msg = str(excinfo.value)
    assert "solutions.hands" in msg and "0.10.14" in msg


def test_camera_unavailable():
    cap = FakeCapture(opened=False)
    with pytest.raises(RuntimeError) as excinfo:
        _make_detector(_fake_cv2([cap, cap, cap]), _fake_mediapipe())
    assert "Could not open camera" in str(excinfo.value)


def test_opens_but_no_frames():
    cap = FakeCapture(opened=True, frames=[(False, None)])
    with pytest.raises(RuntimeError) as excinfo:
        _make_detector(_fake_cv2([cap]), _fake_mediapipe())
    assert "no frame could be read" in str(excinfo.value)
    assert cap.released          # resource must be released on init failure


def test_mediapipe_fails_after_camera_open():
    cap = FakeCapture(frames=[(True, object())])
    with pytest.raises(RuntimeError) as excinfo:
        _make_detector(_fake_cv2([cap]), _fake_mediapipe(hands_error=True))
    assert "MediaPipe hand tracker failed to load" in str(excinfo.value)
    assert cap.released          # camera must not leak when tracker fails


def test_status_callbacks_fire():
    seen = []
    cap = FakeCapture(frames=[(True, object())])
    _make_detector(_fake_cv2([cap]), _fake_mediapipe(), status_cb=seen.append)
    assert any("Opening camera" in s for s in seen)
    assert any("Hand tracker ready" in s for s in seen)


def test_import_error_when_mediapipe_absent():
    with patch.dict(sys.modules, {"mediapipe": None}):
        with pytest.raises(RuntimeError) as excinfo:
            import_mediapipe()
    assert "not installed" in str(excinfo.value)
