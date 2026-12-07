"""SysEx framing and flow control, shared by the daemon and the FL script.

The installer copies this file into FL's script folder as flbridge_wire.py, so it must stay plain Python 3.12
with only the stdlib modules FL's embedded interpreter has (json, time).

Frame: F0 7D 46 42 <proto> <type> <ASCII JSON> F7 (ensure_ascii, so every byte is 7-bit).

A message whose JSON is longer than CHUNK chars travels as T_CHUNK frames: a header {"k": key, "t": type,
"s": seq, "n": total, "w": the sender's window}, a newline, then CHUNK chars of the message's JSON as they are (compact JSON never contains
a raw newline, and re-escaping it inside a string could double its size).

Flow control: the sender sends WINDOW chunks, then waits for T_ACK {"k": key, "s": next_seq}; the receiver
acknowledges each full window and the end of the message (s = n). This keeps at most WINDOW frames (~2 KB) of a
message in flight, well under the 200-cell ALSA input pools of the daemon and of Wine (~5.6 KB, measured:
bursts over ~4-6 KB were lost). Lost frames: a sender that hears no ACK for RESEND seconds sends the window again
(the caller drives this with retry(), from a timer or FL's OnIdle); the receiver ignores chunks it already has
and acknowledges again. Nobody ever blocks. Single-frame messages are not acknowledged: the daemon's request
timeout covers them.
"""

import json

try:
    from time import monotonic as _now
except Exception:  # pragma: no cover
    def _now():
        return 0.0

MAGIC = (0x7D, 0x46, 0x42)  # 0x7D = non-commercial manufacturer ID, then "FB"
PROTO = 2
T_REQ, T_RES, T_EVT, T_CHUNK, T_ACK = 1, 2, 3, 4, 5
CHUNK = 240  # JSON chars per chunk (frame stays under 300 bytes with its header)
WINDOW = 8  # chunks per window: 8 x ~280 B ~= 2.2 KB in flight
RESEND = 0.05  # seconds without an ACK before a window is sent again
GIVE_UP = 20  # resends of one window before the message is dropped
STALE = 10.0  # seconds before an unfinished incoming message is dropped
DONE_KEEP = 64  # completed incoming keys remembered (to re-ACK late duplicates)


def _frame(ftype, text):
    return bytes((0xF0,) + MAGIC + (PROTO, ftype)) + text.encode("ascii") + b"\xf7"


def _dump(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True)


def parse(raw):
    """One raw frame -> (type, obj), or None if it is not ours. A chunk's obj carries its text as "d"."""
    b = bytes(raw)
    if len(b) < 7 or b[0] != 0xF0 or b[-1] != 0xF7 or tuple(b[1:4]) != MAGIC or b[4] != PROTO:
        return None
    text = b[6:-1].decode("ascii")
    if b[5] != T_CHUNK:
        return b[5], json.loads(text)
    head, _, data = text.partition("\n")
    obj = json.loads(head)
    obj["d"] = data
    return T_CHUNK, obj


class Outbox:
    """Sends messages through write(frame_bytes), one window per ACK. Call retry() now and then."""

    def __init__(self, write, tag="", chunk=CHUNK, window=WINDOW, resend=RESEND):
        self.write = write
        self.resend = resend
        self.tag = tag  # unique per process, so a restarted peer can't confuse old and new messages
        self.chunk = chunk
        self.window = window
        self.pending = {}  # key -> {"parts", "start", "end", "t", "tries"}
        self.seq = 0
        self.resent = 0
        self.dropped = 0

    def send(self, ftype, obj):
        text = _dump(obj)
        if len(text) <= self.chunk:
            self.write(_frame(ftype, text))
            return
        self.seq += 1
        key = "%s%d.%d" % (self.tag, ftype, self.seq)
        parts = [text[i:i + self.chunk] for i in range(0, len(text), self.chunk)]
        self.pending[key] = {"parts": parts, "start": 0, "end": 0, "t": _now(), "tries": 0, "ftype": ftype}
        self._send_window(key, 0)

    def on_ack(self, ack):
        p = self.pending.get(ack.get("k"))
        if p is None or ack.get("s") != p["end"]:
            return
        if p["end"] >= len(p["parts"]):
            del self.pending[ack["k"]]
        else:
            self._send_window(ack["k"], p["end"])

    def retry(self):
        t = _now()
        for key in list(self.pending):
            p = self.pending.get(key)
            if p is None or t - p["t"] < self.resend:
                continue
            if p["tries"] >= GIVE_UP:
                del self.pending[key]
                self.dropped += 1
                continue
            p["tries"] += 1
            self.resent += 1
            self._send_window(key, p["start"], resend=True)

    def _send_window(self, key, start, resend=False):
        p = self.pending[key]
        parts = p["parts"]
        end = min(start + self.window, len(parts))
        p.update(start=start, end=end, t=_now())
        if not resend:
            p["tries"] = 0
        for s in range(start, end):
            head = _dump({"k": key, "t": p["ftype"], "s": s, "n": len(parts), "w": self.window})
            self.write(_frame(T_CHUNK, head + "\n" + parts[s]))


class Inbox:
    """Reassembles messages from frames. feed() returns (type, obj) for a complete message, ("ack", obj) for
    an ACK addressed to our Outbox, or None. ACKs go out through ack(frame_bytes)."""

    def __init__(self, ack, window=WINDOW):
        self.ack = ack
        self.window = window
        self.partial = {}  # key -> [parts dict, time]
        self.done = []  # recently completed keys

    def _ack(self, key, s):
        self.ack(_frame(T_ACK, _dump({"k": key, "s": s})))

    def feed(self, raw):
        got = parse(raw)
        if got is None:
            return None
        ftype, obj = got
        if ftype == T_ACK:
            return "ack", obj
        if ftype != T_CHUNK:
            return ftype, obj
        key, s, n = obj["k"], obj["s"], obj["n"]
        if key in self.done:  # a resend after our final ACK was lost: acknowledge again
            if s == n - 1:
                self._ack(key, n)
            return None
        if key not in self.partial:
            self._drop_stale()
            self.partial[key] = [{}, _now()]
        slot = self.partial[key]
        slot[0][s] = obj["d"]
        slot[1] = _now()
        parts = slot[0]
        if len(parts) >= n:
            del self.partial[key]
            self.done = (self.done + [key])[-DONE_KEEP:]
            self._ack(key, n)
            return obj["t"], json.loads("".join(parts[i] for i in range(n)))
        boundary = s + 1
        if boundary % obj.get("w", self.window) == 0 and all(i in parts for i in range(boundary)):
            self._ack(key, boundary)
        return None

    def _drop_stale(self):
        t = _now()
        for k in [k for k, v in self.partial.items() if t - v[1] > STALE]:
            del self.partial[k]
