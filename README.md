# Real-Time Hand Gesture Control & Cross-System File Transfer

Transfer files between two systems on the same network, where the whole
transfer workflow is driven by **hand gestures** captured through a webcam.

- **Open palm** = confirm / start the transfer
- **Fist** = cancel / stop / deselect

| | |
|---|---|
| Gesture engine | MediaPipe Hands (model_complexity=0, real-time on consumer hardware) |
| Transport | TCP, length-prefixed JSON headers + raw chunk payloads |
| Integrity | SHA-256 (streaming, verified by the receiver) |
| UI | Tkinter (ships with Python) + OpenCV camera feed |
| Python | 3.9 - 3.12 (MediaPipe requirement) |

---

## 1. Project structure

```
gesture_transfer/
├── run.py                    # entry point
├── config/settings.py        # every tunable value (env-overridable)
├── gesture/
│   ├── detector.py           # camera + MediaPipe hand tracking
│   ├── gestures.py           # rule-based classifier (OPEN_PALM / FIST)
│   ├── debounce.py           # stable-frames + cooldown + release-to-rearm
│   └── controller.py         # gesture -> command, filtered by app state
├── networking/
│   ├── protocol.py           # framed messages: [len][JSON header][raw bytes]
│   ├── connection.py         # listener, handshake, pairing, LAN beacon/scan
│   └── transfer.py           # chunked send/receive + SHA-256 verification
├── storage/
│   ├── validation.py         # sanitisation, size checks, no-clobber naming
│   └── receive_manager.py    # .part temp-file lifecycle
├── app/
│   ├── state.py              # central thread-safe state machine
│   ├── ui.py                 # Tkinter window
│   └── main.py               # CLI / logging bootstrap
├── tests/                    # pytest suite (no camera/network hardware needed)
├── requirements.txt
└── README.md
```

## 2. How it works

1. Both systems run the same app; each picks a **role** (`sender` or `receiver`).
2. On connection they exchange a `HELLO` handshake (role + optional pair code);
   both-same-role and pair-code mismatch are rejected.
3. The **sender** selects a file with a normal file dialog (validated for
   existence and size). Nothing is transferred yet.
4. The sender shows an **open palm** -> the app moves
   `WAITING_FOR_CONFIRMATION -> TRANSFERRING` and streams the file in
   256 KB chunks (each acked, stop-and-wait, 2 s socket timeout so a local
   cancel request is always noticed).
5. The **receiver** writes chunks to `filename.part`, then verifies the byte
   count and SHA-256, atomically renames to the final name and replies
   `TRANSFER_SUCCESS`. Failures delete the `.part` file and reply
   `TRANSFER_FAILED`.
6. Duplicate transfers are impossible by construction: the debouncer fires
   once per gesture presentation, **and** the state machine only accepts
   `TRANSFERRING` from `WAITING_FOR_CONFIRMATION`, which is left as soon as
   the transfer starts. Holding the palm for 10 seconds still transfers once.
7. Name collisions are never overwritten: `report.pdf` -> `report (1).pdf`.
8. Filenames are flattened and sanitised on receipt; all writes are proven to
   stay inside the configured receive directory.

### Transfer protocol

```
HELLO {role, pair_code, device_name}     handshake (both directions)
TRANSFER_REQUEST {file_name, file_size, sha256}
TRANSFER_ACCEPT | TRANSFER_REJECT {reason}
FILE_CHUNK {seq, size} + <raw bytes>     repeated
CHUNK_ACK {seq}                          per chunk
TRANSFER_COMPLETE {chunks}
TRANSFER_SUCCESS {path} | TRANSFER_FAILED {reason}
CANCEL                                   either side
ERROR {reason}
```

Frame format: 4-byte big-endian header length, JSON header, then exactly
`header["size"]` raw bytes. No base64, no whole-file buffering.

## 3. Installation (do this on BOTH systems)

> **Python 3.9 - 3.12 is required.** mediapipe does not provide Python 3.13
> wheels, and the project uses the legacy `mp.solutions.hands` API.
> If you see `module 'mediapipe' has no attribute 'solutions'`, your
> mediapipe/numpy install is broken or mismatched - repair with:
> `pip uninstall -y mediapipe numpy` then `pip install -r requirements.txt`.

```bash
# 1. Python 3.9-3.12 required (check: python --version)
cd gesture_transfer

# 2. (strongly recommended) virtual environment
python -m venv venv
# Windows:
venv\Scripts\activate
# macOS / Linux:
source venv/bin/activate

# 3. dependencies (pinned, compatible set - see requirements.txt)
pip install -r requirements.txt

# 3b. VERIFY the installation before first run (must print ALL CHECKS PASSED)
python tools/check_env.py
```

The receiver needs a folder for incoming files. By default it is created
automatically at `~/GestureTransfer/Received Files` (Windows: `C:\Users\<you>\GestureTransfer\Received Files`).

> **Camera permission**: the OS will ask for webcam access the first time -
> allow it, or run with `--no-camera` and use the buttons instead.

## 4. Running manually - System A (receiver)

```bash
python run.py --role receiver
```

Optional flags:

```bash
python run.py --role receiver --port 5007 --pair-code 1234
python run.py --role receiver --no-camera        # headless-ish / no webcam
```

The receiver starts listening on TCP 5007 (configurable) and broadcasts a LAN
beacon every 2 s so senders can discover it. It shows "Listening for
connections..." and then just waits - incoming transfers are accepted and
saved automatically.

## 5. Running manually - System B (sender)

```bash
python run.py --role sender
```

Then inside the window:

