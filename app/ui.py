"""Tkinter user interface for the gesture-controlled file transfer app."""
import base64
import logging
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from app.state import STATE_TEXT, State, StateMachine
from config import settings
from gesture.debounce import (
    FistOpenSequenceDetector,
    GestureDebouncer,
    PalmCloseSequenceDetector,
)
from gesture.gestures import GESTURE_LABELS
from networking import connection as net
from networking.transfer import (TransferCancelled, TransferError,
                                 receive_file, send_file)
from storage.validation import FileValidationError, validate_source_file

log = logging.getLogger("app.ui")


class GestureTransferApp(tk.Tk):
    def __init__(self, role, connect_host=None, port=None, pair_code=None,
                 enable_camera=True, mouse_enabled=None):
        super().__init__()
        self.role = role
        self.port = port or settings.NETWORK_PORT
        self.pair_code = pair_code if pair_code is not None else settings.PAIR_CODE
        self.enable_camera = enable_camera

        self.title(f"Gesture Transfer - {role.title()}")
        self.geometry("760x680")
        self.minsize(700, 560)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.states = StateMachine()
        self.states.add_listener(lambda s: self.ui_queue.put(("state", s)))
        self.debouncer = GestureDebouncer(settings.GESTURE_STABLE_FRAMES,
                                          settings.GESTURE_COOLDOWN_FRAMES)
        if self.role == "sender":
            self.sequence_detector = PalmCloseSequenceDetector()
        else:
            self.sequence_detector = FistOpenSequenceDetector()
        from gesture.controller import GestureController
        confirm_fn = self._start_transfer if self.role == "sender" else self._approve_pending_transfer
        self.controller = GestureController(self.debouncer, self.states, self.role,
                                            confirm_fn, self._cancel_transfer,
                                            lambda m: self.ui_queue.put(("log", m)),
                                            on_select_file=lambda: self.ui_queue.put(("select_file", None)),
                                            on_ready_gesture=lambda: self.ui_queue.put(("thumbs_up_ready", None)),
                                            on_reject=lambda m: self.ui_queue.put(("stage", m)),
                                            sequence_detector=self.sequence_detector)
        self.peer = None            # (socket, device_name)
        self.selected_file = None
        self.cancel_event = threading.Event()
        self.ui_queue = queue.Queue()
        self.mouse_enabled = (settings.MOUSE_ENABLED if mouse_enabled is None
                              else mouse_enabled)
        self._closing = threading.Event()
        self.listener = None
        self.beacon_stop = None
        self._cam_img = None
        self._camera_thread = None
        self._camera_failed = False
        self._camera_heartbeat_id = None

        # Priority 2: Recipient selection & thumbs-up readiness
        self.readiness = net.ReceiverReadiness() if role == "receiver" else None
        self.selected_recipient = None
        self._discovered_list = []
        self._transfer_lock = threading.Lock()
        self._transfer_in_progress = False
        self._pending_transfer = None
        self._receiver_approval_event = threading.Event()
        self._current_transfer_id = None
        self._last_logged_stage = None
        self._last_raw_gesture = None
        self.current_stage = "Idle"
        self._main_thread = threading.current_thread()

        self._build_widgets()
        self.after(100, self._drain_queue)

        if role == "receiver":
            self._start_listener()
            self._start_beacon()

        if enable_camera:
            self._camera_requested_at = time.time()
            self._camera_thread = threading.Thread(target=self._camera_loop, name="camera", daemon=True)
            self._camera_thread.start()
            self._camera_heartbeat_id = self.after(1000, self._camera_heartbeat)
        else:
            self._log("Camera disabled (--no-camera). Gestures unavailable.")

        if role == "sender" and connect_host:
            self.after(400, lambda: self._connect(connect_host))

    # ------------------------------------------------------------ UI build
    def _build_widgets(self):
        pad = {"padx": 10, "pady": 3}
        title = ttk.Label(self, text=f"Hand-Gesture File Transfer - {self.role.upper()}",
                          font=("Helvetica", 14, "bold"))
        title.pack(padx=10, pady=(6, 2))

        conn = ttk.LabelFrame(self, text="Connection")
        conn.pack(fill="x", **pad)
        self.conn_status = ttk.Label(conn, text="Status: Not connected")
        self.conn_status.pack(side="left", padx=8, pady=3)
        self.device_label = ttk.Label(conn, text="Connected: -")
        self.device_label.pack(side="left", padx=8, pady=3)

        if self.role == "receiver":
            self.readiness_label = ttk.Label(conn, text="Readiness: NOT READY (show 👍 to accept)")
            self.readiness_label.pack(side="left", padx=8, pady=3)
            ttk.Button(conn, text="Mark Ready 👍", command=self._mark_ready_clicked).pack(side="right", padx=4, pady=2)
        elif self.role == "sender":
            ttk.Button(conn, text="Connect", command=self._connect_clicked).pack(side="right", padx=4, pady=2)
            ttk.Button(conn, text="Scan LAN", command=self._scan_clicked).pack(side="right", padx=4, pady=2)
            self.recipient_combo = ttk.Combobox(conn, state="readonly", width=26)
            self.recipient_combo.pack(side="right", padx=4, pady=2)
            self.recipient_combo.bind("<<ComboboxSelected>>", self._on_recipient_selected)
            self.target_label = ttk.Label(conn, text="Recipient: None")
            self.target_label.pack(side="right", padx=4, pady=3)

        if self.role == "sender":
            f = ttk.LabelFrame(self, text="File")
            f.pack(fill="x", **pad)
            ttk.Button(f, text="Select File...", command=self._select_file).pack(side="left", padx=8, pady=2)
            self.file_label = ttk.Label(f, text="Selected file: -")
            self.file_label.pack(side="left", padx=8, pady=2)
            self.size_label = ttk.Label(f, text="Size: -")
            self.size_label.pack(side="left", padx=8, pady=2)

        cam = ttk.LabelFrame(
            self,
            text="Camera & Gestures - INDEX=move | PINCH=click | HOLD PINCH=drag | "
                 "2-FINGER=right-click | 3-FINGER=scroll | OPEN PALM=confirm | FIST=cancel | "
                 "THUMBS-UP=ready (receiver) / select (sender)"
        )
        cam.pack(fill="x", **pad)
        self.cam_label = ttk.Label(cam, text="Starting camera...")
        self.cam_label.pack(anchor="center", padx=4, pady=2)
        self.gesture_label = ttk.Label(cam, text="Detected gesture: -")
        self.gesture_label.pack(anchor="center", padx=4, pady=1)
        row = ttk.Frame(cam)
        row.pack(fill="x", padx=8, pady=2)
        self.camera_status = ttk.Label(row, text="Camera: starting...")
        self.camera_status.pack(side="left")
        self.mouse_btn = ttk.Button(
            row, text=f"Mouse Control: {'ON' if self.mouse_enabled else 'OFF'}",
            command=self._toggle_mouse)
        self.mouse_btn.pack(side="right")


        tr = ttk.LabelFrame(self, text="Transfer")
        tr.pack(fill="x", **pad)
        self.state_label = ttk.Label(tr, text="Transfer status: Idle")
        self.state_label.pack(anchor="w", padx=8, pady=2)
        self.progress = ttk.Progressbar(tr, length=500, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=8, pady=2)
        self.progress_label = ttk.Label(tr, text="Progress: 0%")
        self.progress_label.pack(anchor="w", padx=8, pady=1)
        self.result_label = ttk.Label(tr, text="")
        self.result_label.pack(anchor="w", padx=8, pady=1)

        btns = ttk.Frame(self)
        btns.pack(fill="x", padx=10, pady=3)
        if self.role == "sender":
            self.send_btn = ttk.Button(btns, text="Send File", command=self._start_transfer)
            self.send_btn.pack(side="left", padx=4)
            self.send_btn.state(["disabled"])
        elif self.role == "receiver":
            self.approve_btn = ttk.Button(btns, text="Approve Transfer 👍", command=self._approve_pending_transfer)
            self.approve_btn.pack(side="left", padx=4)
            self.approve_btn.state(["disabled"])
            self.reject_btn = ttk.Button(btns, text="Reject Transfer ✕", command=self._reject_pending_transfer)
            self.reject_btn.pack(side="left", padx=4)
            self.reject_btn.state(["disabled"])
        ttk.Button(btns, text="Cancel Transfer", command=self._cancel_transfer).pack(side="left", padx=4)
        self.new_btn = ttk.Button(btns, text="New Transfer", command=self._new_transfer)
        self.new_btn.pack(side="left", padx=4)
        self.new_btn.state(["disabled"])
        ttk.Button(btns, text="Quit", command=self._on_close).pack(side="right", padx=4)

        logf = ttk.LabelFrame(self, text="Log")
        logf.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(logf, height=4, state="disabled")
        self.log_text.pack(fill="both", expand=True, padx=4, pady=2)


    # ------------------------------------------------------------- helpers
    def _set_stage(self, stage_text, log_msg=None):
        """Update transfer stage diagnostic in UI and log changes without frame spam."""
        self.current_stage = stage_text
        self.ui_queue.put(("stage", stage_text))
        msg_to_log = log_msg if log_msg is not None else stage_text
        if msg_to_log and msg_to_log != getattr(self, "_last_logged_stage", None):
            self._last_logged_stage = msg_to_log
            self._log(msg_to_log)

    def _update_send_button_state(self):
        """Update buttons state on sender or receiver."""
        if threading.current_thread() is not getattr(self, "_main_thread", None):
            self.ui_queue.put(("update_buttons", None))
            return
        self._apply_send_button_state()

    def _apply_send_button_state(self):
        if self.role == "sender" and hasattr(self, "send_btn"):
            has_file = bool(self.selected_file and Path(self.selected_file).is_file())
            has_peer = bool(self.peer)
            has_ready = bool(self.selected_recipient and self.selected_recipient.get("ready"))
            in_transfer = (
                self.states.current in (State.TRANSFERRING, State.VERIFYING, State.WAITING_FOR_RECEIVER_CONFIRMATION)
                or getattr(self, "_transfer_in_progress", False)
            )
            try:
                if has_file and has_peer and has_ready and not in_transfer:
                    self.send_btn.state(["!disabled"])
                else:
                    self.send_btn.state(["disabled"])
            except Exception:
                pass
        elif self.role == "receiver":
            has_pending = (
                self._pending_transfer is not None
                and not self._pending_transfer.get("approved")
                and not self._pending_transfer.get("rejected")
            )
            if hasattr(self, "approve_btn"):
                try:
                    if has_pending:
                        self.approve_btn.state(["!disabled"])
                        self.reject_btn.state(["!disabled"])
                    else:
                        self.approve_btn.state(["disabled"])
                        self.reject_btn.state(["disabled"])
                except Exception:
                    pass

    def _camera_heartbeat(self):
        """Periodically check camera startup and running status without blocking UI."""
        if self._closing.is_set():
            return

        if self.role == "receiver" and self.readiness:
            self._update_readiness_ui()

        if self.role == "sender":
            self._update_send_button_state()
            # Non-blocking live readiness poll over TCP when waiting for transfer
            if (
                self.peer
                and not getattr(self, "_transfer_in_progress", False)
                and self.states.current in (State.CONNECTED, State.FILE_SELECTED, State.WAITING_FOR_CONFIRMATION)
            ):
                peer_sock = self.peer[0]
                def _poll_worker():
                    try:
                        p_stat = net.query_peer_readiness(peer_sock, timeout=0.8)
                        if p_stat:
                            self.ui_queue.put(("peer_readiness_polled", p_stat))
                    except Exception:
                        pass
                threading.Thread(target=_poll_worker, daemon=True).start()

        thread = getattr(self, "_camera_thread", None)
        detector = getattr(self, "_detector", None)

        if detector is None:
            # Camera startup phase
            if thread is not None and not thread.is_alive():
                if not getattr(self, "_camera_failed", False):
                    self._camera_failed = True
                    self._log("Camera thread terminated before initialization completed.")
                    try:
                        self.camera_status.configure(text="Camera: unavailable - use buttons")
                        self.cam_label.configure(text="Camera unavailable - use buttons instead.")
                    except tk.TclError:
                        pass
            else:
                elapsed = time.time() - getattr(self, "_camera_requested_at", time.time())
                if elapsed > 15.0 and int(elapsed) % 15 == 0:
                    self._log(f"Camera initialization in progress ({int(elapsed)}s elapsed)...")
        else:
            # Camera running phase
            if thread is not None and not thread.is_alive():
                if not getattr(self, "_camera_failed", False):
                    self._camera_failed = True
                    self._log("Camera worker thread stopped.")
                    try:
                        self.camera_status.configure(text="Camera: stopped - use buttons")
                        self.cam_label.configure(text="Camera stopped - use buttons.")
                    except tk.TclError:
                        pass
            elif detector is not None and not getattr(detector, "tracker_operational", True):
                try:
                    self.camera_status.configure(text="Camera: running | Hand tracker: UNAVAILABLE (use buttons)")
                except tk.TclError:
                    pass

        if self.role == "receiver":
            self._update_readiness_ui()

        if not self._closing.is_set():
            try:
                self._camera_heartbeat_id = self.after(1000, self._camera_heartbeat)
            except tk.TclError:
                self._camera_heartbeat_id = None

    def _log(self, msg):
        try:
            log.info(msg)
        except Exception:
            pass
        self.ui_queue.put(("log", msg))

    def _set_state(self, state):
        if not self.states.transition(state):
            self._log(f"Ignored invalid state change to {STATE_TEXT[state]}.")
            return
        self.ui_queue.put(("state_label", STATE_TEXT[state]))
        if state == State.CONNECTED:
            self.cancel_event.clear()
        self._update_send_button_state()

    def _transfer_event(self, event):
        if event == "receiver_approved":
            self.states.transition(State.RECEIVER_APPROVED)
            self.ui_queue.put(("stage", "Receiver approved"))
            self.ui_queue.put(("stage", "Receiver validated — starting transfer"))
        elif event == "transferring":
            self.states.transition(State.TRANSFERRING)
            self.ui_queue.put(("log", "Streaming chunks..."))
        elif event == "verifying":
            self.states.transition(State.VERIFYING)
            self.ui_queue.put(("stage", "Verifying file"))
        elif event == "completed":
            self.states.transition(State.COMPLETED)
            if self.role == "receiver":
                self.ui_queue.put(("stage", "Verified and saved"))
            else:
                self.ui_queue.put(("stage", "Completed"))

    def _approve_pending_transfer(self):
        if not self._pending_transfer or getattr(self._pending_transfer, "get", lambda k: None)("approved"):
            self._log("Gesture ignored on receiver: No pending transfer request to approve.")
            return
        now = time.time()
        req_time = self._pending_transfer.get("timestamp", now)
        timeout = float(self._pending_transfer.get("timeout", settings.PENDING_APPROVAL_TIMEOUT))
        if now - req_time > timeout:
            self._set_stage("Transfer expired")
            self._pending_transfer = None
            self._update_send_button_state()
            return
        self._pending_transfer["approved"] = True
        self._receiver_approval_event.set()
        self._set_stage("Approved — transfer starting")
        self._log(f"Receiver approved transfer ID [{self._pending_transfer.get('transfer_id')}]!")
        self._update_send_button_state()

    def _reject_pending_transfer(self):
        if not self._pending_transfer:
            return
        self._pending_transfer["rejected"] = True
        self._receiver_approval_event.set()
        self._set_stage("Cancelled")
        self._log(f"Receiver rejected transfer ID [{self._pending_transfer.get('transfer_id')}].")
        self._update_send_button_state()

    def _on_pending_transfer_request(self, meta):
        """Called by receive_file thread when a PENDING_TRANSFER_REQUEST is received."""
        self._pending_transfer = meta
        self._pending_transfer["approved"] = False
        self._pending_transfer["rejected"] = False
        self._pending_transfer["timestamp"] = time.time()
        self._receiver_approval_event.clear()
        if hasattr(self, "sequence_detector"):
            self.sequence_detector.reset()

        sender_id = meta.get("sender_name") or meta.get("sender_device_id", "sender")
        fname = meta.get("file_name", "file")
        fsize = meta.get("file_size", 0)
        self.ui_queue.put(("incoming_request", (sender_id, fname, fsize)))
        self.ui_queue.put(("update_buttons", None))

        timeout = float(meta.get("timeout", settings.PENDING_APPROVAL_TIMEOUT))
        deadline = time.time() + timeout
        while time.time() < deadline and not self._closing.is_set():
            if self.cancel_event.is_set():
                self._pending_transfer = None
                self.ui_queue.put(("stage", "Cancelled"))
                return False, "Cancelled by user"
            if self._receiver_approval_event.wait(timeout=0.2):
                if self._pending_transfer and self._pending_transfer.get("approved"):
                    return True, "Approved"
                else:
                    self._pending_transfer = None
                    return False, "Transfer rejected by receiver"
        self._pending_transfer = None
        self.ui_queue.put(("stage", "Transfer expired"))
        self.ui_queue.put(("update_buttons", None))
        return False, "Transfer expired: Approval timed out"

    # --------------------------------------------------------- readiness & recipients
    def _mark_ready_clicked(self):
        if self.role == "receiver" and self.readiness:
            token = self.readiness.mark_ready()
            self._log(f"Receiver is READY for session [{token}] (valid 120s). Show OPEN PALM on sender to transfer.")
            self._update_readiness_ui()

    def _mark_ready_from_gesture(self):
        if self.role == "receiver" and self.readiness:
            token = self.readiness.mark_ready()
            self._log(f"Gesture 'thumbs-up' -> Receiver is READY for session [{token}]!")
            self._update_readiness_ui()

    def _update_readiness_ui(self):
        if self.role == "receiver" and self.readiness and hasattr(self, "readiness_label"):
            valid, token, rem, dev_id = self.readiness.status()
            if valid:
                self.readiness_label.configure(text=f"Readiness: READY 👍 [{token}] ({rem}s)")
            else:
                self.readiness_label.configure(text="Readiness: NOT READY (show 👍 to accept)")

    def _on_recipient_selected(self, event=None):
        if not hasattr(self, "recipient_combo"):
            return
        idx = self.recipient_combo.current()
        if idx >= 0 and self._discovered_list and idx < len(self._discovered_list):
            rec = self._discovered_list[idx]
            self._select_recipient(rec)

    def _select_recipient(self, rec):
        self.selected_recipient = {
            "ip": rec.ip,
            "port": rec.port,
            "name": rec.name,
            "device_id": rec.device_id,
            "ready": rec.ready,
            "session_token": rec.session_token
        }
        tag = "[READY 👍]" if rec.ready else "[Not Ready]"
        if hasattr(self, "target_label"):
            self.target_label.configure(text=f"Recipient: {rec.name} {tag}")
        self._log(f"Selected recipient: {rec.name} ({rec.ip}:{rec.port}) {tag}")
        self._set_stage(f"Receiver selected: {rec.name}")

        if self.selected_file and Path(self.selected_file).is_file():
            self.states.transition(State.WAITING_FOR_CONFIRMATION)
            self._set_stage("Ready to transfer — show OPEN PALM")

        if hasattr(self, "debouncer"):
            self.debouncer.reset()

        self._update_send_button_state()

        if not self.peer or self.peer[1] != rec.name:
            self._connect(rec.ip)

    # --------------------------------------------------------- networking
    def _start_listener(self):
        self.listener = net.Listener(self.port, self.role, self.pair_code,
                                     self._on_peer, lambda m: self.ui_queue.put(("log", m)),
                                     readiness=self.readiness)
        try:
            self.listener.start()
        except OSError as exc:
            self._log(f"Cannot listen on port {self.port}: {exc}")

    def _start_beacon(self):
        self.beacon_stop = threading.Event()
        threading.Thread(target=net.beacon_loop,
                         args=(self.beacon_stop, self.port, self.readiness),
                         daemon=True).start()

    def _on_peer(self, sock, name):
        self.ui_queue.put(("peer", (sock, name)))

    def _connect_clicked(self):
        host = simpledialog.askstring("Connect", "Receiver IP address:", parent=self)
        if host:
            self._connect(host.strip())

    def _scan_clicked(self):
        self._log("Scanning LAN for receivers...")
        def worker():
            found = net.scan_for_receivers()
            self.ui_queue.put(("scan_done", found))
        threading.Thread(target=worker, daemon=True).start()

    def _connect(self, host):
        def worker():
            try:
                sock, name = net.connect_to(host, self.port, self.role, self.pair_code)
                self.ui_queue.put(("peer", (sock, name)))
            except Exception as exc:
                self.ui_queue.put(("log", f"Connection failed: {exc}"))
        threading.Thread(target=worker, daemon=True).start()

    def _handle_peer(self, sock, name):
        self.peer = (sock, name)
        self._log(f"Connected to {name}.")
        self.ui_queue.put(("state_label", "Device connected"))
        self._set_stage(f"Connected — select a receiver (Connected to {name})")

        meta = net.get_peer_meta(sock)
        if self.role == "sender":
            peer_ip = "unknown"
            try:
                peer_ip = sock.getpeername()[0]
            except Exception:
                pass
            is_ready = bool(meta.get("ready", False))
            session_tok = meta.get("session_token", "")
            dev_id = meta.get("device_id", name)
            if not self.selected_recipient or self.selected_recipient.get("name") != name:
                self.selected_recipient = {
                    "ip": peer_ip,
                    "port": self.port,
                    "name": name,
                    "device_id": dev_id,
                    "ready": is_ready,
                    "session_token": session_tok
                }
            elif is_ready:
                self.selected_recipient["ready"] = True
                self.selected_recipient["session_token"] = session_tok
                self.selected_recipient["device_id"] = dev_id

            tag = "[READY 👍]" if self.selected_recipient.get("ready") else "[Not Ready]"
            if hasattr(self, "target_label"):
                self.target_label.configure(text=f"Recipient: {name} {tag}")

        if self.selected_file and Path(self.selected_file).is_file():
            self.states.transition(State.WAITING_FOR_CONFIRMATION)
            self._set_stage("Ready to transfer — show OPEN PALM")
            self._log("File and recipient ready. Show OPEN PALM to confirm transfer (or click Send File).")
        else:
            self.states.transition(State.DEVICE_CONNECTED)

        if hasattr(self, "debouncer"):
            self.debouncer.reset()
        self._update_send_button_state()

        if self.role == "receiver":
            threading.Thread(target=self._receiver_loop, args=(sock, name),
                             daemon=True).start()

    # ------------------------------------------------------------- sender
    def _select_file(self):
        path = filedialog.askopenfilename()
        if not path:
            return
        try:
            p, size = validate_source_file(path, settings.MAX_FILE_SIZE)
        except FileValidationError as exc:
            messagebox.showerror("Invalid file", str(exc))
            self._log(f"File rejected: {exc}")
            return
        self.selected_file = str(p)
        self.ui_queue.put(("file", (p.name, size)))
        self._log(f"Selected file: {p.name} ({size} bytes).")
        self._set_stage(f"File selected: {p.name} ({size} bytes)")

        if self.peer:
            self.states.transition(State.FILE_SELECTED)
            self._set_stage(f"File selected: {p.name} ({size} bytes) — show open palm, then close hand to prepare transfer")
            self._log("File ready. Show open palm, then close your hand to prepare the transfer (or click Send File).")
        else:
            self.states.transition(State.FILE_SELECTED)
            self._set_stage(f"File selected: {p.name} ({size} bytes)")
            self._log("File selected. Connect to receiver or scan LAN to choose recipient.")

        if hasattr(self, "debouncer"):
            self.debouncer.reset()
        if hasattr(self, "sequence_detector"):
            self.sequence_detector.reset()
        self._update_send_button_state()

    def _start_transfer(self):
        with self._transfer_lock:
            if (
                getattr(self, "_transfer_in_progress", False)
                or self.states.current in (
                    State.WAITING_FOR_RECEIVER_CONFIRMATION,
                    State.RECEIVER_APPROVED,
                    State.TRANSFERRING,
                    State.VERIFYING,
                    State.COMPLETED,
                )
            ):
                self._log("Transfer already in progress - ignoring duplicate confirmation.")
                return
            self._transfer_in_progress = True

        self._log("Evaluating transfer eligibility...")
        if self.role != "sender":
            with self._transfer_lock:
                self._transfer_in_progress = False
            self._set_stage("Transfer ignored: only the sender initiates file transfers.")
            return

        if not self.peer:
            with self._transfer_lock:
                self._transfer_in_progress = False
            msg = "Transfer blocked: Not connected to any receiver. Scan LAN or click Connect first."
            self._set_stage(msg)
            return

        if not self.selected_file or not Path(self.selected_file).is_file():
            with self._transfer_lock:
                self._transfer_in_progress = False
            msg = "Transfer blocked: No valid file selected. Click 'Select File...' first."
            self._set_stage(msg)
            return

        sock, peer_name = self.peer
        if not self.selected_recipient:
            self.selected_recipient = {
                "ip": "peer", "port": self.port, "name": peer_name,
                "device_id": peer_name, "ready": False, "session_token": ""
            }

        # Query peer over TCP for real-time readiness status
        self._log(f"Querying receiver readiness directly from '{peer_name}' over TCP...")
        peer_status = net.query_peer_readiness(sock, timeout=2.0)
        if peer_status:
            is_ready = peer_status.get("ready", False)
            token = peer_status.get("session_token", "")
            dev_id = peer_status.get("device_id", peer_name)
            self.selected_recipient["ready"] = is_ready
            self.selected_recipient["session_token"] = token
            self.selected_recipient["device_id"] = dev_id
            tag = f"[READY 👍 token={token[:6]}...]" if is_ready else "[Not Ready]"
            self.ui_queue.put(("update_recipient_tag", (peer_name, tag)))
            self._log(f"Receiver live readiness status: {tag}")

        if not self.selected_recipient.get("ready"):
            with self._transfer_lock:
                self._transfer_in_progress = False
            msg = f"Transfer blocked: Recipient '{peer_name}' is not ready (thumbs-up required on receiver)."
            self._set_stage(msg)
            if hasattr(self, "debouncer"):
                self.debouncer.reset()
            if hasattr(self, "sequence_detector"):
                self.sequence_detector.reset()
            self._update_send_button_state()
            return

        token = self.selected_recipient.get("session_token")
        if not token:
            with self._transfer_lock:
                self._transfer_in_progress = False
            msg = "Transfer blocked: receiver session expired"
            self._set_stage(msg)
            if hasattr(self, "debouncer"):
                self.debouncer.reset()
            if hasattr(self, "sequence_detector"):
                self.sequence_detector.reset()
            self._update_send_button_state()
            return

        self._set_stage("Confirmation accepted — validating receiver")
        self._set_stage("Waiting for receiver approval")

        import secrets
        self._current_transfer_id = secrets.token_hex(6)

        if not self.states.transition(State.SENDER_CONFIRMED):
            self.states.transition(State.WAITING_FOR_CONFIRMATION)
        if not self.states.transition(State.WAITING_FOR_RECEIVER_APPROVAL):
            if not self.states.transition(State.WAITING_FOR_RECEIVER_CONFIRMATION):
                with self._transfer_lock:
                    self._transfer_in_progress = False
                self._set_stage("Transfer blocked: Internal state machine error.")
                return

        self.cancel_event.clear()
        self._update_send_button_state()
        self._log(f"All checks passed! Requesting receiver approval for '{Path(self.selected_file).name}' [transfer={self._current_transfer_id}, token={token}]...")
        threading.Thread(target=self._transfer_worker, daemon=True).start()

    def _transfer_worker(self):
        sock, name = self.peer
        try:
            token = self.selected_recipient.get("session_token") if self.selected_recipient else None
            dev_id = self.selected_recipient.get("device_id") if self.selected_recipient else None
            send_file(sock, self.selected_file,
                      progress_cb=lambda s, t: self.ui_queue.put(("progress", (s, t))),
                      cancel_event=self.cancel_event,
                      event_cb=self._transfer_event,
                      session_token=token,
                      target_device_id=dev_id,
                      transfer_id=self._current_transfer_id,
                      sender_name=net.device_name(),
                      sender_device_id=net.device_id())
            self.states.transition(State.COMPLETED)
            self.ui_queue.put(("state", State.COMPLETED))
            self.ui_queue.put(("stage", "Completed"))
            self.ui_queue.put(("result", "Transfer completed successfully - receiver verified file integrity."))
        except TransferCancelled:
            self.states.transition(State.CANCELLED)
            self.ui_queue.put(("state", State.CANCELLED))
            self.ui_queue.put(("stage", "Cancelled"))
            self.ui_queue.put(("result", "Transfer cancelled."))
        except (TransferError, ConnectionError, OSError) as exc:
            self.states.transition(State.FAILED)
            self.ui_queue.put(("state", State.FAILED))
            err_msg = str(exc)
            if "expired" in err_msg.lower() or "timed out" in err_msg.lower():
                self.ui_queue.put(("stage", f"Transfer expired: {exc}"))
            else:
                self.ui_queue.put(("stage", f"Transfer failed: {exc}"))
            self.ui_queue.put(("result", f"Transfer failed: {exc}"))
        finally:
            with self._transfer_lock:
                self._transfer_in_progress = False
            if hasattr(self, "debouncer"):
                self.debouncer.reset()
            if hasattr(self, "sequence_detector"):
                self.sequence_detector.reset()
            self.ui_queue.put(("update_buttons", None))

    # ----------------------------------------------------------- receiver
    def _receiver_loop(self, sock, name):
        try:
            while True:
                result = receive_file(
                    sock, str(settings.RECEIVE_DIR),
                    progress_cb=lambda s, t: self.ui_queue.put(("progress", (s, t))),
                    cancel_event=self.cancel_event,
                    event_cb=self._transfer_event,
                    readiness=self.readiness,
                    approval_cb=self._on_pending_transfer_request)
                self.ui_queue.put(("state", State.COMPLETED))
                self.ui_queue.put(("stage", "Verified and saved"))
                self.ui_queue.put(("result", f"File received and verified: {result['path']}"))
                self.ui_queue.put(("readiness_update", None))

                # Auto-open verified received file
                from storage.opener import open_file_async
                open_file_async(
                    result["path"],
                    receive_dir=settings.RECEIVE_DIR,
                    on_result=lambda ok, msg: self.ui_queue.put(("log", f"Auto-open: {msg}"))
                )

                self.cancel_event.clear()
                if self.states.transition(State.CONNECTED):
                    self.ui_queue.put(("state_label", "Connected to sender"))
        except TransferCancelled:
            self.ui_queue.put(("state", State.CANCELLED))
            self.ui_queue.put(("stage", "Cancelled"))
            self.ui_queue.put(("result", "Incoming transfer cancelled."))
            self.cancel_event.clear()
            if self.states.transition(State.CONNECTED):
                self.ui_queue.put(("state_label", "Connected to sender"))
                self._receiver_loop(sock, name)  # keep serving
        except (TransferError, ConnectionError, OSError) as exc:
            self.ui_queue.put(("log", f"Connection/transfer ended: {exc}"))
        finally:
            self.ui_queue.put(("disconnected", None))

    # -------------------------------------------------------------- misc
    def _cancel_transfer(self):
        state = self.states.current
        if state in (State.TRANSFERRING, State.VERIFYING, State.WAITING_FOR_RECEIVER_CONFIRMATION):
            self.cancel_event.set()
            self._log("Cancellation requested.")
            self._set_stage("Cancelled")
        elif state in (State.WAITING_FOR_CONFIRMATION, State.FILE_SELECTED):
            self.selected_file = None
            self.states.transition(State.CONNECTED)
            self.ui_queue.put(("file", (None, 0)))
            self._set_stage("File deselected.")
            self._log("File deselected.")
        if self.role == "receiver" and self._pending_transfer:
            self._reject_pending_transfer()

    def _toggle_mouse(self):
        self.mouse_enabled = not self.mouse_enabled
        self.mouse_btn.configure(
            text=f"Mouse Control: {'ON' if self.mouse_enabled else 'OFF'}")
        if self.mouse_enabled:
            self._log("Gesture mouse ON: index=move, pinch=click, hold=drag, "
                      "2-finger=right-click, 3-finger=scroll.")
        else:
            self._log("Gesture mouse OFF.")

    def _new_transfer(self):
        self.selected_file = None
        self.ui_queue.put(("file", (None, 0)))
        self.ui_queue.put(("progress", (0, 1)))
        self.ui_queue.put(("result", ""))
        self.states.transition(State.DEVICE_CONNECTED)
        self.new_btn.state(["disabled"])
        self._log("Ready for the next transfer.")

    def _camera_loop(self):
        """Outer guard: ANY unexpected error in the camera pipeline is reported
        to the UI with a full traceback instead of silently killing the thread."""
        try:
            self._camera_loop_inner()
        except Exception:
            import traceback
            self.ui_queue.put(("log", "Camera thread terminated unexpectedly:\n"
                                     + traceback.format_exc()))
            self.ui_queue.put(("camera_status", "Camera: ERROR - see log"))

    def _camera_loop_inner(self):
        from gesture.detector import HandGestureDetector
        self.ui_queue.put(("camera_status", "Camera: opening..."))
        self.ui_queue.put(("log", "Opening camera..."))
        try:
            detector = HandGestureDetector(
                settings.CAMERA_INDEX, settings.CAMERA_WIDTH,
                settings.CAMERA_HEIGHT, settings.GESTURE_MIN_CONFIDENCE,
                status_cb=lambda m: self.ui_queue.put(("camera_status", m)))
        except Exception as exc:
            # Camera failure must never kill the app - buttons/network keep working.
            self.ui_queue.put(("log", f"Camera failed to start: {exc}"))
            self.ui_queue.put(("camera_status", "Camera: unavailable - use buttons"))
            self.ui_queue.put(("camera_dead", None))
            return
        self._detector = detector          # kept so shutdown can release it
        controller = self.controller
        # ---- HandGestureMouse integration (user's project, modules in gesturemouse) ----
        mouse = gdet = gstate = None
        pinch_start = None
        pinching = False
        dragging = False

        # Load gesture detector independently of mouse toggle so hand landmarks can always be analyzed
        try:
            import importlib
            pkg_dir = str(Path(__file__).resolve().parent.parent / "gesturemouse")
            if pkg_dir not in sys.path:
                sys.path.insert(0, pkg_dir)
            importlib.invalidate_caches()
            gstate_mod = importlib.import_module("gesture_state")
            gstate = getattr(gstate_mod, "GestureState", gstate_mod)
            importlib.import_module("gesture_config")
            gdet = importlib.import_module("gesture_detector").GestureDetector()
        except Exception as exc:
            self.ui_queue.put(("log", f"Gesture detector module unavailable: {exc}"))

        if self.mouse_enabled:
            try:
                mouse = importlib.import_module("mouse_controller").MouseController()
                self.ui_queue.put(("log", "Gesture mouse active: index=move, "
                                           "pinch=click, hold pinch=drag, "
                                           "2-finger=right-click, 3-finger=scroll."))
            except Exception as exc:
                self.ui_queue.put(("log", f"Gesture mouse unavailable: {exc}"))
                self.mouse_enabled = False
                self.ui_queue.put(("mouse_off", None))
        import time as _time

        def _tracker_status_text():
            tracker_ok = getattr(detector, "tracker_operational", True)
            if not tracker_ok:
                return "Camera: running | Hand tracker: UNAVAILABLE (use buttons)"
            if self.mouse_enabled:
                return "Camera: running | Hand tracker: active (mouse ON)"
            return "Camera: running | Hand tracker: active"

        self.ui_queue.put(("camera_status", _tracker_status_text()))
        last_tracker_status = getattr(detector, "tracker_operational", True)
        frame_errors = 0
        while not self._closing.is_set():
            try:
                frame, _raw_gesture = detector.read()
            except Exception as exc:
                frame_errors += 1
                self.ui_queue.put(("log", f"Camera read error ({frame_errors}): {exc}"))
                if frame_errors >= 30:
                    self.ui_queue.put(("log", "Camera keeps failing - stopping camera thread."))
                    break
                continue
            if frame is None:
                continue

            curr_tracker_status = getattr(detector, "tracker_operational", True)
            if curr_tracker_status != last_tracker_status:
                last_tracker_status = curr_tracker_status
                self.ui_queue.put(("camera_status", _tracker_status_text()))
            frame_errors = 0
            # Whole per-frame pipeline guarded: one bad frame can never kill
            # the camera thread (this was the receiver's silent termination).
            try:
                frame = detector._cv2.flip(frame, 1)   # selfie (mirrored) view
                h, w = frame.shape[:2]

                # landmarks in pixel space, mirrored like the displayed frame
                px = None
                if detector.last_landmarks:
                    px = [((1.0 - lm.x) * w, lm.y * h) for lm in detector.last_landmarks]
                else:
                    if mouse is not None:
                        mouse.reset_tracking()
                    if gdet is not None and hasattr(gdet, "reset"):
                        gdet.reset()
                    pinching = False
                    dragging = False

                # ---- transfer gestures (open palm / fist / thumb) - always evaluated,
                #      the controller only acts on them in valid app states ----
                transfer = None
                if detector.last_landmarks:
                    from gesture.gestures import classify_gesture
                    transfer = classify_gesture(detector.last_landmarks)
                if not transfer and px and len(px) == 21 and gdet is not None:
                    fingers = gdet.fingers_up(px)
                    if fingers[1:] == [1, 1, 1, 1] or (sum(fingers[1:]) >= 3 and fingers[0] == 1 and fingers[4] == 1):
                        transfer = "OPEN_PALM"
                    elif fingers == [0, 0, 0, 0, 0]:
                        transfer = "FIST"
                    elif fingers[1:] == [0, 0, 0, 0]:
                        t_tip = px[4]
                        t_ip = px[3]
                        if t_tip[1] < t_ip[1] - 15:
                            transfer = "THUMB"
                        else:
                            transfer = "FIST"

                # Stage feedback for two-stage confirmation / approval sequences:
                if self.sequence_detector:
                    if self.role == "sender" and getattr(self.sequence_detector, "is_palm_detected", False):
                        if self.states.current in (State.FILE_SELECTED, State.WAITING_FOR_CONFIRMATION, getattr(State, "SENDER_CONFIRMED", None)):
                            self.ui_queue.put(("stage", "Open palm detected — now close your hand to prepare the transfer"))
                    elif self.role == "receiver" and getattr(self.sequence_detector, "is_fist_detected", False):
                        if self._pending_transfer:
                            self.ui_queue.put(("stage", "Closed fist detected — now open hand into palm to approve transfer"))
                elif transfer == "OPEN_PALM" and self.role == "sender" and self.states.current in (State.FILE_SELECTED, State.WAITING_FOR_CONFIRMATION):
                    cnt = getattr(self.debouncer, "stable_count", 0)
                    if cnt < self.debouncer.stable_frames:
                        self.ui_queue.put(("stabilizing", cnt + 1))

                controller.handle(transfer, self.states.current)

                # Log gesture transitions without frame spam
                if transfer != getattr(self, "_last_raw_gesture", None):
                    self._last_raw_gesture = transfer
                    if transfer is not None:
                        self.ui_queue.put(("log", f"Detected gesture: {transfer}"))

                # ---- virtual mouse: driven by dedicated MouseStateMachine ----
                label = "-"
                if self.mouse_enabled and mouse is not None and gstate is not None:
                    is_open_palm = (transfer == "OPEN_PALM" or getattr(self.sequence_detector, "is_palm_detected", False))
                    if is_open_palm:
                        # Open-palm grab gesture takes precedence: stabilize cursor and suppress
                        # mouse clicks, releases, and movement to prevent accidental file deselection.
                        if hasattr(mouse, "stabilize_cursor"):
                            mouse.stabilize_cursor()
                        label = "OPEN_PALM"
                    else:
                        action = (gdet.detect(px) if (gdet and px) else {"state": gstate.IDLE})
                        # transfer gestures take precedence over virtual mouse actions
                        if transfer in ("FIST", "THUMB"):
                            action = {"state": gstate.IDLE}
                        label = mouse.state_machine.update(action, mouse, w, h)


                # Proportionally scale frame preview for compact UI layout
                preview_w = getattr(settings, "PREVIEW_WIDTH", 360)
                preview_h = getattr(settings, "PREVIEW_HEIGHT", 270)
                preview_frame = detector._cv2.resize(
                    frame, (preview_w, preview_h),
                    interpolation=detector._cv2.INTER_AREA
                )
                ok, png = detector._cv2.imencode(".png", preview_frame)
                if ok:
                    from gesture.gestures import GESTURE_LABELS
                    trans_text = GESTURE_LABELS.get(transfer, "None")
                    shown = f"Gesture: {trans_text}"
                    if self.mouse_enabled:
                        shown += f" | Mouse: {label}"
                    self.ui_queue.put(("camera", (base64.b64encode(png).decode(), shown)))

            except Exception as exc:
                frame_errors += 1
                self.ui_queue.put(("log", f"Frame processing error ({frame_errors}): {exc}"))
                if frame_errors >= 30:
                    self.ui_queue.put(("log", "Camera keeps failing - stopping camera thread."))
                    break
                continue
        self.ui_queue.put(("log", "Camera thread exited."))
        if mouse is not None and getattr(mouse, "dragging", False):
            try:
                mouse.stop_drag()
            except Exception:
                pass
        try:
            detector.release()
        except Exception:
            pass
        self.ui_queue.put(("camera_status", "Camera: stopped"))

    # -------------------------------------------------------- queue drain
    def _drain_queue(self):
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                self._apply(kind, payload)
        except queue.Empty:
            pass
        if not self._closing.is_set():
            self.after(80, self._drain_queue)

    def _apply(self, kind, payload):
        if kind == "log":
            self.log_text.configure(state="normal")
            self.log_text.insert("end", payload + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        elif kind == "state_label":
            self.conn_status.configure(text=f"Status: {payload}")
        elif kind == "state":
            self.state_label.configure(text=f"Transfer status: {STATE_TEXT[payload]}")
            if payload in (State.COMPLETED, State.FAILED, State.CANCELLED):
                self.new_btn.state(["!disabled"])
            self._update_send_button_state()
        elif kind == "stage":
            self.current_stage = payload
            self.state_label.configure(text=f"Transfer status: {payload}")
            self._update_send_button_state()
        elif kind == "stabilizing":
            cnt = payload
            if self.states.current == State.WAITING_FOR_CONFIRMATION:
                self.state_label.configure(
                    text=f"Transfer status: Open palm detected — stabilizing gesture ({cnt}/{self.debouncer.stable_frames})"
                )
        elif kind == "update_buttons":
            self._apply_send_button_state()
        elif kind == "update_recipient_tag":
            peer_name, tag = payload
            if hasattr(self, "target_label"):
                self.target_label.configure(text=f"Recipient: {peer_name} {tag}")
        elif kind == "peer_readiness_polled":
            p_stat = payload
            if self.role == "sender" and self.selected_recipient and p_stat:
                is_ready = bool(p_stat.get("ready", False))
                token = p_stat.get("session_token", "")
                dev_id = p_stat.get("device_id", self.selected_recipient.get("device_id", ""))
                was_ready = self.selected_recipient.get("ready", False)
                self.selected_recipient["ready"] = is_ready
                self.selected_recipient["session_token"] = token
                self.selected_recipient["device_id"] = dev_id
                tag = f"[READY 👍 token={token[:6]}...]" if is_ready else "[Not Ready]"
                if hasattr(self, "target_label"):
                    self.target_label.configure(text=f"Recipient: {self.selected_recipient.get('name', 'Peer')} {tag}")
                if is_ready and not was_ready:
                    self._log(f"Receiver is now READY for session [{token}]!")
                    if self.selected_file and Path(self.selected_file).is_file():
                        self.states.transition(State.WAITING_FOR_CONFIRMATION)
                        self._set_stage("Ready to transfer — show OPEN PALM")
                self._update_send_button_state()
        elif kind == "incoming_request":
            sender_id, fname, fsize = payload
            self.state_label.configure(
                text=f"Transfer status: Incoming transfer approval required: {fname} ({fsize} bytes) from {sender_id}\nShow closed fist, then open hand into palm to approve"
            )
            self._set_stage(f"Incoming transfer approval required: {fname} ({fsize} bytes) from {sender_id}")
            self._update_send_button_state()
        elif kind == "progress":
            sent, total = payload
            pct = int(100 * sent / total) if total else 0
            self.progress["value"] = pct
            self.progress_label.configure(text=f"Progress: {pct}%  ({sent}/{total} bytes)")
            if self.states.current == State.TRANSFERRING:
                if self.role == "receiver":
                    self.state_label.configure(text=f"Transfer status: Receiving: {pct}%")
                else:
                    self.state_label.configure(text=f"Transfer status: Transferring: {pct}%")
        elif kind == "result":
            self.result_label.configure(text=payload)
        elif kind == "file":
            name, size = payload
            if name is None:
                self.file_label.configure(text="Selected file: -")
                self.size_label.configure(text="Size: -")
            else:
                self.file_label.configure(text=f"Selected file: {name}")
                self.size_label.configure(text=f"Size: {size} bytes")
        elif kind == "camera":
            b64, shown = payload
            self._cam_img = tk.PhotoImage(data=b64)
            self.cam_label.configure(image=self._cam_img, text="")
            self.gesture_label.configure(text=f"Gestures -> {shown}")
        elif kind == "camera_status":
            self.camera_status.configure(text=payload)
        elif kind == "mouse_off":
            self.mouse_btn.configure(text="Mouse Control: OFF")
        elif kind == "camera_dead":
            self.cam_label.configure(text="Camera unavailable - use buttons instead.")
        elif kind == "select_file":
            if self.role == "sender" and self.states.current == State.DEVICE_CONNECTED:
                self._select_file()
        elif kind == "peer":
            self._handle_peer(*payload)
        elif kind == "thumbs_up_ready":
            self._mark_ready_from_gesture()
        elif kind == "readiness_update":
            self._update_readiness_ui()
        elif kind == "scan_done":
            found = payload
            self._discovered_list = found
            if not found:
                self._log("No receivers found on the LAN.")
                if hasattr(self, "recipient_combo"):
                    self.recipient_combo["values"] = ["No receivers found"]
                    self.recipient_combo.current(0)
            else:
                labels = []
                for rec in found:
                    tag = "👍 READY" if getattr(rec, "ready", False) else "Not Ready"
                    labels.append(f"{rec.name} ({rec.ip}:{rec.port}) [{tag}]")
                    self._log(f"Found receiver: {rec.name} at {rec.ip}:{rec.port} [{tag}]")
                if hasattr(self, "recipient_combo"):
                    self.recipient_combo["values"] = labels
                    # Prioritize selecting the first ready receiver, or the first found
                    best_idx = 0
                    for i, rec in enumerate(found):
                        if getattr(rec, "ready", False):
                            best_idx = i
                            break
                    self.recipient_combo.current(best_idx)
                    self._select_recipient(found[best_idx])
        elif kind == "disconnected":
            self.peer = None
            self.states.transition(State.IDLE)
            self.ui_queue.put(("state_label", "Not connected"))
            self.state_label.configure(text="Transfer status: Idle")
            self.progress["value"] = 0
            self._log("Peer disconnected.")

    def _on_close(self):
        self._closing.set()
        if getattr(self, "_camera_heartbeat_id", None):
            try:
                self.after_cancel(self._camera_heartbeat_id)
            except Exception:
                pass
            self._camera_heartbeat_id = None
        self.cancel_event.set()

        # Allow camera worker thread a short window to terminate its loop cleanly
        cam_thread = getattr(self, "_camera_thread", None)
        if cam_thread is not None and cam_thread.is_alive():
            cam_thread.join(timeout=0.5)

        detector = getattr(self, "_detector", None)
        if detector is not None:
            try:
                detector.release()
            except Exception:
                pass
        if self.listener:
            self.listener.stop()
        if self.beacon_stop:
            self.beacon_stop.set()
        if self.peer:
            try:
                self.peer[0].close()
            except OSError:
                pass
        self.destroy()
