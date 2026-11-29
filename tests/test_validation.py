import pytest

from storage.validation import (FileValidationError, is_within,
                                sanitize_filename, unique_destination,
                                validate_source_file)


def test_sanitize_strips_path_traversal():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("..\\..\\evil.exe") == "evil.exe"


def test_sanitize_removes_invalid_chars():
    assert sanitize_filename('a<b>c:d|e?f*g.txt') == "a_b_c_d_e_f_g.txt"


def test_sanitize_rejects_empty():
    with pytest.raises(FileValidationError):
        sanitize_filename("...")


def test_validate_source_missing(tmp_path):
    with pytest.raises(FileValidationError):
        validate_source_file(tmp_path / "nope.bin", 1000)


def test_validate_source_oversize(tmp_path):
    p = tmp_path / "big.bin"
    p.write_bytes(b"x" * 100)
    with pytest.raises(FileValidationError):
        validate_source_file(p, 10)
    ok, size = validate_source_file(p, 1000)
    assert size == 100


def test_unique_destination_no_clobber(tmp_path):
    (tmp_path / "file.txt").write_text("a")
    second = unique_destination(tmp_path, "file.txt")
    assert second.name == "file (1).txt"
    second.write_text("b")
    third = unique_destination(tmp_path, "file.txt")
    assert third.name == "file (2).txt"


def test_is_within_blocks_traversal(tmp_path):
    assert is_within(tmp_path, tmp_path / "sub" / "f.txt")
    assert not is_within(tmp_path / "sub", tmp_path / "escape.txt")


def test_normalize_role_aliases():
    from app.main import _normalize_role

    assert _normalize_role("receiver") == "receiver"
    assert _normalize_role("reciver") == "receiver"
    assert _normalize_role("reciever") == "receiver"
    assert _normalize_role("recv") == "receiver"
    assert _normalize_role("Receiver") == "receiver"
    assert _normalize_role("sender") == "sender"
    assert _normalize_role("send") == "sender"
    assert _normalize_role("S") == "sender"
    assert _normalize_role("invalid") == "invalid"

