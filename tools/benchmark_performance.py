"""Benchmark real-time frame processing latency and FPS for Gesture Transfer 4.1."""
import sys
import time
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_root))
sys.path.insert(0, str(_root / "gesturemouse"))

import cv2
import numpy as np
from gesture.detector import HandGestureDetector
from gesturemouse.gesture_detector import GestureDetector
from gesturemouse.mouse_controller import MouseController
from config import settings

def run_benchmark(num_frames=60):
    print("Initializing HandGestureDetector for benchmark...")
    t0 = time.time()
    try:
        detector = HandGestureDetector(
            settings.CAMERA_INDEX,
            settings.CAMERA_WIDTH,
            settings.CAMERA_HEIGHT,
            settings.GESTURE_MIN_CONFIDENCE,
        )
    except Exception as exc:
        print(f"Could not open physical camera: {exc}")
        print("Running synthetic benchmark instead...")
        run_synthetic_benchmark(num_frames)
        return

    init_time = time.time() - t0
    print(f"Detector initialized in {init_time:.2f}s.")

    gdet = GestureDetector()
    mouse = MouseController()

    latencies_capture = []
    latencies_mediapipe = []
    latencies_gesture = []
    latencies_mouse = []
    latencies_preview = []
    latencies_total = []

    print(f"Warming up and benchmarking {num_frames} live frames...")
    start_total = time.time()

    for i in range(num_frames):
        t_start = time.perf_counter()

        # Capture + MediaPipe
        frame, raw_gesture = detector.read()
        t_read = time.perf_counter()

        if frame is None:
            continue

        # Flip & coordinates
        frame = cv2.flip(frame, 1)
        h, w = frame.shape[:2]
        px = None
        if detector.last_landmarks:
            px = [((1.0 - lm.x) * w, lm.y * h) for lm in detector.last_landmarks]
        t_geom = time.perf_counter()

        # Gesture classification
        action = gdet.detect(px) if px else {"state": "IDLE"}
        t_detect = time.perf_counter()

        # Mouse simulation
        if action.get("state") == "MOVE":
            # Note: test calculation without disturbing user's real desktop cursor
            usable_w = max(1, w - 2 * 150)
            target_x = max(0.0, min(float((action["x"] - 150) / usable_w * mouse.screen_w), float(mouse.screen_w - 1)))
            mouse.filter_x.filter(target_x)
        t_mouse = time.perf_counter()

        # Preview resize
        preview = cv2.resize(frame, (settings.PREVIEW_WIDTH, settings.PREVIEW_HEIGHT), interpolation=cv2.INTER_AREA)
        _ok, _png = cv2.imencode(".png", preview)
        t_preview = time.perf_counter()

        latencies_mediapipe.append((t_read - t_start) * 1000.0)
        latencies_gesture.append((t_detect - t_geom) * 1000.0)
        latencies_mouse.append((t_mouse - t_detect) * 1000.0)
        latencies_preview.append((t_preview - t_mouse) * 1000.0)
        latencies_total.append((t_preview - t_start) * 1000.0)

    total_time = time.time() - start_total
    detector.release()

    fps = len(latencies_total) / total_time
    avg_mp = np.mean(latencies_mediapipe)
    avg_gest = np.mean(latencies_gesture)
    avg_mouse = np.mean(latencies_mouse)
    avg_prev = np.mean(latencies_preview)
    avg_total = np.mean(latencies_total)

    print("\n--- BENCHMARK RESULTS (Physical Webcam) ---")
    print(f"Frames Processed:            {len(latencies_total)}")
    print(f"Overall Processing FPS:      {fps:.1f} FPS")
    print(f"MediaPipe Tracking Latency:  {avg_mp:.2f} ms")
    print(f"Gesture Classify Latency:    {avg_gest:.3f} ms")
    print(f"Filter & Smoothing Latency:  {avg_mouse:.3f} ms")
    print(f"Preview (360x270) Encode:    {avg_prev:.2f} ms")
    print(f"Average Total Frame Latency: {avg_total:.2f} ms")
    print("------------------------------------------\n")


def run_synthetic_benchmark(num_frames=100):
    import mediapipe as mp
    mp_hands = mp.solutions.hands.Hands(
        static_image_mode=False,
        max_num_hands=1,
        model_complexity=0,
        min_detection_confidence=0.6,
        min_tracking_confidence=0.5,
    )
    gdet = GestureDetector()
    mouse = MouseController()

    latencies = []
    dummy_frame = np.zeros((480, 640, 3), dtype=np.uint8)
    # Draw simple hand-like shape
    cv2.circle(dummy_frame, (320, 240), 60, (200, 200, 200), -1)

    t0 = time.time()
    for _ in range(num_frames):
        t_start = time.perf_counter()
        rgb = cv2.cvtColor(dummy_frame, cv2.COLOR_BGR2RGB)
        rgb.flags.writeable = False
        res = mp_hands.process(rgb)
        preview = cv2.resize(dummy_frame, (settings.PREVIEW_WIDTH, settings.PREVIEW_HEIGHT), interpolation=cv2.INTER_AREA)
        _ok, _png = cv2.imencode(".png", preview)
        t_end = time.perf_counter()
        latencies.append((t_end - t_start) * 1000.0)

    mp_hands.close()
    fps = num_frames / (time.time() - t0)
    print("\n--- SYNTHETIC BENCHMARK RESULTS ---")
    print(f"Frames:                     {num_frames}")
    print(f"Processing FPS:             {fps:.1f} FPS")
    print(f"Average Processing Latency: {np.mean(latencies):.2f} ms")
    print("------------------------------------\n")

if __name__ == "__main__":
    run_benchmark(45)
