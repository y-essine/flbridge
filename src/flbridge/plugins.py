"""The plugins FL can load, and the ones it can't yet.

FL under Wine hosts Windows builds only (VST2 .dll, VST3, CLAP). `catalog` is FL's plugin database (what a scan
registered). `missing` compares it with the plugin files in the prefix (installed, not scanned: `fl
scan-plugins`) and with this machine's Linux plugins (a Linux DAW's: FL needs their Windows build).
"""

from __future__ import annotations

import re
from pathlib import Path

from .install import default_prefix

# where Windows plugins usually go, under drive_c
WIN_DIRS = ["Program Files/Common Files/VST3", "Program Files/Common Files/CLAP", "Program Files/VstPlugins",
            "Program Files/Steinberg/VstPlugins", "Program Files/Common Files/VST2",
            "Program Files/Image-Line/Shared/VstPlugins", "Program Files (x86)/VstPlugins"]
LINUX_DIRS = ["~/.vst3", "/usr/lib/vst3", "/usr/local/lib/vst3", "~/.clap", "/usr/lib/clap", "/usr/local/lib/clap",
              "~/.vst", "/usr/lib/vst", "/usr/local/lib/vst"]
EXTS = {".vst3": "VST3", ".clap": "CLAP", ".vst": "VST", ".dll": "VST", ".so": "VST"}


class PluginError(Exception):
    pass


def norm(name: str) -> str:
    """Names compared loosely: "Dragonfly Hall Reverb" is DragonflyHallReverb.vst3."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def catalog(match: str = "", kind: str | None = None, call=None) -> list[dict]:
    """FL's plugin database: [{name, kind, family}] (family: Fruity for FL's own, VST, VST3, CLAP...)."""
    from . import client

    call = call or (lambda op, **kw: client.request({"op": op, "timeout": 10.0, **kw}))
    r = call("plugins.catalog", match=match, **({"kind": kind} if kind else {}))
    if not r.get("ok"):
        raise PluginError(f"plugins.catalog: {r.get('err')}")
    return [{"name": p["name"], "kind": k[:-1], "family": p["family"] or "?"}
            for k, items in r["ret"].items() for p in items]


def _files(dirs: list[Path]) -> dict[str, dict]:
    """{normalized name: {name, formats, path, count}} of the plugins in these folders. A vendor folder of many
    plugins (Airwindows' hundreds) is one entry; a plugin in several formats too ("ZamComp-vst.so" is ZamComp)."""
    out: dict[str, dict] = {}

    def add(name: str, fmt: str, path: Path, count: int = 1) -> None:
        name = re.sub(r"-vst$", "", name)
        e = out.setdefault(norm(name), {"name": name, "formats": set(), "path": str(path), "count": count})
        e["formats"].add(fmt)

    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            fmt = EXTS.get(f.suffix.lower())
            if fmt:
                add(f.stem, fmt, f)
            elif f.is_dir():  # a vendor folder
                inside = [g for g in f.iterdir() if g.suffix.lower() in EXTS]
                if inside:
                    add(f.name, EXTS[inside[0].suffix.lower()], f, len(inside))
    return out


def missing(prefix: Path | None = None, call=None, linux_dirs: list[str] | None = None) -> dict:
    """{"not_scanned": [{name, format, path}]: in the prefix, not in FL's database (`fl scan-plugins`);
    "linux_only": [{name, format}]: on this machine for Linux DAWs, with no plugin of that name in FL}."""
    prefix = prefix or default_prefix()
    known = {norm(p["name"]) for p in catalog(call=call)}
    win = _files([prefix / "drive_c" / d for d in WIN_DIRS])
    lin = _files([Path(d).expanduser() for d in (linux_dirs or LINUX_DIRS)])

    def known_as(n: str) -> bool:  # "Surge XT" for SurgeXT, also prefixes like "lspplugins" bundles
        return n in known or any(k.startswith(n) or n.startswith(k) for k in known if min(len(k), len(n)) >= 5)

    def show(e: dict) -> dict:
        return {"name": e["name"], "formats": sorted(e["formats"]), "count": e["count"], "path": e["path"]}

    return {
        "not_scanned": [show(e) for n, e in sorted(win.items()) if not known_as(n)],
        "linux_only": [show(e) for n, e in sorted(lin.items()) if not known_as(n) and n not in win],
    }
