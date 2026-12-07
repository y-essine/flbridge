import json
import random

from flbridge import wire
from flbridge.daemon import at_path, merge


class Pipe:
    """Two endpoints joined by queues; counts how many frames of one direction are in flight (sent, not yet
    received), the thing ALSA's 200-cell pools can't take much of."""

    def __init__(self, loss=0.0, seed=1):
        self.rng = random.Random(seed)
        self.loss = loss
        self.to_b, self.to_a = [], []
        self.max_in_flight = 0
        self.a_out = wire.Outbox(self._a_write, tag="a")
        self.a_in = wire.Inbox(self._a_write)
        self.b_out = wire.Outbox(self._b_write, tag="b")
        self.b_in = wire.Inbox(self._b_write)
        self.got_b, self.got_a = [], []

    def _b_write(self, f):
        if self.rng.random() >= self.loss:
            self.to_a.append(f)

    def _a_write(self, f):
        if self.rng.random() < self.loss:
            return
        self.to_b.append(f)
        self.max_in_flight = max(self.max_in_flight, len(self.to_b))

    def run(self):
        """Deliver everything; B only reads after A has sent all it can (worst case for flow control)."""
        while self.to_b or self.to_a:
            while self.to_b:
                got = self.b_in.feed(self.to_b.pop(0))
                if got and got[0] == "ack":
                    self.b_out.on_ack(got[1])
                elif got:
                    self.got_b.append(got)
            while self.to_a:
                got = self.a_in.feed(self.to_a.pop(0))
                if got and got[0] == "ack":
                    self.a_out.on_ack(got[1])
                elif got:
                    self.got_a.append(got)


def run_lossy(p, monkeypatch, rounds=2000):
    """Deliver with a fake clock: each idle round advances time past RESEND so senders resend."""
    clock = [wire._now()]
    monkeypatch.setattr(wire, "_now", lambda: clock[0])
    for _ in range(rounds):
        p.run()
        if not (p.a_out.pending or p.b_out.pending):
            return
        clock[0] += wire.RESEND * 1.5
        p.a_out.retry()
        p.b_out.retry()


def test_small_message_is_one_frame():
    p = Pipe()
    p.a_out.send(wire.T_REQ, {"op": "ping", "id": 1})
    assert len(p.to_b) == 1
    p.run()
    assert p.got_b == [(wire.T_REQ, {"op": "ping", "id": 1})]


def test_large_message_is_windowed_and_reassembled():
    p = Pipe()
    msg = {"id": 7, "data": "x" * 100_000, "u": "é ☃"}
    p.a_out.send(wire.T_RES, msg)
    assert len(p.to_b) == wire.WINDOW  # only one window goes out before an ACK
    p.run()
    assert p.got_b == [(wire.T_RES, msg)]
    assert p.max_in_flight <= wire.WINDOW
    assert not p.a_out.pending and not p.b_in.partial


def test_frames_are_7bit_and_small():
    frames = []
    ob = wire.Outbox(frames.append)
    ob.send(wire.T_EVT, {"d": "ü" * 2000})
    for f in frames:
        assert f[0] == 0xF0 and f[-1] == 0xF7
        assert all(b < 0x80 for b in f[1:-1])
        assert len(f) <= 300


def test_both_directions_interleaved():
    p = Pipe()
    big_a = {"id": 1, "x": list(range(3000))}
    big_b = {"id": 2, "y": "z" * 9000}
    p.a_out.send(wire.T_REQ, big_a)
    p.b_out.send(wire.T_RES, big_b)
    p.a_out.send(wire.T_REQ, {"id": 3})
    p.run()
    assert (wire.T_REQ, big_a) in p.got_b and (wire.T_REQ, {"id": 3}) in p.got_b
    assert p.got_a == [(wire.T_RES, big_b)]


def test_restarted_sender_reusing_key_starts_fresh():
    p = Pipe()
    p.a_out.send(wire.T_RES, {"id": 1, "d": "a" * 5000})
    p.b_in.feed(p.to_b.pop(0))  # B got one chunk, then A "restarts"
    p.to_b.clear()
    p.a_out = wire.Outbox(p._a_write, tag="a2")
    msg = {"id": 2, "d": "b" * 5000}
    p.a_out.send(wire.T_RES, msg)
    p.run()
    assert p.got_b == [(wire.T_RES, msg)]


def test_foreign_sysex_ignored():
    ib = wire.Inbox(lambda f: None)
    assert ib.feed(bytes([0xF0, 0x7E, 0x7F, 0x06, 0x01, 0xF7])) is None
    assert ib.feed(bytes([0xF0, 0x7D, 0x46, 0x42, 1, 1]) + b"{}" + b"\xf7") is None  # old protocol


def test_merge_state_events():
    m = {"mixer": [{"name": "Master"}, {"name": "A"}, {"name": "B"}], "channels": [{"name": "Kick"}]}
    merge(m, {"mixer": {"1": {"name": "A2"}}, "transport": {"playing": True}})
    assert m["mixer"][1] == {"name": "A2"} and m["transport"]["playing"]
    merge(m, {"mixer_n": 2})
    assert len(m["mixer"]) == 2
    merge(m, {"channels_n": 3, "channels": {"2": {"name": "Hat"}}})
    assert [c.get("name") for c in m["channels"]] == ["Kick", None, "Hat"]
    assert at_path(m, "mixer.1.name") == "A2"
    assert at_path(m, None) is m
    json.dumps(m)


def test_recovers_from_lost_frames(monkeypatch):
    p = Pipe(loss=0.2, seed=7)
    msgs = [{"id": i, "d": "q" * (3000 * i)} for i in range(1, 6)]
    for m in msgs:
        p.a_out.send(wire.T_REQ, m)
    back = {"id": 99, "d": list(range(5000))}
    p.b_out.send(wire.T_RES, back)
    run_lossy(p, monkeypatch)
    assert sorted(p.got_b, key=lambda g: g[1]["id"]) == [(wire.T_REQ, m) for m in msgs]
    assert p.got_a == [(wire.T_RES, back)]
    assert p.a_out.resent and not p.a_out.pending and not p.b_out.pending


def test_final_ack_lost_then_duplicate_is_reacked(monkeypatch):
    p = Pipe()
    msg = {"id": 1, "d": "w" * 1000}  # one window: only the final ACK
    p.a_out.send(wire.T_REQ, msg)
    while p.to_b:
        got = p.b_in.feed(p.to_b.pop(0))
        if got:
            p.got_b.append(got)
    p.to_a.clear()  # the final ACK is lost
    run_lossy(p, monkeypatch)
    assert p.got_b == [(wire.T_REQ, msg)]  # delivered once, not twice
    assert not p.a_out.pending


def test_sender_gives_up(monkeypatch):
    p = Pipe(loss=1.0)
    p.a_out.send(wire.T_REQ, {"id": 1, "d": "x" * 5000})
    run_lossy(p, monkeypatch, rounds=wire.GIVE_UP + 5)
    assert not p.a_out.pending and p.a_out.dropped == 1


def test_sender_window_rules_acks():
    p = Pipe()
    p.a_out = wire.Outbox(p._a_write, tag="a", window=3)
    msg = {"id": 1, "d": "v" * 5000}
    p.a_out.send(wire.T_REQ, msg)
    assert len(p.to_b) == 3
    p.run()
    assert p.got_b == [(wire.T_REQ, msg)] and p.max_in_flight <= 3
