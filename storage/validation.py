"""Filesystem safety: filename sanitisation, size validation, collision handling."""
import os
import re
from pathlib import Path

INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class FileValidationError(Exception):
    """Raised when a file fails validation."""


def sanitize_filename(name):
    """Return a safe, flat file name. Never allows path components."""
    # strip any directory components (both separator styles) before filtering
    cleaned = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = INVALID_CHARS.sub("_", cleaned)
    cleaned = cleaned.strip().strip(".")
    if cleaned in ("", ".", ".."):
        raise FileValidationError("Invalid file name.")
    return cleaned


def validate_source_file(path, max_size):
    """Validate a sender-side file. Returns (Path, size)."""
    p = Path(path)
    if not p.exists():
        raise FileValidationError("File does not exist.")
    if not p.is_file():
        raise FileValidationError("Not a regular file.")
    size = p.stat().st_size
    if size > max_size:
        raise FileValidationError(
            f"File is {size} bytes, which exceeds the {max_size} byte limit."
        )
    return p, size


def ensure_receive_dir(directory):
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_within(directory, target):
    """True only if target resolves to a path inside directory (no traversal)."""
    d = Path(directory).resolve()
    t = Path(target).resolve()
    return t == d or d in t.parents


def unique_destination(directory, file_name):
    """Return a non-clobbering destination path: file.txt -> file (1).txt ..."""
    directory = ensure_receive_dir(directory)
    name = sanitize_filename(file_name)
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = os.path.splitext(name)
    i = 1
    while True:
        candidate = directory / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def safe_receive_path(receive_dir, file_name):
    """Combined helper: unique + sanitised + guaranteed inside receive_dir."""
    directory = ensure_receive_dir(receive_dir)
    target = unique_destination(directory, file_name)
    if not is_within(directory, target):
        raise FileValidationError("Unsafe receive path rejected.")
    return target
