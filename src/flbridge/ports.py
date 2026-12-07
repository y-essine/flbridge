"""The port holder: a tiny process that owns the ALSA ports FL talks to, so the daemon can restart.

Wine binds to an ALSA port's client:port address once, when FL first opens MIDI, so the ports must live as long
as FL does. `flbridge portd` opens them and relays raw MIDI messages over a Unix socket; the daemon connects to
it (starting it if needed) and reconnects after its own restarts. It holds no state and should never need to
change, so it can keep running across daemon updates.

Socket: $XDG_RUNTIME_DIR/flbridge/ports.sock. Each message, both ways: u16 big-endian length, then the bytes.
One client at a time: a new connection replaces the old one. While no client is connected, FL's messages are
dropped (the daemon's request retries cover the gap).
"""

from __future__ import annotations

import os
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

PORT_IN, PORT_OUT = "flbridge - to-fl", "flbridge - from-fl"


def sock_path() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "flbridge" / "ports.sock"


def _read_exact(s: socket.socket, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def _frame(msg: bytes) -> bytes:
    return struct.pack(">H", len(msg)) + msg


# ------------------------------------------------------------------ the holder (flbridge portd)

def serve() -> None:
    import rtmidi

    path = sock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:  # one holder: if another answers, leave
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.connect(str(path))
        probe.close()
        print("flbridge portd: already running", file=sys.stderr)
        return
    except OSError:
        pass
    path.unlink(missing_ok=True)

    api = rtmidi.API_LINUX_ALSA
    out = rtmidi.MidiOut(api, name="flbridge")
    out.open_virtual_port("to-fl")
    inp = rtmidi.MidiIn(api, name="flbridge", queue_size_limit=4096)
    inp.ignore_types(sysex=False, timing=True, active_sense=True)
    inp.open_virtual_port("from-fl")

    lock = threading.Lock()
    client: list[socket.socket | None] = [None]

    def from_fl(msg, _data) -> None:
        with lock:
            c = client[0]
            if c is None:
                return
            try:
                c.sendall(_frame(bytes(msg[0])))
            except OSError:
                client[0] = None

    inp.set_callback(from_fl)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    os.chmod(path, 0o600)
    srv.listen(4)
    print(f"flbridge portd: ports '{PORT_IN}' / '{PORT_OUT}', socket {path}", file=sys.stderr, flush=True)

    def to_fl(c: socket.socket) -> None:
        try:
            while True:
                head = _read_exact(c, 2)
                if head is None:
                    break
                msg = _read_exact(c, struct.unpack(">H", head)[0])
                if msg is None:
                    break
                out.send_message(msg)
        except OSError:
            pass
        with lock:
            if client[0] is c:
                client[0] = None
        c.close()

    while True:
        c, _ = srv.accept()
        c.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        with lock:
            old, client[0] = client[0], c
        if old is not None:
            try:
                old.close()
            except OSError:
                pass
        threading.Thread(target=to_fl, args=(c,), daemon=True).start()


# ------------------------------------------------------------------ the daemon's side

def start_holder() -> None:
    """Start `flbridge portd` detached (it must outlive the daemon)."""
    log = sock_path().parent / "portd.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as f:
        subprocess.Popen([sys.executable, "-m", "flbridge.cli", "portd"], stdin=subprocess.DEVNULL, stdout=f,
                         stderr=f, start_new_session=True, close_fds=True)


class PortClient:
    """Sends to FL and receives from FL through the holder; reconnects (and starts the holder) as needed."""

    def __init__(self, on_message: Callable[[bytes], None]) -> None:
        self.on_message = on_message
        self.sock: socket.socket | None = None
        self.lock = threading.Lock()
        self.connected = threading.Event()
        self.reconnects = 0
        threading.Thread(target=self._run, name="flbridge-ports", daemon=True).start()
        self.connected.wait(5)

    def _connect(self) -> socket.socket:
        started = False
        for attempt in range(50):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(sock_path()))
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
                return s
            except OSError:
                if not started:
                    start_holder()
                    started = True
                time.sleep(0.1)
        raise OSError(f"can't reach the port holder at {sock_path()}")

    def _run(self) -> None:
        while True:
            try:
                s = self._connect()
            except OSError:
                time.sleep(1)
                continue
            with self.lock:
                self.sock = s
            self.connected.set()
            try:
                while True:
                    head = _read_exact(s, 2)
                    if head is None:
                        break
                    msg = _read_exact(s, struct.unpack(">H", head)[0])
                    if msg is None:
                        break
                    self.on_message(msg)
            except OSError:
                pass
            with self.lock:
                self.sock = None
            self.connected.clear()
            self.reconnects += 1
            time.sleep(0.2)

    def send(self, msg: bytes) -> None:
        with self.lock:
            s = self.sock
        if s is None:
            self.connected.wait(2)
            with self.lock:
                s = self.sock
            if s is None:
                raise OSError("the port holder isn't connected")
        s.sendall(_frame(msg))
