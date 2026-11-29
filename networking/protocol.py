"""Length-prefixed message protocol.

Frame layout (all sizes big-endian):
    [4 bytes: header length][header JSON][raw payload of header["size"] bytes]

Keeping chunk payloads out of JSON avoids base64 overhead and giant messages.
"""
import json
import socket
import struct

HEADER_SIZE = 4
MAX_HEADER = 1024 * 1024  # 1 MB - headers only carry metadata


class ProtocolError(Exception):
    """Raised on malformed frames."""


def send_message(sock, msg_type, payload=None, raw=b""):
    header = {"type": msg_type}
    if payload:
        header.update(payload)
    data = json.dumps(header).encode("utf-8")
    if len(data) > MAX_HEADER:
        raise ProtocolError("Header too large.")
    sock.sendall(struct.pack(">I", len(data)) + data + raw)


def recv_exact(sock, n):
    """Read exactly n bytes or raise ConnectionError."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(n - len(buf), 65536))
        if not chunk:
            raise ConnectionError("Connection closed by peer.")
        buf.extend(chunk)
    return bytes(buf)


def recv_message(sock):
    """Return (msg_type, payload_dict, raw_bytes)."""
    (hlen,) = struct.unpack(">I", recv_exact(sock, HEADER_SIZE))
    if hlen <= 0 or hlen > MAX_HEADER:
        raise ProtocolError("Invalid header length.")
    try:
        header = json.loads(recv_exact(sock, hlen).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"Invalid header: {exc}") from exc
    msg_type = header.pop("type", None)
    size = header.get("size", 0)
    raw = recv_exact(sock, size) if size else b""
    return msg_type, header, raw
