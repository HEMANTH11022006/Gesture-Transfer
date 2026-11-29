"""Reliable chunked file transfer with SHA-256 integrity verification.

Protocol flow:
    sender  -> TRANSFER_REQUEST {file_name, file_size, sha256}
    receiver-> TRANSFER_ACCEPT            (or TRANSFER_REJECT {reason})
    sender  -> FILE_CHUNK {seq, size} + raw bytes     (repeated)
    receiver-> CHUNK_ACK {seq}            (per chunk, stop-and-wait)
    sender  -> TRANSFER_COMPLETE {chunks}
    receiver-> TRANSFER_SUCCESS {path}    (or TRANSFER_FAILED {reason})
    either  -> CANCEL
"""
import hashlib
import os
import socket

from config import settings
from networking.protocol import send_message, recv_message
from storage.validation import sanitize_filename, unique_destination


class TransferError(Exception):
    """A transfer failed and was reported/rolled back."""


class TransferCancelled(Exception):
    """The transfer was cancelled by either side."""


def hash_file(path, chunk_size=1024 * 1024):
    """Streaming SHA-256 - never loads the whole file into RAM."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _recv_or_cancel(sock, cancel_event):
    """Receive one message; a local cancel request fires on socket timeout."""
    while True:
        try:
            return recv_message(sock)
        except socket.timeout:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    send_message(sock, "CANCEL")
                except OSError:
                    pass
                raise TransferCancelled("Cancelled by user.")


import secrets


def send_file(sock, file_path, chunk_size=None, max_size=None,
              progress_cb=None, cancel_event=None, event_cb=None,
              session_token=None, target_device_id=None,
              transfer_id=None, sender_device_id=None, sender_name=None,
              timeout=None):
    """Stream file_path to the peer. Returns the SHA-256 hex digest on success."""
    chunk_size = chunk_size or settings.CHUNK_SIZE
    max_size = max_size or settings.MAX_FILE_SIZE
    file_path = os.path.abspath(file_path)
    if not os.path.isfile(file_path):
        raise TransferError("File does not exist.")
    size = os.path.getsize(file_path)
    if size > max_size:
        raise TransferError(f"File exceeds the maximum size of {max_size} bytes.")
    digest = hash_file(file_path)
    name = sanitize_filename(os.path.basename(file_path))
    tid = transfer_id or secrets.token_hex(6)

    # Send pending-transfer request and metadata to selected receiver (NO file contents yet)
    send_message(sock, "PENDING_TRANSFER_REQUEST", {
        "transfer_id": tid,
        "file_name": name,
        "file_size": size,
        "sha256": digest,
        "session_token": session_token or "",
        "target_device_id": target_device_id or "",
        "sender_device_id": sender_device_id or "",
        "sender_name": sender_name or "",
        "timeout": timeout or getattr(settings, "PENDING_APPROVAL_TIMEOUT", 60.0),
    })

    # Wait for receiver approval response
    mtype, payload, _ = _recv_or_cancel(sock, cancel_event)
    if mtype in ("TRANSFER_REJECT", "PENDING_TRANSFER_REJECT"):
        raise TransferError("Receiver rejected the transfer: "
                            + payload.get("reason", "unknown reason"))
    if mtype == "PENDING_TRANSFER_APPROVAL":
        if payload.get("transfer_id") and payload.get("transfer_id") != tid:
            raise TransferError("Transfer ID mismatch in receiver approval.")
        if not payload.get("approved"):
            raise TransferError("Receiver did not approve the transfer.")
        if event_cb:
            event_cb("receiver_approved")
    elif mtype == "TRANSFER_ACCEPT":
        # Direct accept from headless / legacy tests
        if event_cb:
            event_cb("receiver_approved")
    else:
        raise TransferError("Unexpected response from receiver: " + str(mtype))

    if event_cb:
        event_cb("transferring")

    sent, seq = 0, 0
    old_timeout = sock.gettimeout()
    sock.settimeout(2.0)  # lets us poll cancel_event while waiting for acks
    try:
        with open(file_path, "rb") as fh:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    send_message(sock, "CANCEL")
                    raise TransferCancelled("Cancelled by user.")
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                send_message(sock, "FILE_CHUNK", {"seq": seq, "size": len(chunk)}, chunk)
                mtype, payload, _ = _recv_or_cancel(sock, cancel_event)
                if mtype == "CANCEL":
                    raise TransferCancelled("Cancelled by receiver.")
                if mtype != "CHUNK_ACK" or payload.get("seq") != seq:
                    raise TransferError("Transfer protocol desynchronised.")
                sent += len(chunk)
                seq += 1
                if progress_cb:
                    progress_cb(sent, size)
        if event_cb:
            event_cb("verifying")
        send_message(sock, "TRANSFER_COMPLETE", {"chunks": seq, "transfer_id": tid})
        mtype, payload, _ = _recv_or_cancel(sock, cancel_event)
        if mtype == "TRANSFER_SUCCESS":
            if event_cb:
                event_cb("completed")
            return digest
        raise TransferError("Receiver reported failure: "
                            + payload.get("reason", "unknown reason"))
    finally:
        sock.settimeout(old_timeout)


def receive_file(sock, receive_dir, max_size=None,
                 progress_cb=None, cancel_event=None, event_cb=None,
                 readiness=None, approval_cb=None):
    """Receive exactly one file. Returns dict(path, size, sha256) on success."""
    max_size = max_size or settings.MAX_FILE_SIZE
    while True:
        mtype, meta, _ = _recv_or_cancel(sock, cancel_event)
        if mtype == "READINESS_QUERY":
            if readiness is not None:
                valid, active_token, rem, dev_id = readiness.status()
                send_message(sock, "READINESS_STATUS", {
                    "ready": valid,
                    "session_token": active_token or "",
                    "remaining": rem,
                    "device_id": dev_id
                })
            else:
                send_message(sock, "READINESS_STATUS", {"ready": True, "session_token": "", "device_id": ""})
            continue
        break
    if mtype not in ("PENDING_TRANSFER_REQUEST", "TRANSFER_REQUEST"):
        raise TransferError("Expected a transfer request.")
    try:
        name = sanitize_filename(meta["file_name"])
        size = int(meta["file_size"])
        expected_hash = meta["sha256"]
        tid = meta.get("transfer_id", "legacy")
        if size < 0:
            raise ValueError("negative size")
    except (KeyError, ValueError, TypeError) as exc:
        send_message(sock, "TRANSFER_REJECT", {"reason": "invalid metadata", "transfer_id": meta.get("transfer_id", "")})
        raise TransferError(f"Invalid transfer metadata: {exc}") from exc

    # Enforce receiver readiness and session binding
    if readiness is not None:
        valid, active_token, _, dev_id = readiness.status()
        if not valid:
            send_message(sock, "TRANSFER_REJECT",
                         {"reason": "Receiver not ready (thumbs-up gesture required on receiver)", "transfer_id": tid})
            raise TransferError("Incoming transfer rejected: receiver is not ready (thumbs-up required).")

        target_dev = meta.get("target_device_id", "")
        if target_dev and target_dev != dev_id:
            send_message(sock, "TRANSFER_REJECT",
                         {"reason": "Transfer targeted to a different recipient", "transfer_id": tid})
            raise TransferError("Incoming transfer rejected: targeted to a different recipient.")

        req_token = meta.get("session_token", "")
        if active_token and req_token != active_token:
            send_message(sock, "TRANSFER_REJECT",
                         {"reason": "Session token mismatch or expired", "transfer_id": tid})
            raise TransferError("Incoming transfer rejected: session token mismatch.")

    if size > max_size:
        send_message(sock, "TRANSFER_REJECT", {"reason": "file exceeds size limit", "transfer_id": tid})
        raise TransferError("Incoming file exceeds the configured size limit.")

    # Two-sided confirmation: receiver must explicitly approve the transfer if approval_cb provided
    if approval_cb is not None:
        approved, reason = approval_cb(meta)
        if not approved:
            send_message(sock, "PENDING_TRANSFER_REJECT",
                         {"reason": reason or "Transfer rejected by receiver user", "transfer_id": tid})
            raise TransferError(f"Incoming transfer rejected: {reason}")
        active_token = readiness.status()[1] if readiness else ""
        send_message(sock, "PENDING_TRANSFER_APPROVAL", {
            "transfer_id": tid,
            "session_token": active_token or "",
            "approved": True
        })
    else:
        # Direct accept fallback for headless tests
        send_message(sock, "TRANSFER_ACCEPT", {"transfer_id": tid})

    final_path = unique_destination(receive_dir, name)
    tmp_path = final_path.with_name(final_path.name + settings.TEMP_SUFFIX)

    if event_cb:
        event_cb("transferring")

    received, seq = 0, 0
    old_timeout = sock.gettimeout()
    sock.settimeout(2.0)
    try:
        with open(tmp_path, "wb") as fh:
            while received < size:
                mtype, payload, raw = _recv_or_cancel(sock, cancel_event)
                if mtype == "CANCEL":
                    raise TransferCancelled("Cancelled by sender.")
                if mtype != "FILE_CHUNK":
                    raise TransferError("Unexpected message during transfer.")
                if payload.get("seq") != seq:
                    raise TransferError("Chunks arrived out of order.")
                fh.write(raw)
                received += len(raw)
                send_message(sock, "CHUNK_ACK", {"seq": seq})
                seq += 1
                if progress_cb:
                    progress_cb(received, size)
        mtype, _, _ = _recv_or_cancel(sock, cancel_event)
        if mtype != "TRANSFER_COMPLETE":
            raise TransferError("Transfer did not complete properly.")
        if event_cb:
            event_cb("verifying")

        actual_hash = hash_file(tmp_path)
        if received != size or actual_hash != expected_hash:
            send_message(sock, "TRANSFER_FAILED", {"reason": "integrity check failed", "transfer_id": tid})
            raise TransferError("Integrity verification failed.")

        os.replace(tmp_path, final_path)  # atomic: no partial files visible
        send_message(sock, "TRANSFER_SUCCESS", {"path": str(final_path), "transfer_id": tid})
        if readiness is not None:
            readiness.consume()
        if event_cb:
            event_cb("completed")
        return {"path": str(final_path), "size": received, "sha256": actual_hash, "transfer_id": tid}
    except BaseException:
        try:
            if tmp_path.exists():
                os.remove(tmp_path)
        except OSError:
            pass
        raise
    finally:
        sock.settimeout(old_timeout)
