"""Rule-based gesture classification from 21 MediaPipe hand landmarks.

Deliberately tiny, visually distinct gesture set to avoid false triggers:
    OPEN_PALM -> confirm / start transfer
    FIST      -> cancel / stop
"""
from math import dist

TIP_PIP = ((8, 6), (12, 10), (16, 14), (20, 18))  # index, middle, ring, pinky


def _get_xy(pt):
    if hasattr(pt, "x") and hasattr(pt, "y"):
        return float(pt.x), float(pt.y)
    return float(pt[0]), float(pt[1])


def finger_extended(landmarks, tip, pip):
    """Public alias used by the virtual mouse module."""
    return _extended(landmarks, tip, pip)


def _extended(landmarks, tip, pip):
    tip_pt = _get_xy(landmarks[tip])
    pip_pt = _get_xy(landmarks[pip])
    w_pt = _get_xy(landmarks[0])
    # Scale margins if landmarks are in pixel coordinates (> 1.0)
    scale = 1.0 if (w_pt[1] <= 1.0 and pip_pt[1] <= 1.0) else 480.0
    vert_margin = 0.03 * scale

    # Primary image-space check (tip vertically above pip)
    if tip_pt[1] < pip_pt[1] - vert_margin:
        return True
    # Rotation-tolerant check: radial distance from wrist (0)
    d_tip = dist(tip_pt, w_pt)
    d_pip = dist(pip_pt, w_pt)
    return d_tip > 1.12 * d_pip


def _thumb_out(landmarks):
    wrist = _get_xy(landmarks[0])
    tip = dist(_get_xy(landmarks[4]), wrist)
    joint = dist(_get_xy(landmarks[3]), wrist)
    return tip > 1.15 * joint


def _is_thumbs_up(landmarks):
    """Distinguish a genuine thumbs-up gesture from a fist with thumb curled over fingers."""
    w_pt = _get_xy(landmarks[0])
    t_tip = _get_xy(landmarks[4])
    t_ip = _get_xy(landmarks[3])
    idx_mcp = _get_xy(landmarks[5]) if len(landmarks) > 5 else w_pt
    mid_mcp = _get_xy(landmarks[9]) if len(landmarks) > 9 else w_pt

    scale = 1.0 if (w_pt[1] <= 1.0 and t_tip[1] <= 1.0) else 480.0
    palm_scale = dist(w_pt, mid_mcp)
    if palm_scale < 0.05 * scale:
        palm_scale = 0.3 * scale

    d_tip_w = dist(t_tip, w_pt)
    d_ip_w = dist(t_ip, w_pt)
    d_tip_idx = dist(t_tip, idx_mcp)

    vert_margin = 0.02 * scale
    is_elevated = t_tip[1] < t_ip[1] - vert_margin
    is_far = d_tip_idx > 0.40 * palm_scale
    is_radial = d_tip_w > 1.20 * d_ip_w

    return is_far and (is_elevated or is_radial)


def classify_gesture(landmarks):
    """Return 'OPEN_PALM', 'FIST', 'THUMB' or None (unknown / unreliable pose)."""
    if not landmarks or len(landmarks) < 21:
        return None
    ext = [_extended(landmarks, t, p) for t, p in TIP_PIP]
    # Three fingers raised (index, middle, ring) with pinky folded is the scroll gesture, not open palm
    if ext[0] and ext[1] and ext[2] and not ext[3]:
        return None
    fingers = sum(ext)
    thumb_extended = _thumb_out(landmarks)
    if fingers >= 4 or (fingers >= 3 and thumb_extended):
        return "OPEN_PALM"
    if fingers == 0:
        return "THUMB" if _is_thumbs_up(landmarks) else "FIST"
    return None



GESTURE_LABELS = {
    "OPEN_PALM": "Open palm (confirm)",
    "FIST": "Fist (cancel)",
    "THUMB": "Thumb (select / ready)",
    None: "None",
}
