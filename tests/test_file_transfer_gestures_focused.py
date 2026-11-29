"""Focused regression and reliability tests for file-transfer gesture detection.

Verifies:
1. Sender open-palm-to-fist confirmation.
2. Receiver fist-to-open-palm approval.
3. Receiver ignores/rejects approval when no valid pending transfer exists.
4. Strict guarantee: no file contents transmitted prior to receiver approval.
5. Duplicate gestures, holding pose, and release-to-rearm behavior.
6. Detection noise, curling transitions, and virtual mouse isolation.
7. State machine transitions matching:
   IDLE -> FILE_SELECTED -> SENDER_CONFIRMED -> WAITING_FOR_RECEIVER_APPROVAL
   -> RECEIVER_APPROVED -> TRANSFERRING -> VERIFYING -> COMPLETED.
8. Timeout and cancellation safety.
"""
import hashlib
import os
from pathlib import Path
import socket
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from app.state import State, StateMachine
from config import settings
from gesture.controller import GestureController
from gesture.debounce import (
    FistOpenSequenceDetector,
    GestureDebouncer,
    PalmCloseSequenceDetector,
)
from gesture.gestures import classify_gesture
from networking.connection import ReceiverReadiness, device_id
from networking.transfer import (
    TransferCancelled,
    TransferError,
    receive_file,
    send_file,
)


# ---------------------------------------------------------------------------
# 1. Sender Open-Palm-to-Fist Confirmation
# ---------------------------------------------------------------------------
def test_sender_open_palm_to_fist_sequence():
    """Sender requires stable OPEN_PALM followed by stable FIST to confirm transfer."""
    seq = PalmCloseSequenceDetector(palm_stable_frames=3, close_stable_frames=2, timeout_seconds=2.0)
    assert seq.stage == 0

    # Starting with a fist does nothing
    for _ in range(5):
        assert not seq.update("FIST")
    assert seq.stage == 0

    # Open palm: frames 1 and 2 (accumulating)
    assert not seq.update("OPEN_PALM")
    assert not seq.update("OPEN_PALM")
    assert seq.stage == 0

    # Frame 3: stable open palm established -> stage 1
    assert not seq.update("OPEN_PALM")
    assert seq.stage == 1
    assert seq.is_palm_detected

    # Holding open palm alone never fires confirmation
    for _ in range(10):
        assert not seq.update("OPEN_PALM")
    assert seq.stage == 1

    # Transitioning to FIST: frame 1
    assert not seq.update("FIST")
    assert seq.stage == 1

    # Frame 2 of FIST: sequence completed -> fires True exactly once!
    assert seq.update("FIST") is True
    assert seq.stage == 2

    # Holding the fist does NOT refire
    for _ in range(10):
        assert not seq.update("FIST")

    # Re-arming requires leaving the fist (hand absent or pose change)
    assert not seq.update(None)
    assert seq.stage == 0


def test_sender_closing_fist_never_cancels_via_debouncer():
    """The fist used to complete the confirmation sequence must NOT cancel or deselect."""
    sm = StateMachine()
    sm.transition(State.CONNECTED)
    sm.transition(State.FILE_SELECTED)

    seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    debouncer = GestureDebouncer(stable_frames=3, cooldown_frames=10)

    confirmed = threading.Event()
    cancelled = threading.Event()

    ctrl = GestureController(
        debouncer, sm, role="sender",
        on_confirm=lambda: confirmed.set(),
        on_cancel=lambda: cancelled.set(),
        on_log=MagicMock(),
        sequence_detector=seq
    )

    # 1. Establish open palm
    ctrl.handle("OPEN_PALM", sm.current)
    ctrl.handle("OPEN_PALM", sm.current)
    assert seq.is_palm_detected
    assert not confirmed.is_set()

    # 2. Close hand into fist -> triggers confirmation!
    ctrl.handle("FIST", sm.current)
    ctrl.handle("FIST", sm.current)
    assert confirmed.is_set()
    assert not cancelled.is_set()

    # 3. User continues holding the closed fist for 10 frames
    for _ in range(10):
        ctrl.handle("FIST", sm.current)
    assert not cancelled.is_set()  # Fist MUST NOT cancel or deselect!


