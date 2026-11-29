"""Tests for Two-Sided Open-Palm Transfer Confirmation Workflow.

Tests all phases:
- Phase A: Connection and recipient validation
- Phase B: File selection on sender (no transmission)
- Phase C: Sender confirmation via open-palm-then-close (creates pending request, no file sent)
- Phase D: Receiver approval via open-palm-then-close (validates ID and session, approves transfer)
- Phase E: Transfer, chunk streaming, verification, completion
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
from gesture.debounce import GestureDebouncer, PalmCloseSequenceDetector
from gesture.controller import GestureController
from networking.connection import ReceiverReadiness, device_id
from networking.transfer import (
    TransferCancelled,
    TransferError,
    receive_file,
    send_file,
)


def test_palm_close_sequence_detector_requires_open_then_close():
    """Sequence detector requires stable open palm followed by stable closed hand (fist)."""
    det = PalmCloseSequenceDetector(palm_stable_frames=3, close_stable_frames=2, timeout_seconds=2.0)
    assert det.stage == 0

    # 1. Open palm for 2 frames (not yet stable)
    assert not det.update("OPEN_PALM")
    assert not det.update("OPEN_PALM")
    assert det.stage == 0

    # 2. 3rd frame: stable open palm recognized
    assert not det.update("OPEN_PALM")
    assert det.stage == 1
    assert det.is_palm_detected

    # 3. Holding open palm alone does NOT fire confirmation
    for _ in range(5):
        assert not det.update("OPEN_PALM")
    assert det.stage == 1

    # 4. Closing hand (FIST): 1st frame
    assert not det.update("FIST")
    assert det.stage == 1

    # 5. 2nd frame of FIST: sequence complete -> fires True!
    assert det.update("FIST") is True
    assert det.stage == 2

    # 6. Sustained fist does not refire
    for _ in range(10):
        assert not det.update("FIST")

    # 7. Release (hand absent) rearms to stage 0
    assert not det.update(None)
    assert det.stage == 0


def test_palm_close_sequence_tracking_loss_resets_safely():
    """Incomplete sequence safely resets when hand tracking is lost."""
    det = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2, max_lost_frames=5)
    det.update("OPEN_PALM")
    det.update("OPEN_PALM")
    assert det.is_palm_detected

    # Tracking lost for 6 frames (> max_lost_frames)
    for _ in range(6):
        det.update(None)
    assert det.stage == 0
    assert not det.is_palm_detected


def test_mouse_actions_never_trigger_confirmation():
    """Virtual mouse gestures (pinch, 2-finger, 3-finger) do not trigger open-palm sequence."""
    det = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    # Pinch / right-click / scroll classify as None or ambiguous
    for _ in range(20):
        assert not det.update(None)
        assert not det.update("THUMB")
    assert det.stage == 0


def test_two_sided_confirmation_end_to_end_roundtrip(tmp_path):
    """Complete two-sided confirmation workflow:
    1. Sender open-palm-then-close creates pending request.
    2. Receiver displays pending request and approves with open-palm-then-close.
    3. File contents stream and verify with matching SHA-256.
    """
    data = b"Two-sided open-palm confirmed payload for Gesture Transfer 4.1"
    src = tmp_path / "document.bin"
    src.write_bytes(data)
    expected_hash = hashlib.sha256(data).hexdigest()
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()

    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()
    s_sock, r_sock = socket.socketpair()

    results = {}
    errors = {}
    pending_recorded = {}
    receiver_approval_event = threading.Event()

    def receiver_approval_callback(meta):
        pending_recorded.update(meta)
        # Wait for receiver's gesture confirmation
        if receiver_approval_event.wait(timeout=5.0):
            return True, "Approved by receiver"
        return False, "Timed out waiting for approval"

    def receiver_worker():
        try:
            results["receiver"] = receive_file(
                r_sock, str(recv_dir),
                readiness=readiness,
                approval_cb=receiver_approval_callback
            )
        except Exception as exc:
            errors["receiver"] = exc

    t_recv = threading.Thread(target=receiver_worker, daemon=True)
    t_recv.start()

    # Sender sequence detector and state machine
    sender_seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    sender_sm = StateMachine()
    sender_sm.transition(State.CONNECTED)
    sender_sm.transition(State.FILE_SELECTED)

    transfer_started = threading.Event()
    sender_events = []

    def sender_confirm():
        transfer_started.set()
        assert sender_sm.transition(State.WAITING_FOR_RECEIVER_CONFIRMATION)
        def _send():
            try:
                results["sender_hash"] = send_file(
                    s_sock, str(src),
                    session_token=token,
                    target_device_id=readiness.device_id,
                    transfer_id="tid_12345",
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

    # 1. Sender performs open-palm then close hand
    sender_ctrl.handle("OPEN_PALM", sender_sm.current)
    sender_ctrl.handle("OPEN_PALM", sender_sm.current)
    assert not transfer_started.is_set()

    sender_ctrl.handle("FIST", sender_sm.current)
    sender_ctrl.handle("FIST", sender_sm.current)
    assert transfer_started.is_set()
    assert sender_sm.current == State.WAITING_FOR_RECEIVER_CONFIRMATION

    # Wait for pending request to arrive at receiver
    for _ in range(50):
        if pending_recorded.get("transfer_id"):
            break
        time.sleep(0.05)
    assert pending_recorded.get("transfer_id") == "tid_12345"
    assert pending_recorded.get("file_name") == "document.bin"
    assert pending_recorded.get("file_size") == len(data)

    # 2. Receiver confirms via open-palm then close hand
    receiver_seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2)
    receiver_sm = StateMachine()
    receiver_sm.transition(State.CONNECTED)

    receiver_ctrl = GestureController(
        GestureDebouncer(stable_frames=1, cooldown_frames=0),
        receiver_sm, role="receiver",
        on_confirm=lambda: receiver_approval_event.set(),
        on_cancel=MagicMock(), on_log=MagicMock(),
        sequence_detector=receiver_seq
    )

    receiver_ctrl.handle("OPEN_PALM", receiver_sm.current)
    receiver_ctrl.handle("OPEN_PALM", receiver_sm.current)
    assert not receiver_approval_event.is_set()

    receiver_ctrl.handle("FIST", receiver_sm.current)
    receiver_ctrl.handle("FIST", receiver_sm.current)
    assert receiver_approval_event.is_set()

    # 3. Transfer completes and hashes match
    t_recv.join(timeout=5)
    if hasattr(sender_confirm, "thread"):
        sender_confirm.thread.join(timeout=5)
    assert not errors, errors
    assert results["sender_hash"] == expected_hash
    assert results["receiver"]["sha256"] == expected_hash
    assert "receiver_approved" in sender_events
    assert "transferring" in sender_events


def test_sender_confirmation_alone_never_transmits_without_approval(tmp_path):
    """If receiver does not approve, sender's gesture alone never transmits file contents."""
    data = b"Secret data that must not transfer without receiver approval"
    src = tmp_path / "secret.txt"
    src.write_bytes(data)

    s_sock, r_sock = socket.socketpair()
    receiver_saw_request = threading.Event()
    errors = {}

    def receiver_worker():
        try:
            # Reject the pending request
            receive_file(
                r_sock, str(tmp_path),
                approval_cb=lambda meta: (receiver_saw_request.set() or False, "User rejected")
            )
        except Exception as exc:
            errors["receiver"] = exc

    t_recv = threading.Thread(target=receiver_worker, daemon=True)
    t_recv.start()

    with pytest.raises(TransferError) as exc_info:
        send_file(s_sock, str(src), transfer_id="tid_no_approval")

    assert "rejected" in str(exc_info.value).lower()
    t_recv.join(timeout=5)


