"""Camera capture + MediaPipe hand tracking with graceful failure and safe recovery."""
import logging
import platform
import threading

log = logging.getLogger("gesture.detector")


def import_mediapipe():
    """Import mediapipe and verify the legacy `solutions.hands` API exists.

    Raises RuntimeError with an actionable message for the classic failure
    'module \'mediapipe\' has no attribute \'solutions\'', which means the
    installation is broken/partial, shadowed by a local file, or installed for
    a different interpreter than the one running the app.
    """
    try:
        import mediapipe as mp
    except ImportError as exc:
        raise RuntimeError(
            f"mediapipe is not installed for this interpreter ({exc}). "
            "Run: pip install -r requirements.txt"
        ) from exc
    if not hasattr(mp, "solutions") or not hasattr(mp.solutions, "hands"):
        version = getattr(mp, "__version__", "unknown")
        raise RuntimeError(
            "Broken or incompatible mediapipe installation: the module imported "
            f"(version {version!r}) but 'mediapipe.solutions.hands' is missing. "
            "Fix it with:\n"
            "    pip uninstall -y mediapipe numpy\n"
            '    pip install "mediapipe==0.10.14" "numpy>=1.26,<2"\n'
            "Checklist: (1) python --version must be 3.9-3.12; (2) no file or "
            "folder named 'mediapipe' in the project directory; (3) the SAME "
            "venv/interpreter must be used for 'pip install' and 'python run.py'."
        ) from None
    return mp


