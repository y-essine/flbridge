"""Every preset on disk, searchable, loadable into a channel or a mixer slot.

Indexed: FL's factory presets (Data/Patches/Plugin presets/<Generators|Effects>/<plugin>/..., ~7,800 .fst),
channel presets, your own (Documents/Image-Line/FL Studio/Presets/...) and the presets adapters build (the
flbridge script folder's presets/). The plugin comes from the folder a preset sits in; the category from the
folders under it. The index is cached in ~/.cache/flbridge/presets.json and rebuilt when a folder changes.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .install import default_prefix, fl_program_dir, hardware_dir, user_data

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "flbridge/presets.json"
EXTS = (".fst",)


class PresetError(Exception):
    pass


def roots(prefix: Path | None = None) -> list[tuple[str, Path]]:
    prefix = prefix or default_prefix()
    out = []
    prog = fl_program_dir(prefix)
    if prog:
        out += [("factory", prog / "Data/Patches/Plugin presets"), ("factory", prog / "Data/Patches/Channel presets")]
    docs = user_data(prefix) / "Image-Line/FL Studio/Presets"
    out += [("user", docs / "Plugin presets"), ("user", docs / "Channel presets"),
            ("adapter", hardware_dir(prefix) / "presets")]
    return [(src, p) for src, p in out if p.is_dir()]


def _stamp(dirs: list[Path]) -> float:
    """Newest folder mtime: a preset added or removed changes its folder's mtime."""
    newest = 0.0
    for d in dirs:
        for dirpath, _dirs, _files in os.walk(d):
            newest = max(newest, os.stat(dirpath).st_mtime)
    return newest


def _entry(src: str, root: Path, f: Path) -> dict:
    rel = f.relative_to(root).parts
    if root.name == "Plugin presets" and len(rel) >= 3:  # Generators/Sytrus/Bass/Foo.fst
        kind, plugin, cats = rel[0].lower(), rel[1], rel[2:-1]
    elif root.name == "Channel presets":
        kind, plugin, cats = "channel", rel[0] if len(rel) > 1 else "", rel[1:-1]
    elif src == "adapter":  # presets/jv1080/<hash>/<name>.fst
        kind, plugin, cats = "generators", rel[0], ()
    else:
        kind, plugin, cats = "", rel[0] if len(rel) > 1 else "", rel[1:-1]
    return {"name": f.stem, "plugin": plugin, "kind": kind, "category": "/".join(cats), "source": src,
            "path": str(f)}


def index(prefix: Path | None = None, refresh: bool = False) -> list[dict]:
    rs = roots(prefix)
    stamp = _stamp([p for _s, p in rs])
    if CACHE.exists() and not refresh:
        cached = json.loads(CACHE.read_text())
        if cached.get("stamp") == stamp and cached.get("roots") == [str(p) for _s, p in rs]:
            return cached["presets"]
    out = []
    for src, root in rs:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if name.lower().endswith(EXTS):
                    out.append(_entry(src, root, Path(dirpath) / name))
    out.sort(key=lambda e: (e["plugin"].lower(), e["category"].lower(), e["name"].lower()))
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps({"stamp": stamp, "roots": [str(p) for _s, p in rs], "presets": out}))
    return out


def search(query: str = "", plugin: str | None = None, kind: str | None = None, prefix: Path | None = None,
           limit: int | None = 50) -> list[dict]:
    """Presets whose name, category or plugin hold every word of `query` (case ignored); best matches first:
    name hits before category hits."""
    words = [w for w in re.split(r"\s+", query.lower()) if w]
    out = []
    for e in index(prefix):
        if plugin and plugin.lower() != e["plugin"].lower():
            continue
        if kind and not e["kind"].startswith(kind.lower()[:3]):
            continue
        hay = f"{e['name']} {e['category']} {e['plugin']}".lower()
        if all(w in hay for w in words):
            score = sum(2 if w in e["name"].lower() else 1 for w in words) + (e["name"].lower() == query.lower()) * 10
            out.append((score, e))
    out.sort(key=lambda se: -se[0])
    hits = [e for _s, e in out]
    return hits[:limit] if limit else hits


def pick(query: str, plugin: str | None = None, kind: str | None = None, prefix: Path | None = None) -> dict:
    """The one preset `query` means: an exact name (unique), else the single search hit."""
    hits = search(query, plugin, kind, prefix, limit=None)
    exact = [e for e in hits if e["name"].lower() == query.strip().lower()]
    if len(exact) == 1:
        return exact[0]
    if len(hits) == 1:
        return hits[0]
    raise PresetError(f"{len(hits)} presets match {query!r}" + (": " + "; ".join(
        f"{e['plugin']}: {e['category'] + '/' if e['category'] else ''}{e['name']}" for e in hits[:10]) if hits else
        "") + (" (add --plugin, or more words)" if hits else ""))


def load(where: str, preset: dict, call=None, prefix: Path | None = None) -> dict:
    """Load into channel `where` ("9"), a new channel ("new"), or mixer track:slot ("15:new" adds an effect to
    the track's first free slot). Returns FL's answer."""
    from . import arrange, client

    call = call or client.call
    win = arrange.windows_path(Path(preset["path"]), prefix)
    if where == "new":
        r = call("channels.add", path=win, name_as=preset["name"])
    elif ":" in where:
        track = int(where.split(":", 1)[0])
        r = call("plugins.add_effect", track=track, path=win)
    else:
        r = call("plugins.load", channel=int(where), path=win)
    if not r.get("ok"):
        raise PresetError(r.get("err", "FL refused the preset"))
    return r.get("ret", {})
