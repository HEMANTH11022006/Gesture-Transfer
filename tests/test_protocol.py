import socket

import pytest

from networking.protocol import (ProtocolError, recv_message, send_message)


def test_roundtrip_with_raw_payload():
    a, b = socket.socketpair()
    send_message(a, "FILE_CHUNK", {"seq": 3, "size": 5}, b"hello")
    mtype, payload, raw = recv_message(b)
    assert mtype == "FILE_CHUNK"
    assert payload["seq"] == 3
    a.close(); b.close()


def test_roundtrip_no_payload():
    a, b = socket.socketpair()
    send_message(a, "TRANSFER_COMPLETE", {"chunks": 0})
    mtype, payload, raw = recv_message(b)
    assert mtype == "TRANSFER_COMPLETE"
    assert payload["chunks"] == 0
    assert raw == b""
    a.close(); b.close()


def test_bogus_header_length_rejected():
    a, b = socket.socketpair()
    a.sendall(b"\xff\xff\xff\xff")  # giant header length
    with pytest.raises((ProtocolError, ConnectionError)):
        recv_message(b)
    a.close(); b.close()


def test_closed_connection_raises():
    a, b = socket.socketpair()
    a.close()
    with pytest.raises(ConnectionError):
        recv_message(b)
    b.close()
