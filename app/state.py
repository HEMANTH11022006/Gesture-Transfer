"""Centralised, thread-safe application state machine."""
import threading
from enum import Enum, auto


class State(Enum):
    IDLE = auto()
    CONNECTED = auto()
    DEVICE_CONNECTED = CONNECTED
    FILE_SELECTED = auto()
    WAITING_FOR_CONFIRMATION = auto()
    SENDER_CONFIRMED = WAITING_FOR_CONFIRMATION
    WAITING_FOR_RECEIVER_CONFIRMATION = auto()
    WAITING_FOR_RECEIVER_APPROVAL = WAITING_FOR_RECEIVER_CONFIRMATION
    RECEIVER_APPROVED = auto()
    TRANSFERRING = auto()
    VERIFYING = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELLED = auto()


ALLOWED = {
    State.IDLE: [State.CONNECTED, State.FILE_SELECTED],
    State.CONNECTED: [State.FILE_SELECTED, State.WAITING_FOR_CONFIRMATION,
                      State.WAITING_FOR_RECEIVER_CONFIRMATION, State.IDLE],
    State.FILE_SELECTED: [State.WAITING_FOR_CONFIRMATION,
                          State.WAITING_FOR_RECEIVER_CONFIRMATION,
                          State.CONNECTED, State.IDLE],
    State.WAITING_FOR_CONFIRMATION: [State.WAITING_FOR_RECEIVER_CONFIRMATION,
                                     State.RECEIVER_APPROVED,
                                     State.TRANSFERRING, State.CONNECTED,
                                     State.FILE_SELECTED, State.CANCELLED,
                                     State.FAILED, State.IDLE],
    State.WAITING_FOR_RECEIVER_CONFIRMATION: [State.RECEIVER_APPROVED,
                                              State.TRANSFERRING,
                                              State.CONNECTED, State.FILE_SELECTED,
                                              State.CANCELLED, State.FAILED,
                                              State.IDLE],
    State.RECEIVER_APPROVED: [State.TRANSFERRING, State.CONNECTED,
                              State.CANCELLED, State.FAILED, State.IDLE],
    State.TRANSFERRING: [State.VERIFYING, State.FAILED, State.CANCELLED],
    State.VERIFYING: [State.COMPLETED, State.FAILED, State.CANCELLED],
    State.COMPLETED: [State.CONNECTED, State.FILE_SELECTED,
                     State.WAITING_FOR_CONFIRMATION,
                     State.WAITING_FOR_RECEIVER_CONFIRMATION, State.IDLE],
    State.FAILED: [State.CONNECTED, State.FILE_SELECTED,
                   State.WAITING_FOR_CONFIRMATION,
                   State.WAITING_FOR_RECEIVER_CONFIRMATION, State.IDLE],
    State.CANCELLED: [State.CONNECTED, State.FILE_SELECTED,
                      State.WAITING_FOR_CONFIRMATION,
                      State.WAITING_FOR_RECEIVER_CONFIRMATION, State.IDLE],
}

STATE_TEXT = {
    State.IDLE: "Idle",
    State.CONNECTED: "Connected",
    State.FILE_SELECTED: "File selected",
    State.WAITING_FOR_CONFIRMATION: "Show open palm, then close your hand to prepare the transfer",
    State.WAITING_FOR_RECEIVER_CONFIRMATION: "Waiting for receiver approval",
    State.RECEIVER_APPROVED: "Receiver approved",
    State.TRANSFERRING: "Transferring",
    State.VERIFYING: "Verifying file",
    State.COMPLETED: "Completed",
    State.FAILED: "Failed",
    State.CANCELLED: "Cancelled",
}


class StateMachine:
    def __init__(self):
        self._current = State.IDLE
        self._lock = threading.Lock()
        self._listeners = []

    @property
    def current(self):
        with self._lock:
            return self._current

    def add_listener(self, fn):
        self._listeners.append(fn)

    def can(self, target):
        with self._lock:
            return target in ALLOWED[self._current]

    def transition(self, target):
        """Atomic transition; returns False (and changes nothing) if illegal."""
        with self._lock:
            if target not in ALLOWED[self._current]:
                return False
            self._current = target
        for fn in self._listeners:
            try:
                fn(target)
            except Exception:
                pass
        return True
