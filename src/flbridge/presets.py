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


# ------------------------------------------------------------------ a plugin's own presets (its program list)


def _ok(call, op: str, **args) -> dict:
    r = call(op, **args)
    if not r.get("ok"):
        raise PresetError(f"{op}: {r.get('err')}")
    return r["ret"]


def _call():
    from . import client

    return lambda op, **kw: client.request({"op": op, "timeout": 10.0, **kw})


def own(target: str, match: str = "", call=None) -> dict:
    """The plugin's own preset list (plugins.presets): FL's plugins list their factory presets, VSTs their
    programs. TARGET: a channel ("4") or a mixer track:slot ("1:0")."""
    from .adapters.params import target_args

    return _ok(call or _call(), "plugins.presets", **target_args(target), match=match, limit=100000)


def go_to(target: str, spec: str, call=None, wait: float = 30.0) -> dict:
    """Go to one of the plugin's own presets: `spec` is its exact name, words all in one name, or "#N" (index).
    FL loads a preset after the step returns, so this steps one at a time, the short way round, waiting for each
    to show."""
    import time

    from .adapters.params import target_args

    call = call or _call()
    t = target_args(target)
    info = own(target, call=call)
    names = [p["name"] for p in info["presets"]]
    if not names:
        raise PresetError(f"{info['plugin']} lists no presets of its own: try `flbridge presets search`")
    if spec.startswith("#") and spec[1:].isdigit():
        want = int(spec[1:])
        if not 0 <= want < len(names):
            raise PresetError(f"#{want}: {info['plugin']} has presets #0..#{len(names) - 1}")
    else:
        exact = [k for k, n in enumerate(names) if n.lower() == spec.lower()]
        words = spec.lower().split()
        hits = exact or [k for k, n in enumerate(names) if all(w in n.lower() for w in words)]
        if len(hits) != 1:
            raise PresetError(f"{len(hits)} of {info['plugin']}'s presets match {spec!r}"
                              + (": " + ", ".join(names[k] for k in hits[:10]) if hits else ""))
        want = hits[0]

    def now() -> str | None:
        r = call("plugins.presets", **t, limit=0)
        if r.get("ok"):
            return r["ret"]["current"]
        if r.get("timeout"):  # FL busy loading the preset (FLEX loads its samples)
            return None
        raise PresetError(f"plugins.presets: {r.get('err')}")

    def step(direction: str, before: str) -> str:
        _ok(call, "plugins.preset", **t, dir=direction, undo=False)
        end = time.time() + wait
        while time.time() < end:
            cur = now()
            if cur is not None and cur != before:
                return cur
            time.sleep(0.02)
        raise PresetError(f"FL didn't change {info['plugin']}'s preset in {wait:.0f} s")

    cur_name, steps = info["current"], 0
    if cur_name not in names:  # an edited sound or a preset file: start from the list
        cur_name, steps = step("next", cur_name), 1
    cur = names.index(cur_name) if cur_name in names else 0
    n = len(names)
    fwd = (want - cur) % n
    direction, count = ("next", fwd) if fwd <= n - fwd else ("prev", n - fwd)
    for _ in range(count):
        cur_name = step(direction, cur_name)
        steps += 1
        if cur_name == names[want]:  # duplicate names on the way, or FL skipped some
            break
    if cur_name != names[want]:
        raise PresetError(f"stepped {steps} presets and got {cur_name!r}, not {names[want]!r}")
    return {"plugin": info["plugin"], "index": want, "name": cur_name, "steps": steps}


# ------------------------------------------------------------------ saving a sound


def save(target: str, name: str, prefix: Path | None = None, call=None, overwrite: bool = False) -> dict:
    """Save the sound of the plugin on TARGET (a channel "4" or mixer track:slot "1:0"), any plugin (FL's own,
    VST2, VST3), as a preset of yours: Presets/Plugin presets/<Generators|Effects>/<plugin>/<name>.fst, where
    FL's browser lists it and `presets search/load` find it. FL saves the open project first (Ctrl+S): its
    state is read from the file."""
    import time

    from . import arrange, flfile
    from .adapters.params import target_args
    from .adapters.vst3 import AdapterError, _db_preset

    prefix = prefix or default_prefix()
    call = call or _call()
    t = target_args(target)
    plugin = _ok(call, "plugins.info", **t)["name"]
    if arrange.fl_untitled():
        raise PresetError(arrange.UNTITLED + ", or open a scratch one (flbridge arrange new NAME)")
    db = None
    root = user_data(prefix) / "Image-Line/FL Studio/Presets/Plugin database/Installed"
    for f in sorted(root.rglob(f"{plugin}.fst")):
        if "New" not in f.parts:
            db = f
            break
    if db is None:
        try:
            _db_preset(plugin, prefix)
        except AdapterError as e:
            raise PresetError(str(e)) from e
        raise PresetError(f"{plugin} isn't in FL's plugin database")
    kind = "Effects" if "Effects" in db.relative_to(root).parts else "Generators"
    safe = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    if not safe:
        raise PresetError("give the sound a name")
    dest = user_data(prefix) / "Image-Line/FL Studio/Presets/Plugin presets" / kind / plugin / f"{safe}.fst"
    if dest.exists() and not overwrite:
        raise PresetError(f"{dest.name} exists for {plugin} (--overwrite replaces it)")
    if "channel" in t:
        where = {"channel": _ok(call, "eval", src=f"_=channels.getChannelIndex({t['channel']})")}
    else:
        where = t
    # FL writes a project only when it has changes: nudge the tempo there and back
    tempo = _ok(call, "transport.get")["tempo"]
    _ok(call, "tempo.set", bpm=tempo + 1, undo=False)
    _ok(call, "tempo.set", bpm=tempo, undo=False)
    since = time.time()
    _ok(call, "eval", main=True, src="_=transport.globalTransport(midi.FPT_Save, 1)")
    path = None
    for _ in range(30):
        time.sleep(0.2)
        try:
            path = arrange.project_path(prefix, saved_since=since)
            if path.stat().st_mtime >= since - 1:
                break
        except arrange.ArrangeError:
            pass
    if path is None or path.stat().st_mtime < since - 1:
        raise PresetError("FL didn't save the project (a dialog open in FL?)")
    try:
        pname, state = flfile.plugin_state(path.read_bytes(), **where)
    except ValueError as e:
        raise PresetError(f"{path.name}: {e}") from e
    dbname = next((v for e, v in flfile.events(flfile.split(db.read_bytes())[1]) if e == 201), None)
    if dbname is not None and dbname != pname:
        raise PresetError(f"the project has another plugin there than {plugin} (FL's file and FL disagree)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(flfile.with_plugin_state(db.read_bytes(), state))
    return {"plugin": plugin, "name": safe, "kind": kind.lower(), "path": str(dest), "state_bytes": len(state),
            "project_saved": str(path)}
