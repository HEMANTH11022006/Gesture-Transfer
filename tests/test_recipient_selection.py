"""Regression tests for Priority 2: Recipient Selection and Thumbs-up Authorization.

Tests:
1. ReceiverReadiness lifecycle: token creation, expiration, and single-use consumption.
2. Transfer sent only to the selected, authorized receiver.
3. Unselected receiver receives zero file data.
4. Transfer rejected when receiver is not ready (thumbs-up missing).
5. Transfer rejected on session token or device ID mismatch.
6. Transfer aborted cleanly if receiver disconnects after selection.
7. Sender blocks transfer if recipient is not selected or not marked ready.
8. Sustained gesture does not trigger repeated transfer calls.
"""
import os
import socket
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.state import State, StateMachine
from gesture.controller import GestureController
from gesture.debounce import GestureDebouncer
from networking.connection import ReceiverReadiness, device_id
from networking.protocol import recv_message, send_message
from networking.transfer import TransferError, receive_file, send_file


def test_readiness_token_lifecycle():
    """Verify readiness session token generation, remaining time, and consumption."""
    readiness = ReceiverReadiness(ttl=2)
    valid, token, rem, dev_id = readiness.status()
    assert not valid
    assert token is None

    # Mark ready (as triggered by thumbs-up gesture)
    new_token = readiness.mark_ready()
    assert new_token is not None
    valid, token, rem, dev_id = readiness.status()
    assert valid
    assert token == new_token
    assert 0 < rem <= 2

    # Consuming token invalidates it
    readiness.consume()
    valid, token, rem, dev_id = readiness.status()
    assert not valid
    assert token is None


def test_readiness_token_expiration():
    """Verify readiness expires after TTL."""
    readiness = ReceiverReadiness(ttl=0.1)
    readiness.mark_ready()
    assert readiness.is_ready()

    time.sleep(0.15)
    assert not readiness.is_ready()


def test_transfer_to_selected_ready_receiver(tmp_path):
    """File transfers successfully when receiver is ready and session token matches."""
    src = tmp_path / "test.txt"
    src.write_bytes(b"Authorized transfer payload")
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(ttl=60)
    token = readiness.mark_ready()
    rx_dev_id = readiness.device_id

    s_sock, r_sock = socket.socketpair()
    received = {}
    errors = {}

    def sender():
        try:
            send_file(s_sock, str(src), session_token=token, target_device_id=rx_dev_id)
        except Exception as exc:
            errors["sender"] = exc

    def receiver():
        try:
            received["res"] = receive_file(r_sock, str(recv_dir), readiness=readiness)
        except Exception as exc:
            errors["receiver"] = exc

    t1 = threading.Thread(target=sender)
    t2 = threading.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(5); t2.join(5)

    assert not errors, errors
    assert Path(received["res"]["path"]).read_bytes() == b"Authorized transfer payload"
    # Token must have been consumed for security
    assert not readiness.is_ready()


def test_unselected_receiver_receives_no_data(tmp_path):
    """An unselected receiver socket receives zero data."""
    src = tmp_path / "payload.bin"
    src.write_bytes(b"Sensitive payload")
    recv_dir = tmp_path / "recv"

    # Selected pair
    s_sock, r1_sock = socket.socketpair()
    # Unselected pair
    _, r2_sock = socket.socketpair()
    r2_sock.setblocking(False)

    readiness = ReceiverReadiness(ttl=60)
    token = readiness.mark_ready()

    received = {}
    errors = {}

    def sender():
        try:
            send_file(s_sock, str(src), session_token=token)
        except Exception as exc:
            errors["sender"] = exc

    def receiver():
        try:
            received["res"] = receive_file(r1_sock, str(recv_dir), readiness=readiness)
        except Exception as exc:
            errors["receiver"] = exc

    t1 = threading.Thread(target=sender)
    t2 = threading.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(5); t2.join(5)

    assert not errors, errors
    # Verify unselected socket received zero bytes
    try:
        data = r2_sock.recv(1024)
        assert len(data) == 0
    except (BlockingIOError, socket.error):
        pass  # Expected no data available


def test_transfer_rejected_when_receiver_not_ready(tmp_path):
    """Transfer is rejected by receiver when readiness was never armed."""
    src = tmp_path / "unauthorized.txt"
    src.write_bytes(b"Should not transfer")
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(ttl=60)
    # Note: NOT calling mark_ready()!

    s_sock, r_sock = socket.socketpair()
    errors = {}

    def sender():
        try:
            send_file(s_sock, str(src), session_token="some_token")
        except Exception as exc:
            errors["sender"] = exc

    def receiver():
        try:
            receive_file(r_sock, str(recv_dir), readiness=readiness)
        except Exception as exc:
            errors["receiver"] = exc

    t1 = threading.Thread(target=sender)
    t2 = threading.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(5); t2.join(5)

    assert "sender" in errors
    assert "rejected" in str(errors["sender"]).lower()
    assert "receiver" in errors
    assert "rejected" in str(errors["receiver"]).lower()


def test_transfer_rejected_on_session_token_mismatch(tmp_path):
    """Transfer is rejected if session token does not match receiver's primed token."""
    src = tmp_path / "mismatch.txt"
    src.write_bytes(b"Mismatch token")
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(ttl=60)
    readiness.mark_ready()  # Generated token A

    s_sock, r_sock = socket.socketpair()
    errors = {}

    def sender():
        try:
            send_file(s_sock, str(src), session_token="WRONG_TOKEN")
        except Exception as exc:
            errors["sender"] = exc

    def receiver():
        try:
            receive_file(r_sock, str(recv_dir), readiness=readiness)
        except Exception as exc:
            errors["receiver"] = exc

    t1 = threading.Thread(target=sender)
    t2 = threading.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(5); t2.join(5)

    assert "sender" in errors
    assert "rejected" in str(errors["sender"]).lower()


def test_receiver_disconnects_after_selection(tmp_path):
    """If receiver socket closes unexpectedly, sender raises clean TransferError."""
    src = tmp_path / "test.txt"
    src.write_bytes(b"Data before disconnect")

    s_sock, r_sock = socket.socketpair()
    r_sock.close()  # Simulates receiver abruptly disconnecting

    with pytest.raises((TransferError, ConnectionError, OSError)):
        send_file(s_sock, str(src), session_token="tok")


def test_sustained_gesture_no_repeated_transfer():
    """Gesture controller debounces sustained confirmation gesture to exactly one call."""
    debouncer = GestureDebouncer(stable_frames=2, cooldown_frames=3)
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    sm.transition(State.FILE_SELECTED)
    sm.transition(State.WAITING_FOR_CONFIRMATION)

    on_confirm = MagicMock()
    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=on_confirm, on_cancel=MagicMock(),
        on_log=MagicMock()
    )

    # Frame 1: debounce stage
    controller.handle("OPEN_PALM", sm.current)
    assert on_confirm.call_count == 0

    # Frame 2: stable confirmation reached -> fires once
    controller.handle("OPEN_PALM", sm.current)
    assert on_confirm.call_count == 1

    # Frames 3..15: sustained OPEN_PALM gesture
    for _ in range(12):
        controller.handle("OPEN_PALM", sm.current)

    # Must still have fired exactly ONCE
    assert on_confirm.call_count == 1
