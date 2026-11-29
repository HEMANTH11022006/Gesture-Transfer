"""Application entry point."""
import argparse
import logging
from pathlib import Path
import sys

from config import settings


def _normalize_role(val: str) -> str:
    cleaned = (val or "").strip().lower()
    if cleaned in ("receiver", "reciver", "reciever", "recv", "receive", "r"):
        return "receiver"
    if cleaned in ("sender", "send", "s"):
        return "sender"
    return cleaned


def main():
    parser = argparse.ArgumentParser(
        description="Vision-Based Hand Gesture Recognition for Touchless Computer Interaction and File Transfer")
    parser.add_argument("--role", type=_normalize_role, choices=["sender", "receiver"], required=True,
                        help="Run this system as sender or receiver.")
    parser.add_argument("--host", help="Receiver IP address (sender only).")
    parser.add_argument("--port", type=int, default=settings.NETWORK_PORT)
    parser.add_argument("--pair-code", default=settings.PAIR_CODE,
                        help="Optional shared pairing code (must match on both systems).")
    parser.add_argument("--no-camera", action="store_true",
                        help="Disable the camera (buttons only).")
    parser.add_argument("--mouse", dest="mouse", action="store_true", default=None,
                        help="Force the gesture mouse ON at startup (default: on).")
    parser.add_argument("--no-mouse", dest="mouse", action="store_false",
                        help="Disable the gesture mouse at startup.")
    args = parser.parse_args()

    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(settings.LOG_FILE, encoding="utf-8", errors="replace"),
            logging.StreamHandler(sys.stdout),
        ],
    )

    from app.ui import GestureTransferApp
    app = GestureTransferApp(role=args.role, connect_host=args.host,
                             port=args.port, pair_code=args.pair_code,
                             enable_camera=not args.no_camera,
                             mouse_enabled=args.mouse)
    app.mainloop()


if __name__ == "__main__":
    main()
