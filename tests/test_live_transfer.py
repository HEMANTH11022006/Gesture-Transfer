"""Integration tests for live TCP connection handshake, pairing, and end-to-end file transfer."""
import hashlib
import socket
import threading
import time
from pathlib import Path

import pytest

from networking import connection as net
from networking.transfer import receive_file, send_file


def _find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_tcp_handshake_and_transfer(tmp_path):
    """Test full TCP listener, handshake, connection, chunked transfer, and SHA-256 match."""
    port = _find_free_port()
    src_file = tmp_path / "sample_doc.txt"
    test_content = b"Gesture Transfer 4.1 Integration Test File Data\n" * 500
    src_file.write_bytes(test_content)
    expected_sha256 = hashlib.sha256(test_content).hexdigest()

    recv_dir = tmp_path / "received"
    recv_dir.mkdir(parents=True, exist_ok=True)

    peer_socket_holder = []
    received_result = {}
    transfer_errors = []

    def on_peer(client_sock, peer_name):
        peer_socket_holder.append((client_sock, peer_name))

        def receiver_worker():
            try:
                res = receive_file(client_sock, str(recv_dir))
                received_result["data"] = res
            except Exception as exc:
                transfer_errors.append(f"Receiver error: {exc}")

        threading.Thread(target=receiver_worker, daemon=True).start()

    listener = net.Listener(
        port=port, my_role="receiver", pair_code="test1234",
        on_peer=on_peer, log=lambda m: None
    )
    listener.start()
    time.sleep(0.1)

    # Sender connects
    sender_sock, peer_name = net.connect_to(
        host="127.0.0.1", port=port, my_role="sender", pair_code="test1234"
    )

    # Sender sends the file
    try:
        sender_sha = send_file(sender_sock, str(src_file), chunk_size=2048)
        assert sender_sha == expected_sha256
    finally:
        sender_sock.close()

    # Wait for receiver to finish
    t0 = time.time()
    while "data" not in received_result and time.time() - t0 < 5.0:
        time.sleep(0.05)

    listener.stop()

    assert not transfer_errors, transfer_errors
    assert "data" in received_result, "Transfer did not complete in time"
    saved_path = Path(received_result["data"]["path"])
    assert saved_path.exists()
    assert saved_path.read_bytes() == test_content
    assert received_result["data"]["sha256"] == expected_sha256
    assert received_result["data"]["size"] == len(test_content)


def test_handshake_rejects_mismatched_pair_code():
    """Connecting with the wrong pair code is rejected during handshake."""
    port = _find_free_port()
    listener = net.Listener(
        port=port, my_role="receiver", pair_code="secret_code",
        on_peer=lambda s, n: None, log=lambda m: None
    )
    listener.start()
    time.sleep(0.1)

    with pytest.raises(ConnectionError) as excinfo:
        net.connect_to(
            host="127.0.0.1", port=port, my_role="sender", pair_code="wrong_code"
        )
    assert "pair code mismatch" in str(excinfo.value)
    listener.stop()


def test_handshake_rejects_same_role():
    """Connecting sender to sender is rejected."""
    port = _find_free_port()
    listener = net.Listener(
        port=port, my_role="sender", pair_code="code",
        on_peer=lambda s, n: None, log=lambda m: None
    )
    listener.start()
    time.sleep(0.1)

    with pytest.raises(ConnectionError) as excinfo:
        net.connect_to(
            host="127.0.0.1", port=port, my_role="sender", pair_code="code"
        )
    assert "same role" in str(excinfo.value)
    listener.stop()
