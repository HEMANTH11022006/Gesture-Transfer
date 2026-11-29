"""Maps debounced gestures to application commands, filtered by state.

A gesture command only fires when the application state makes it valid;
combined with the GestureDebouncer this gives 'one gesture -> one action'.
"""


class GestureController:
    def __init__(self, debouncer, state_machine, role, on_confirm, on_cancel, on_log,
                 on_select_file=None, on_ready_gesture=None, on_reject=None,
                 sequence_detector=None):
        self.debouncer = debouncer
        self.states = state_machine
        self.role = role
        self.on_confirm = on_confirm
        self.on_cancel = on_cancel
        self.on_log = on_log
        self.on_select_file = on_select_file
        self.on_ready_gesture = on_ready_gesture
        self.on_reject = on_reject
        self.sequence_detector = sequence_detector

    def handle(self, raw_gesture, state):
        """Feed one frame. raw_gesture is a label or None."""
        from app.state import State

        # Two-stage confirmation sequence evaluation
        if self.sequence_detector is not None:
            if self.sequence_detector.update(raw_gesture):
                if self.role == "sender":
                    if state in (State.FILE_SELECTED, State.WAITING_FOR_CONFIRMATION, getattr(State, "SENDER_CONFIRMED", None)):
                        self.on_log("Gesture 'open palm then close' recognised -> PREPARE TRANSFER")
                        if self.debouncer:
                            self.debouncer.reset()
                        self.on_confirm()
                    elif state == State.CONNECTED:
                        msg = "Open palm rejected: select a file first."
                        self.on_log(msg)
                        if self.on_reject:
                            self.on_reject(msg)
                    elif state in (State.TRANSFERRING, State.VERIFYING):
                        msg = "Open palm ignored: transfer already in progress."
                        self.on_log(msg)
                        if self.on_reject:
                            self.on_reject(msg)
                    else:
                        msg = f"Open palm ignored in {state.name}: ensure receiver is connected and file is selected."
                        self.on_log(msg)
                        if self.on_reject:
                            self.on_reject(msg)
                elif self.role == "receiver":
                    self.on_log("Receiver gesture recognised -> APPROVE TRANSFER")
                    if self.debouncer:
                        self.debouncer.reset()
                    self.on_confirm()

        event = self.debouncer.update(raw_gesture) if self.debouncer else None
        if event is None:
            return

        if event == "OPEN_PALM":
            # If sequence detector is not provided (legacy mode / unit tests), allow single open palm
            if self.sequence_detector is None:
                if state == State.WAITING_FOR_CONFIRMATION:
                    self.on_log("Gesture 'open palm' recognised -> CONFIRM")
                    self.on_confirm()
                elif state == State.CONNECTED and self.role == "sender":
                    msg = "Open palm rejected: select a file first."
                    self.on_log(msg)
                    if self.on_reject:
                        self.on_reject(msg)
                elif state in (State.IDLE, State.FILE_SELECTED) and self.role == "sender":
                    msg = f"Open palm ignored in {state.name}: ensure receiver is connected and file is selected."
                    self.on_log(msg)
                    if self.on_reject:
                        self.on_reject(msg)
                elif state in (State.TRANSFERRING, State.VERIFYING):
                    msg = "Open palm ignored: transfer already in progress."
                    self.on_log(msg)
                    if self.on_reject:
                        self.on_reject(msg)
                else:
                    msg = "Open palm ignored on receiver."
                    self.on_log(msg)
                    if self.on_reject:
                        self.on_reject(msg)
        elif event == "FIST":
            # If sequence detector is currently active (e.g. user just closed hand to confirm,
            # or is in middle of confirmation sequence), this FIST must not cancel or deselect!
            if self.sequence_detector and (
                getattr(self.sequence_detector, "is_palm_detected", False)
                or getattr(self.sequence_detector, "is_active", False)
            ):
                return
            if state in (State.TRANSFERRING, State.VERIFYING):
                self.on_log("Gesture 'fist' recognised -> CANCEL")
                self.on_cancel()
            elif state in (State.WAITING_FOR_CONFIRMATION, State.FILE_SELECTED):
                if self.sequence_detector is None:
                    self.on_log("Gesture 'fist' recognised -> DESELECT")
                    self.on_cancel()
        elif event == "THUMB":
            if self.role == "receiver":
                if self.on_ready_gesture:
                    self.on_log("Gesture 'thumbs-up' recognised -> MARK READY FOR SESSION")
                    self.on_ready_gesture()
            elif self.role == "sender":
                if self.on_select_file:
                    self.on_log("Gesture 'thumb' recognised -> SELECT FILE")
                    self.on_select_file()

