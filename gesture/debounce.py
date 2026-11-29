"""Gesture debouncing: stable-frame requirement + cooldown + release-to-rearm.

Guarantees: holding a gesture for any length of time fires its command
exactly once. The gesture must be released (hand removed) before the same
command can fire again.
"""


class GestureDebouncer:
    def __init__(self, stable_frames=6, cooldown_frames=20):
        self.stable_frames = stable_frames
        self.cooldown_frames = cooldown_frames
        self._current = None
        self._stable_count = 0
        self._cooldown = 0
        self._fired_for = None

    def reset(self):
        """Reset internal debouncing state to cleanly re-arm."""
        self._current = None
        self._stable_count = 0
        self._cooldown = 0
        self._fired_for = None

    def update(self, gesture):
        """Feed one frame's classification. Returns the gesture if its command
        should fire this frame, else None."""
        if self._cooldown > 0:
            self._cooldown -= 1

        if gesture == self._current:
            self._stable_count += 1
        else:
            self._current = gesture
            self._stable_count = 1
            if gesture is None or gesture != self._fired_for:
                self._fired_for = None  # release or leaving confirmation pose re-arms

        if (
            gesture is not None
            and self._stable_count >= self.stable_frames
            and self._fired_for != gesture
            and self._cooldown == 0
        ):
            self._fired_for = gesture
            self._cooldown = self.cooldown_frames
            return gesture
        return None

    @property
    def stable_count(self):
        return self._stable_count

    @property
    def current_gesture(self):
        return self._current


class PalmCloseSequenceDetector:
    """Detects a two-stage open-palm-then-close confirmation sequence.

    Lifecycle stages:
        0 (IDLE): Waiting for stable OPEN_PALM.
        1 (PALM_CONFIRMED): Stable OPEN_PALM held, waiting for closed hand (FIST).
        2 (FIRED): Sequence completed and confirmation emitted; must release to rearm.
    """

    def __init__(self, palm_stable_frames=None, close_stable_frames=None,
                 timeout_seconds=None, fps=30.0, max_lost_frames=10):
        from config import settings
        self.palm_stable_frames = (
            palm_stable_frames if palm_stable_frames is not None
            else getattr(settings, "CONFIRMATION_PALM_FRAMES", 5)
        )
        self.close_stable_frames = (
            close_stable_frames if close_stable_frames is not None
            else getattr(settings, "CONFIRMATION_CLOSE_FRAMES", 3)
        )
        timeout_sec = (
            timeout_seconds if timeout_seconds is not None
            else getattr(settings, "CONFIRMATION_SEQUENCE_TIMEOUT", 4.0)
        )
        self.timeout_frames = int(timeout_sec * fps)
        self.max_lost_frames = max_lost_frames

        self._stage = 0
        self._palm_count = 0
        self._close_count = 0
        self._lost_count = 0
        self._elapsed_in_stage1 = 0
        self._intervening_count = 0

    def reset(self):
        """Cleanly reset confirmation state to IDLE."""
        self._stage = 0
        self._palm_count = 0
        self._close_count = 0
        self._lost_count = 0
        self._elapsed_in_stage1 = 0
        self._intervening_count = 0

    @property
    def stage(self):
        return self._stage

    @property
    def is_palm_detected(self):
        """True if the initial OPEN_PALM pose has been stably recognized."""
        return self._stage == 1

    @property
    def is_active(self):
        """True if the sequence is in progress or has just fired."""
        return self._stage in (1, 2)

    @property
    def palm_count(self):
        return self._palm_count

    @property
    def close_count(self):
        return self._close_count

    def update(self, gesture):
        """Feed one frame's classification. Returns True exactly once when the full
        sequence (OPEN_PALM followed by closed hand/FIST) completes."""
        if self._stage == 2:  # FIRED
            # Hand must leave fist or be removed before rearming
            if gesture is None or gesture != "FIST":
                self.reset()
            return False

        if self._stage == 0:  # IDLE
            if gesture == "OPEN_PALM":
                self._palm_count += 1
                if self._palm_count >= self.palm_stable_frames:
                    self._stage = 1
                    self._close_count = 0
                    self._lost_count = 0
                    self._elapsed_in_stage1 = 0
                    self._intervening_count = 0
            elif gesture == "FIST":
                self._palm_count = 0
            else:
                self._palm_count = max(0, self._palm_count - 1)
            return False

        if self._stage == 1:  # PALM_CONFIRMED: awaiting closed hand
            self._elapsed_in_stage1 += 1
            if self._elapsed_in_stage1 > self.timeout_frames:
                self.reset()
                return False

            if gesture is None:
                self._lost_count += 1
                if self._lost_count > self.max_lost_frames:
                    # Tracking loss resets incomplete sequence safely
                    self.reset()
                    return False
                self._intervening_count += 1
                if self._intervening_count > 2:
                    self._close_count = 0
                return False

            self._lost_count = 0
            if gesture == "FIST":
                self._close_count += 1
                self._intervening_count = 0
                if self._close_count >= self.close_stable_frames:
                    self._stage = 2
                    return True
            elif gesture == "OPEN_PALM":
                # User still holding open palm; remain in stage 1 awaiting close
                self._close_count = 0
                self._intervening_count = 0
            else:
                # Ambiguous or intervening pose (e.g. while fingers curling)
                self._intervening_count += 1
                if self._intervening_count > 2:
                    self._close_count = 0
            return False