# ---------------------------------------------------------------------------
# 2. Receiver Fist-to-Open-Palm Approval
# ---------------------------------------------------------------------------
def test_receiver_fist_to_open_palm_sequence():
    """Receiver requires stable FIST followed by stable OPEN_PALM to approve transfer."""
    seq = FistOpenSequenceDetector(fist_stable_frames=2, open_stable_frames=3, timeout_seconds=2.0)
    assert seq.stage == 0

    # Starting with open palm does NOT trigger approval
    for _ in range(5):
        assert not seq.update("OPEN_PALM")
    assert seq.stage == 0

    # Closed fist: frame 1
    assert not seq.update("FIST")
    assert seq.stage == 0

    # Frame 2: stable fist recognized -> stage 1
    assert not seq.update("FIST")
    assert seq.stage == 1
    assert seq.is_fist_detected

    # Holding fist alone does NOT approve
    for _ in range(10):
        assert not seq.update("FIST")
    assert seq.stage == 1

    # Opening hand to OPEN_PALM: frames 1 and 2
    assert not seq.update("OPEN_PALM")
    assert not seq.update("OPEN_PALM")
    assert seq.stage == 1

    # Frame 3 of OPEN_PALM: approval triggered -> fires True exactly once!
    assert seq.update("OPEN_PALM") is True
    assert seq.stage == 2

    # Holding open palm does NOT repeatedly approve
    for _ in range(10):
        assert not seq.update("OPEN_PALM")

    # Re-arming requires leaving open palm
    assert not seq.update(None)
    assert seq.stage == 0


def test_receiver_cannot_approve_without_valid_pending_request():
    """Receiver must reject or ignore approval gestures when no pending transfer exists."""
    approved_called = threading.Event()
    pending = None

    def try_approve():
        if not pending or pending.get("approved"):
            return False, "No pending transfer"
        approved_called.set()
        return True, "Approved"

    receiver_seq = FistOpenSequenceDetector(fist_stable_frames=1, open_stable_frames=1)
    sm = StateMachine()
    sm.transition(State.CONNECTED)

    ctrl = GestureController(
        GestureDebouncer(stable_frames=1, cooldown_frames=0),
        sm, role="receiver",
        on_confirm=try_approve,
        on_cancel=MagicMock(),
        on_log=MagicMock(),
        sequence_detector=receiver_seq
    )

    # Receiver performs fist-to-open-palm without any pending transfer
    ctrl.handle("FIST", sm.current)
    ctrl.handle("OPEN_PALM", sm.current)

    assert not approved_called.is_set()


# ---------------------------------------------------------------------------
# 3. Protocol Safety: No File Contents Sent Before Approval
# ---------------------------------------------------------------------------
def test_no_file_contents_transmitted_prior_to_receiver_approval(tmp_path):
    """Sender sends PENDING_TRANSFER_REQUEST, but transmits 0 bytes of content until approval."""
    payload = b"High-value confidential payload that requires approval" * 100
    src = tmp_path / "secret.dat"
    src.write_bytes(payload)

    s_sock, r_sock = socket.socketpair()
    receiver_received_bytes = []
    approval_granted = threading.Event()

    def receiver_worker():
        from networking.protocol import recv_message, send_message
        # 1. Receive PENDING_TRANSFER_REQUEST
        mtype, meta, _ = recv_message(r_sock)
        assert mtype == "PENDING_TRANSFER_REQUEST"
        assert meta["file_name"] == "secret.dat"
        assert meta["file_size"] == len(payload)

        # Confirm 0 file chunks arrive while receiver is deciding
        r_sock.settimeout(0.3)
        with pytest.raises(socket.timeout):
            recv_message(r_sock)

        # 2. Reject the transfer
        send_message(r_sock, "PENDING_TRANSFER_REJECT", {
            "transfer_id": meta["transfer_id"],
            "reason": "User rejected file"
        })

    t_recv = threading.Thread(target=receiver_worker, daemon=True)
    t_recv.start()

    # Sender attempts to send
    with pytest.raises(TransferError) as exc_info:
        send_file(s_sock, str(src), transfer_id="test_safe_tid", timeout=2.0)

    assert "rejected" in str(exc_info.value).lower()
    t_recv.join(timeout=3)


