"""The hub owns the ALSA MIDI ports FL talks to and serves clients on a Unix socket.

Wine enumerates ALSA sequencer ports once, when FL first opens MIDI, and remembers each port's client:port
address. So the hub must be running before FL starts and must not restart while FL runs: everything that
changes often (MCP server, tools, apps) connects to the hub instead of owning ports.

Ports, as FL sees them: "flbridge - to-fl" (FL's MIDI input) and "flbridge - from-fl" (FL's MIDI output).

Client protocol on $XDG_RUNTIME_DIR/flbridge/hub.sock: one JSON object per line.
  {"op": "...", ...}                          -> forwarded to the FL script, answered with its response
  {"local": "status"}                         -> hub state, recent FL events
  {"local": "bench", "n": 200, "mode": "idle"|"wake"|"direct", "wake": bool, "size": 0}
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import threading
import time
from collections import deque
from pathlib import Path

import rtmidi

from . import wire

SOCK = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "flbridge" / "hub.sock"


class Hub:
    def __init__(self) -> None:
        api = rtmidi.API_LINUX_ALSA
        self.out = rtmidi.MidiOut(api, name="flbridge")
        self.out.open_virtual_port("to-fl")
        self.inp = rtmidi.MidiIn(api, name="flbridge", queue_size_limit=4096)
        self.inp.ignore_types(sysex=False, timing=True, active_sense=True)
        self.inp.open_virtual_port("from-fl")
        self.inp.set_callback(self._on_midi)
        self.dec = wire.Decoder()
        self.lock = threading.Lock()
        self.pending: dict[int, tuple[threading.Event, list]] = {}
        self.next_id = 1
        self.events: deque[dict] = deque(maxlen=50)
        self.wake = True
        self.started = time.time()

    # rtmidi thread
    def _on_midi(self, msg, _data) -> None:
        t = time.perf_counter_ns()
        raw, _delta = msg
        if not raw or raw[0] != 0xF0:
            return
        try:
            got = self.dec.feed(raw)
        except Exception as e:  # noqa: BLE001
            self.events.append({"ev": "decode_error", "err": repr(e)})
            return
        if got is None:
            return
        ftype, obj = got
        if ftype == wire.T_RES:
            with self.lock:
                slot = self.pending.pop(obj.get("id"), None)
            if slot:
                slot[1].extend((obj, t))
                slot[0].set()
        elif ftype == wire.T_EVT:
            obj["at"] = time.time()
            self.events.append(obj)
            print("fl event:", json.dumps(obj)[:300], flush=True)

    def call(self, req: dict, timeout: float = 2.0, wake: bool | None = None) -> tuple[dict, float]:
        """Send one request, wait for its response. Returns (response, round trip in ms)."""
        with self.lock:
            rid = self.next_id
            self.next_id += 1
            ev, box = threading.Event(), []
            self.pending[rid] = (ev, box)
        req = {**req, "id": rid}
        frames = wire.encode(wire.T_REQ, req)
        t0 = time.perf_counter_ns()
        for f in frames:
            self.out.send_message(f)
        if self.wake if wake is None else wake:
            self.out.send_message(wire.WAKE)
        if not ev.wait(timeout):
            with self.lock:
                self.pending.pop(rid, None)
            return {"id": rid, "ok": False, "err": f"timeout after {timeout}s (is FL running with the flbridge script?)"}, -1
        res, t1 = box
        return res, (t1 - t0) / 1e6

    def bench(self, n: int = 200, mode: str = "idle", wake: bool = True, size: int = 0) -> dict:
        res, _ = self.call({"op": "mode", "mode": mode}, wake=wake)
        if res.get("ok") is False:
            return {"error": res}
        rtts, vias, fails = [], {}, 0
        payload = "x" * size
        for i in range(n):
            req = {"op": "echo", "data": payload} if size else {"op": "ping", "t": i}
            r, ms = self.call(req, timeout=2.0, wake=wake)
            if ms < 0 or r.get("ok") is False:
                fails += 1
                continue
            rtts.append(ms)
            vias[r.get("via")] = vias.get(r.get("via"), 0) + 1
        if not rtts:
            return {"mode": mode, "wake": wake, "fails": fails}
        rtts.sort()
        q = lambda p: round(rtts[min(len(rtts) - 1, int(p * len(rtts)))], 3)  # noqa: E731
        return {"mode": mode, "wake": wake, "size": size, "n": len(rtts), "fails": fails, "via": vias,
                "min": round(rtts[0], 3), "p50": q(0.5), "p95": q(0.95), "p99": q(0.99), "max": round(rtts[-1], 3),
                "mean": round(statistics.fmean(rtts), 3)}

    # asyncio side
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        loop = asyncio.get_running_loop()
        try:
            while line := await reader.readline():
                try:
                    req = json.loads(line)
                    if req.get("local") == "status":
                        out = {"ok": True, "uptime": round(time.time() - self.started), "events": list(self.events),
                               "ports": {"fl_input": "flbridge - to-fl", "fl_output": "flbridge - from-fl"}}
                    elif req.get("local") == "bench":
                        kw = {k: req[k] for k in ("n", "mode", "wake", "size") if k in req}
                        out = {"ok": True, "bench": await loop.run_in_executor(None, lambda: self.bench(**kw))}
                    else:
                        timeout = float(req.pop("timeout", 2.0))
                        res, ms = await loop.run_in_executor(None, lambda: self.call(req, timeout))
                        out = {**res, "rtt_ms": round(ms, 3)}
                except Exception as e:  # noqa: BLE001
                    out = {"ok": False, "err": f"{type(e).__name__}: {e}"}
                writer.write(json.dumps(out).encode() + b"\n")
                await writer.drain()
        finally:
            writer.close()


async def serve() -> None:
    hub = Hub()
    SOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    SOCK.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(hub.handle, path=str(SOCK))
    os.chmod(SOCK, 0o600)
    print(f"flbridge hub: ports 'flbridge - to-fl' / 'flbridge - from-fl', socket {SOCK}", flush=True)
    async with server:
        await server.serve_forever()


def request(obj: dict, timeout: float = 30.0) -> dict:
    import socket

    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(SOCK))
        s.sendall(json.dumps(obj).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)