class FistOpenSequenceDetector:
    """Detects a two-stage closed-fist-then-open-palm approval sequence on receiver.

    Lifecycle stages:
        0 (IDLE): Waiting for stable closed hand (FIST).
        1 (FIST_CONFIRMED): Stable FIST held, waiting for open palm (OPEN_PALM).
        2 (FIRED): Sequence completed and approval emitted; must release to rearm.
    """

    def __init__(self, fist_stable_frames=None, open_stable_frames=None,
                 timeout_seconds=None, fps=30.0, max_lost_frames=10):
        from config import settings
        self.fist_stable_frames = (
            fist_stable_frames if fist_stable_frames is not None
            else getattr(settings, "CONFIRMATION_CLOSE_FRAMES", 3)
        )
        self.open_stable_frames = (
            open_stable_frames if open_stable_frames is not None
            else getattr(settings, "CONFIRMATION_PALM_FRAMES", 4)
        )
        timeout_sec = (
            timeout_seconds if timeout_seconds is not None
            else getattr(settings, "CONFIRMATION_SEQUENCE_TIMEOUT", 4.0)
        )
        self.timeout_frames = int(timeout_sec * fps)
        self.max_lost_frames = max_lost_frames

        self._stage = 0
        self._fist_count = 0
        self._open_count = 0
        self._lost_count = 0
        self._elapsed_in_stage1 = 0
        self._intervening_count = 0

    def reset(self):
        """Cleanly reset approval state to IDLE."""
        self._stage = 0
        self._fist_count = 0
        self._open_count = 0
        self._lost_count = 0
        self._elapsed_in_stage1 = 0
        self._intervening_count = 0

    @property
    def stage(self):
        return self._stage

    @property
    def is_fist_detected(self):
        """True if the initial FIST pose has been stably recognized."""
        return self._stage == 1

    @property
    def is_palm_detected(self):
        return False

    @property
    def is_active(self):
        return self._stage in (1, 2)

    @property
    def fist_count(self):
        return self._fist_count

    @property
    def open_count(self):
        return self._open_count

    def update(self, gesture):
        """Feed one frame's classification. Returns True exactly once when the full
        sequence (closed hand/FIST followed by OPEN_PALM) completes."""
        if self._stage == 2:  # FIRED
            # Hand must leave open palm or be removed before rearming
            if gesture is None or gesture != "OPEN_PALM":
                self.reset()
            return False

        if self._stage == 0:  # IDLE
            if gesture == "FIST":
                self._fist_count += 1
                if self._fist_count >= self.fist_stable_frames:
                    self._stage = 1
                    self._open_count = 0
                    self._lost_count = 0
                    self._elapsed_in_stage1 = 0
                    self._intervening_count = 0
            elif gesture == "OPEN_PALM":
                self._fist_count = 0
            else:
                self._fist_count = max(0, self._fist_count - 1)
            return False

        if self._stage == 1:  # FIST_CONFIRMED: awaiting OPEN_PALM
            self._elapsed_in_stage1 += 1
            if self._elapsed_in_stage1 > self.timeout_frames:
                self.reset()
                return False

            if gesture is None:
                self._lost_count += 1
                if self._lost_count > self.max_lost_frames:
                    self.reset()
                    return False
                self._intervening_count += 1
                if self._intervening_count > 2:
                    self._open_count = 0
                return False

            self._lost_count = 0
            if gesture == "OPEN_PALM":
                self._open_count += 1
                self._intervening_count = 0
                if self._open_count >= self.open_stable_frames:
                    self._stage = 2
                    return True
            elif gesture == "FIST":
                # User still holding closed fist; remain in stage 1 awaiting open palm
                self._open_count = 0
                self._intervening_count = 0
            else:
                # Ambiguous or intervening pose (e.g. while fingers uncurling)
                self._intervening_count += 1
                if self._intervening_count > 2:
                    self._open_count = 0
            return False
