"""End-to-end transfer tests over real sockets (sender+receiver threads)."""
import hashlib
import os
import socket
import threading
from pathlib import Path

import pytest

from networking.protocol import recv_message, send_message
from networking.transfer import (TransferCancelled, TransferError,
                                 receive_file, send_file)


def _loopback(tmp_path, data, name, recv_subdir="recv"):
    src_dir = tmp_path / "src"
    src_dir.mkdir(exist_ok=True)
    src = src_dir / name
    src.write_bytes(data)
    recv_dir = tmp_path / recv_subdir
    a, b = socket.socketpair()
    errors, received = {}, {}

    def sender():
        try:
            send_file(a, str(src), chunk_size=1024, max_size=10**9)
        except Exception as exc:
            errors["sender"] = exc

    def receiver():
        try:
            received["result"] = receive_file(b, str(recv_dir), max_size=10**9)
        except Exception as exc:
            errors["receiver"] = exc

    t1 = threading.Thread(target=sender)
    t2 = threading.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(15); t2.join(15)
    assert not t1.is_alive() and not t2.is_alive()
    assert not errors, errors
    return src, Path(received["result"]["path"])


def test_small_file_roundtrip(tmp_path):
    data = os.urandom(100_000)   # forces ~100 chunks at 1 KiB
    src, dst = _loopback(tmp_path, data, "a.bin")
    assert dst.read_bytes() == data


def test_large_file_chunked(tmp_path):
    data = os.urandom(3 * 1024 * 1024)  # 3 MB in 1 KiB chunks
    src, dst = _loopback(tmp_path, data, "large.iso")
    assert dst.read_bytes() == data


def test_zero_byte_file(tmp_path):
    src, dst = _loopback(tmp_path, b"", "empty.txt")
    assert dst.exists() and dst.read_bytes() == b""


def test_duplicate_transfer_gets_unique_name(tmp_path):
    data = b"x" * 5000
    src1, dst1 = _loopback(tmp_path, data, "dup.txt", recv_subdir="recv2")
    assert dst1.name == "dup.txt"
    src2, dst2 = _loopback(tmp_path, data, "dup.txt", recv_subdir="recv2")
    assert dst2.name == "dup (1).txt"
    assert dst2.read_bytes() == data


def test_oversize_rejected_by_sender(tmp_path):
    src = tmp_path / "big.bin"
    src.write_bytes(b"0" * 100)
    a, b = socket.socketpair()
    with pytest.raises(TransferError):
        send_file(a, str(src), max_size=10)
    a.close(); b.close()


def test_oversize_rejected_by_receiver(tmp_path):
    a, b = socket.socketpair()

    def receiver():
        with pytest.raises(TransferError):
            receive_file(b, str(tmp_path / "recv3"), max_size=10)

    t = threading.Thread(target=receiver)
    t.start()
    send_message(a, "TRANSFER_REQUEST",
                 {"file_name": "f.txt", "file_size": 999, "sha256": "0" * 64})
    t.join(10)
    assert not t.is_alive()
    a.close(); b.close()


def test_corrupted_transfer_detected(tmp_path):
    """Advertised hash does not match the payload -> receiver rejects, no file saved.

    Each socket is read by exactly ONE thread to avoid recv races.
    """
    import threading as th
    src = tmp_path / "c.txt"
    payload = b"real content"
    src.write_bytes(payload)
    fake_hash = hashlib.sha256(b"tampered content").hexdigest()
    recv_dir = tmp_path / "recv4"
    a, b = socket.socketpair()
    outcome = {}

    def sender():
        try:
            send_message(a, "TRANSFER_REQUEST",
                         {"file_name": "c.txt", "file_size": len(payload),
                          "sha256": fake_hash})
            mtype, _, _ = recv_message(a)
            outcome["accept"] = mtype
            send_message(a, "FILE_CHUNK", {"seq": 0, "size": len(payload)}, payload)
            mtype, _, _ = recv_message(a)
            outcome["ack"] = mtype
            send_message(a, "TRANSFER_COMPLETE", {"chunks": 1})
            outcome["final"], _, _ = recv_message(a)
        except Exception as exc:
            outcome["sender_error"] = exc

    def receiver():
        try:
            receive_file(b, str(recv_dir), max_size=10**9)
        except Exception as exc:
            outcome["error"] = exc

    t1 = th.Thread(target=sender)
    t2 = th.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(10); t2.join(10)
    assert not t1.is_alive() and not t2.is_alive()
    assert outcome.get("accept") == "TRANSFER_ACCEPT"
    assert outcome.get("ack") == "CHUNK_ACK"
    assert outcome.get("final") == "TRANSFER_FAILED"
    assert isinstance(outcome.get("error"), TransferError)
    assert not (recv_dir / "c.txt").exists()       # never saved
    a.close(); b.close()


def test_cancel_stops_transfer(tmp_path):
    import threading as th

    src = tmp_path / "cancel.bin"
    src.write_bytes(os.urandom(5 * 1024 * 1024))
    recv_dir = tmp_path / "recv5"
    a, b = socket.socketpair()
    cancel = th.Event()
    outcomes = {}

    def cancel_after_five_chunks(sent, total):
        # deterministic cancel: no reliance on wall-clock timing
        if sent >= 64 * 1024 * 5:
            cancel.set()

    def sender():
        try:
            send_file(a, str(src), chunk_size=64 * 1024, cancel_event=cancel,
                      progress_cb=cancel_after_five_chunks)
        except Exception as exc:
            outcomes["sender"] = exc

    def receiver():
        try:
            receive_file(b, str(recv_dir), cancel_event=th.Event())
        except Exception as exc:
            outcomes["receiver"] = exc

    t1 = th.Thread(target=sender)
    t2 = th.Thread(target=receiver)
    t1.start(); t2.start()
    t1.join(20); t2.join(20)
    assert not t1.is_alive() and not t2.is_alive()
    assert isinstance(outcomes.get("sender"), TransferCancelled)
    leftovers = list(recv_dir.glob("*.part")) if recv_dir.exists() else []
    assert leftovers == []
    a.close(); b.close()