class HandGestureDetector:
    def __init__(self, camera_index=0, width=640, height=480, min_confidence=0.6,
                 status_cb=None):
        """status_cb: callable(str) invoked at each bring-up step so the UI
        can show exactly where camera startup is."""
        self._status = status_cb or (lambda m: log.info(m))
        self._lock = threading.Lock()
        self._min_confidence = min_confidence
        self._camera_index = camera_index
        self._width = width
        self._height = height
        self._recovery_attempts = 0
        self._max_recovery_attempts = 3
        self._tracker_error_logged = False
        self.tracker_operational = False

        try:
            import cv2
        except ImportError as exc:
            raise RuntimeError(
                "opencv-python is not installed for this interpreter. "
                "Run: pip install -r requirements.txt"
            ) from exc
        mp = import_mediapipe()          # raises RuntimeError with real cause
        self._cv2 = cv2
        self._mp = mp
        self.last_landmarks = None

        self._status("Opening camera (hangs here if permission is denied or "
                     "another app holds the webcam)...")
        self._capture = self._open_camera(cv2, camera_index)

        self._status("Camera open. Verifying that frames can be read...")
        ok, _probe = self._capture.read()
        if not ok:
            self._capture.release()
            raise RuntimeError(
                "Camera opened but no frame could be read. Another application "
                "may be holding the webcam, or the driver is stuck - unplug/replug "
                "or close other camera apps and retry."
            )
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)

        self._status("Loading MediaPipe hand tracker (10-30 s on first run)...")
        try:
            self._hands = self._init_tracker()
            self.tracker_operational = True
        except Exception as exc:
            self._capture.release()      # never leak the webcam on tracker failure
            raise RuntimeError(
                f"MediaPipe hand tracker failed to load: {exc}. "
                'If the error mentions numpy, run: pip install "numpy<2"'
            ) from exc
        self._status("Hand tracker ready.")

    def _init_tracker(self):
        """Instantiate a new MediaPipe Hands tracker."""
        return self._mp.solutions.hands.Hands(
            static_image_mode=False,
            max_num_hands=1,
            model_complexity=0,          # fastest model: real-time on normal hardware
            min_detection_confidence=self._min_confidence,
            min_tracking_confidence=0.5,
        )

    @staticmethod
    def _open_camera(cv2, camera_index):
        """Try capture backends in order of reliability (Windows first)."""
        is_windows = platform.system() == "Windows"
        backends = (
            [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY]
            if is_windows else [cv2.CAP_ANY]
        )
        errors = []
        for backend in backends:
            name = {getattr(cv2, "CAP_DSHOW", -1): "DirectShow",
                    getattr(cv2, "CAP_MSMF", -1): "Media Foundation",
                    getattr(cv2, "CAP_ANY", -1): "default"}.get(backend, str(backend))
            log.info("Trying camera %s with %s backend...", camera_index, name)
            capture = cv2.VideoCapture(camera_index, backend)
            if capture is not None and capture.isOpened():
                log.info("Camera %s opened (%s backend).", camera_index, name)
                return capture
            errors.append(name)
            if capture is not None:
                capture.release()
        raise RuntimeError(
            f"Could not open camera {camera_index} (tried: {', '.join(errors)}). "
            "Checklist: (1) Windows Settings > Privacy & security > Camera - allow "
            "access AND allow desktop apps; (2) no other app (Zoom, Teams, browser) "
            "is using the webcam; (3) if the laptop has multiple cameras, set "
            "GT_CAMERA=1 and retry."
        )

    def read(self):
        """Return (frame_bgr, gesture_or_None). (None, None) if frame unavailable.

        Guaranteed single-thread synchronization and automatic recovery
        if the MediaPipe calculator graph encounters an error.
        """
        with self._lock:
            if self._capture is None:
                return None, None
            ok, frame = self._capture.read()
            if not ok:
                return None, None
            self.last_landmarks = None

            # Attempt safe recovery if tracker is down and retry quota remains
            if not self.tracker_operational or self._hands is None:
                if self._recovery_attempts < self._max_recovery_attempts:
                    self._recovery_attempts += 1
                    log.info("Attempting to recover MediaPipe tracker (attempt %d/%d)...",
                             self._recovery_attempts, self._max_recovery_attempts)
                    try:
                        if self._hands is not None:
                            try:
                                self._hands.close()
                            except Exception:
                                pass
                        self._hands = self._init_tracker()
                        self.tracker_operational = True
                        self._tracker_error_logged = False
                        self._status("Hand tracker recovered.")
                    except Exception as rec_exc:
                        log.warning("Tracker recovery attempt failed: %s", rec_exc)
                        self._hands = None
                        self.tracker_operational = False
                        if self._recovery_attempts >= self._max_recovery_attempts:
                            self._status("Hand tracking unavailable - use buttons")
                return frame, None

            # Convert frame to RGB for MediaPipe
            try:
                rgb = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)
                rgb.flags.writeable = False      # performance hint for MediaPipe
            except Exception:
                return frame, None

            # Tracker is operational: process frame
            try:
                results = self._hands.process(rgb)
            except Exception as exc:
                self.tracker_operational = False
                if not self._tracker_error_logged:
                    self._tracker_error_logged = True
                    log.exception("MediaPipe hand tracking failed during process(): %s", exc)
                    self._status(f"Hand tracking error: {exc}")
                # Stop using and safely close failed tracker to avoid repeated CalculatorGraph crashes
                failed_hands = self._hands
                self._hands = None
                try:
                    failed_hands.close()
                except Exception:
                    pass
                return frame, None

            gesture = None
            if results.multi_hand_landmarks:
                from gesture.gestures import classify_gesture
                hand = results.multi_hand_landmarks[0]
                self.last_landmarks = hand.landmark
                gesture = classify_gesture(hand.landmark)
                self._annotate(frame, hand)
            return frame, gesture

    def _annotate(self, frame, hand):
        h, w = frame.shape[:2]
        for lm in hand.landmark:
            self._cv2.circle(frame, (int(lm.x * w), int(lm.y * h)), 3,
                             (0, 200, 255), -1)

    def release(self):
        """Release tracker and capture resources under concurrency lock."""
        with self._lock:
            self.tracker_operational = False
            if self._hands is not None:
                try:
                    self._hands.close()
                except Exception:
                    pass
            if self._capture is not None:
                try:
                    self._capture.release()
                except Exception:
                    pass
                self._capture = None
