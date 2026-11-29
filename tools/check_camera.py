"""Standalone camera diagnostic. Run on the machine where the camera fails:

    python tools/check_camera.py          # camera 0
    python tools/check_camera.py 1        # camera 1

It tries every capture backend, reads one frame, and checks the
mediapipe/numpy versions. Paste the output if it still fails.
"""
import sys
import time

idx = int(sys.argv[1]) if len(sys.argv) > 1 else 0

try:
    import cv2
except ImportError:
    sys.exit("opencv-python is not installed: pip install opencv-python")

print(f"OpenCV version: {cv2.__version__}, testing camera index {idx}")
backends = [("DirectShow", cv2.CAP_DSHOW),
            ("Media Foundation", cv2.CAP_MSMF),
            ("default", cv2.CAP_ANY)]
opened = False
for name, be in backends:
    print(f"Trying {name}...", flush=True)
    t0 = time.time()
    cap = cv2.VideoCapture(idx, be)
    elapsed = time.time() - t0
    ok = cap is not None and cap.isOpened()
    print(f"  opened={ok} in {elapsed:.1f}s", flush=True)
    if ok:
        t0 = time.time()
        ok2, frame = cap.read()
        print(f"  frame read: {ok2} "
              f"{'' if frame is None else frame.shape} in {time.time()-t0:.1f}s",
              flush=True)
        cap.release()
        opened = True
        break
if not opened:
    sys.exit("No backend could open the camera. Check Windows camera privacy "
             "settings and that no other app is using the webcam.")

print("Testing MediaPipe import + hand tracker load (may take 10-30 s)...")
t0 = time.time()
try:
    import mediapipe as mp
    hands = mp.solutions.hands.Hands(max_num_hands=1, model_complexity=0,
                                     min_detection_confidence=0.6)
    print(f"MediaPipe OK in {time.time()-t0:.1f}s")
    hands.close()
except Exception as exc:
    sys.exit(f"MediaPipe FAILED: {exc}\n"
             "If it mentions numpy: pip install \"numpy<2\"")

import numpy
print(f"numpy version: {numpy.__version__}")
print("ALL CHECKS PASSED - the main app should open the camera.")
