"""Roland Cloud JV-1080: choose any patch of its banks from flbridge.

The plugin ignores MIDI program change inside FL (FL takes them) and has no patch parameter, but its VST state is
open enough: a list of big-endian records `u32 key, u32 value` holding the selected bank/patch and a copy of the
patch's parameters, and each bank file (PR-A.bin ...) holds 128 fixed-size patch records with those same
parameters. So a patch is loaded by writing a preset (.fst) whose state is a real JV state with the patch's
parameters copied in, and loading it into a channel (FL's FHD_LoadInChannel, through the flbridge plugin).

The key -> record layout (jv1080_layout.json) was learned from states the plugin saved; see docs/adapters.md.
The template state is one the plugin saved on this machine (found in your FL files, cached in
~/.cache/flbridge/jv1080/); the bank files are read where Roland Cloud installs them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
from pathlib import Path

from .. import flfile
from ..install import default_prefix, hardware_dir, user_data

PLUGIN = "JV-1080"
LAYOUT = json.loads((Path(__file__).with_name("jv1080_layout.json")).read_text())
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "flbridge/jv1080"


class AdapterError(Exception):
    pass


def bank_dir(prefix: Path | None = None) -> Path:
    prefix = prefix or default_prefix()
    for d in (prefix / "drive_c/ProgramData/Roland Cloud/JV-1080", prefix / "drive_c/Program Files/Roland/Patch"):
        if d.is_dir():
            return d
    raise AdapterError(f"no JV-1080 banks in {prefix} (is the Roland Cloud JV-1080 installed?)")


def banks(prefix: Path | None = None) -> list[str]:
    """Installed banks in the plugin's order (its bank index), e.g. ['PR-A', ..., 'PR-E']."""
    d = bank_dir(prefix)
    names = d / "InstalledBankNames.dat"
    if names.exists():
        found = [line.split("/", 1)[-1].strip() for line in names.read_text(errors="replace").splitlines()]
        return [b for b in found if b and (d / f"{b}.bin").exists()]
    return sorted(p.stem for p in d.glob("*.bin"))


def _bank_bytes(bank: str, prefix: Path | None = None) -> bytes:
    return (bank_dir(prefix) / f"{bank}.bin").read_bytes()


