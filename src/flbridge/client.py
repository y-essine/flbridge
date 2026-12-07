"""Talk to the flbridge daemon (what the CLI and the MCP server use)."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator

from .daemon import SOCK


class DaemonNotRunning(RuntimeError):
    pass


def _connect(timeout: float | None) -> socket.socket:
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(str(SOCK))
    except (FileNotFoundError, ConnectionRefusedError) as e:
        s.close()
        raise DaemonNotRunning(f"flbridge daemon not running ({SOCK}): start it with `flbridge daemon`") from e
    return s


def request(obj: dict, timeout: float = 30.0) -> dict:
    with _connect(timeout) as s:
        s.sendall(json.dumps(obj).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


def call(op: str, **args) -> dict:
    """Run one op in FL: call("mixer.set", track=1, volume=0.7)."""
    return request({"op": op, **args})


def subscribe() -> Iterator[dict]:
    """Yield the daemon's events forever: first {"ok": true, "fl": ...}, then {"ev": ...} objects."""
    with _connect(None) as s:
        s.sendall(b'{"local": "subscribe"}\n')
        f = s.makefile("rb")
        for line in f:
            yield json.loads(line)
