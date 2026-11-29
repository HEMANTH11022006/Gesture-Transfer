import math
import time
import pyautogui

try:
    pyautogui.PAUSE = 0.0
    pyautogui.FAILSAFE = False
except Exception:
    pass

import gesture_config
from gesture_config import (
    CAMERA_MARGIN,
    SMOOTHING
)


class LowPassFilter:
    def __init__(self, alpha=0.5):
        self.y = None
        self.alpha = alpha

    def filter(self, x, alpha):
        if self.y is None:
            self.y = x
            return x
        self.y = alpha * x + (1.0 - alpha) * self.y
        return self.y

    def reset(self):
        self.y = None


class OneEuroFilter:
    """Adaptive low-pass filter: high jitter rejection when hovering, zero lag when moving."""
    def __init__(self, t0=None, x0=None, min_cutoff=1.2, beta=0.05, d_cutoff=1.0):
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self.x_filt = LowPassFilter()
        self.dx_filt = LowPassFilter()
        self.t_prev = t0

    def _alpha(self, rate, cutoff):
        tau = 1.0 / (2.0 * math.pi * cutoff)
        te = 1.0 / rate
        return 1.0 / (1.0 + tau / te)

    def filter(self, x, t=None):
        if t is None:
            t = time.monotonic()
        if self.t_prev is None:
            self.t_prev = t
            self.dx_filt.reset()
            return self.x_filt.filter(x, 1.0)
        dt = t - self.t_prev
        self.t_prev = t
        if dt <= 1e-5:
            dt = 1e-5
        rate = 1.0 / dt

        prev_x = self.x_filt.y
        dx = (x - prev_x) * rate if prev_x is not None else 0.0
        edx = self.dx_filt.filter(dx, self._alpha(rate, self.d_cutoff))
        cutoff = self.min_cutoff + self.beta * abs(edx)
        return self.x_filt.filter(x, self._alpha(rate, cutoff))

    def reset(self):
        self.x_filt.reset()
        self.dx_filt.reset()
        self.t_prev = None