1. Click **Connect** and type the receiver's IP address
   (or click **Scan LAN** to auto-discover receivers on the same network).
2. Click **Select File...** and pick a file (<= 512 MB by default).
3. Show an **open palm** to the camera to confirm the transfer
   (or use the on-screen flow; a **fist** deselects/cancels).
4. Watch the progress bar. On completion the receiver verifies SHA-256 and
   the sender shows "Transfer completed successfully".

Direct-connect variant:

```bash
python run.py --role sender --host 192.168.1.50 --port 5007 --pair-code 1234
```

Both systems must use the **same** `--pair-code` if you set one (and the same
`--port`).

## 6. Configuration

All values live in `config/settings.py` and can be overridden with environment
variables (useful when running both roles on one machine for testing):

| Setting | Default | Env var |
|---|---|---|
| TCP port | 5007 | `GT_PORT` |
| Max file size | 512 MB | `GT_MAX_FILE_SIZE` |
| Chunk size | 256 KB | `GT_CHUNK_SIZE` |
| Receive directory | `~/GestureTransfer/Received Files` | `GT_RECEIVE_DIR` |
| Camera index / resolution | 0 / 640x480 | `GT_CAMERA`, `GT_CAM_WIDTH`, `GT_CAM_HEIGHT` |
| Gesture stability / cooldown | 6 / 20 frames | `GT_GESTURE_STABLE`, `GT_GESTURE_COOLDOWN` |
| Detection confidence | 0.6 | `GT_GESTURE_CONF` |
| Pair code | empty (off) | `GT_PAIR_CODE` |
| Connection timeout | 10 s | `GT_CONN_TIMEOUT` |

The 512 MB default is a deliberate, practical ceiling: with 256 KB chunks the
memory footprint stays flat (a few MB of buffers) regardless of file size,
and a failed 512 MB transfer wastes at most a few minutes on a LAN.

### Integrated gesture mouse (HandGestureMouse project, merged verbatim)

The gesture mouse is **ON from the moment the app starts** (both roles).
Its original modules live unchanged in `gesturemouse/` - every feature of
the original project is preserved:

| Hand gesture | Action |
|---|---|
| Index finger only, move it | Move cursor (smoothed, margin-clamped) |
| Pinch thumb + index (quick) | Left click (their click/double-click timing logic) |
| Pinch thumb + index, hold >= 0.4 s | Drag & drop (move while holding, release to drop) |
| Pinch thumb + middle (only middle up) | Double click |
| Index + middle up, fingers close | Right click |
| Index + middle + ring up, hand up/down | Scroll |

The mouse uses a mirrored (selfie) camera view.

### The complete gesture-driven workflow

1. App starts -> camera opens -> **gesture mouse is immediately active**.
2. Point at the screen and **pinch-click the "Scan LAN"** button (or
   "Connect"); the two computers pair.
3. **Pinch-click "Select File..."** - the file dialog opens, and the gesture
   mouse keeps working there: move with your index finger, click a file,
   click **Open** (or double-click it).
4. With a file selected, show an **OPEN PALM** to confirm and start the
   transfer, or a **FIST** to deselect/cancel. Palm/fist are evaluated every
   frame but only act in the right app state (and are debounced), so they
   never misfire while you are moving the mouse.

## 7. Testing

```bash
pip install pytest
python -m pytest tests/ -v
```

Covers: sanitisation & traversal defence, no-clobber naming, protocol framing,
gesture debouncing (held gesture fires exactly once), the state machine's
legal/illegal transitions, and full loopback socket transfers (multi-chunk,
3 MB file, 0-byte file, duplicate naming, oversize rejection on both sides,
corruption detection, mid-transfer cancellation).

## 8. Troubleshooting

| Problem | Fix |
|---|---|
| `Camera unavailable` | Another app is using the webcam, or permission denied. Run with `--no-camera`. |
| `Cannot listen on port 5007` | Port in use - pick another with `--port` on **both** systems. |
| `Connection failed` / timeout | Both systems must be on the **same network**. Check the receiver IP (`ipconfig` / `ip addr`). Disable client isolation on guest Wi-Fi. |
| `Pairing rejected` | `--pair-code` differs between the systems. |
| `Handshake failed: same role` | One system must be `--role sender`, the other `--role receiver`. |
| Camera stuck on "opening... (Ns)" | The status line now shows live progress and the exact step. Most common causes on Windows: (1) camera privacy - Settings > Privacy & security > Camera, enable access AND "let desktop apps access your camera"; (2) another app (Zoom/Teams/browser) holds the webcam; (3) wrong camera index - run `python tools/check_camera.py 0` and `1` to find the right one, then `set GT_CAMERA=N`; (4) a MediaPipe/numpy crash - the Log panel shows the exact error; if it mentions numpy run `pip install "numpy<2"`. First MediaPipe load takes 10-30 s - be patient and watch the counter. |
| Gestures trigger too easily / not at all | Adjust `GT_GESTURE_STABLE` (higher = stricter) or `GT_GESTURE_CONF`. Ensure even lighting and a plain background. |
| Transfer fails midway | Wi-Fi instability. Partial `.part` files are auto-deleted; just retry. |
| `No receivers found` on Scan | Multicast/broadcast blocked by the router/AP; connect by IP instead. |

## 9. Security notes

- Pair code acts as a lightweight pre-shared key at handshake time.
- Incoming filenames are flattened (`basename` + character filter), the final
  path is re-verified to resolve inside the receive directory, and nothing
  received is ever executed.
- Only the configured TCP/UDP ports are used; the TCP listener is the only
  open socket.
- Logs contain metadata only - never file contents.
