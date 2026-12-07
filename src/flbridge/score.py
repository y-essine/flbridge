"""The notes of a saved project: read them (FL's script API can't read the piano roll), lay them out in song time,
and set the note properties the plugin SDK can't write (slide, release, fine pitch, Mod X/Y, pan).

In an .flp (FL 26) a pattern's notes follow its event 65 (pattern number) in event 224, 24 bytes a note:
u32 position (ticks), u16 flags (0x4000 always, 0x0008 slide), u16 channel index, u32 length, u16 key, u16 group,
u8 fine pitch (120 = none; its unit isn't verified here), u8 ?,
u8 release (64), u8 color / MIDI channel, u8 pan (64 = center), u8 velocity (0..128, 100 = FL's default),
u8 Mod X (128 = center), u8 Mod Y. 50964 notes in FL's demo projects have this size.
"""

from __future__ import annotations

import struct

from . import arrange, flfile

PATTERN, NOTES = 65, 224
NOTE = 24
SLIDE = 0x0008
FIELDS = ("pos", "flags", "channel", "len", "key", "group", "fine", "u17", "release", "color", "pan", "vel_raw",
          "mod_x", "mod_y")
FMT = "<IHHIHHBBBBBBBB"
assert struct.calcsize(FMT) == NOTE


def decode(v: bytes) -> list[dict]:
    out = []
    for o in range(0, len(v) - NOTE + 1, NOTE):
        n = dict(zip(FIELDS, struct.unpack_from(FMT, v, o)))
        n["slide"] = bool(n["flags"] & SLIDE)
        out.append(n)
    return out


def encode(notes: list[dict]) -> bytes:
    out = bytearray()
    for n in notes:
        flags = (n["flags"] | SLIDE) if n.get("slide") else (n["flags"] & ~SLIDE)
        out += struct.pack(FMT, *[flags if f == "flags" else int(n[f]) for f in FIELDS])
    return bytes(out)


def patterns(flp: bytes) -> dict[int, list[dict]]:
    """{pattern: notes} (ticks, raw fields)."""
    pat, out = None, {}
    for e, v in flfile.events(flfile.split(flp)[1]):
        if e == PATTERN:
            pat = int.from_bytes(v, "little")
        elif e == NOTES and pat is not None:
            out.setdefault(pat, []).extend(decode(v))
    return out


def ppq(flp: bytes) -> int:
    return struct.unpack_from("<H", flp, 12)[0]


def song_notes(flp: bytes, channel: int) -> list[dict]:
    """A channel's notes as the song plays them: [{pos, len (beats, from the song's start), key, vel (0..1),
    pattern}] from every pattern clip on the first arrangement (clipped to the clip's length)."""
    q = ppq(flp)
    pats = patterns(flp)
    items = []
    for e, v in flfile.events(flfile.split(flp)[1]):
        if e == arrange.PLAYLIST:
            items = arrange.items_of(v)
            break
    out = []
    for it in items:
        if "pattern" not in it:
            continue
        for n in pats.get(it["pattern"], []):
            if n["channel"] != channel or n["pos"] >= it["length"]:
                continue
            ln = min(n["len"], it["length"] - n["pos"])
            out.append({"pos": (it["tick"] + n["pos"]) / q, "len": ln / q, "key": n["key"],
                        "vel": n["vel_raw"] / 128.0, "pattern": it["pattern"]})
    return sorted(out, key=lambda n: (n["pos"], n["key"]))


def edit(flp: bytes, pattern: int, channel: int, change) -> tuple[bytes, int]:
    """Run change(note) on each note of `channel` in `pattern` (raw fields; set note["slide"], "release",
    "fine", "mod_x", "mod_y", "pan", "vel_raw" ...); returns the new file and how many notes changed."""
    header, data = flfile.split(flp)
    evs = list(flfile.events(data))
    pat, changed = None, 0
    for k, (e, v) in enumerate(evs):
        if e == PATTERN:
            pat = int.from_bytes(v, "little")
        elif e == NOTES and pat == pattern:
            notes = decode(v)
            for n in notes:
                if n["channel"] == channel:
                    before = dict(n)
                    change(n)
                    changed += n != before
            evs[k] = (e, encode(notes))
    return flfile.join(header, b"".join(flfile.encode(e, v) for e, v in evs)), changed