class MouseStateMachine:
    """Manages the lifecycle of clicks, dragging, and release confirmation.

    Guarantees:
    - Dedicated state machine decides when an actual click occurs.
    - Exactly one click per pinch gesture.
    - Stable frame count (CLICK_STABLE_FRAMES) required before triggering click.
    - Pinch held > DRAG_HOLD_TIME initiates drag (mouseDown).
    - Drag release lifts mouse (mouseUp) without an accidental click.
    - Genuine release (RELEASE_STABLE_FRAMES) required before another click can occur.
    - Dedicated right-click with RIGHT_CLICK_STABLE_FRAMES confirmation.
    - Scrolling and movement never trigger clicks.
    - Safe state reset on tracking loss.
    """
    def __init__(self, click_stable_frames=None, release_stable_frames=None,
                 right_click_stable_frames=None, drag_hold_time=None,
                 scroll_stable_frames=None):
        self.click_stable_frames = (
            click_stable_frames if click_stable_frames is not None
            else getattr(gesture_config, "CLICK_STABLE_FRAMES", 2)
        )
        self.release_stable_frames = (
            release_stable_frames if release_stable_frames is not None
            else getattr(gesture_config, "RELEASE_STABLE_FRAMES", 2)
        )
        self.right_click_stable_frames = (
            right_click_stable_frames if right_click_stable_frames is not None
            else getattr(gesture_config, "RIGHT_CLICK_STABLE_FRAMES", 2)
        )
        self.scroll_stable_frames = (
            scroll_stable_frames if scroll_stable_frames is not None
            else getattr(gesture_config, "SCROLL_STABLE_FRAMES", 2)
        )
        self.drag_hold_time = (
            drag_hold_time if drag_hold_time is not None
            else getattr(gesture_config, "DRAG_HOLD_TIME", 0.35)
        )

        self.pinch_frames = 0
        self.release_frames = self.release_stable_frames
        self.right_click_frames = 0
        self.right_release_frames = self.release_stable_frames
        self.scroll_frames = 0

        self.click_committed = False
        self.right_click_committed = False
        self.dragging = False
        self.pinch_start_time = None

    def reset(self, controller=None):
        """Reset all counters and safely release any held buttons."""
        if self.dragging and controller is not None:
            controller.stop_drag()
        if controller is not None and hasattr(controller, "unfreeze_cursor"):
            controller.unfreeze_cursor()
        self.pinch_frames = 0
        self.release_frames = self.release_stable_frames
        self.right_click_frames = 0
        self.right_release_frames = self.release_stable_frames
        self.scroll_frames = 0
        if controller is not None and hasattr(controller, "reset_scroll"):
            controller.reset_scroll()
        self.click_committed = False
        self.right_click_committed = False
        self.dragging = False
        self.pinch_start_time = None

    def update(self, action, controller, cam_w=None, cam_h=None):
        """Process one frame's detector action dict and drive the controller."""
        state = action.get("state", "IDLE")

        # Manage scroll lifecycle: stop immediately when gesture changes or is released
        if state == "SCROLL":
            self.scroll_frames += 1
            if self.scroll_frames == 1:
                if hasattr(controller, "stabilize_cursor"):
                    controller.stabilize_cursor()
        else:
            if self.scroll_frames > 0:
                self.scroll_frames = 0
                if hasattr(controller, "reset_scroll"):
                    controller.reset_scroll()
                if hasattr(controller, "unfreeze_cursor"):
                    controller.unfreeze_cursor()

        # 1. PINCH / LEFT CLICK / DRAG
        if state == "LEFT_CLICK":
            self.release_frames = 0
            self.pinch_frames += 1
            if self.pinch_start_time is None:
                self.pinch_start_time = time.monotonic()
                if hasattr(controller, "stabilize_cursor"):
                    controller.stabilize_cursor()

            # Confirm click after stable frames
            if not self.click_committed and not self.dragging:
                if self.pinch_frames >= self.click_stable_frames:
                    if hasattr(controller, "left_click") and callable(controller.left_click):
                        controller.left_click()
                    else:
                        controller.click()
                    self.click_committed = True
                    return "CLICK"

            # Check for drag promotion if held beyond drag_hold_time
            if not self.dragging:
                if time.monotonic() - self.pinch_start_time >= self.drag_hold_time:
                    if hasattr(controller, "unfreeze_cursor"):
                        controller.unfreeze_cursor()
                    controller.start_drag()
                    self.dragging = True
                    return "DRAG_START"
            else:
                # In drag mode: move cursor with button held down
                x = action.get("x")
                y = action.get("y")
                if x is not None and y is not None and cam_w and cam_h:
                    controller.move(x, y, cam_w, cam_h)
                return "DRAGGING"

            return "PINCH_HELD"

        else:
            # Handle pinch release
            if self.pinch_frames > 0 or self.pinch_start_time is not None or self.dragging:
                if self.dragging:
                    controller.stop_drag()
                    self.dragging = False
                    self.click_committed = True  # Prevent drag release from clicking
                if hasattr(controller, "unfreeze_cursor"):
                    controller.unfreeze_cursor()
                self.pinch_frames = 0
                self.pinch_start_time = None

            self.release_frames += 1
            if self.release_frames >= self.release_stable_frames:
                self.click_committed = False  # Re-armed for next click!

        # 2. RIGHT CLICK
        if state == "RIGHT_CLICK":
            self.right_release_frames = 0
            self.right_click_frames += 1
            if not self.right_click_committed:
                if self.right_click_frames >= self.right_click_stable_frames:
                    controller.right_click()
                    self.right_click_committed = True
                    return "RIGHT_CLICK"
            return "RIGHT_CLICK_HELD"
        else:
            self.right_click_frames = 0
            self.right_release_frames += 1
            if self.right_release_frames >= self.release_stable_frames:
                self.right_click_committed = False  # Re-armed!

        # 3. MOVE
        if state == "MOVE":
            x = action.get("x")
            y = action.get("y")
            if x is not None and y is not None and cam_w and cam_h:
                controller.move(x, y, cam_w, cam_h)
            return "MOVE"

        # 4. SCROLL
        if state == "SCROLL":
            if self.scroll_frames >= self.scroll_stable_frames:
                y = action.get("y")
                if y is not None:
                    controller.scroll(y)
            return "SCROLL"

        # 5. DOUBLE CLICK
        if state == "DOUBLE_CLICK":
            controller.double_click()
            return "DOUBLE_CLICK"

        if state == "IDLE":
            if hasattr(controller, "reset_scroll"):
                controller.reset_scroll()
            if hasattr(controller, "unfreeze_cursor"):
                controller.unfreeze_cursor()
            return "IDLE"

        return state


