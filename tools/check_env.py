"""Verify interpreter + dependency versions and the mediapipe legacy API.

Run from the project root (uses the SAME interpreter as run.py):

    python tools/check_env.py

Print Python / OpenCV / mediapipe / numpy / pyautogui versions, checks that
mediapipe.solutions.hands is importable, and verifies webcam capture.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

print(f"Python:    {sys.version.split()[0]}  ({sys.executable})")
print("          must be 3.9 - 3.12 for mediapipe==0.10.14")

ok = True
for pkg in ("cv2", "mediapipe", "numpy", "pyautogui"):
    try:
        m = __import__(pkg)
        print(f"{pkg:<10} {getattr(m, '__version__', '?')}")
    except Exception as exc:
        ok = False
        print(f"{pkg:<10} NOT AVAILABLE: {exc}")

try:
    from gesture.detector import import_mediapipe
    import_mediapipe()
    print("mediapipe.solutions.hands: OK")
except Exception as exc:
    ok = False
    print(f"mediapipe.solutions.hands: FAILED - {exc}")

try:
    import cv2
    cap = cv2.VideoCapture(0, getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY))
    if cap.isOpened():
        good, frame = cap.read()
        print(f"webcam capture: OK (frame read: {good})")
    else:
        ok = False
        print("webcam capture: FAILED to open camera 0 (privacy setting / busy / wrong index)")
    cap.release()
except Exception as exc:
    ok = False
    print(f"webcam capture: FAILED - {exc}")

print("RESULT:", "ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED - read the lines above")