def test_receiver_gesture_without_pending_request_does_not_approve():
    """If receiver has no pending request, its open-palm gesture does not approve or transfer."""
    with patch("tkinter.Tk.mainloop"):
        from app.ui import GestureTransferApp
        app = GestureTransferApp(role="receiver", enable_camera=False)
        try:
            app._pending_transfer = None
            log_messages = []
            app._log = lambda m: log_messages.append(m)
            app._approve_pending_transfer()
            assert not app._receiver_approval_event.is_set()
            assert any("no pending transfer" in m.lower() for m in log_messages)
        finally:
            app.destroy()


def test_state_machine_rejects_direct_file_selected_to_transferring():
    """State machine strictly forbids transition directly from FILE_SELECTED to TRANSFERRING."""
    sm = StateMachine()
    sm.transition(State.CONNECTED)
    sm.transition(State.FILE_SELECTED)
    assert not sm.transition(State.TRANSFERRING)
    assert sm.current == State.FILE_SELECTED

    # Proper sequence required:
    assert sm.transition(State.WAITING_FOR_RECEIVER_CONFIRMATION)
    assert sm.transition(State.RECEIVER_APPROVED)
    assert sm.transition(State.TRANSFERRING)
    assert sm.transition(State.VERIFYING)
    assert sm.transition(State.COMPLETED)


def test_ui_stage_reporting_two_sided_workflow(tmp_path):
    """UI reports all required stage strings across the two-sided confirmation workflow."""
    src = tmp_path / "data.csv"
    src.write_bytes(b"col1,col2\nval1,val2\n")

    with patch("tkinter.Tk.mainloop"):
        from app.ui import GestureTransferApp
        # Sender UI stages
        sender_app = GestureTransferApp(role="sender", enable_camera=False)
        try:
            sender_app._set_stage("Connected")
            assert "Connected" in sender_app.current_stage

            with patch("tkinter.filedialog.askopenfilename", return_value=str(src)):
                sender_app._select_file()
            assert "File selected" in sender_app.current_stage

            sender_app._set_stage("Waiting for receiver approval")
            assert sender_app.current_stage == "Waiting for receiver approval"

            sender_app._set_stage("Receiver approved")
            assert sender_app.current_stage == "Receiver approved"

            sender_app._set_stage("Verifying file")
            assert sender_app.current_stage == "Verifying file"

            sender_app._set_stage("Completed")
            assert sender_app.current_stage == "Completed"
        finally:
            sender_app.destroy()

        # Receiver UI stages
        receiver_app = GestureTransferApp(role="receiver", enable_camera=False)
        try:
            receiver_app._set_stage("Connected to sender")
            assert receiver_app.current_stage == "Connected to sender"

            receiver_app.ui_queue.put(("incoming_request", ("DESKTOP-SENDER", "data.csv", 21)))
            receiver_app._drain_queue()
            assert "Incoming transfer approval required" in receiver_app.current_stage

            receiver_app._set_stage("Approved — transfer starting")
            assert receiver_app.current_stage == "Approved — transfer starting"

            receiver_app._set_stage("Verified and saved")
            assert receiver_app.current_stage == "Verified and saved"
        finally:
            receiver_app.destroy()
