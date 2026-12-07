"""FL Studio's file format (.flp projects, .fst presets): just enough to read and write VST plugin states.

A file is a "FLhd" header chunk and a "FLdt" chunk of events: a 1-byte id, then 1, 2 or 4 bytes for ids under
64, 128, 192, else a varint length and that many bytes. Event 213 holds a plugin's wrapper data; for a VST it
is a 4-byte head then records `u32 id, u64 size, data`: 1 MIDI (input port, output port, pitch-bend range),
2 flags, 50 info, 51 fourcc ("1sdV" for VST2), 53 the plugin's own state (its VST chunk), 54 name, 55 path,
56 vendor. FL 2026 projects nest most events in one big event (254), so `find_vst_states` scans the bytes for
record sequences rather than walking events.
"""

from __future__ import annotations

import struct
from pathlib import Path

WRAPPER = 213


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(b: bytes, i: int) -> tuple[int, int]:
    n = s = 0
    while True:
        c = b[i]
        i += 1
        n |= (c & 0x7F) << s
        s += 7
        if not c & 0x80:
            return n, i


SIZE_EXCEPTIONS = {172: 3}  # FL 26 writes event 172 with 3 bytes: all 177 projects on disk parse with this


def events(data: bytes):
    i = 0
    while i < len(data):
        eid = data[i]
        i += 1
        if eid in SIZE_EXCEPTIONS:
            size = SIZE_EXCEPTIONS[eid]
        elif eid < 64:
            size = 1
        elif eid < 128:
            size = 2
        elif eid < 192:
            size = 4
        else:
            size, i = _read_varint(data, i)
        yield eid, data[i:i + size]
        i += size


def encode(eid: int, val: bytes) -> bytes:
    return bytes([eid]) + (_varint(len(val)) if eid >= 192 else b"") + val


def split(b: bytes) -> tuple[bytes, bytes]:
    """File bytes -> (header chunk, event data)."""
    if b[:4] != b"FLhd":
        raise ValueError("not an FL file")
    hlen = struct.unpack_from("<I", b, 4)[0]
    if b[8 + hlen:12 + hlen] != b"FLdt":
        raise ValueError("no FLdt chunk")
    return b[:8 + hlen], b[16 + hlen:]


def join(header: bytes, data: bytes) -> bytes:
    return header + b"FLdt" + struct.pack("<I", len(data)) + data


def records(val: bytes) -> tuple[bytes, list[tuple[int, bytes]]]:
    head, i, recs = val[:4], 4, []
    while i < len(val):
        rid, size = struct.unpack_from("<IQ", val, i)
        i += 12
        recs.append((rid, val[i:i + size]))
        i += size
    return head, recs


def pack_records(head: bytes, recs: list[tuple[int, bytes]]) -> bytes:
    return head + b"".join(struct.pack("<IQ", rid, len(v)) + v for rid, v in recs)


def with_state(preset: bytes, state: bytes, midi_in: int | None = None) -> bytes:
    """A copy of a VST preset (.fst) whose plugin state is `state` (and MIDI input port, if given; FL applies
    the port only from a project, not from a preset)."""
    header, data = split(preset)
    out = bytearray()
    for eid, val in events(data):
        if eid == WRAPPER:
            head, recs = records(val)
            recs = [r for r in recs if r[0] != 53] + [(53, state)]
            if midi_in is not None:
                recs = [r for r in recs if r[0] != 1]
                recs.insert(0, (1, struct.pack("<iiIII", midi_in, -1, 12, 0, 0)))
            val = pack_records(head, recs)
        out += encode(eid, val)
    return join(header, bytes(out))


def find_vst_states(b: bytes, name: str) -> list[bytes]:
    """The states (record 53) of every VST called `name` (record 54) in an FL file, in file order: VST2 and VST3
    alike (a VST3's wrapper has class 8 in record 50 and its class id in 52, no "1sdV" magic). Reads the wrapper
    events; files that don't parse as FL events fall back to a byte scan for VST2 wrappers."""
    try:
        if b[:4] == b"FLhd":
            want, found = name.encode(), []
            for eid, val in events(split(b)[1]):
                if eid == WRAPPER:
                    recs = dict(records(val)[1])
                    if recs.get(54) == want and 53 in recs:
                        found.append(recs[53])
            return found
    except Exception:  # noqa: BLE001 - malformed or unknown: the byte scan below
        pass
    return _scan_vst2_states(b, name)


def _scan_vst2_states(b: bytes, name: str) -> list[bytes]:
    out = []
    want = name.encode()
    start = 0
    while (j := b.find(b"1sdV", start)) >= 0:
        start = j + 4
        # the wrapper data opens with the MIDI record (1), or the flags record (2) when FL wrote no MIDI settings
        i = max(b.rfind(struct.pack("<IQ", 1, 20), max(0, j - 400), j),
                b.rfind(struct.pack("<IQ", 2, 25), max(0, j - 400), j) if b.rfind(
                    struct.pack("<IQ", 1, 20), max(0, j - 400), j) < 0 else -1)
        if i < 0:
            continue
        recs = {}
        while i + 12 <= len(b):
            rid, size = struct.unpack_from("<IQ", b, i)
            if rid > 200 or size > len(b):
                break
            recs[rid] = b[i + 12:i + 12 + size]
            i += 12 + size
            if 53 in recs and 54 in recs and 56 in recs:
                break
        if recs.get(54) == want and 53 in recs:
            out.append(recs[53])
    return out


def scan_vst_states(paths: list[Path], name: str) -> list[tuple[Path, bytes]]:
    found = []
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.fl[p]")) + sorted(root.rglob("*.fst"))
        for f in files:
            try:
                b = f.read_bytes()
            except OSError:
                continue
            if b[:4] == b"FLhd" and name.encode() in b:
                found += [(f, s) for s in find_vst_states(b, name)]
    return found
