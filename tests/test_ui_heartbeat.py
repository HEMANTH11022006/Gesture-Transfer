"""Unit tests for GestureTransferApp camera heartbeat and startup.

Uses mocks/headless Tkinter window - no physical webcam required.
"""
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from app.ui import GestureTransferApp


@pytest.fixture(scope="module")
def app():
    """Create a headless GestureTransferApp with camera disabled."""
    app_instance = GestureTransferApp(role="sender", enable_camera=False)
    # Hide window so it doesn't pop up during testing
    try:
        app_instance.withdraw()
    except Exception:
        pass
    yield app_instance
    try:
        app_instance.destroy()
    except Exception:
        pass


def test_heartbeat_stops_when_closing(app):
    """Heartbeat callback stops immediately when app is closing."""
    app._closing.set()
    try:
        app._camera_heartbeat()
        # No subsequent callback should be scheduled
        assert getattr(app, "_camera_heartbeat_id", None) is None
    finally:
        app._closing.clear()


def test_heartbeat_detects_dead_camera_thread_during_startup(app):
    """If camera thread dies before detector is ready, status updates safely."""
    dead_thread = threading.Thread(target=lambda: None)
    dead_thread.start()
    dead_thread.join()

    app._camera_thread = dead_thread
    app._detector = None
    app._camera_failed = False

    app._camera_heartbeat()

    assert app._camera_failed is True
    assert "unavailable" in app.camera_status.cget("text")
    assert "unavailable" in app.cam_label.cget("text")


def test_heartbeat_detects_stopped_thread_after_startup(app):
    """If camera thread dies after detector was running, status updates safely."""
    dead_thread = threading.Thread(target=lambda: None)
    dead_thread.start()
    dead_thread.join()

    app._camera_thread = dead_thread
    app._detector = MagicMock()
    app._camera_failed = False

    app._camera_heartbeat()

    assert app._camera_failed is True
    assert "stopped" in app.camera_status.cget("text")


def test_button_controls_remain_usable_when_camera_unavailable(app):
    """Buttons and menus remain operational when camera is disabled or fails."""
    # Ensure Select File, Connect, Cancel buttons are not destroyed
    assert app.new_btn is not None
    assert app.mouse_btn is not None
    assert app.camera_status is not None

    # Toggle mouse button works independently of camera
    init_mouse = app.mouse_enabled
    app._toggle_mouse()
    assert app.mouse_enabled != init_mouse


def test_on_close_cancels_heartbeat_timer(app):
    """Closing the app cancels any pending camera heartbeat."""
    app._camera_heartbeat_id = app.after(10000, lambda: None)
    app._on_close()
    assert app._closing.is_set()
    assert app._camera_heartbeat_id is None