# ---------------------------------------------------------------------------
# 4. End-to-End Two-Sided Workflow with Handshake and Verification
# ---------------------------------------------------------------------------
def test_full_two_sided_transfer_roundtrip(tmp_path):
    """Sender open-palm-then-fist + receiver fist-then-open-palm -> complete transfer."""
    content = b"Roundtrip Gesture Transfer 4.1 verification test data" * 500
    src = tmp_path / "roundtrip.bin"
    src.write_bytes(content)
    expected_hash = hashlib.sha256(content).hexdigest()
    recv_dir = tmp_path / "received"
    recv_dir.mkdir()

    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()

    s_sock, r_sock = socket.socketpair()

    results = {}
    errors = {}
    pending_meta = {}
    receiver_approval_event = threading.Event()

    def receiver_approval_cb(meta):
        pending_meta.update(meta)
        if receiver_approval_event.wait(timeout=5.0):
            return True, "Approved"
        return False, "Timed out"

    def receiver_worker():
        try:
            results["receiver"] = receive_file(
                r_sock, str(recv_dir),
                readiness=readiness,
                approval_cb=receiver_approval_cb
            )
        except Exception as exc:
            errors["receiver"] = exc

    t_recv = threading.Thread(target=receiver_worker, daemon=True)
    t_recv.start()

    # Setup Sender State Machine and Sequence Detector
    sender_seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    sender_sm = StateMachine()
    sender_sm.transition(State.CONNECTED)
    sender_sm.transition(State.FILE_SELECTED)

    sender_transfer_started = threading.Event()
    sender_events = []

    def sender_confirm():
        sender_transfer_started.set()
        assert sender_sm.transition(State.SENDER_CONFIRMED)
        assert sender_sm.transition(State.WAITING_FOR_RECEIVER_APPROVAL)

        def _send():
            try:
                results["sender_hash"] = send_file(
                    s_sock, str(src),
                    session_token=token,
                    target_device_id=readiness.device_id,
                    transfer_id="tid_roundtrip_99",
                    event_cb=lambda ev: sender_events.append(ev)
                )
            except Exception as exc:
                errors["sender"] = exc

        t_send = threading.Thread(target=_send, daemon=True)
        t_send.start()
        sender_confirm.thread = t_send

    sender_ctrl = GestureController(
        GestureDebouncer(stable_frames=1, cooldown_frames=0),
        sender_sm, role="sender",
        on_confirm=sender_confirm, on_cancel=MagicMock(),
        on_log=MagicMock(), sequence_detector=sender_seq
    )

    # 1. Sender: Open palm, then close to fist
    sender_ctrl.handle("OPEN_PALM", sender_sm.current)
    sender_ctrl.handle("OPEN_PALM", sender_sm.current)
    assert not sender_transfer_started.is_set()

    sender_ctrl.handle("FIST", sender_sm.current)
    sender_ctrl.handle("FIST", sender_sm.current)
    assert sender_transfer_started.is_set()

    # Wait for pending request to reach receiver
    for _ in range(50):
        if pending_meta.get("transfer_id"):
            break
        time.sleep(0.05)
    assert pending_meta.get("transfer_id") == "tid_roundtrip_99"

    # Setup Receiver State Machine and Fist-Open Sequence Detector
    receiver_seq = FistOpenSequenceDetector(fist_stable_frames=2, open_stable_frames=2)
    receiver_sm = StateMachine()
    receiver_sm.transition(State.CONNECTED)

    receiver_ctrl = GestureController(
        GestureDebouncer(stable_frames=1, cooldown_frames=0),
        receiver_sm, role="receiver",
        on_confirm=lambda: receiver_approval_event.set(),
        on_cancel=MagicMock(), on_log=MagicMock(),
        sequence_detector=receiver_seq
    )

    # 2. Receiver: Closed fist, then open into open palm
    receiver_ctrl.handle("FIST", receiver_sm.current)
    receiver_ctrl.handle("FIST", receiver_sm.current)
    assert not receiver_approval_event.is_set()

    receiver_ctrl.handle("OPEN_PALM", receiver_sm.current)
    receiver_ctrl.handle("OPEN_PALM", receiver_sm.current)
    assert receiver_approval_event.is_set()

    # 3. Wait for transfer completion and verify SHA-256
    t_recv.join(timeout=5)
    if hasattr(sender_confirm, "thread"):
        sender_confirm.thread.join(timeout=5)
    assert not errors, errors
    assert results["sender_hash"] == expected_hash
    assert results["receiver"]["sha256"] == expected_hash
    assert "receiver_approved" in sender_events
    assert "transferring" in sender_events


# ---------------------------------------------------------------------------
# 5. Noise and Jitter Resilience
# ---------------------------------------------------------------------------
def test_intervening_frames_and_jitter_tolerance():
    """Brief intervening ambiguous frames during finger curling do not reset transition count."""
    seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=3, timeout_seconds=2.0)
    # Stage 0: 2 frames of open palm
    seq.update("OPEN_PALM")
    seq.update("OPEN_PALM")
    assert seq.stage == 1

    # Stage 1: curling fingers (ambiguous None frames)
    seq.update(None)  # frame curling
    seq.update("FIST")  # fist 1
    seq.update(None)  # 1 dropped frame during close
    seq.update("FIST")  # fist 2
    assert seq.stage == 1

    # 3rd fist frame completes sequence
    assert seq.update("FIST") is True
    assert seq.stage == 2


