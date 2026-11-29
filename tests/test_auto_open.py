"""Regression tests for Priority 3: Automatic opening of received files.

Tests:
1. Auto-open invokes mocked OS opener for valid, safe document/image files.
2. Executable / script / installer extensions (.exe, .bat, .cmd, .msi, .vbs, .ps1, .py, .sh, etc.)
   are strictly blocked from auto-opening.
3. Path traversal / files outside receive_dir are rejected.
4. Nonexistent and empty zero-byte files are not opened.
5. Repeated opening requests for the same file are deduplicated (opens at most once).
6. Auto-open is suppressed when settings.AUTO_OPEN_RECEIVED is False.
7. Verification failure prevents auto-open from being triggered.
"""
import os
import socket
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from networking.connection import ReceiverReadiness
from networking.transfer import TransferError, receive_file, send_file
from storage.opener import (
    BLOCKED_EXTENSIONS,
    _opened_paths,
    is_file_safe_to_open,
    open_file,
    open_file_async,
)


@pytest.fixture(autouse=True)
def clean_opened_cache():
    """Ensure deduplication set is reset between tests."""
    _opened_paths.clear()
    yield
    _opened_paths.clear()


def test_safe_file_types_allowed(tmp_path):
    """Common document, image, and data formats are verified as safe to open."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()

    for ext in (".pdf", ".docx", ".txt", ".png", ".jpg", ".csv", ".json", ".xlsx"):
        f = recv_dir / f"test{ext}"
        f.write_text("sample content")
        safe, reason = is_file_safe_to_open(f, receive_dir=recv_dir)
        assert safe is True, f"Expected {ext} to be safe, got: {reason}"


def test_dangerous_extensions_strictly_blocked(tmp_path):
    """Executables, scripts, batch files, and installers are strictly blocked."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()

    dangerous_sample = [
        ".exe", ".bat", ".cmd", ".msi", ".ps1", ".vbs", ".js", ".vbe",
        ".wsf", ".scr", ".com", ".pif", ".py", ".sh", ".reg"
    ]
    for ext in dangerous_sample:
        f = recv_dir / f"malicious{ext}"
        f.write_text("echo payload")
        safe, reason = is_file_safe_to_open(f, receive_dir=recv_dir)
        assert safe is False
        assert "blocked" in reason.lower() or "dangerous" in reason.lower()


def test_path_traversal_outside_receive_dir_blocked(tmp_path):
    """Files located outside the designated receive directory are blocked."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()
    outside_file = tmp_path / "system.txt"
    outside_file.write_text("outside text")

    safe, reason = is_file_safe_to_open(outside_file, receive_dir=recv_dir)
    assert safe is False
    assert "outside" in reason.lower() or "escape" in reason.lower()


def test_empty_or_nonexistent_files_rejected(tmp_path):
    """Nonexistent files and 0-byte files are not opened."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()

    empty = recv_dir / "empty.pdf"
    empty.touch()
    safe, reason = is_file_safe_to_open(empty, receive_dir=recv_dir)
    assert safe is False
    assert "empty" in reason.lower()

    nonexistent = recv_dir / "missing.pdf"
    safe, reason = is_file_safe_to_open(nonexistent, receive_dir=recv_dir)
    assert safe is False
    assert "not exist" in reason.lower()


def test_mocked_file_open_success(tmp_path):
    """open_file calls system launcher for safe files and logs success."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()
    sample = recv_dir / "document.pdf"
    sample.write_text("dummy pdf binary data")

    with patch("os.startfile", create=True) as mock_startfile, \
         patch("subprocess.run") as mock_sub:
        ok, msg = open_file(sample, receive_dir=recv_dir)
        assert ok is True
        assert "opened" in msg.lower()
        # Verify OS launcher was called
        assert mock_startfile.called or mock_sub.called


def test_file_opens_at_most_once_deduplication(tmp_path):
    """Subsequent open calls for the same file path are deduplicated."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()
    sample = recv_dir / "report.docx"
    sample.write_text("word document content")

    with patch("os.startfile", create=True) as mock_startfile, \
         patch("subprocess.run"):
        # First call: opens
        ok1, msg1 = open_file(sample, receive_dir=recv_dir)
        assert ok1 is True
        initial_calls = mock_startfile.call_count

        # Second call: deduplicated, no additional launch
        ok2, msg2 = open_file(sample, receive_dir=recv_dir)
        assert ok2 is False
        assert "already opened" in msg2.lower()
        assert mock_startfile.call_count == initial_calls


def test_auto_open_setting_disabled(tmp_path, monkeypatch):
    """When settings.AUTO_OPEN_RECEIVED is False, files are not opened."""
    recv_dir = tmp_path / "recv"
    recv_dir.mkdir()
    sample = recv_dir / "sheet.xlsx"
    sample.write_text("data")

    monkeypatch.setattr(settings, "AUTO_OPEN_RECEIVED", False)
    with patch("os.startfile", create=True) as mock_startfile:
        ok, msg = open_file(sample, receive_dir=recv_dir)
        assert ok is False
        assert "disabled" in msg.lower()
        assert not mock_startfile.called


def test_corrupted_transfer_never_triggers_auto_open(tmp_path):
    """Hash corruption during transfer causes TransferError; receiver never returns verified path."""
    src = tmp_path / "data.bin"
    src.write_bytes(b"Original pristine data" * 100)
    recv_dir = tmp_path / "recv"

    readiness = ReceiverReadiness(ttl=60)
    token = readiness.mark_ready()

    s_sock, r_sock = socket.socketpair()

    with patch("storage.opener.open_file_async") as mock_auto_open:
        # Corrupt data in transit
        def faulty_sender():
            try:
                # Normal request
                from networking.protocol import send_message
                send_message(s_sock, "TRANSFER_REQUEST", {
                    "filename": "data.bin",
                    "file_size": 100,
                    "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
                    "session_token": token
                })
                # Send bogus chunk
                send_message(s_sock, "CHUNK", {"offset": 0, "size": 100}, b"x" * 100)
                send_message(s_sock, "TRANSFER_COMPLETE", {"sha256": "0000000000000000000000000000000000000000000000000000000000000000"})
            except Exception:
                pass

        t1 = threading.Thread(target=faulty_sender)
        t1.start()

        with pytest.raises(TransferError):
            receive_file(r_sock, str(recv_dir), readiness=readiness)

        t1.join(5)
        # Verify auto-open was NEVER triggered
        assert not mock_auto_open.called
