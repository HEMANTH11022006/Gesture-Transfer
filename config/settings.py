"""Central configuration. Every tunable value lives here (env overrides in caps)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# --- networking ---
NETWORK_PORT = _env_int("GT_PORT", 5007)                 # TCP port for transfers
BEACON_PORT = _env_int("GT_BEACON_PORT", 5008)           # UDP port for LAN discovery
CONNECTION_TIMEOUT = _env_int("GT_CONN_TIMEOUT", 10)     # seconds
LISTEN_HOST = os.environ.get("GT_HOST", "0.0.0.0")
PAIR_CODE = os.environ.get("GT_PAIR_CODE", "")           # optional shared pairing code

# --- file transfer ---
CHUNK_SIZE = _env_int("GT_CHUNK_SIZE", 256 * 1024)       # 256 KB chunks
MAX_FILE_SIZE = _env_int("GT_MAX_FILE_SIZE", 512 * 1024 * 1024)  # 512 MB
TEMP_SUFFIX = ".part"

# --- storage ---
RECEIVE_DIR = Path(os.environ.get(
    "GT_RECEIVE_DIR",
    str(Path.home() / "GestureTransfer" / "Received Files"),
))
AUTO_OPEN_RECEIVED = bool(_env_int("GT_AUTO_OPEN", 1))  # 1 = auto-open verified received files


# --- camera / gesture ---
CAMERA_INDEX = _env_int("GT_CAMERA", 0)
CAMERA_WIDTH = _env_int("GT_CAM_WIDTH", 640)
CAMERA_HEIGHT = _env_int("GT_CAM_HEIGHT", 480)
PREVIEW_WIDTH = _env_int("GT_PREVIEW_WIDTH", 360)
PREVIEW_HEIGHT = _env_int("GT_PREVIEW_HEIGHT", 270)
GESTURE_MIN_CONFIDENCE = _env_float("GT_GESTURE_CONF", 0.6)
GESTURE_STABLE_FRAMES = _env_int("GT_GESTURE_STABLE", 6)
GESTURE_COOLDOWN_FRAMES = _env_int("GT_GESTURE_COOLDOWN", 20)
CONFIRMATION_PALM_FRAMES = _env_int("GT_PALM_FRAMES", 5)
CONFIRMATION_CLOSE_FRAMES = _env_int("GT_CLOSE_FRAMES", 3)
CONFIRMATION_SEQUENCE_TIMEOUT = _env_float("GT_SEQUENCE_TIMEOUT", 4.0)  # seconds
PENDING_APPROVAL_TIMEOUT = _env_float("GT_APPROVAL_TIMEOUT", 60.0)      # seconds


# --- virtual mouse ---
MOUSE_ENABLED = bool(_env_int("GT_MOUSE", 1))  # 1 = gesture mouse on at startup (default)

# --- logging ---
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "gesture_transfer.log"