def _records(data: bytes):
    head, size = LAYOUT["record"]["header"], LAYOUT["record"]["size"]
    for n in range((len(data) - head) // size):
        yield n, data[head + n * size:head + (n + 1) * size]


def patches(bank: str | None = None, match: str | None = None, prefix: Path | None = None) -> list[dict]:
    out = []
    for b in [bank] if bank else banks(prefix):
        for n, rec in _records(_bank_bytes(b, prefix)):
            name = rec[:12].decode("latin-1").rstrip()
            pid = f"{b} {n + 1:03d}"
            if match and match.lower() not in f"{pid} {name}".lower():
                continue
            out.append({"patch": pid, "bank": b, "number": n + 1, "name": name})
    return out


def find(spec: str, prefix: Path | None = None) -> dict:
    """'PR-D 005', 'PR-D:5', or a name ('D-50 EP'; must be unique)."""
    m = re.fullmatch(r"\s*([A-Za-z0-9-]+)[\s:]+(\d+)\s*", spec)
    if m and m.group(1).upper() in [b.upper() for b in banks(prefix)]:
        bank = next(b for b in banks(prefix) if b.upper() == m.group(1).upper())
        hits = [p for p in patches(bank, prefix=prefix) if p["number"] == int(m.group(2))]
    else:
        hits = [p for p in patches(prefix=prefix) if p["name"].lower() == spec.strip().lower()]
        hits = hits or patches(match=spec.strip(), prefix=prefix)
    if len(hits) != 1:
        raise AdapterError(f"{len(hits)} patches match {spec!r}" + (": " + ", ".join(
            f"{p['patch']} {p['name']}" for p in hits[:8]) if hits else ""))
    return hits[0]


# ------------------------------------------------------------------ the template state

def _search_paths(prefix: Path) -> list[Path]:
    return [p for p in (user_data(prefix), prefix / "drive_c/users") if p.is_dir()]


def template(prefix: Path | None = None, refresh: bool = False) -> bytes:
    """A JV-1080 state the plugin saved on this machine: the cached one, else the newest found in FL files."""
    cached = CACHE / "template.bin"
    if cached.exists() and not refresh:
        return cached.read_bytes()
    prefix = prefix or default_prefix()
    found = flfile.scan_vst_states(_search_paths(prefix), PLUGIN)
    ours = hardware_dir(prefix) / "presets"  # our own presets are built from a template: never use them as one
    found = [(f, s) for f, s in found if _alignment(s) is not None and ours not in f.parents]
    if not found:
        raise AdapterError("no saved JV-1080 state in your FL files yet: add the JV-1080 to a project once, save "
                           "it, then retry (only its state is reused, as a template)")
    f, state = max(found, key=lambda fs: fs[0].stat().st_mtime)
    CACHE.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(state)
    (CACHE / "template.source").write_text(str(f))
    return state


def _alignment(state: bytes) -> int | None:
    i = state.find(bytes.fromhex(LAYOUT["select"]["bank"]))
    return None if i < 0 else i % 8


def _index(state: bytes) -> dict[int, int]:
    a = _alignment(state)
    return {struct.unpack_from(">I", state, o)[0]: o for o in range(a, len(state) - 7, 8)}


# ------------------------------------------------------------------ patch -> state

def _decode(rec: bytes, off: int, width: str) -> int:
    if width == "1":
        return rec[off]
    if width == "2n":
        return rec[off] << 7 | rec[off + 1]
    v = 0
    for x in rec[off:off + int(width)]:
        v = v << 4 | (x & 0xF)
    return v


def state_for(patch: dict, prefix: Path | None = None, base: bytes | None = None) -> bytes:
    base = base if base is not None else template(prefix)
    rec = dict(_records(_bank_bytes(patch["bank"], prefix)))[patch["number"] - 1]
    st = bytearray(base)
    at = _index(base)
    missing = 0
    for entry in LAYOUT["keys"]:
        key, off, width = entry.split()
        o = at.get(int(key, 16))
        if o is None:
            missing += 1
            continue
        struct.pack_into(">I", st, o + 4, _decode(rec, int(off), width))
    if missing > len(LAYOUT["keys"]) // 10:
        raise AdapterError(f"the template state lacks {missing} known keys: another JV-1080 version?")
    values = {k: struct.unpack_from(">I", st, o + 4)[0] for k, o in at.items()}
    for dst, src in LAYOUT["mirror"]:
        if int(dst, 16) in at and int(src, 16) in values:
            struct.pack_into(">I", st, at[int(dst, 16)] + 4, values[int(src, 16)])
    sel = LAYOUT["select"]
    struct.pack_into(">I", st, at[int(sel["bank"], 16)] + 4, banks(prefix).index(patch["bank"]))
    struct.pack_into(">I", st, at[int(sel["patch"], 16)] + 4, patch["number"] - 1)
    return bytes(st)


def _db_preset(prefix: Path) -> bytes:
    db = user_data(prefix) / "Image-Line/FL Studio/Presets/Plugin database/Installed/Generators"
    for p in (db / "VST/JV-1080.fst", *db.rglob("JV-1080.fst")):
        if p.exists():
            return p.read_bytes()
    raise AdapterError("FL hasn't registered the JV-1080 (Options > Manage plugins > Find installed plugins)")


def write_preset(patch: dict, prefix: Path | None = None) -> str:
    """Write the patch as a preset next to the FL script; returns its path relative to the script folder.
    FL keeps presets it loaded by path, so the folder is named after the content."""
    prefix = prefix or default_prefix()
    data = flfile.with_state(_db_preset(prefix), state_for(patch, prefix))
    tag = hashlib.sha1(data).hexdigest()[:10]
    safe = re.sub(r'[\\/:*?"<>|]', "_", f"{patch['patch']} {patch['name']}").strip()
    rel = f"presets/jv1080/{tag}/{safe}.fst"
    dest = hardware_dir(prefix) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel


def load(channel: int | None, spec: str, prefix: Path | None = None, call=None) -> dict:
    """Load the JV-1080 with patch `spec` into `channel` (replacing what it plays), or into a new channel when
    channel is None. The channel takes the patch's name. Returns the patch and the channel."""
    from .. import client

    call = call or client.call
    patch = find(spec, prefix)
    rel = write_preset(patch, prefix)
    if channel is None:
        res = call("channels.add", path=rel)
        if res.get("ok"):
            channel = call("channels.list")["ret"].__len__() - 1
    else:
        res = call("plugins.load", channel=channel, path=rel)
    if not res.get("ok"):
        raise AdapterError(res.get("err", "FL refused the preset"))
    return {**patch, "channel": channel}
