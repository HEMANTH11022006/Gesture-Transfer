"""Safe automatic file opener for verified received files on the receiver."""
import logging
import os
import platform
import subprocess
import threading
from pathlib import Path

from config import settings
from storage.validation import is_within

log = logging.getLogger("storage.opener")

# Potentially executable or script extensions that must NEVER be opened automatically
BLOCKED_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".msi", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".wsh", ".ps1", ".ps1xml", ".ps2", ".psc1", ".psc2",
    ".scr", ".pif", ".com", ".reg", ".hta", ".cpl", ".jar",
    ".py", ".pyw", ".sh", ".bash", ".bin", ".dll", ".sys",
    ".lnk", ".inf", ".scf"
}

_opened_paths = set()
_opened_lock = threading.Lock()


def is_file_safe_to_open(file_path, receive_dir=None):
    """Check if file exists, is inside receive_dir, is non-empty, and has a safe extension."""
    try:
        p = Path(file_path).resolve()
    except Exception as exc:
        return False, f"Invalid file path: {exc}"

    if not p.is_file():
        return False, "File does not exist"

    try:
        if p.stat().st_size == 0:
            return False, "File is empty (0 bytes)"
    except OSError as exc:
        return False, f"Cannot stat file: {exc}"

    r_dir = Path(receive_dir or settings.RECEIVE_DIR).resolve()
    if not is_within(r_dir, p):
        return False, "File path escapes the designated receive directory"

    ext = p.suffix.lower()
    if ext in BLOCKED_EXTENSIONS:
        return False, f"Potentially dangerous file type '{ext}' blocked from auto-opening"

    return True, "Safe"


def open_file(file_path, receive_dir=None, enabled=None):
    """Synchronously validate, deduplicate, and open verified file using system default app."""
    is_enabled = (
        enabled if enabled is not None
        else getattr(settings, "AUTO_OPEN_RECEIVED", True)
    )
    if not is_enabled:
        log.info("Auto-open skipped: disabled by configuration.")
        return False, "Auto-open disabled by settings"

    try:
        p = Path(file_path).resolve()
    except Exception as exc:
        msg = f"Invalid file path: {exc}"
        log.warning("Auto-open aborted: %s", msg)
        return False, msg

    with _opened_lock:
        if str(p) in _opened_paths:
            log.info("File %s already opened; suppressing duplicate trigger.", p.name)
            return False, f"Already opened: {p.name}"
        _opened_paths.add(str(p))

    safe, reason = is_file_safe_to_open(p, receive_dir=receive_dir)
    if not safe:
        log.warning("Auto-open blocked for %s: %s", p.name, reason)
        return False, f"Blocked: {reason}"

    try:
        log.info("Opening verified file with default application: %s", p)
        if platform.system() == "Windows":
            # os.startfile is native to Windows, respects shell file associations
            os.startfile(str(p))
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        log.info("Successfully initiated default application for %s", p.name)
        return True, f"Opened {p.name}"
    except Exception as exc:
        log.warning("Failed to open file %s: %s", p.name, exc)
        return False, f"Failed to open {p.name}: {exc}"


def open_file_async(file_path, receive_dir=None, enabled=None, on_result=None):
    """Open verified file with system default application in a background daemon thread."""
    def _worker():
        ok, msg = open_file(file_path, receive_dir=receive_dir, enabled=enabled)
        if on_result:
            on_result(ok, msg)

    threading.Thread(target=_worker, name="auto_opener", daemon=True).start()


def reset_opened_history():
    """Clear the deduplication set (used primarily by unit tests)."""
    with _opened_lock:
        _opened_paths.clear()
