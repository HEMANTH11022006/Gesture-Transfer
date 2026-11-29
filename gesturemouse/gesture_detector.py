import math
import time

from gesture_state import GestureState
import gesture_config
from gesture_config import (
    LEFT_CLICK_DISTANCE,
    RIGHT_CLICK_DISTANCE
)


def _get_xy(pt):
    if hasattr(pt, "x") and hasattr(pt, "y"):
        return float(pt.x), float(pt.y)
    return float(pt[0]), float(pt[1])


class GestureDetector:
    def __init__(self):
        self._pinching = False
        self.pinch_enter_ratio = getattr(gesture_config, "PINCH_ENTER_RATIO", 0.30)
        self.pinch_release_ratio = getattr(gesture_config, "PINCH_RELEASE_RATIO", 0.40)

    def reset(self):
        """Reset internal gesture state (e.g., hysteresis on tracking loss)."""
        self._pinching = False

    def _get_palm_size(self, landmarks):
        """Estimate palm size using wrist (0) to middle MCP (9) or index MCP (5)."""
        w = _get_xy(landmarks[0])
        # Middle MCP
        m_mcp = _get_xy(landmarks[9])
        palm = math.hypot(m_mcp[0] - w[0], m_mcp[1] - w[1])
        if palm > 1e-4:
            return palm
        # Middle PIP
        m_pip = _get_xy(landmarks[10])
        palm = math.hypot(m_pip[0] - w[0], m_pip[1] - w[1])
        if palm > 1e-4:
            return palm
        return 120.0

    def fingers_up(self, landmarks):
        """Classify each of the 5 fingers as extended (1) or curled (0).

        Combines vertical elevation and radial extension from the wrist to remain
        robust under hand rotation and varying camera distances.
        """
        fingers = []
        w = _get_xy(landmarks[0])

        # Thumb (tip=4, ip=3)
        t_tip = _get_xy(landmarks[4])
        t_ip = _get_xy(landmarks[3])
        # In mirrored view: index MCP (5) < pinky MCP (17) indicates right hand where thumb is on the left.
        # Fallback to t_tip[0] > t_ip[0] when landmarks 5 and 17 have identical x (synthetic tests).
        m_idx = _get_xy(landmarks[5]) if len(landmarks) > 17 else (0.0, 0.0)
        m_pky = _get_xy(landmarks[17]) if len(landmarks) > 17 else (0.0, 0.0)
        if m_idx[0] < m_pky[0]:
            is_thumb_up = t_tip[0] < t_ip[0]
        else:
            is_thumb_up = t_tip[0] > t_ip[0]
        fingers.append(1 if is_thumb_up else 0)

        # Fingers: index(8,6), middle(12,10), ring(16,14), pinky(20,18)
        finger_pairs = ((8, 6), (12, 10), (16, 14), (20, 18))
        for tip_idx, pip_idx in finger_pairs:
            tip = _get_xy(landmarks[tip_idx])
            pip = _get_xy(landmarks[pip_idx])
            d_tip = math.hypot(tip[0] - w[0], tip[1] - w[1])
            d_pip = math.hypot(pip[0] - w[0], pip[1] - w[1])

            # Extended if tip is higher than pip in image space (tip[1] < pip[1]),
            # or radially extended from wrist with rotation tolerance
            is_up = (tip[1] < pip[1]) or (d_tip > 1.15 * d_pip and tip[1] < pip[1] + 20)
            fingers.append(1 if is_up else 0)

        return fingers

    def detect(self, landmarks):
        if len(landmarks) != 21:
            self._pinching = False
            return {
                "state": GestureState.IDLE
            }

        fingers = self.fingers_up(landmarks)

        thumb = _get_xy(landmarks[4])
        index = _get_xy(landmarks[8])
        middle = _get_xy(landmarks[12])

        thumb_index_distance = math.hypot(
            thumb[0] - index[0],
            thumb[1] - index[1]
        )
        thumb_middle_distance = math.hypot(
            thumb[0] - middle[0],
            thumb[1] - middle[1]
        )
        index_middle_distance = math.hypot(
            index[0] - middle[0],
            index[1] - middle[1]
        )

        # Determine if coordinates are normalized (0..1) or pixel space (>1)
        is_norm = thumb[0] <= 1.0 and thumb[1] <= 1.0 and index[0] <= 1.0 and index[1] <= 1.0
        if is_norm:
            palm = self._get_palm_size(landmarks)
            left_thresh = palm * self.pinch_enter_ratio
            left_release = palm * self.pinch_release_ratio
            right_thresh = palm * self.pinch_enter_ratio
        else:
            left_thresh = LEFT_CLICK_DISTANCE
            left_release = LEFT_CLICK_DISTANCE * 1.30
            right_thresh = RIGHT_CLICK_DISTANCE

        # -------------------------
        # PINCH / LEFT CLICK (with Hysteresis)
        # -------------------------
        if not self._pinching:
            if thumb_index_distance < left_thresh:
                self._pinching = True
                return {
                    "state": GestureState.LEFT_CLICK,
                    "x": index[0],
                    "y": index[1]
                }
        else:
            if thumb_index_distance < left_release:
                return {
                    "state": GestureState.LEFT_CLICK,
                    "x": index[0],
                    "y": index[1]
                }
            else:
                self._pinching = False

        # -------------------------
        # DOUBLE CLICK
        # -------------------------
        if (
            thumb_middle_distance < left_thresh
            and fingers == [0, 0, 1, 0, 0]
        ):
            return {
                "state": GestureState.DOUBLE_CLICK
            }

        # -------------------------
        # RIGHT CLICK (2-Finger touch or thumb-middle pinch)
        # -------------------------
        # Case A: 2 fingers up (Index + Middle extended, Ring + Pinky folded), touching together
        two_fingers_up = (
            fingers[1] == 1
            and fingers[2] == 1
            and fingers[3] == 0
            and fingers[4] == 0
        )
        if (
            (
                two_fingers_up
                and index_middle_distance < right_thresh
                and thumb_index_distance >= left_thresh
            )
            or
            (
                thumb_middle_distance < right_thresh
                and thumb_index_distance >= left_release
                and fingers[1] == 0
            )
        ):
            return {
                "state": GestureState.RIGHT_CLICK
            }

        # -------------------------
        # MOVE (Only index up)
        # -------------------------
        if fingers == [0, 1, 0, 0, 0]:
            return {
                "state": GestureState.MOVE,
                "x": index[0],
                "y": index[1]
            }

        # -------------------------
        # SCROLL (Index, middle, ring up)
        # -------------------------
        three_fingers_up = (
            fingers[1] == 1
            and fingers[2] == 1
            and fingers[3] == 1
            and fingers[4] == 0
            and thumb_index_distance >= left_thresh
        )
        if fingers == [0, 1, 1, 1, 0] or three_fingers_up:
            wrist = _get_xy(landmarks[0])
            m_mcp = _get_xy(landmarks[9])
            palm_center_y = (wrist[1] + m_mcp[1]) / 2.0
            return {
                "state": GestureState.SCROLL,
                "y": palm_center_y
            }

        return {
            "state": GestureState.IDLE
        }

