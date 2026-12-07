"""Automation clips: any parameter FL can automate, moved over time, written into the project.

FL's script and plugin APIs can't make an automation clip, so this edits the saved .flp and reopens it (like
`arrange`). In the file (FL 26) an automation clip is:

- a channel of type 5 in the channel list (events 64 new channel, 21 type, 203 name, ...) holding event 234,
  its points: a 21-byte head (the point count at byte 17), then 24 bytes a point (f64 beats since the previous
  point, f64 value 0..1, f32 tension, u32 kind), then a 112-byte tail;
- a link, event 227 (after the patterns, before the channels): u16 0, u16 the clip's channel, u32 0, u32 the
  target's REC event id (the id FL's script API uses: `channels.getRecEventId(ch) + midi.REC_Chan_Pitch`, ...),
  u32 8, u32 469;
- playlist items whose index is the clip's channel (pattern clips use 0x5000 + pattern).

1079 of the 1081 clips in FL's demo projects have this layout. A new clip channel is a copy of a clip channel
from FL's own demo projects (cached), renamed, with new points. A clip flbridge made before (found by name) is
updated in place: new points, new target, its playlist items replaced.

Values are FL's normalized 0..1 for the target (channel pitch: 0.5 = no bend, 0/1 = minus/plus the channel's
pitch range; volumes: FL's fader curve).
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

from . import arrange, flfile
from .install import default_prefix, fl_program_dir

NEW_CHANNEL, CHANNEL_TYPE, CHANNEL_NAME, POINTS, LINK, LINK_HEAD = 64, 21, 203, 234, 227, 226
ARRANGEMENT, PLAYLIST = arrange.ARRANGEMENT, arrange.PLAYLIST
CLIP_TYPE = 5
HEAD, POINT, TAIL = 21, 24, 112
LINK_TAIL = struct.pack("<II", 8, 469)
KIND_FIRST, KIND_CURVE = 0, 0x02000000  # what FL writes for a first point / a single-curve point
TEMPLATE_CACHE = arrange.CACHE / "automation-channel.bin"


class AutomationError(Exception):
    pass


# --- file layout ---------------------------------------------------------------------------------------------

def _channels(evs: list[tuple[int, bytes]]) -> list[tuple[int, int, int]]:
    """(index, first event, end event) of each channel block. A block runs to the next channel, or for the last
    channel to the first arrangement."""
    starts = [n for n, (e, _) in enumerate(evs) if e == NEW_CHANNEL]
    if not starts:
        return []
    end = next((n for n in range(starts[-1], len(evs)) if evs[n][0] == ARRANGEMENT), len(evs))
    bounds = starts[1:] + [end]
    return [(int.from_bytes(evs[s][1], "little"), s, b) for s, b in zip(starts, bounds)]


def _value(evs, s, b, eid):
    return next((v for e, v in evs[s:b] if e == eid), None)


def _name(v: bytes | None) -> str:
    return v.decode("utf-16-le", "replace").rstrip("\0") if v else ""


def points_data(points: list[tuple], template: bytes) -> bytes:
    """Event 234 for `points` [(beat, value[, tension])] (beats from the clip's start, increasing), with the head
    and tail of `template` (an event 234 FL wrote)."""
    n = struct.unpack_from("<I", template, 17)[0]
    if len(template) != HEAD + POINT * n + TAIL:
        raise AutomationError("the template clip has an unknown layout")
    if not points:
        raise AutomationError("a clip needs at least one point")
    out, prev = bytearray(template[:17] + struct.pack("<I", len(points))), 0.0
    for k, p in enumerate(points):
        beat, value = float(p[0]), float(p[1])
        tension = float(p[2]) if len(p) > 2 else 0.0
        if beat < prev - 1e-9:
            raise AutomationError(f"points must be in time order (beat {beat} after {prev})")
        out += struct.pack("<ddfI", beat - prev if k else beat, min(1.0, max(0.0, value)), tension,
                           KIND_FIRST if k == 0 else KIND_CURVE)
        prev = beat
    return bytes(out + template[HEAD + POINT * n:])


def read_points(v: bytes) -> list[tuple[float, float, float]]:
    n = struct.unpack_from("<I", v, 17)[0]
    out, t = [], 0.0
    for k in range(n):
        d, value, tension, _ = struct.unpack_from("<ddfI", v, HEAD + POINT * k)
        t += d
        out.append((t, value, tension))
    return out


def link(channel: int, rec: int) -> bytes:
    return struct.pack("<HHII", 0, channel, 0, rec & 0xFFFFFFFF) + LINK_TAIL


def template(prefix: Path | None = None) -> list[tuple[int, bytes]]:
    """The events of an automation clip channel FL wrote, from FL's demo projects (cached)."""
    if TEMPLATE_CACHE.exists():
        return list(flfile.events(TEMPLATE_CACHE.read_bytes()))
    fl = fl_program_dir(prefix or default_prefix())
    demos = sorted((fl / "Data/Demo projects").rglob("*.flp")) if fl else []
    if os.environ.get("FLBRIDGE_AUTOMATION_TEMPLATE"):
        demos.insert(0, Path(os.environ["FLBRIDGE_AUTOMATION_TEMPLATE"]))
    for f in demos:
        try:
            evs = list(flfile.events(flfile.split(f.read_bytes())[1]))
        except (ValueError, IndexError):
            continue
        for _, s, b in _channels(evs):
            block = evs[s:b]
            t, pts = _value(evs, s, b, CHANNEL_TYPE), _value(evs, s, b, POINTS)
            if t and t[0] == CLIP_TYPE and pts and len(pts) == HEAD + POINT * struct.unpack_from("<I", pts, 17)[0] \
                    + TAIL and {e for e, _ in block} <= {*_TEMPLATE_EVENTS}:
                TEMPLATE_CACHE.parent.mkdir(parents=True, exist_ok=True)
                TEMPLATE_CACHE.write_bytes(b"".join(flfile.encode(e, v) for e, v in block))
                return block
    raise AutomationError("no automation clip found in FL's demo projects to copy (set FLBRIDGE_AUTOMATION_TEMPLATE "
                          "to an .flp that has one)")


# the events of a plain clip channel (no sample, no plugin): a template with others is skipped
_TEMPLATE_EVENTS = (64, 21, 201, 212, 203, 155, 128, 41, 0, 209, 138, 139, 89, 97, 48, 69, 86, 71, 83, 74, 75, 76,
                    85, 131, 70, 104, 50, 219, 229, 221, 215, 132, 144, 145, 234, 32, 228, 218, 143, 20, 170, 51)


def edit(flp: bytes, clips: list[dict], tmpl: list[tuple[int, bytes]]) -> tuple[bytes, list[dict]]:
    """Write automation clips into an .flp. clips: [{name, rec (target REC event id), points [(beat, value[,
    tension])], items [{track, tick, length}]}]. A clip channel with that name is reused. Returns the new file and
    [{name, channel, new}]."""
    header, data = flfile.split(flp)
    evs = list(flfile.events(data))
    if not any(e == ARRANGEMENT for e, _ in evs):
        raise AutomationError("no arrangement in the project")
    chans = _channels(evs)
    tpl_points = next(v for e, v in tmpl if e == POINTS)
    done = []
    for c in clips:
        name = str(c["name"])
        chans = _channels(evs)
        found = [(i, s, b) for i, s, b in chans
                 if (_value(evs, s, b, CHANNEL_TYPE) or b"\0")[0] == CLIP_TYPE
                 and _name(_value(evs, s, b, CHANNEL_NAME)) == name]
        data_v = points_data(c["points"], tpl_points)
        if found:
            idx, s, b = found[0]
            at = next(n for n in range(s, b) if evs[n][0] == POINTS)
            evs[at] = (POINTS, data_v)
            new = False
        else:
            idx = max((i for i, _, _ in chans), default=-1) + 1
            block = []
            for e, v in tmpl:
                if e == NEW_CHANNEL:
                    v = struct.pack("<H", idx)
                elif e == CHANNEL_NAME:
                    v = (name + "\0").encode("utf-16-le")
                elif e == POINTS:
                    v = data_v
                block.append((e, v))
            end = chans[-1][2] if chans else next(n for n, (e, _) in enumerate(evs) if e == ARRANGEMENT)
            evs[end:end] = block
            new = True
        # the link: replace this channel's, or add one after the others (before the first channel)
        links = [n for n, (e, v) in enumerate(evs) if e == LINK and struct.unpack_from("<H", v, 2)[0] == idx]
        lv = link(idx, int(c["rec"]))
        if links:
            evs[links[0]] = (LINK, lv)
            for n in reversed(links[1:]):
                del evs[n]
        else:
            first_chan = next(n for n, (e, _) in enumerate(evs) if e == NEW_CHANNEL)
            evs.insert(first_chan, (LINK, lv))
        # playlist: drop this clip's items, add the new ones
        first = next(n for n, (e, _) in enumerate(evs) if e == ARRANGEMENT)
        stop = next((n for n in range(first + 1, len(evs)) if evs[n][0] == ARRANGEMENT), len(evs))
        at = next((n for n in range(first, stop) if evs[n][0] == PLAYLIST), None)
        if at is None:
            at = first + 1
            while at < stop and evs[at][0] in (241, 36):
                at += 1
            evs.insert(at, (PLAYLIST, b""))
        v = evs[at][1]
        kept = b"".join(v[o:o + arrange.ITEM_SIZE] for o in range(0, len(v), arrange.ITEM_SIZE)
                        if struct.unpack_from("<HH", v, o + 4) != (arrange.BASE, idx))
        new_items = b"".join(arrange.channel_item(idx, int(it["track"]), int(it["tick"]), int(it["length"]))
                             for it in c.get("items", []))
        evs[at] = (PLAYLIST, kept + new_items)
        done.append({"name": name, "channel": idx, "new": new})
    count = len(_channels(evs))
    header = bytearray(header)
    struct.pack_into("<H", header, 10, count)  # FLhd: format, channel count, ppq
    return flfile.join(bytes(header), b"".join(flfile.encode(e, v) for e, v in evs)), done


def clips_in(flp: bytes) -> list[dict]:
    """The automation clips of an .flp: [{channel, name, rec, points}]."""
    evs = list(flfile.events(flfile.split(flp)[1]))
    recs = {}
    for e, v in evs:
        if e == LINK and len(v) >= 12:
            recs.setdefault(struct.unpack_from("<H", v, 2)[0], struct.unpack_from("<I", v, 8)[0])
    out = []
    for i, s, b in _channels(evs):
        t = _value(evs, s, b, CHANNEL_TYPE)
        if t and t[0] == CLIP_TYPE:
            pts = _value(evs, s, b, POINTS)
            out.append({"channel": i, "name": _name(_value(evs, s, b, CHANNEL_NAME)), "rec": recs.get(i),
                        "points": read_points(pts) if pts else []})
    return out


# --- live: targets and writing --------------------------------------------------------------------------------

CHANNEL_WHAT = {"volume": "REC_Chan_Vol", "pan": "REC_Chan_Pan", "pitch": "REC_Chan_Pitch",
                "cutoff": "REC_Chan_FCut", "resonance": "REC_Chan_FRes"}
MIXER_WHAT = {"volume": "REC_Mixer_Vol", "pan": "REC_Mixer_Pan", "stereo": "REC_Mixer_SS"}
GLOBAL = {"tempo": "midi.REC_Tempo", "main volume": "midi.REC_MainVol", "main pitch": "midi.REC_MainPitch"}


def _ev(src: str):
    from . import client
    r = client.call("eval", src="_=" + src)
    if not r.get("ok"):
        raise AutomationError(r.get("err", "FL didn't answer"))
    return r["ret"]


def _channel_index(name: str) -> int:
    from . import client
    chans = client.call("channels.list")["ret"]
    if name.isdigit():
        return int(name)
    hits = [i for i, c in enumerate(chans) if c["name"].lower() == name.lower()]
    if len(hits) != 1:
        raise AutomationError(f"{len(hits)} channels named {name!r}")
    return hits[0]


def _param_index(locate: str, name: str) -> int:
    """A plugin parameter by index, exact name, "ccN" (the VST's MIDI CC N) or a unique name substring."""
    if name.isdigit():
        return int(name)
    count = _ev(f"plugins.getParamCount({locate}, -1)")
    names = _ev(f"[plugins.getParamName(i, {locate}, -1) for i in range({count})]")
    if name.lower().startswith("cc") and name[2:].isdigit():
        want = f"midi cc #{int(name[2:])}"
        hits = [i for i, n in enumerate(names) if n.lower() == want or n.lower().startswith(want + " ")]
    else:
        hits = [i for i, n in enumerate(names) if n.lower() == name.lower()] or \
               [i for i, n in enumerate(names) if name.lower() in n.lower()]
    if len(hits) != 1:
        raise AutomationError(f"{len(hits)} parameters match {name!r}" +
                              (": " + ", ".join(names[i] for i in hits[:8]) if hits else ""))
    return hits[0]


def target(spec: str) -> dict:
    """A target spec -> {rec, name (FL's), value (now, 0..1)}. Specs:
    CHANNEL:pitch|volume|pan|cutoff|resonance, CHANNEL:ccN, CHANNEL:param:NAME (CHANNEL = name or index);
    mixer:TRACK:volume|pan|stereo, mixer:TRACK:SLOT:param:NAME (an effect's parameter); tempo; main volume."""
    s = spec.strip()
    if s.lower() in GLOBAL:
        rec = _ev(GLOBAL[s.lower()])
    elif s.lower().startswith("mixer:"):
        parts = s.split(":", 4)
        track = int(parts[1])
        if len(parts) == 3 and parts[2].lower() in MIXER_WHAT:
            rec = _ev(f"mixer.getTrackPluginId({track}, 0) + midi.{MIXER_WHAT[parts[2].lower()]}")
        elif len(parts) == 5 and parts[3].lower() == "param":
            slot = int(parts[2])
            p = _param_index(f"{track}, {slot}", parts[4])
            rec = _ev(f"midi.REC_Plug_First + mixer.getTrackPluginId({track}, {slot}) + midi.REC_PluginBase + {p}")
            # FL doesn't name effect parameters' events ("Unknown event"): name it from the plugin
            name = _ev(f"'%s - %s - %s' % (mixer.getTrackName({track}), plugins.getPluginName({track}, {slot}), "
                       f"plugins.getParamName({p}, {track}, {slot}))")
            return {"rec": rec, "name": name, "value": _ev(f"mixer.getEventValue({rec})") / float(1 << 30)}
        else:
            raise AutomationError(f"bad mixer target {spec!r}: mixer:TRACK:volume|pan|stereo or "
                                  "mixer:TRACK:SLOT:param:NAME")
    else:
        chan, _, what = s.partition(":")
        ch = _channel_index(chan)
        base = _ev(f"channels.getRecEventId({ch})")
        w = what.lower()
        if w in CHANNEL_WHAT:
            rec = base + _ev(f"midi.{CHANNEL_WHAT[w]}")
        elif w.startswith("cc") and w[2:].isdigit():
            rec = base + 0x8000 + _param_index(f"{ch}", w)
        elif w.startswith("param:"):
            rec = base + 0x8000 + _param_index(f"{ch}", what[6:])
        else:
            raise AutomationError(f"bad target {spec!r}: CHANNEL:pitch|volume|pan|cutoff|resonance|ccN|param:NAME")
    name = _ev(f"mixer.getEventIDName({rec})")
    if not name or "Unknown event" in name:
        raise AutomationError(f"FL doesn't know target {spec!r} (event {rec:#x}: {name!r})")
    return {"rec": rec, "name": name, "value": _ev(f"mixer.getEventValue({rec})") / float(1 << 30)}


def pitch_range(channel: str) -> float:
    """The channel's pitch range in semitones (channel pitch automation 0..1 spans minus to plus this)."""
    return float(_ev(f"channels.getChannelPitch({_channel_index(channel)}, 2)"))


def write(clips: list[dict], prefix: Path | None = None) -> dict:
    """Write automation clips into the open project and reopen it (restarts FL). clips: [{name, target (spec,
    see `target`) or rec, points [(beat, value[, tension])], items [{track, bar (1-based) or tick, bars/beats or
    length (ticks)}]}]; an item's length defaults to the clip's last point."""
    ppq = int(_ev("general.getRecPPQ()"))
    ready = []
    for c in clips:
        rec = c.get("rec")
        if rec is None:
            rec = target(c["target"])["rec"]
        last = max(float(p[0]) for p in c["points"])
        items = []
        for it in c.get("items", []):
            tick = int(it["tick"]) if "tick" in it else int(round((float(it.get("bar", 1)) - 1) * 4 * ppq))
            if "length" in it:
                length = int(it["length"])
            elif "bars" in it:
                length = int(round(float(it["bars"]) * 4 * ppq))
            elif "beats" in it:
                length = int(round(float(it["beats"]) * ppq))
            else:
                length = max(1, int(round(last * ppq)))
            items.append({"track": int(it.get("track", 1)), "tick": tick, "length": length})
        ready.append({"name": c["name"], "rec": int(rec), "points": c["points"], "items": items})
    tmpl = template(prefix)
    n = len(ready)
    return arrange.rewrite(lambda b: edit(b, ready, tmpl), f"automation: {n} clip{'s' * (n != 1)} written", prefix)


def remove(flp: bytes, names: list[str]) -> tuple[bytes, list[str]]:
    """Delete automation clips by name: channel, link and playlist items. Only clips at the end of the channel
    list (where flbridge adds them): deleting a channel before others would renumber them, notes included."""
    header, data = flfile.split(flp)
    evs = list(flfile.events(data))
    gone = []
    for name in names:
        chans = _channels(evs)
        hit = [(i, s, b) for i, s, b in chans if (_value(evs, s, b, CHANNEL_TYPE) or b"\0")[0] == CLIP_TYPE
               and _name(_value(evs, s, b, CHANNEL_NAME)) == name]
        if not hit:
            raise AutomationError(f"no automation clip named {name!r}")
        idx, s, b = hit[0]
        if idx != max(i for i, _, _ in chans):
            raise AutomationError(f"{name!r} isn't the last channel: remove the clips after it first, or empty it")
        del evs[s:b]
        evs = [(e, v) for e, v in evs if not (e == LINK and struct.unpack_from("<H", v, 2)[0] == idx)]
        for n, (e, v) in enumerate(evs):
            if e == PLAYLIST:
                evs[n] = (e, b"".join(v[o:o + arrange.ITEM_SIZE] for o in range(0, len(v), arrange.ITEM_SIZE)
                                      if struct.unpack_from("<HH", v, o + 4) != (arrange.BASE, idx)))
        gone.append(name)
    header = bytearray(header)
    struct.pack_into("<H", header, 10, len(_channels(evs)))
    return flfile.join(bytes(header), b"".join(flfile.encode(e, v) for e, v in evs)), gone