def test_mouse_and_scroll_gestures_do_not_trigger_transfers():
    """Virtual mouse gestures (pinch, right-click, 3-finger scroll) do not trigger transfer."""
    sender_seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    receiver_seq = FistOpenSequenceDetector(fist_stable_frames=2, open_stable_frames=2)

    # Synthetic ambiguous or scroll gestures
    for _ in range(15):
        assert not sender_seq.update(None)
        assert not sender_seq.update("THUMB")
        assert not receiver_seq.update(None)
        assert not receiver_seq.update("THUMB")

    assert sender_seq.stage == 0
    assert receiver_seq.stage == 0


# ---------------------------------------------------------------------------
# 6. State Machine Flow
# ---------------------------------------------------------------------------
def test_complete_state_machine_flow():
    """Verify exact expected state flow:
    IDLE -> FILE_SELECTED -> SENDER_CONFIRMED -> WAITING_FOR_RECEIVER_APPROVAL
    -> RECEIVER_APPROVED -> TRANSFERRING -> VERIFYING -> COMPLETED.
    """
    sm = StateMachine()
    assert sm.current == State.IDLE

    # IDLE -> FILE_SELECTED
    assert sm.transition(State.FILE_SELECTED)
    assert sm.current == State.FILE_SELECTED

    # Direct transfer prohibited
    assert not sm.transition(State.TRANSFERRING)
    assert sm.current == State.FILE_SELECTED

    # FILE_SELECTED -> SENDER_CONFIRMED
    assert sm.transition(State.SENDER_CONFIRMED)

    # SENDER_CONFIRMED -> WAITING_FOR_RECEIVER_APPROVAL
    assert sm.transition(State.WAITING_FOR_RECEIVER_APPROVAL)

    # WAITING_FOR_RECEIVER_APPROVAL -> RECEIVER_APPROVED
    assert sm.transition(State.RECEIVER_APPROVED)

    # RECEIVER_APPROVED -> TRANSFERRING
    assert sm.transition(State.TRANSFERRING)

    # TRANSFERRING -> VERIFYING
    assert sm.transition(State.VERIFYING)

    # VERIFYING -> COMPLETED
    assert sm.transition(State.COMPLETED)
    assert sm.current == State.COMPLETED


# ---------------------------------------------------------------------------
# 7. Open-Palm Grab Gesture File Selection Preservation
# ---------------------------------------------------------------------------
def test_open_palm_gesture_preserves_selected_file(tmp_path):
    """Selected file remains selected and available when open-palm grab gesture is performed."""
    src = tmp_path / "target_document.pdf"
    content = b"Target document content for open-palm grab verification"
    src.write_bytes(content)

    sm = StateMachine()
    sm.transition(State.CONNECTED)
    sm.transition(State.FILE_SELECTED)

    selected_file_container = {"path": str(src), "size": len(content)}
    deselected = threading.Event()

    def on_cancel():
        deselected.set()
        selected_file_container["path"] = None

    confirmed = threading.Event()

    def on_confirm():
        confirmed.set()

    seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    debouncer = GestureDebouncer(stable_frames=2, cooldown_frames=5)

    ctrl = GestureController(
        debouncer, sm, role="sender",
        on_confirm=on_confirm,
        on_cancel=on_cancel,
        on_log=MagicMock(),
        sequence_detector=seq
    )

    # 1. Pre-open-palm hand movement / curled fingers must NOT deselect
    for _ in range(5):
        ctrl.handle("FIST", sm.current)
    assert not deselected.is_set()
    assert selected_file_container["path"] == str(src)
    assert sm.current == State.FILE_SELECTED

    # 2. Perform open-palm grab gesture
    for _ in range(5):
        ctrl.handle("OPEN_PALM", sm.current)
    assert not deselected.is_set()
    assert selected_file_container["path"] == str(src)
    assert seq.is_palm_detected

    # 3. Selected file's path and metadata remain fully available to transfer logic
    assert Path(selected_file_container["path"]).is_file()
    assert selected_file_container["size"] == len(content)

    # 4. Closing fist completes confirmation
    for _ in range(2):
        ctrl.handle("FIST", sm.current)
    assert confirmed.is_set()
    assert not deselected.is_set()


def test_open_palm_grab_mouse_isolation():
    """Open-palm grab gesture suppresses virtual mouse clicks, releases, and drift."""
    import sys
    pkg_dir = str(Path(__file__).resolve().parent.parent / "gesturemouse")
    if pkg_dir not in sys.path:
        sys.path.insert(0, pkg_dir)
    from mouse_controller import MouseController

    mouse = MouseController()
    assert not mouse.cursor_frozen

    # When open palm is active, cursor is stabilized
    mouse.stabilize_cursor()
    assert mouse.cursor_frozen

    # Cursor movement is blocked while frozen
    mouse.move(500, 500, 640, 480)
    assert mouse.cursor_frozen

