"""The adapter lab: tools to learn how a VST stores its sounds, the way the JV-1080 adapter was made.

  capture CHANNEL LABEL   save the open project, keep the channel's VST state and its parameter values
                          (~/.cache/flbridge/lab/<plugin>/<label>.{bin,json})
  diff A B                what changed between two captures: the state's format (FXP/FXB, JUCE/XML, zlib,
                          u32 records), the changed byte runs read as numbers, changed XML attributes, and the
                          parameters FL sees change
  find TEXT [PATH...]     where a sound's name appears in files (bank files, presets, an install folder): ASCII
                          and UTF-16, case ignored, with the spacing between hits in a file (a bank's record size)
  locate A B PATH...      search the bytes that changed from A to B (and, for record states, the changed values
                          as a byte string) in bank files: a constant state-offset - file-offset is a layout
  try TEMPLATE LAYOUT FILE:OFF CHANNEL
                          build a state from a capture (the template) with a bank record's values written in by
                          a learned layout, as a preset, and load it on CHANNEL: an adapter before its code
  learn A=FILE:OFF B=FILE:OFF ... [--size N]
                          for a record state: pair each capture with the bank record its sound came from (find
                          gives the offsets), and find, for every key, the record offset and encoding (byte,
                          7-bit pair, nibbles, u16) that reproduce its value in all pairs: a layout like
                          jv1080_layout.json; more pairs make fewer keys ambiguous

Capturing saves the open project (FL can't hand a plugin's state over otherwise): use a scratch project, e.g.
`flbridge arrange new adapter-lab`. FL saves only a modified project, so a capture first nudges the tempo and
puts it back.
"""

from __future__ import annotations

import json
import os
import re
import struct
import time
import zlib
from pathlib import Path

from .. import client, flfile
from . import params as pm

LAB = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "flbridge/lab"


class LabError(Exception):
    pass


def _ok(op: str, **args):
    r = client.call(op, **args)
    if not r.get("ok"):
        raise LabError(f"{op}: {r.get('err')}")
    return r["ret"]


def _ev(src: str):
    r = client.request({"op": "eval", "main": True, "src": "_=" + src})
    if not r.get("ok"):
        raise LabError(f"FL: {r.get('err')}")
    return r.get("ret")


# ------------------------------------------------------------------ capture

def capture(channel: int, label: str) -> dict:
    from .. import arrange

    info = _ok("plugins.info", channel=channel)
    plugin = info["name"]
    same = [c for c in range(_ev("channels.channelCount(1)"))
            if _ev(f"plugins.isValid({c}, -1, True) and plugins.getPluginName({c}, -1, False, True)") == plugin]
    if channel not in same:
        raise LabError(f"channel {channel} isn't a {plugin}")
    if arrange.fl_untitled():
        raise LabError(arrange.UNTITLED)
    snapshot = pm.all_params(channel)
    tempo = _ok("transport.get")["tempo"]
    _ok("tempo.set", bpm=tempo + 1)
    _ok("tempo.set", bpm=tempo)
    t = time.time()
    _ev("transport.globalTransport(midi.FPT_Save, 1)")
    time.sleep(1.5)
    path = arrange.project_path(saved_since=t)
    if path.stat().st_mtime < t - 1:
        raise LabError(f"FL didn't write {path.name} (a dialog open in FL? look with cc-win list)")
    states = flfile.find_vst_states(path.read_bytes(), plugin)
    if len(states) != len(same):
        raise LabError(f"{len(states)} {plugin} states in {path.name} for {len(same)} channels: can't tell which")
    state = states[same.index(channel)]
    d = LAB / _safe(plugin)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{_safe(label)}.bin").write_bytes(state)
    meta = {"plugin": plugin, "label": label, "channel": channel, "project": str(path), "time": time.time(),
            "size": len(state), "format": describe(state)["format"],
            "params": {p["name"]: [p["value"], p["text"]] for p in snapshot}}
    (d / f"{_safe(label)}.json").write_text(json.dumps(meta, indent=1))
    return {k: v for k, v in meta.items() if k != "params"} | {"params": len(snapshot), "file": str(d / f"{_safe(label)}.bin")}


