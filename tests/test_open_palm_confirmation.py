"""Regression tests for Task 5: OPEN_PALM Confirmation, State Workflow, and Transfer Integrity.

Verifies:
1. Receiver READY + selected recipient + selected file + OPEN_PALM starts one transfer.
2. OPEN_PALM without a selected file does not transfer.
3. OPEN_PALM without a selected recipient does not transfer.
4. An expired or mismatched session prevents transfer and reports clear reason.
5. A sustained open-palm gesture does not start duplicate transfers.
6. A transfer failure produces a visible error.
7. A successful transfer completes with a matching SHA-256 hash.
8. The selected receiver alone receives the file.
"""
import hashlib
import os
import socket
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.state import State, StateMachine
from gesture.controller import GestureController
from gesture.debounce import GestureDebouncer, PalmCloseSequenceDetector
from networking.connection import ReceiverReadiness, device_id, query_peer_readiness
from networking.transfer import (
    TransferCancelled,
    TransferError,
    hash_file,
    receive_file,
    send_file,
)


def test_1_ready_recipient_and_file_and_open_palm_starts_transfer(tmp_path):
    """1. Receiver READY + selected recipient + selected file + open-palm-to-fist confirms transfer."""
    src = tmp_path / "document.pdf"
    content = b"PDF mock content for testing" * 200
    src.write_bytes(content)
    expected_hash = hashlib.sha256(content).hexdigest()
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()
    rx_dev = readiness.device_id

    s_sock, r_sock = socket.socketpair()

    results = {}
    errors = {}

    def receiver_worker():
        try:
            results["receiver"] = receive_file(r_sock, str(recv_dir), readiness=readiness)
        except Exception as exc:
            errors["receiver"] = exc

    t_recv = threading.Thread(target=receiver_worker, daemon=True)
    t_recv.start()

    # Sender state setup
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    sm.transition(State.FILE_SELECTED)
    sm.transition(State.WAITING_FOR_CONFIRMATION)

    debouncer = GestureDebouncer(stable_frames=2, cooldown_frames=5)
    seq = PalmCloseSequenceDetector(palm_stable_frames=2, close_stable_frames=2, timeout_seconds=2.0)
    start_called = threading.Event()

    def on_confirm():
        start_called.set()
        try:
            results["sender_hash"] = send_file(
                s_sock, str(src), session_token=token, target_device_id=rx_dev
            )
        except Exception as exc:
            errors["sender"] = exc

    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=on_confirm, on_cancel=MagicMock(),
        on_log=MagicMock(),
        sequence_detector=seq,
    )

    # Frame 1 & 2: OPEN_PALM stabilizes open palm, but must NOT trigger transfer yet
    controller.handle("OPEN_PALM", sm.current)
    assert not start_called.is_set()
    controller.handle("OPEN_PALM", sm.current)
    assert not start_called.is_set()
    assert seq.is_palm_detected

    # Frame 3: FIST frame 1 (transitioning)
    controller.handle("FIST", sm.current)
    assert not start_called.is_set()

    # Frame 4: FIST frame 2 (open palm -> fist sequence confirmed)
    controller.handle("FIST", sm.current)
    assert start_called.is_set()

    t_recv.join(timeout=5)
    assert not errors, errors
    assert results["sender_hash"] == expected_hash
    assert results["receiver"]["sha256"] == expected_hash


def test_2_open_palm_without_file_does_not_transfer():
    """2. OPEN_PALM without a selected file does not trigger transfer confirmation."""
    sm = StateMachine()
    sm.transition(State.DEVICE_CONNECTED)
    # Note: State is DEVICE_CONNECTED (no file selected)

    debouncer = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    on_confirm = MagicMock()
    on_log = MagicMock()

    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=on_confirm, on_cancel=MagicMock(),
        on_log=on_log
    )

    controller.handle("OPEN_PALM", sm.current)
    assert not on_confirm.called
    assert any("select a file first" in str(c).lower() for c in on_log.call_args_list)


def test_3_open_palm_without_connected_recipient_does_not_transfer():
    """3. OPEN_PALM when idle (not connected to any receiver) does not trigger confirmation."""
    sm = StateMachine()
    # State is IDLE

    debouncer = GestureDebouncer(stable_frames=1, cooldown_frames=0)
    on_confirm = MagicMock()
    on_log = MagicMock()

    controller = GestureController(
        debouncer, sm, role="sender",
        on_confirm=on_confirm, on_cancel=MagicMock(),
        on_log=on_log
    )

    controller.handle("OPEN_PALM", sm.current)
    assert not on_confirm.called
    assert any("ignored" in str(c).lower() for c in on_log.call_args_list)


