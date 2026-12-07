"""Surge XT: any patch of its library, by name.

A Surge patch file (.fxp) is a 60-byte VST2 program header ("CcnK"... "FPCh") around Surge's patch chunk
("sub3" header, XML, wavetables); Surge's VST3 component state is that same chunk. A patch is loaded by putting
the file's chunk in a state Surge saved on this machine.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import vst3
from .vst3 import AdapterError
from ..install import default_prefix, user_data

PLUGIN = "Surge XT"


def patch_dirs(prefix: Path | None = None) -> list[tuple[str, Path]]:
    prefix = prefix or default_prefix()
    data = prefix / "drive_c/ProgramData/Surge XT"
    dirs = [("factory", data / "patches_factory"), ("3rd party", data / "patches_3rdparty"),
            ("user", user_data(prefix) / "Surge XT/Patches")]
    if os.environ.get("FLBRIDGE_SURGE_PATCHES"):
        dirs += [("extra", Path(p)) for p in os.environ["FLBRIDGE_SURGE_PATCHES"].split(os.pathsep)]
    return [(k, d) for k, d in dirs if d.is_dir()]


def patches(match: str | None = None, prefix: Path | None = None) -> list[dict]:
    """{name, category (folder path), library, path}, filtered by words in `match` (name and folders)."""
    words = (match or "").lower().split()
    out = []
    for lib, d in patch_dirs(prefix):
        for f in sorted(d.rglob("*.fxp")):
            cat = str(f.parent.relative_to(d))
            p = {"name": f.stem, "category": cat, "library": lib, "path": str(f)}
            if all(w in f"{cat} {f.stem}".lower() for w in words):
                out.append(p)
    return out


def find(spec: str, prefix: Path | None = None) -> dict:
    """A patch by "Category/Name", exact name, or words matching exactly one patch."""
    s = spec.strip().lower()
    every = patches(None, prefix)
    hits = ([p for p in every if f"{p['category']}/{p['name']}".lower().endswith(s)] if "/" in s else []) \
        or [p for p in every if p["name"].lower() == s] or patches(spec, prefix)
    if len(hits) != 1:
        some = ", ".join(f"{p['category']}/{p['name']}" for p in hits[:8])
        raise AdapterError(f"{len(hits)} Surge patches match {spec!r}" + (f": {some}" if hits else ""))
    return hits[0]


def chunk(fxp: bytes) -> bytes:
    if fxp[:4] != b"CcnK" or fxp[8:12] != b"FPCh" or fxp[60:64] != b"sub3":
        raise AdapterError("not a Surge patch (.fxp with a sub3 chunk)")
    return fxp[60:]


def load(channel: int | None, spec: str, prefix: Path | None = None, call=None) -> dict:
    """Put Surge XT playing patch `spec` on `channel` (None: a new channel named after the patch)."""
    p = find(spec, prefix)
    state = vst3.with_component(vst3.template(PLUGIN, prefix), chunk(Path(p["path"]).read_bytes()))
    ch = vst3.load(channel, PLUGIN, state, p["name"], prefix, call)
    return {k: p[k] for k in ("name", "category", "library")} | {"channel": ch}


def describe(p: dict) -> str:
    return f"{p['category']}/{p['name']}" + ("" if p["library"] == "factory" else f"  ({p['library']})")