class MouseController:

    def __init__(self, min_cutoff=None, beta=None, scroll_speed=None, scroll_threshold=None):
        try:
            pyautogui.PAUSE = 0.0
        except Exception:
            pass

        self.screen_w, self.screen_h = pyautogui.size()

        cutoff = min_cutoff if min_cutoff is not None else getattr(gesture_config, "MOUSE_MIN_CUTOFF", 1.2)
        b = beta if beta is not None else getattr(gesture_config, "MOUSE_BETA", 0.05)

        self.filter_x = OneEuroFilter(min_cutoff=cutoff, beta=b)
        self.filter_y = OneEuroFilter(min_cutoff=cutoff, beta=b)

        self.state_machine = MouseStateMachine()

        self.prev_x = 0
        self.prev_y = 0
        self.has_prev = False

        self.cursor_frozen = False
        self.frozen_x = None
        self.frozen_y = None

        self.left_pressed = False
        self.right_pressed = False

        self.last_left_click = 0
        self.last_right_click = 0

        self.click_delay = 0.4

        self.previous_scroll_y = None
        self.scroll_speed = (
            scroll_speed if scroll_speed is not None
            else getattr(gesture_config, "SCROLL_SPEED", 6)
        )
        self.scroll_threshold = (
            scroll_threshold if scroll_threshold is not None
            else getattr(gesture_config, "SCROLL_THRESHOLD", 4)
        )
        self.max_scroll_clicks = getattr(gesture_config, "SCROLL_MAX_CLICKS", 30)
        scroll_cutoff = getattr(gesture_config, "SCROLL_MIN_CUTOFF", 1.2)
        scroll_beta = getattr(gesture_config, "SCROLL_BETA", 0.1)
        self.scroll_filter = OneEuroFilter(min_cutoff=scroll_cutoff, beta=scroll_beta)
        self.click_count = 0
        self.first_click_time = 0
        self.double_click_delay = 0.4
        self.dragging = False

    def stabilize_cursor(self):
        """Temporarily lock cursor at current position during pinch or scroll."""
        self.cursor_frozen = True
        if self.has_prev:
            self.frozen_x = self.prev_x
            self.frozen_y = self.prev_y
        else:
            try:
                pos = pyautogui.position()
                self.prev_x, self.prev_y = pos[0], pos[1]
                self.has_prev = True
                self.frozen_x, self.frozen_y = self.prev_x, self.prev_y
            except Exception:
                self.frozen_x, self.frozen_y = self.prev_x, self.prev_y

    def unfreeze_cursor(self):
        """Resume cursor movement without jump."""
        self.cursor_frozen = False
        if self.has_prev:
            self.filter_x.x_filt.y = float(self.prev_x)
            self.filter_x.dx_filt.reset()
            self.filter_x.t_prev = time.monotonic()
            self.filter_y.x_filt.y = float(self.prev_y)
            self.filter_y.dx_filt.reset()
            self.filter_y.t_prev = time.monotonic()

    def reset_tracking(self):
        """Reset filters and release held buttons when tracking is lost."""
        self.state_machine.reset(self)
        self.filter_x.reset()
        self.filter_y.reset()
        if hasattr(self, "scroll_filter"):
            self.scroll_filter.reset()
        self.has_prev = False
        self.previous_scroll_y = None
        self.cursor_frozen = False
        self.frozen_x = None
        self.frozen_y = None
        if self.dragging:
            self.stop_drag()
        self.left_pressed = False
        self.right_pressed = False
        self.click_count = 0

    def move(self, x, y, cam_w, cam_h):
        if getattr(self, "cursor_frozen", False):
            return

        usable_w = cam_w - (2 * CAMERA_MARGIN)
        usable_h = cam_h - (2 * CAMERA_MARGIN)
        if usable_w <= 0:
            usable_w = 1
        if usable_h <= 0:
            usable_h = 1

        x = max(CAMERA_MARGIN, min(x, cam_w - CAMERA_MARGIN))
        y = max(CAMERA_MARGIN, min(y, cam_h - CAMERA_MARGIN))

        norm_x = (x - CAMERA_MARGIN) / usable_w
        norm_y = (y - CAMERA_MARGIN) / usable_h

        target_x = norm_x * self.screen_w
        target_y = norm_y * self.screen_h

        # Clamp raw target to screen boundaries
        target_x = max(0.0, min(float(target_x), float(self.screen_w - 1)))
        target_y = max(0.0, min(float(target_y), float(self.screen_h - 1)))

        # Adaptive One Euro Filter smoothing
        curr_x = self.filter_x.filter(target_x)
        curr_y = self.filter_y.filter(target_y)

        # Clamp smoothed coordinates
        curr_x = max(0, min(int(round(curr_x)), self.screen_w - 1))
        curr_y = max(0, min(int(round(curr_y)), self.screen_h - 1))

        pyautogui.moveTo(curr_x, curr_y)

        self.prev_x = curr_x
        self.prev_y = curr_y
        self.has_prev = True

    # -------------------------
    # ATOMIC CLICKS
    # -------------------------
    def click(self):
        """Execute a single left click."""
        pyautogui.click()
        self.last_left_click = time.time()

    def left_click(self):
        """Alias for click()."""
        return self.click()

    def right_click(self):
        """Execute a single right click."""
        pyautogui.rightClick()
        self.last_right_click = time.time()

    def double_click(self):
        """Execute a double click."""
        pyautogui.doubleClick()

    def release_left(self):
        self.left_pressed = False

    def release_right(self):
        self.right_pressed = False

    # -------------------------
    # SCROLL
    # -------------------------

    def scroll(self, current_y):
        smooth_y = self.scroll_filter.filter(float(current_y))

        if self.previous_scroll_y is None:
            self.previous_scroll_y = smooth_y
            return

        delta = self.previous_scroll_y - smooth_y
        thresh = self.scroll_threshold if smooth_y > 1.0 else (self.scroll_threshold / 480.0)

        if abs(delta) >= thresh:
            raw_clicks = delta * self.scroll_speed if smooth_y > 1.0 else (delta * 480.0) * self.scroll_speed
            clicks = int(raw_clicks / thresh) if thresh > 0 else int(raw_clicks)
            if clicks == 0:
                clicks = 1 if delta > 0 else -1
            clicks = max(-self.max_scroll_clicks, min(self.max_scroll_clicks, clicks))
            try:
                pyautogui.scroll(clicks)
            except Exception:
                pass
            self.previous_scroll_y = smooth_y

    def reset_scroll(self):
        self.previous_scroll_y = None
        if hasattr(self, "scroll_filter"):
            self.scroll_filter.reset()

    # -------------------------
    # DRAG & DROP
    # -------------------------

    def start_drag(self):

        if not self.dragging:

            pyautogui.mouseDown()

            self.dragging = True

    def stop_drag(self):

        if self.dragging:

            pyautogui.mouseUp()

            self.dragging = False

    def is_dragging(self):

        return self.dragging