"""TCP connection management, role handshake, and lightweight LAN discovery."""
import socket
import threading
import time

from config import settings
from networking.protocol import send_message, recv_message


def device_name():
    import platform
    return platform.node() or "device"


def device_id():
    """Stable hardware/node identifier for recipient verification."""
    import hashlib
    import platform
    import uuid
    node = platform.node() or "device"
    mac = uuid.getnode()
    return hashlib.sha256(f"{node}:{mac}".encode()).hexdigest()[:12]


class ReceiverReadiness:
    """Tracks explicit thumbs-up readiness and session tokens on the receiver."""

    def __init__(self, timeout_sec=120.0, ttl=None):
        if ttl is not None:
            timeout_sec = ttl
        self.timeout_sec = timeout_sec
        self._lock = threading.Lock()
        self._ready = False
        self._ready_until = 0.0
        self._session_token = None
        self._device_id = device_id()

    @property
    def device_id(self):
        return self._device_id

    def mark_ready(self):
        with self._lock:
            # If already ready and valid, maintain active session token and extend window
            if self._ready and self._session_token and time.time() < self._ready_until:
                self._ready_until = time.time() + self.timeout_sec
                return self._session_token
            import secrets
            self._ready = True
            self._ready_until = time.time() + self.timeout_sec
            self._session_token = secrets.token_hex(6)
            return self._session_token

    def is_ready(self, session_token=None):
        with self._lock:
            if not self._ready:
                return False
            if time.time() > self._ready_until:
                self._ready = False
                self._session_token = None
                return False
            if session_token is not None and self._session_token != session_token:
                return False
            return True

    def consume(self):
        """Consume readiness for the current completed or active session."""
        with self._lock:
            token = self._session_token
            self._ready = False
            self._ready_until = 0.0
            self._session_token = None
            return token

    def clear(self):
        with self._lock:
            self._ready = False
            self._ready_until = 0.0
            self._session_token = None

    def status(self):
        with self._lock:
            valid = self._ready and (time.time() <= self._ready_until)
            remaining = max(0, int(self._ready_until - time.time())) if valid else 0
            return valid, self._session_token, remaining, self._device_id


class ReceiverRecord:
    """Discovered receiver entry. Unpacks as (ip, name, port) for backwards compatibility."""

    def __init__(self, ip, name, port, dev_id="", ready=False, session_token=""):
        self.ip = ip
        self.name = name
        self.port = port
        self.device_id = dev_id or name
        self.ready = bool(ready)
        self.session_token = session_token or ""

    def __iter__(self):
        return iter((self.ip, self.name, self.port))

    def __getitem__(self, index):
        return (self.ip, self.name, self.port)[index]

    def __len__(self):
        return 3

    def __repr__(self):
        r_str = f" [READY 👍 token={self.session_token}]" if self.ready else ""
        return f"<Receiver {self.name}@{self.ip}:{self.port}{r_str}>"


def handshake(sock, my_role, pair_code, device, timeout, readiness=None):
    """Exchange HELLO frames; enforce pair code and opposite roles."""
    sock.settimeout(timeout)
    hello_data = {
        "role": my_role, "pair_code": pair_code, "device_name": device,
        "device_id": device_id(),
    }
    if readiness is not None:
        r_ok, r_token, r_rem, r_dev = readiness.status()
        hello_data["ready"] = r_ok
        hello_data["session_token"] = r_token or ""
        hello_data["device_id"] = r_dev
    send_message(sock, "HELLO", hello_data)
    mtype, payload, _ = recv_message(sock)
    if mtype != "HELLO":
        raise ConnectionError("Handshake failed: unexpected greeting.")
    if payload.get("pair_code", "") != pair_code:
        send_message(sock, "ERROR", {"reason": "pair code mismatch"})
        raise ConnectionError("Pairing rejected: pair code mismatch.")
    if payload.get("role") == my_role:
        raise ConnectionError("Both systems are running in the same role.")
    sock.settimeout(None)
    try:
        _PEER_META[sock.fileno()] = payload
    except Exception:
        pass
    return payload.get("device_name", "unknown-device")


_PEER_META = {}


def get_peer_meta(sock):
    """Retrieve handshake metadata associated with a connected peer socket."""
    try:
        return _PEER_META.get(sock.fileno(), {})
    except Exception:
        return {}