def _safe(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")


def captures(plugin: str | None = None) -> list[dict]:
    out = []
    for j in sorted(LAB.glob(f"{_safe(plugin) if plugin else '*'}/*.json")):
        m = json.loads(j.read_text())
        out.append({"plugin": m["plugin"], "label": m["label"], "size": m["size"], "format": m["format"],
                    "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(m["time"]))})
    return out


def load_capture(ref: str) -> tuple[bytes, dict]:
    """'label' (unique across plugins), 'plugin/label', or a file path (any state blob)."""
    p = Path(ref)
    if p.is_file():
        return p.read_bytes(), {"label": p.name, "params": {}}
    plugin, _, label = ref.rpartition("/")
    hits = sorted(LAB.glob(f"{_safe(plugin) if plugin else '*'}/{_safe(label)}.bin"))
    if len(hits) != 1:
        raise LabError(f"{len(hits)} captures called {ref!r}" + (": use plugin/label" if hits else ""))
    return hits[0].read_bytes(), json.loads(hits[0].with_suffix(".json").read_text())


# ------------------------------------------------------------------ formats

def describe(b: bytes) -> dict:
    """What a state looks like: FXP/FXB ('CcnK'), JUCE ('VC2!' + XML), XML, zlib, u32 key/value records, or
    opaque. Returns {"format", ...details, "body": the inner bytes worth diffing}."""
    if b[:4] == b"CcnK" and len(b) >= 60:
        magic = b[8:12].decode("latin-1")
        fx_id = b[16:20].decode("latin-1")
        out = {"format": f"fxp/fxb ({magic})", "plugin_id": fx_id, "version": struct.unpack(">i", b[20:24])[0]}
        if magic in ("FPCh", "FxCk"):
            out["program"] = b[28:56].split(b"\0")[0].decode("latin-1")
        if magic == "FPCh":
            size = struct.unpack(">i", b[56:60])[0]
            out["body"] = b[60:60 + size]
            inner = describe(out["body"])
            if inner["format"] != "opaque":
                out["inner"] = inner["format"]
                out["body"] = inner.get("body", out["body"])
        elif magic == "FBCh":
            size = struct.unpack(">i", b[152:156])[0] if len(b) >= 156 else 0
            out["body"] = b[156:156 + size]
        return out
    if b[:4] == b"VC2!":
        size = struct.unpack("<I", b[4:8])[0]
        return {"format": "juce (VC2! xml)", "body": b[8:8 + size]}
    s = b.lstrip()[:5]
    if s.startswith(b"<?xml") or s.startswith(b"<"):
        return {"format": "xml", "body": b}
    x = b.find(b"<?xml", 0, 1024)  # behind a small binary header (FL's VST3 wrapper puts ~100 bytes first)
    if x > 0:
        end = b.rfind(b">")
        return {"format": f"xml at byte {x}", "header": b[:x], "body": b[x:end + 1], "after": b[end + 1:]}
    for off in (0, 4, 8):
        if len(b) > off + 2 and b[off] == 0x78 and b[off + 1] in (0x01, 0x5E, 0x9C, 0xDA):
            try:
                body = zlib.decompress(b[off:])
                inner = describe(body)
                return {"format": f"zlib at {off}" + (f" > {inner['format']}" if inner["format"] != "opaque" else ""),
                        "body": inner.get("body", body)}
            except zlib.error:
                pass
    rec = _record_layout(b)
    if rec:
        return {"format": f"u32 key/value records ({rec[0]}, from byte {rec[1]})", "records": rec, "body": b}
    return {"format": "opaque", "body": b}


def _record_layout(b: bytes) -> tuple[str, int] | None:
    """Big- or little-endian (u32 key, u32 value) records: at the right alignment, consecutive keys mostly step
    up by a little (other alignments can rise too, but in big jumps). The best-scoring alignment, if good."""
    best = None
    for endian in (">", "<"):
        for start in range(0, 8):
            n = (len(b) - start) // 8
            if n < 32:
                continue
            keys = [struct.unpack_from(endian + "I", b, start + 8 * i)[0] for i in range(min(n, 400))]
            small = sum(1 for x, y in zip(keys, keys[1:]) if 0 < y - x <= 64) / (len(keys) - 1)
            if small > 0.8 and (best is None or small > best[0]):
                best = (small, "big-endian" if endian == ">" else "little-endian", start)
    return (best[1], best[2]) if best else None


# ------------------------------------------------------------------ diff

def runs(a: bytes, b: bytes, gap: int = 3) -> list[tuple[int, int]]:
    """Changed byte ranges [start, end) between equal-length blobs, merged across gaps of `gap` bytes."""
    out: list[list[int]] = []
    for i in range(min(len(a), len(b))):
        if a[i] != b[i]:
            if out and i - out[-1][1] <= gap:
                out[-1][1] = i + 1
            else:
                out.append([i, i + 1])
    return [(s, e) for s, e in out]


def _readings(blob: bytes, start: int) -> dict:
    """The aligned 4-byte word at `start` read several ways."""
    w = start - start % 4
    word = blob[w:w + 4]
    if len(word) < 4:
        return {}
    r = {"word_at": w, "u32le": struct.unpack("<I", word)[0], "u32be": struct.unpack(">I", word)[0]}
    for name, fmt in (("f32le", "<f"), ("f32be", ">f")):
        v = struct.unpack(fmt, word)[0]
        if v == v and 1e-6 < abs(v) < 1e7:
            r[name] = round(v, 6)
    return r


def _xml_attrs(b: bytes) -> dict[str, str]:
    text = b.decode("utf-8", "replace")
    out, path = {}, []
    for m in re.finditer(r"<(/?)([\w:.-]+)([^>]*?)(/?)>", text):
        close, tag, attrs, selfclose = m.groups()
        if close:
            path = path[:-1]
            continue
        path.append(tag)
        for a in re.finditer(r'([\w:.-]+)="([^"]*)"', attrs):
            key = "/".join(path) + "@" + a.group(1)
            while key in out:
                key += "'"
            out[key] = a.group(2)
        if selfclose:
            path = path[:-1]
    return out


def diff(ref_a: str, ref_b: str, limit: int = 40) -> dict:
    a, ma = load_capture(ref_a)
    b, mb = load_capture(ref_b)
    da, db_ = describe(a), describe(b)
    out = {"a": {"label": ma["label"], "size": len(a), "format": da["format"]},
           "b": {"label": mb["label"], "size": len(b), "format": db_["format"]}}
    for k in ("program", "plugin_id"):
        if k in da or k in db_:
            out[k] = [da.get(k), db_.get(k)]
    ba, bb = da.get("body", a), db_.get("body", b)
    if "xml" in da["format"] or "xml" in out["a"]["format"] or ba.lstrip()[:1] == b"<":
        xa, xb = _xml_attrs(ba), _xml_attrs(bb)
        changed = {k: [xa.get(k), xb.get(k)] for k in sorted(set(xa) | set(xb)) if xa.get(k) != xb.get(k)}
        out["xml"] = {"attributes": len(xa), "changed": len(changed), "first": dict(list(changed.items())[:limit])}
    if len(ba) != len(bb):
        out["note"] = f"sizes differ ({len(ba)} vs {len(bb)} bytes): byte runs are compared up to the shorter"
    rs = runs(ba, bb)
    out["changed_bytes"] = sum(e - s for s, e in rs)
    out["runs"] = len(rs)
    shown = []
    for s, e in rs[:limit]:
        shown.append({"at": s, "len": e - s, "a": ba[s:min(e, s + 16)].hex(" "), "b": bb[s:min(e, s + 16)].hex(" "),
                      "text_b": _printable(bb[s:min(e, s + 32)]), "read_a": _readings(ba, s), "read_b": _readings(bb, s)})
    out["first_runs"] = shown
    if "records" in da:
        endian, start = da["records"]
        f = ">II" if endian == "big-endian" else "<II"
        recs_a = {struct.unpack_from(f, ba, o)[0]: struct.unpack_from(f, ba, o)[1] for o in range(start, len(ba) - 7, 8)}
        recs_b = {struct.unpack_from(f, bb, o)[0]: struct.unpack_from(f, bb, o)[1] for o in range(start, len(bb) - 7, 8)}
        ch = sorted(k for k in set(recs_a) | set(recs_b) if recs_a.get(k) != recs_b.get(k))
        groups: dict[str, int] = {}
        for k in ch:
            groups[f"{k >> 16:04x}"] = groups.get(f"{k >> 16:04x}", 0) + 1
        out["records"] = {"changed": len(ch), "by_group": groups,
                          "first": [[f"{k >> 16:04x}:{k & 0xFFFF:04x}", recs_a.get(k), recs_b.get(k)] for k in ch[:limit]]}
    pa, pb = ma.get("params", {}), mb.get("params", {})
    if pa and pb:
        moved = {n: [pa[n][1], pb[n][1]] for n in pa if n in pb and pa[n][0] != pb[n][0]}
        out["params"] = {"changed": len(moved), "first": dict(list(moved.items())[:limit])}
    return out


def _printable(b: bytes) -> str:
    return "".join(chr(c) if 32 <= c < 127 else "." for c in b)


# ------------------------------------------------------------------ find and locate

def _files(paths: list[str | Path]) -> list[Path]:
    out = []
    for p in map(Path, paths):
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out += [f for f in sorted(p.rglob("*")) if f.is_file() and f.stat().st_size < 256 << 20]
    return out


def find_text(text: str, paths: list[str | Path], limit: int = 50) -> list[dict]:
    """Where `text` appears (ASCII or UTF-16LE, case ignored) in the files under `paths`."""
    if not text.strip():
        raise LabError("find: nothing to search for")
    pats = [(re.compile(re.escape(text.encode("latin-1", "replace")), re.I), "ascii"),
            (re.compile(re.escape(text.encode("utf-16-le")), re.I), "utf-16")]
    out = []
    for f in _files(paths):
        try:
            data = f.read_bytes()
        except OSError:
            continue
        for pat, enc in pats:
            hits = [m.start() for m in pat.finditer(data)]
            if hits:
                gaps = [y - x for x, y in zip(hits, hits[1:])]
                out.append({"file": str(f), "encoding": enc, "hits": len(hits), "offsets": hits[:8],
                            "size": len(data), "context": _printable(data[max(0, hits[0] - 16):hits[0] + 48]),
                            "spacing": sorted(set(gaps))[:4] if gaps else None})
        if len(out) >= limit:
            break
    return out


def locate(ref_a: str, ref_b: str, paths: list[str | Path], min_len: int = 4) -> dict:
    """Search what changed from A to B in the files under `paths`. For each run of new bytes (and, in a record
    state, the changed values as one byte string), the files and offsets holding it; a shift (state offset -
    file offset) shared by many runs means the state copies that file's record."""
    a, _ = load_capture(ref_a)
    b, _ = load_capture(ref_b)
    da = describe(a)
    ba, bb = da.get("body", a), describe(b).get("body", b)
    needles = [(s, bb[s:e]) for s, e in runs(ba, bb, gap=0) if e - s >= min_len]
    if "records" in da:
        endian, start = da["records"]
        f = ">II" if endian == "big-endian" else "<II"
        vals = bytes(struct.unpack_from(f, bb, o)[1] & 0xFF for o in range(start, len(bb) - 7, 8)
                     if struct.unpack_from(f, ba, o)[1] != struct.unpack_from(f, bb, o)[1])
        for k in range(0, max(0, len(vals) - 7), 8):
            needles.append((-1, vals[k:k + 8]))
    found, shifts = [], {}
    for f in _files(paths):
        data = f.read_bytes()
        for at, needle in needles:
            j = data.find(needle)
            if j >= 0:
                found.append({"file": str(f), "state_at": at, "file_at": j, "len": len(needle)})
                if at >= 0:
                    key = (str(f), at - j)
                    shifts[key] = shifts.get(key, 0) + 1
    best = sorted(shifts.items(), key=lambda kv: -kv[1])[:5]
    return {"needles": len(needles), "found": found[:60],
            "shifts": [{"file": k[0], "state_minus_file": k[1], "runs": n} for k, n in best]}


# ------------------------------------------------------------------ learn (record states)

ENCODINGS = {
    "1": (1, lambda r, o: r[o]),
    "2n": (2, lambda r, o: r[o] << 7 | r[o + 1]),  # two 7-bit bytes (MIDI style)
    "2": (2, lambda r, o: (r[o] & 0xF) << 4 | (r[o + 1] & 0xF)),  # nibbles, high first
    "4": (4, lambda r, o: (r[o] & 0xF) << 12 | (r[o + 1] & 0xF) << 8 | (r[o + 2] & 0xF) << 4 | (r[o + 3] & 0xF)),
    "u16be": (2, lambda r, o: r[o] << 8 | r[o + 1]),
    "u16le": (2, lambda r, o: r[o] | r[o + 1] << 8),
}


def _record_values(state: bytes) -> dict[int, int]:
    d = describe(state)
    if "records" not in d:
        raise LabError(f"learn needs a record state; this one is {d['format']}")
    endian, start = d["records"]
    f = ">II" if endian == "big-endian" else "<II"
    return {struct.unpack_from(f, state, o)[0]: struct.unpack_from(f, state, o)[1] for o in range(start, len(state) - 7, 8)}


def learn(pairs: list[tuple[str, str, int]], size: int = 32768, keys: list[int] | None = None) -> dict:
    """pairs: (capture, bank file, record offset). For each key that differs between captures (or `keys`), the
    (offset, encoding) choices that give its value in every pair. Keys with one choice form the layout."""
    if len(pairs) < 2:
        raise LabError("learn needs two captures at least, of different sounds")
    vals, recs = [], []
    for ref, path, off in pairs:
        vals.append(_record_values(load_capture(ref)[0]))
        recs.append(Path(path).read_bytes()[off:off + size])
    common = set(vals[0]).intersection(*vals[1:])
    if keys is None:
        keys = sorted(k for k in common if len({v[k] for v in vals}) > 1)
    # for each pair and encoding: value -> offsets in that record
    index = []
    for rec in recs:
        per = {}
        for name, (width, read) in ENCODINGS.items():
            m: dict[int, list[int]] = {}
            for o in range(0, len(rec) - width + 1):
                m.setdefault(read(rec, o), []).append(o)
            per[name] = m
        index.append(per)
    layout, ambiguous, missing = [], {}, []
    for k in keys:
        choices = []
        for name in ENCODINGS:
            offs = set(index[0][name].get(vals[0][k], ()))
            for i in range(1, len(pairs)):
                offs &= set(index[i][name].get(vals[i][k], ()))
                if not offs:
                    break
            choices += [(o, name) for o in sorted(offs)]
        key = f"{k:08x}"
        if len(choices) == 1:
            layout.append(f"{key} {choices[0][0]} {choices[0][1]}")
        elif choices:
            ambiguous[key] = [f"{o} {e}" for o, e in choices]
        else:
            missing.append(key)
    inferred = _by_neighbours(layout, ambiguous)
    layout = sorted(layout + inferred)
    present = sorted(set(vals[0]))
    filled = _interpolate(layout, present, recs, vals)
    layout = sorted(layout + filled)
    return {"keys": len(keys), "learned": len(layout), "inferred": len(inferred), "interpolated": len(filled),
            "ambiguous": len(ambiguous),
            "missing": len(missing), "layout": layout, "ambiguous_keys": dict(list(ambiguous.items())[:30]), "missing_keys": missing[:30]}


def _by_neighbours(layout: list[str], ambiguous: dict[str, list[str]]) -> list[str]:
    """Settle ambiguous keys from their neighbours: a record lays a group's keys out in key order, so a key's
    offset lies between those of the nearest settled keys before and after it in the same group. Takes the one
    candidate in that window (repeats while that settles more). Removes the settled keys from `ambiguous`."""
    known = {int(l.split()[0], 16): int(l.split()[1]) for l in layout}
    out = []
    changed = True
    while changed:
        changed = False
        for key in sorted(ambiguous):
            k = int(key, 16)
            group = [g for g in known if g >> 16 == k >> 16]
            before = [known[g] for g in group if g < k]
            after = [known[g] for g in group if g > k]
            lo = max(before, default=None)
            hi = min(after, default=None)
            if lo is None and hi is None:
                continue
            fits = [c for c in ambiguous[key] if (lo is None or int(c.split()[0]) > lo)
                    and (hi is None or int(c.split()[0]) < hi)]
            if len(fits) == 1 and lo is not None and hi is not None:
                out.append(f"{key} {fits[0]}")
                known[k] = int(fits[0].split()[0])
                del ambiguous[key]
                changed = True
    return out


def save_layout(learned: dict, path: str | Path, size: int) -> Path:
    path = Path(path)
    path.write_text(json.dumps({"record": {"size": size}, "keys": learned["layout"]}, indent=0))
    return path


def build_state(template: bytes, layout: dict, record: bytes) -> tuple[bytes, int]:
    """The template with each layout key's value read from `record`. Returns (state, keys written)."""
    d = describe(template)
    if "records" not in d:
        raise LabError(f"the template isn't a record state ({d['format']})")
    endian, start = d["records"]
    f = ">II" if endian == "big-endian" else "<II"
    at = {struct.unpack_from(f, template, o)[0]: o for o in range(start, len(template) - 7, 8)}
    st = bytearray(template)
    n = 0
    for entry in layout["keys"]:
        key, off, enc = entry.split()
        o = at.get(int(key, 16))
        if o is None:
            continue
        width, read = ENCODINGS[enc]
        struct.pack_into(f[0] + "I", st, o + 4, read(record, int(off)))
        n += 1
    return bytes(st), n


def try_layout(template_ref: str, layout_path: str, bank: str, offset: int, channel: int) -> dict:
    """Build, write as a preset (next to the FL script, under presets/lab/), load on `channel`."""
    import hashlib

    from .. import arrange
    from ..install import default_prefix, hardware_dir, user_data

    template, meta = load_capture(template_ref)
    layout = json.loads(Path(layout_path).read_text())
    size = layout.get("record", {}).get("size", 32768)
    record = Path(bank).read_bytes()[offset:offset + size]
    state, n = build_state(template, layout, record)
    plugin = meta.get("plugin") or _ok("plugins.info", channel=channel)["name"]
    prefix = default_prefix()
    db = user_data(prefix) / "Image-Line/FL Studio/Presets/Plugin database/Installed"
    base = next(iter(sorted(db.rglob(f"{plugin}.fst"))), None)
    if base is None:
        raise LabError(f"FL hasn't registered {plugin} (Options > Manage plugins > Find installed plugins)")
    data = flfile.with_state(base.read_bytes(), state)
    rel = f"presets/lab/{_safe(plugin)}/{hashlib.sha1(data).hexdigest()[:10]}/{Path(bank).stem}-{offset}.fst"
    dest = hardware_dir(prefix) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    r = client.call("plugins.load", channel=channel, path=arrange.windows_path(dest, prefix))
    if not r.get("ok"):
        raise LabError(r.get("err", "FL refused the preset"))
    return {"plugin": plugin, "keys_written": n, "preset": str(dest), "channel": channel}


def _interpolate(layout: list[str], present: list[int], recs: list[bytes], vals: list[dict]) -> list[str]:
    """Fill the keys between two learned ones of a group when the two share an encoding and sit exactly
    (key distance x width) apart: the keys between them step through the record the same way. A filled key is
    kept only if its value checks out in every capture, under that encoding only (a constant key is tested,
    not assumed; if a byte and a nibble pair both fit, more captures decide)."""
    learned = sorted((int(l.split()[0], 16), int(l.split()[1]), l.split()[2]) for l in layout)
    have = {k for k, _o, _e in learned}
    out = []
    for (k1, o1, e1), (k2, o2, e2) in zip(learned, learned[1:]):
        if k1 >> 16 != k2 >> 16 or e1 != e2 or k2 - k1 < 2:
            continue
        width = ENCODINGS[e1][0]
        if o2 - o1 != (k2 - k1) * width:
            continue
        for k in range(k1 + 1, k2):
            if k in have or k not in present:
                continue
            o = o1 + (k - k1) * width
            read = ENCODINGS[e1][1]
            fits = [name for name, (w, rd) in ENCODINGS.items()
                    if all(o + w <= len(r) and rd(r, o) == v.get(k) for r, v in zip(recs, vals))]
            if fits == [e1]:  # another encoding at the same place fits as well: leave it to more captures
                out.append(f"{k:08x} {o} {e1}")
    return out