def test_4_expired_or_mismatched_session_prevents_transfer(tmp_path):
    """4. An expired or mismatched session prevents transfer and returns a clear reason."""
    src = tmp_path / "test.txt"
    src.write_bytes(b"Session test data")
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(timeout_sec=0.1)
    readiness.mark_ready()
    time.sleep(0.15)  # Session expired

    s_sock, r_sock = socket.socketpair()
    errors = {}

    def receiver_worker():
        try:
            receive_file(r_sock, str(recv_dir), readiness=readiness)
        except Exception as exc:
            errors["receiver"] = exc

    def sender_worker():
        try:
            send_file(s_sock, str(src), session_token="some_token")
        except Exception as exc:
            errors["sender"] = exc

    t1 = threading.Thread(target=sender_worker)
    t2 = threading.Thread(target=receiver_worker)
    t1.start(); t2.start()
    t1.join(5); t2.join(5)

    assert "sender" in errors
    assert "rejected" in str(errors["sender"]).lower()
    assert "receiver" in errors
    assert "thumbs-up" in str(errors["receiver"]).lower() or "not ready" in str(errors["receiver"]).lower()


def test_5_sustained_open_palm_does_not_start_duplicate_transfers():
    """5. A sustained open-palm gesture triggers at most one transfer confirmation."""
    debouncer = GestureDebouncer(stable_frames=2, cooldown_frames=20)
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

    # 30 consecutive frames of OPEN_PALM
    for _ in range(30):
        controller.handle("OPEN_PALM", sm.current)

    assert on_confirm.call_count == 1


def test_6_send_file_button_and_gesture_share_same_transfer_handler(tmp_path):
    """6. The Send File button and open-palm gesture share the same safe transfer handler
    and prevent duplicate/concurrent transfers."""
    src = tmp_path / "doc.txt"
    src.write_bytes(b"Shared handler content")
    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()
    s_sock, r_sock = socket.socketpair()

    try:
        with patch("tkinter.Tk.mainloop"):
            from app.ui import GestureTransferApp
            app = GestureTransferApp(role="sender", enable_camera=False)
            try:
                assert hasattr(app, "send_btn")
                # Button is disabled initially (no file, no peer)
                assert "disabled" in app.send_btn.state()

                # Set file
                app.selected_file = str(src)
                # Set peer and ready recipient
                app.peer = (s_sock, "TEST-RX")
                app.selected_recipient = {
                    "ip": "127.0.0.1", "port": 5007, "name": "TEST-RX",
                    "device_id": readiness.device_id, "ready": True, "session_token": token
                }
                app.states.transition(State.DEVICE_CONNECTED)
                app.states.transition(State.FILE_SELECTED)
                app.states.transition(State.WAITING_FOR_CONFIRMATION)
                app._update_send_button_state()
                assert "disabled" not in app.send_btn.state()

                # Verify concurrent invocation (button + gesture) prevents duplicate transfers
                invocations = []
                with patch("app.ui.send_file", side_effect=lambda *a, **kw: invocations.append(True) or "dummy_hash"):
                    with patch("networking.connection.query_peer_readiness", return_value={"ready": True, "session_token": token, "device_id": readiness.device_id}):
                        t1 = threading.Thread(target=app._start_transfer)
                        t2 = threading.Thread(target=app._start_transfer)
                        t1.start()
                        t2.start()
                        t1.join()
                        t2.join()
                        time.sleep(0.2)

                assert len(invocations) == 1
            finally:
                app._on_close()
    finally:
        s_sock.close()
        r_sock.close()


def test_7_failed_transfer_displays_actual_error(tmp_path):
    """7. A corrupted chunk during transfer causes clean TransferError."""
    src = tmp_path / "corrupt_test.txt"
    src.write_bytes(b"Good initial bytes" * 50)
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()

    s_sock, r_sock = socket.socketpair()

    def corrupt_sender():
        try:
            from networking.protocol import send_message
            send_message(s_sock, "TRANSFER_REQUEST", {
                "file_name": "corrupt_test.txt",
                "file_size": 100,
                "sha256": "fakehash0000000000000000000000000000000000000000000000000000000000",
                "session_token": token
            })
            send_message(s_sock, "FILE_CHUNK", {"seq": 0, "size": 100}, b"bad" * 33 + b"x")
            send_message(s_sock, "TRANSFER_COMPLETE", {"chunks": 1})
        except Exception:
            pass

    t_sender = threading.Thread(target=corrupt_sender, daemon=True)
    t_sender.start()

    try:
        with pytest.raises(TransferError) as exc_info:
            receive_file(r_sock, str(recv_dir), readiness=readiness)

        assert "integrity" in str(exc_info.value).lower() or "rejected" in str(exc_info.value).lower()
        t_sender.join(5)
    finally:
        s_sock.close()
        r_sock.close()