class Listener:
    """Accepts peer connections (one at a time) and runs the handshake."""

    def __init__(self, port, my_role, pair_code, on_peer, log, readiness=None):
        self._port = port
        self._my_role = my_role
        self._pair_code = pair_code
        self._on_peer = on_peer
        self._log = log
        self._readiness = readiness
        self._server = None
        self._running = threading.Event()

    def start(self):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((settings.LISTEN_HOST, self._port))
        self._server.listen(2)
        self._running.set()
        threading.Thread(target=self._accept_loop, name="listener", daemon=True).start()
        self._log(f"Listening for connections on port {self._port}...")

    def _accept_loop(self):
        while self._running.is_set():
            try:
                client, addr = self._server.accept()
            except OSError:
                break
            self._log(f"Incoming connection from {addr[0]}")
            try:
                name = handshake(client, self._my_role, self._pair_code,
                                 device_name(), settings.CONNECTION_TIMEOUT,
                                 readiness=self._readiness)
            except Exception as exc:
                self._log(f"Handshake rejected: {exc}")
                try:
                    client.close()
                except OSError:
                    pass
                continue
            self._on_peer(client, name)

    def stop(self):
        self._running.clear()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass


def connect_to(host, port, my_role, pair_code, timeout=None):
    """Connect and handshake. Returns (socket, peer_device_name)."""
    timeout = timeout or settings.CONNECTION_TIMEOUT
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        name = handshake(sock, my_role, pair_code, device_name(), timeout)
    except Exception:
        sock.close()
        raise
    return sock, name


def query_peer_readiness(sock, timeout=2.0):
    """Query connected peer over TCP for real-time readiness status."""
    try:
        old_timeout = sock.gettimeout()
        sock.settimeout(timeout)
        send_message(sock, "READINESS_QUERY", {})
        mtype, payload, _ = recv_message(sock)
        sock.settimeout(old_timeout)
        if mtype == "READINESS_STATUS":
            return payload
    except Exception:
        pass
    return None


# ------------------------------------------------------------- LAN discovery
def beacon_loop(stop_event, tcp_port, readiness=None, interval=2.0):
    """Receiver side: broadcast presence and readiness so senders can discover it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    dev_name = device_name()
    my_dev_id = device_id()

    while not stop_event.wait(interval):
        try:
            is_ready, token, _, _ = readiness.status() if readiness else (False, "", 0, my_dev_id)
            ready_flag = "1" if is_ready else "0"
            token_str = token or "-"
            # Broadcast GTBEACONv2 with readiness and session token
            payload_v2 = f"GTBEACONv2:{dev_name}:{tcp_port}:{my_dev_id}:{ready_flag}:{token_str}".encode()
            sock.sendto(payload_v2, ("255.255.255.255", settings.BEACON_PORT))
            # Also send legacy v1 packet for backward compatibility
            payload_v1 = f"GTBEACONv1:{dev_name}:{tcp_port}".encode()
            sock.sendto(payload_v1, ("255.255.255.255", settings.BEACON_PORT))
        except OSError:
            pass
    sock.close()


def scan_for_receivers(duration=3.0):
    """Sender side: listen for beacons. Returns list of ReceiverRecord instances."""
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    sock.bind(("", settings.BEACON_PORT))
    sock.settimeout(0.5)
    end = time.time() + duration
    while time.time() < end:
        try:
            data, addr = sock.recvfrom(1024)
        except socket.timeout:
            continue
        except OSError:
            break
        text = data.decode(errors="ignore").strip()
        parts = text.split(":")
        if len(parts) >= 6 and parts[0] == "GTBEACONv2":
            _, name, port, dev_id, ready_flag, token = parts[:6]
            found[addr[0]] = ReceiverRecord(
                ip=addr[0],
                name=name,
                port=int(port),
                dev_id=dev_id,
                ready=(ready_flag == "1"),
                session_token="" if token == "-" else token
            )
        elif len(parts) >= 3 and parts[0] == "GTBEACONv1":
            if addr[0] not in found:
                _, name, port = parts[:3]
                found[addr[0]] = ReceiverRecord(
                    ip=addr[0],
                    name=name,
                    port=int(port),
                    dev_id=name,
                    ready=False,
                    session_token=""
                )
    sock.close()
    return list(found.values())

