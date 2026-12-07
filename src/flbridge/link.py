"""The MIDI link to FL: owns the ALSA ports FL talks to and matches responses to requests.

Wine enumerates ALSA sequencer ports once, when FL first opens MIDI, and remembers each port's client:port
address, and it only accepts input from the port it subscribed to. So the daemon must be running before FL
starts and must not restart while FL runs.

Ports, as FL sees them: "flbridge - to-fl" (FL's MIDI input) and "flbridge - from-fl" (FL's MIDI output).
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable

import rtmidi

from . import wire

PORT_IN, PORT_OUT = "flbridge - to-fl", "flbridge - from-fl"


class Link:
    def __init__(self, on_event: Callable[[dict], None]) -> None:
        self.on_event = on_event
        api = rtmidi.API_LINUX_ALSA
        self.out = rtmidi.MidiOut(api, name="flbridge")
        self.out.open_virtual_port("to-fl")
        self.inp = rtmidi.MidiIn(api, name="flbridge", queue_size_limit=4096)
        self.inp.ignore_types(sysex=False, timing=True, active_sense=True)
        self.inp.open_virtual_port("from-fl")
        # one lock for the ports and the codec state: callers send requests, the rtmidi thread sends ACKs
        self.lock = threading.RLock()
        # toward FL: FL (or Wine) sometimes loses incoming SysEx under load, and an ACK normally comes back in
        # ~1 ms, so resend early; FLBRIDGE_WINDOW / FLBRIDGE_RESEND_MS override for measurements
        self.outbox = wire.Outbox(self._write, tag="d%x." % os.getpid(),
                                  window=int(os.environ.get("FLBRIDGE_WINDOW", 4)),
                                  resend=float(os.environ.get("FLBRIDGE_RESEND_MS", 15)) / 1000)
        self.inbox = wire.Inbox(self._write)
        self.pending: dict[int, tuple[threading.Event, list]] = {}
        self.next_id = 1
        self.errors: list[str] = []
        self.inp.set_callback(self._on_midi)
        threading.Thread(target=self._resend_loop, name="flbridge-resend", daemon=True).start()

    def _resend_loop(self) -> None:
        while True:
            time.sleep(0.005)
            if self.outbox.pending:
                with self.lock:
                    self.outbox.retry()

    def stats(self) -> dict:
        return {"resent": self.outbox.resent, "dropped": self.outbox.dropped, "sending": len(self.outbox.pending),
                "receiving": len(self.inbox.partial), "errors": self.errors[-5:]}

    def _write(self, frame: bytes) -> None:
        self.out.send_message(frame)

    def send_midi(self, msgs: list[list[int]]) -> None:
        """Plain MIDI messages to FL's input port. The script leaves them to FL, which plays them on the
        selected channel (or the channels listening on this port), like a keyboard would."""
        with self.lock:
            for m in msgs:
                if not m or not all(0 <= b <= 255 for b in m) or m[0] < 0x80 or m[0] >= 0xF0:
                    raise ValueError(f"not a channel MIDI message: {m}")
                self.out.send_message(bytes(m))

    # rtmidi thread
    def _on_midi(self, msg, _data) -> None:
        t = time.perf_counter_ns()
        raw = msg[0]
        if not raw or raw[0] != 0xF0:
            return
        try:
            with self.lock:
                got = self.inbox.feed(raw)
                if got and got[0] == "ack":
                    self.outbox.on_ack(got[1])
                    return
                if got and got[0] == wire.T_RES:
                    slot = self.pending.pop(got[1].get("id"), None)
                    if slot:
                        slot[1].extend((got[1], t))
                        slot[0].set()
                    return
        except Exception as e:  # noqa: BLE001
            self.errors = (self.errors + [f"decode: {e!r}"])[-20:]
            return
        if got and got[0] == wire.T_EVT:
            self.on_event(got[1])

    def call(self, req: dict, timeout: float = 2.0) -> tuple[dict, float]:
        """Send one request, wait for its response. Returns (response, round trip in ms; -1 on timeout)."""
        ev, box = threading.Event(), []
        with self.lock:
            rid = self.next_id
            self.next_id += 1
            self.pending[rid] = (ev, box)
            t0 = time.perf_counter_ns()
            self.outbox.send(wire.T_REQ, {**req, "id": rid})
        if not ev.wait(timeout):
            with self.lock:
                self.pending.pop(rid, None)
            return {"id": rid, "ok": False, "timeout": True,
                    "err": f"no answer from FL in {timeout}s (is FL running with the flbridge script?)"}, -1
        res, t1 = box
        return res, (t1 - t0) / 1e6