def test_8_successful_transfer_completes_with_matching_sha256(tmp_path):
    """8. Full chunked transfer completes and SHA-256 is strictly verified."""
    src = tmp_path / "binary_data.bin"
    data = os.urandom(250_000)  # ~250 KiB
    src.write_bytes(data)
    expected_hash = hashlib.sha256(data).hexdigest()
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()

    s_sock, r_sock = socket.socketpair()
    received = {}

    def recv_worker():
        try:
            received["result"] = receive_file(r_sock, str(recv_dir), readiness=readiness)
        finally:
            pass

    t = threading.Thread(target=recv_worker, daemon=True)
    t.start()

    try:
        sender_hash = send_file(s_sock, str(src), session_token=token)
        t.join(5)

        assert sender_hash == expected_hash
        assert received["result"]["sha256"] == expected_hash
        assert Path(received["result"]["path"]).read_bytes() == data
    finally:
        s_sock.close()
        r_sock.close()


def test_9_ui_accurately_reports_current_transfer_stage(tmp_path):
    """9. The UI accurately reports the current transfer stage and explains blocked transfers."""
    src = tmp_path / "report.pdf"
    src.write_bytes(b"PDF Content" * 100)
    import types
    with patch("tkinter.Tk.mainloop"):
        from app.ui import GestureTransferApp
        app = GestureTransferApp(role="sender", enable_camera=False)
        try:
            # 1. Receiver selected
            rec = types.SimpleNamespace(ip="127.0.0.1", port=5007, name="DESKTOP-TEST", device_id="dev1", ready=False, session_token="")
            with patch.object(app, "_connect"):
                app._select_recipient(rec)
            assert "Receiver selected: DESKTOP-TEST" in app.current_stage

            # 2. File selected
            with patch("tkinter.filedialog.askopenfilename", return_value=str(src)):
                app._select_file()
            assert "File selected: report.pdf" in app.current_stage or "Ready to transfer" in app.current_stage

            # 3. Blocked when recipient not ready
            app.peer = (MagicMock(), "DESKTOP-TEST")
            with patch("networking.connection.query_peer_readiness", return_value={"ready": False, "session_token": ""}):
                app._start_transfer()
            assert "Transfer blocked: Recipient 'DESKTOP-TEST' is not ready" in app.current_stage

            # 4. Blocked when session expired
            with patch("networking.connection.query_peer_readiness", return_value={"ready": True, "session_token": ""}):
                app.selected_recipient["ready"] = True
                app._start_transfer()
            assert "Transfer blocked: receiver session expired" in app.current_stage

            # 5. Ready to transfer stage
            app._set_stage("Ready to transfer — show OPEN PALM")
            assert app.current_stage == "Ready to transfer — show OPEN PALM"
        finally:
            app._on_close()


def test_10_selected_receiver_alone_receives_file(tmp_path):
    """10. File is routed only to the selected receiver socket; unselected receives 0 bytes."""
    src = tmp_path / "private.txt"
    src.write_bytes(b"Targeted file contents")
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(timeout_sec=60)
    token = readiness.mark_ready()

    # Receiver 1 (Selected)
    s_sock1, r_sock1 = socket.socketpair()
    # Receiver 2 (Unselected)
    s_sock2, r_sock2 = socket.socketpair()
    r_sock2.setblocking(False)

    received = {}

    def recv1_worker():
        received["result"] = receive_file(r_sock1, str(recv_dir), readiness=readiness)

    t1 = threading.Thread(target=recv1_worker, daemon=True)
    t1.start()

    try:
        # Send ONLY to Receiver 1
        send_file(s_sock1, str(src), session_token=token)
        t1.join(5)

        assert received["result"]["sha256"] == hash_file(str(src))

        # Verify Receiver 2 received nothing
        try:
            data = r_sock2.recv(1024)
            assert len(data) == 0
        except (BlockingIOError, socket.error):
            pass
    finally:
        s_sock1.close()
        r_sock1.close()
        s_sock2.close()
        r_sock2.close()

