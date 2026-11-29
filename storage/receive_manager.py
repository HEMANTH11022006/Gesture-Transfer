"""Tracks temporary .part files so incomplete transfers never look complete."""
from pathlib import Path

from storage.validation import is_within


class ReceiveManager:
    def __init__(self, receive_dir):
        self.receive_dir = Path(receive_dir)

    def temp_path(self, final_path):
        final_path = Path(final_path)
        if not is_within(self.receive_dir, final_path):
            raise ValueError("Final path escapes the receive directory.")
        return final_path.with_name(final_path.name + ".part")

    def abort(self, temp_path):
        temp_path = Path(temp_path)
        try:
            if temp_path.exists() and is_within(self.receive_dir, temp_path):
                temp_path.unlink()
        except OSError:
            pass
