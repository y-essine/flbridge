"""Put pattern clips on FL's playlist.

FL's scripting API can't place clips, so this goes through the project file: FL saves the project (the script
can), flbridge adds playlist items to the .flp (event 233: one 88-byte record per clip in FL 26, a backup of the
file is kept first), and FL is restarted with it (handing a file to a running FL was unreliable: it sometimes
showed "error reading the FLP" or did nothing). The daemon stays up and reconnects by itself.

A playlist item (FL 26): u32 position (ticks), u16 pattern base (0x5000), u16 item index (base + pattern number;
a value under the base is a channel: an audio clip), u32 length (ticks; FL draws a pattern clip at the
pattern's length), u16 499 - track index, then flags and start/end offsets (-1: the whole clip) as FL wrote them.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import struct
import subprocess
import time
from pathlib import Path

from . import client, flfile
from .install import default_prefix, fl_running, user_data

PLAYLIST = 233
FL_VERSION = 199
ARRANGEMENT = 99
ITEM_SIZE = 88
BASE = 0x5000
TRACKS = 500
# an audio clip item FL 26.1.7 wrote; fields we set are overwritten (see the module doc)
TEMPLATE = bytes.fromhex(
    "000000000050060002000000f30100007800400040648080000080bf000080bf020000000000000000000000000000000000"
    "00000000803f0000000000000000000000000000f03f00000000ffffffff0000000000000000")
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "flbridge"
BACKUPS = CACHE / "backups"
LAST = CACHE / "last_project"  # the project restart_fl opened


class ArrangeError(Exception):
    pass


def _log(text: str) -> None:
    try:
        client.request({"local": "log", "text": text})
    except Exception:  # noqa: BLE001 (the activity log is a nicety)
        pass


def item(pattern: int, track: int, tick: int, length: int) -> bytes:
    if not 1 <= track <= TRACKS:
        raise ArrangeError(f"track {track}: playlist tracks are 1..{TRACKS}")
    it = bytearray(TEMPLATE)
    struct.pack_into("<IHHI", it, 0, tick, BASE, BASE + pattern, length)
    struct.pack_into("<H", it, 12, TRACKS - 1 - (track - 1))
    return bytes(it)


def channel_item(channel: int, track: int, tick: int, length: int) -> bytes:
    """A playlist item for a channel's clip (an automation clip, an audio clip)."""
    if not 1 <= track <= TRACKS:
        raise ArrangeError(f"track {track}: playlist tracks are 1..{TRACKS}")
    it = bytearray(TEMPLATE)
    struct.pack_into("<IHHI", it, 0, tick, BASE, channel, length)
    struct.pack_into("<H", it, 12, TRACKS - 1 - (track - 1))
    return bytes(it)


def items_of(val: bytes) -> list[dict]:
    out = []
    for o in range(0, len(val) - ITEM_SIZE + 1, ITEM_SIZE):
        pos, base, idx, length = struct.unpack_from("<IHHI", val, o)
        track = TRACKS - struct.unpack_from("<H", val, o + 12)[0]
        kind = ("pattern", idx - base) if idx >= base else ("channel", idx)
        out.append({kind[0]: kind[1], "track": track, "tick": pos, "length": length})
    return out


def edit(flp: bytes, clips: list[dict], replace: bool = False) -> tuple[bytes, int]:
    """Add clips [{pattern, track, bar (1-based) or tick, bars or length (ticks)}] to an .flp's first
    arrangement. replace=True first removes the pattern clips there (audio clips stay)."""
    header, data = flfile.split(flp)
    ppq = struct.unpack_from("<H", header, 12)[0]
    bar = 4 * ppq  # 4/4; ticks= for anything else
    new = b"".join(item(int(c["pattern"]), int(c["track"]),
                        int(c["tick"]) if "tick" in c else (int(c.get("bar", 1)) - 1) * bar,
                        int(c["length"]) if "length" in c else int(c.get("bars", 1)) * bar) for c in clips)
    evs = list(flfile.events(data))
    version = next((v.rstrip(b"\0").decode("ascii", "replace") for e, v in evs if e == FL_VERSION), "?")
    if int(version.split(".")[0] if version.split(".")[0].isdigit() else 0) < 26:
        raise ArrangeError(f"the project was saved by FL {version}: only FL 26 layouts are known (save it in FL)")
    starts = [n for n, (e, _) in enumerate(evs) if e == ARRANGEMENT]
    if not starts:
        raise ArrangeError("no arrangement in the project")
    first, stop = starts[0], (starts[1] if len(starts) > 1 else len(evs))
    at = next((n for n in range(first, stop) if evs[n][0] == PLAYLIST), None)
    if at is None:  # no clips yet: the playlist event goes after the arrangement's header events (name, flags)
        at = first + 1
        while at < stop and evs[at][0] in (241, 36):
            at += 1
        evs.insert(at, (PLAYLIST, b""))
    v = evs[at][1]
    if replace:
        v = b"".join(v[o:o + ITEM_SIZE] for o in range(0, len(v), ITEM_SIZE)
                     if struct.unpack_from("<HH", v, o + 4)[1] < BASE)
    evs[at] = (PLAYLIST, v + new)
    out = evs
    body = b"".join(flfile.encode(e, v) for e, v in out)
    return flfile.join(header, body), len(clips)


def linux_path(win: str, prefix: Path | None = None) -> Path:
    prefix = prefix or default_prefix()
    w = win.replace("\\", "/")
    docs = f"c:/users/{os.environ.get('USER', 'user')}/documents"
    if w.lower().startswith(docs):  # the fl launcher mounts ~/Music/FL as Documents
        return Path(os.environ.get("FL_MUSIC", Path.home() / "Music/FL")) / w[len(docs):].lstrip("/")
    if w[:2].lower() == "c:":
        return prefix / "drive_c" / w[2:].lstrip("/")
    raise ArrangeError(f"{win} isn't on FL's C: drive")


def project_path(prefix: Path | None = None, saved_since: float | None = None) -> Path:
    """The open project's .flp. FL 26 keeps a project in its own folder and reports that folder's data subfolder
    (FHD_GetProjDataPath, through the flbridge plugin): the project is the .flp there. A project FL didn't create
    (copied in, opened by path) reports FL's default data folder instead, so the project flbridge last opened is
    a candidate too. With saved_since (FL just saved), the file must have been written since then."""
    res = client.call("project.path")
    if not res.get("ok"):
        raise ArrangeError(res.get("err", "FL didn't say where the project is"))
    data = linux_path(res["ret"]["data_path"], prefix)
    folder = data.parent if data.name.lower() in ("audio", "") else data
    found = list(folder.glob("*.flp"))
    if LAST.exists() and Path(LAST.read_text().strip()).exists():
        found.append(Path(LAST.read_text().strip()))
    if saved_since is not None:
        fresh = [p for p in found if p.stat().st_mtime >= saved_since - 1]
        # FL doesn't write a project that has no changes: then the file is current, and the one flbridge
        # opened is the best guess
        last = [p for p in found if LAST.exists() and p == Path(LAST.read_text().strip())]
        found = fresh or last
    if not found:
        raise ArrangeError(f"can't find the open project's file (looked in {folder}"
                           + (" and at the project flbridge last opened" if LAST.exists() else "") + ")")
    return max(found, key=lambda p: p.stat().st_mtime)


def windows_path(path: Path, prefix: Path | None = None) -> str:
    prefix = prefix or default_prefix()
    path = path.resolve()
    music = Path(os.environ.get("FL_MUSIC", Path.home() / "Music/FL")).resolve()
    drive_c = (prefix / "drive_c").resolve()
    if path.is_relative_to(drive_c):
        return "C:\\" + str(path.relative_to(drive_c)).replace("/", "\\")
    if path.is_relative_to(music):  # the fl launcher mounts ~/Music/FL as Documents
        return f"C:\\users\\{os.environ.get('USER', 'user')}\\Documents\\" + str(path.relative_to(music)).replace("/", "\\")
    raise ArrangeError(f"{path} isn't visible to FL")


def restart_fl(project: Path, prefix: Path | None = None, timeout: float = 120) -> None:
    """Restart FL with `project`. FLBRIDGE_FL_START is the command that starts FL (default: fl); the project's
    Windows path is appended."""
    prefix = prefix or default_prefix()
    CACHE.mkdir(parents=True, exist_ok=True)
    LAST.write_text(str(project.resolve()))
    old = (client.call("hello").get("ret") or {}).get("instance")
    subprocess.run(["fl", "kill"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t = time.time()
    while fl_running(prefix) and time.time() - t < 30:
        time.sleep(0.5)
    time.sleep(2)  # Wine needs a moment after FL is gone; a launch right away sometimes never starts FL
    cmd = shlex.split(os.environ.get("FLBRIDGE_FL_START", "fl")) + [windows_path(project, prefix)]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    t = time.time()
    relaunched = False
    while time.time() - t < timeout:
        time.sleep(2)
        if not relaunched and time.time() - t > 25 and not fl_running(prefix):
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            relaunched = True
        try:
            st = client.request({"local": "status"})
            inst = (client.call("hello").get("ret") or {}).get("instance")
        except client.DaemonNotRunning:
            raise
        except Exception:  # noqa: BLE001
            continue
        if st.get("fl", {}).get("connected") and inst and inst != old:
            time.sleep(2)  # let the project finish loading
            client.call("transport.stop")  # projects saved while playing start playing when opened
            return
    raise ArrangeError("FL didn't come back (is the daemon running?)")


def fl_untitled() -> bool:
    """FL's open project was never saved (its window title is just "FL Studio 2026"): saving would open FL's
    Save as dialog and wait there."""
    import json

    try:
        out = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=5).stdout
        titles = [c["title"] for c in json.loads(out) if c.get("class") == "fl64.exe" and c.get("title")]
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return any(re.fullmatch(r"FL Studio \d+", t) for t in titles)


UNTITLED = ("the project open in FL was never saved, so FL would ask where to save it: save it once in FL "
            "(Ctrl+S)")


def _save_open(prefix: Path) -> Path:
    """Save the open project (Ctrl+S) and return its file."""
    if fl_untitled():
        raise ArrangeError(UNTITLED)
    t = time.time()
    res = client.request({"op": "eval", "main": True, "src": "_=transport.globalTransport(midi.FPT_Save, 1)"})
    if not res.get("ok"):
        raise ArrangeError(f"FL didn't save: {res.get('err')}")
    time.sleep(1.5)
    return project_path(prefix, saved_since=t)


def rewrite(change, what: str, prefix: Path | None = None) -> dict:
    """Save the open project, run change(flp bytes) -> (new bytes, result) on it, write it back (a backup in the
    cache first) and reopen it in FL. Restarts FL. Returns {project, backup, result}."""
    prefix = prefix or default_prefix()
    path = _save_open(prefix)
    backup = _backup(path)
    new, result = change(path.read_bytes())
    list(flfile.events(flfile.split(new)[1]))  # parses back
    tmp = path.with_suffix(".flbridge-tmp")
    tmp.write_bytes(new)
    tmp.replace(path)
    _log(f"{what}, reopening {path.name}")
    restart_fl(path, prefix)
    return {"project": str(path), "backup": str(backup), "result": result}


def place(clips: list[dict], replace: bool = False, prefix: Path | None = None) -> dict:
    """Save the open project, add pattern clips to its playlist and reopen it in FL. Restarts FL."""
    r = rewrite(lambda b: edit(b, clips, replace), f"arrange: {len(clips)} clip{'s' * (len(clips) != 1)} placed",
                prefix)
    return {"project": r["project"], "backup": r["backup"], "added": r["result"]}


def clips(prefix: Path | None = None, path: Path | None = None) -> list[dict]:
    """The clips on the saved project's first arrangement (as of its last save)."""
    data = flfile.split((path or project_path(prefix)).read_bytes())[1]
    for e, v in flfile.events(data):
        if e == PLAYLIST:
            return items_of(v)
    return []


def _plugin_slots(evs: list[tuple[int, bytes]], name: str) -> list[tuple[int, int, int]]:
    """(start, end, slot) of each mixer slot holding plugin `name`: a slot is the plugin's events (201 name,
    212, 155, 128, 41, 213 state...) then `98 <slot>`; an empty slot is just the 98."""
    want = name.encode("utf-16-le") + b"\0\0"
    out = []
    for n, (e, v) in enumerate(evs):
        if e == 201 and v == want and n and evs[n - 1][0] in (98, 236, 42, 204):
            end = n
            while end < len(evs) and evs[end][0] != 98:
                end += 1
            if end < len(evs):
                out.append((n, end, struct.unpack("<H", evs[end][1])[0]))
    return out


def remove_plugin(flp: bytes, name: str) -> tuple[bytes, int]:
    """Remove every mixer-slot instance of effect `name` from a project (e.g. a trial plugin FL would lock)."""
    header, data = flfile.split(flp)
    evs = list(flfile.events(data))
    found = _plugin_slots(evs, name)
    for a, b, _ in reversed(found):
        del evs[a:b]
    return flfile.join(header, b"".join(flfile.encode(e, v) for e, v in evs)), len(found)


def _bridge_slot(evs: list[tuple[int, bytes]]) -> tuple[int, list[tuple[int, bytes]]] | None:
    found = _plugin_slots(evs, "flbridge")
    if not found:
        return None
    a, b, slot = found[0]
    return slot, evs[a:b]


SLOTS = 10  # effect slots per mixer track
# The flbridge plugin in a mixer slot as FL 26.1.7 saves it (the plugin keeps no state, so no 213 event). In 212
# the u32 at offset 4 is the slot index (it matches the slot's `98` in all 573 plugin slots of FL's templates);
# the rest is the plugin window's place.
BRIDGE_EVENTS = [
    (201, "flbridge".encode("utf-16-le") + b"\0\0"),
    (212, bytes.fromhex("0000000002000000020000000000000041010000000000000000000000000000"
                        "000000000e00000035000000300200004e010000")),
    (155, bytes(4)), (128, bytes.fromhex("5c656a00")), (41, b"\0"),
]


def _at_slot(plugin: list[tuple[int, bytes]], slot: int) -> list[tuple[int, bytes]]:
    return [(e, v[:4] + struct.pack("<I", slot) + v[8:]) if e == 212 and len(v) >= 8 else (e, v) for e, v in plugin]


def with_bridge(flp: bytes) -> tuple[bytes, int]:
    """Put the flbridge plugin in Master's last slot, after the effects there, so its meters and `listen` hear
    what comes out (after a limiter): the effects from the last free slot on move up one. A project that has
    the plugin is returned as is. Returns (project, slot)."""
    header, data = flfile.split(flp)
    evs = list(flfile.events(data))
    if found := _bridge_slot(evs):
        return flp, found[0]
    master = next((n for n, (e, _) in enumerate(evs) if e == 236), None)  # the first insert is Master
    if master is None:
        raise ArrangeError("the project has no mixer")
    slots: list[list[tuple[int, bytes]]] = []
    plugin: list[tuple[int, bytes]] = []
    end = master + 1
    while end < len(evs) and len(slots) < SLOTS and evs[end][0] != 236:
        e, v = evs[end]
        if e == 98:
            if struct.unpack("<H", v)[0] != len(slots):
                raise ArrangeError("unexpected Master slot layout")
            slots.append(plugin)
            plugin = []
        else:
            plugin.append((e, v))
        end += 1
    if len(slots) != SLOTS or plugin:
        raise ArrangeError("unexpected Master slot layout")
    free = [n for n, p in enumerate(slots) if not p]
    if not free:
        raise ArrangeError("Master's effect slots are all taken")
    slots = slots[:free[-1]] + slots[free[-1] + 1:] + [BRIDGE_EVENTS]
    evs[master + 1:end] = [ev for n, p in enumerate(slots) for ev in [*_at_slot(p, n), (98, struct.pack("<H", n))]]
    return flfile.join(header, b"".join(flfile.encode(e, v) for e, v in evs)), SLOTS - 1


TEMPLATE_BASE = "Minimal/Basic with limiter"  # FL's own default template


def template_path(prefix: Path | None = None) -> Path:
    """Where `make_template` writes: FL lists user templates in File > New from template."""
    return user_data(prefix or default_prefix()) / "Image-Line/FL Studio/Projects/Templates/flbridge/flbridge.flp"


def make_template(base: str = TEMPLATE_BASE, prefix: Path | None = None) -> dict:
    """Write the `flbridge` template: FL's template `base` (e.g. "Minimal/Empty", or any .flp) with the flbridge
    plugin on Master. A project started from it is ready for every op, the plugin's included."""
    prefix = prefix or default_prefix()
    src = Path(base).expanduser()
    if src.suffix.lower() != ".flp":
        found = sorted((prefix / "drive_c/Program Files/Image-Line").glob(
            f"FL Studio*/Data/Templates/{base}/{Path(base).name}.flp"))
        if not found:
            raise ArrangeError(f"no FL template {base!r} (see Data/Templates in FL's folder)")
        src = found[-1]
    out, slot = with_bridge(src.read_bytes())
    dest = template_path(prefix)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(out)
    return {"template": str(dest), "base": str(src), "track": 0, "slot": slot}


def set_default_template(prefix: Path | None = None) -> dict:
    """Make the flbridge template FL's default (what FL starts with and File > New opens). FL rewrites its
    settings when it exits, so only while FL is closed."""
    from .install import fl_key, reg

    prefix = prefix or default_prefix()
    if fl_running(prefix):
        raise ArrangeError("FL Studio is running: close it first (it rewrites its settings on exit)")
    if not template_path(prefix).exists():
        raise ArrangeError("no flbridge template yet: run `flbridge template` first")
    user = os.environ.get("USER", "user")
    win = f"C:\\users\\{user}\\Documents\\Image-Line\\FL Studio\\Projects\\Templates\\flbridge\\flbridge.flp"
    key = f"HKCU\\Software\\Image-Line\\{fl_key(prefix)}\\General"
    reg(prefix, "add", key, "/v", "Template", "/d", win, "/f")
    return {"default_template": win, "registry": f"{key}\\Template"}


def _backup(path: Path) -> Path:
    BACKUPS.mkdir(parents=True, exist_ok=True)
    backup = BACKUPS / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.flp"
    shutil.copyfile(path, backup)
    return backup


def _open_project(prefix: Path) -> Path | None:
    """The project open in FL, or None when FL (or the bridge) isn't there to say."""
    if not fl_running(prefix):
        return None
    try:
        return project_path(prefix)
    except (ArrangeError, OSError):
        return None


def projects_dir(prefix: Path | None = None) -> Path:
    return user_data(prefix or default_prefix()) / "Image-Line/FL Studio/Projects"


def check_projects(root: Path | None = None, prefix: Path | None = None) -> dict:
    """Which projects under `root` (default: FL's Projects folder, templates and backups left out) have the
    flbridge plugin. Reads only. {"with": [...], "without": [...], "unusable": [{project, why}]}: the "without"
    ones `add-plugin FILE...` can fix (Master has a free slot)."""
    root = (root or projects_dir(prefix)).expanduser()
    out: dict = {"root": str(root), "with": [], "without": [], "unusable": []}
    for f in sorted(root.rglob("*.flp")):
        rel = f.relative_to(root).parts
        if (root == projects_dir(prefix) and rel[0] == "Templates") or any(x.lower() == "backup" for x in rel[:-1]):
            continue
        try:
            evs = list(flfile.events(flfile.split(f.read_bytes())[1]))
            if _bridge_slot(evs):
                out["with"].append(str(f))
            else:
                with_bridge(f.read_bytes())  # would it fit?
                out["without"].append(str(f))
        except (ArrangeError, OSError, ValueError, struct.error) as e:
            out["unusable"].append({"project": str(f), "why": str(e) or type(e).__name__})
    return out


def add_plugin(paths: list[Path], prefix: Path | None = None) -> list[dict]:
    """Add the flbridge plugin to Master's last slot of these projects (backups first). No paths: the project
    open in FL (FL saves it, and restarts with the plugin in it). The open project is never edited behind FL's
    back: FL would overwrite the file on its next save."""
    prefix = prefix or default_prefix()
    if not paths:
        return [rewrite(with_bridge, "add-plugin: flbridge on Master", prefix)]
    open_now = _open_project(prefix)
    out = []
    for p in paths:
        p = p.expanduser().resolve()
        if open_now and p == open_now.resolve():
            out.append({"project": str(p), "skipped": "open in FL: run `flbridge add-plugin` with no file"})
            continue
        b = p.read_bytes()
        new, slot = with_bridge(b)
        if new == b:
            out.append({"project": str(p), "already": True, "track": 0, "slot": slot})
            continue
        backup = _backup(p)
        tmp = p.with_suffix(".flbridge-tmp")
        tmp.write_bytes(new)
        tmp.replace(p)
        out.append({"project": str(p), "track": 0, "slot": slot, "backup": str(backup)})
    return out


def undo_file(prefix: Path | None = None) -> dict:
    """Undo the last project-file edit (arrange, automate, express, slide, add-plugin): put the open project's
    newest backup back and reopen it. The current file is backed up first, so a second undo redoes."""
    prefix = prefix or default_prefix()
    t = time.time()
    res = client.request({"op": "eval", "main": True, "src": "_=transport.globalTransport(midi.FPT_Save, 1)"})
    if not res.get("ok"):
        raise ArrangeError(f"FL didn't save: {res.get('err')}")
    time.sleep(1.5)
    path = project_path(prefix, saved_since=t)
    backups = sorted(BACKUPS.glob(f"{path.stem}.*.flp"), key=lambda p: p.stat().st_mtime)
    if not backups:
        raise ArrangeError(f"no backup of {path.name} in {BACKUPS}")
    last = backups[-1]
    data = last.read_bytes()
    last.unlink()
    current = _backup(path)  # may reuse `last`'s name (same second): its content is in `data`
    path.write_bytes(data)
    _log(f"undo: {path.name} back to {last.name}, reopening")
    restart_fl(path, prefix)
    return {"project": str(path), "restored": last.name, "redo_backup": str(current)}


def new_project(name: str, prefix: Path | None = None, discard: bool = False) -> Path:
    """Start project `name` (a folder in the prefix's Music) from the flbridge template (or FL's Basic with
    limiter template plus the plugin) and open it in FL, which restarts. The open project is saved first; one
    that was never saved stops this, unless `discard` (its changes are lost)."""
    prefix = prefix or default_prefix()
    if not name or any(c in name for c in '\\/:*?"<>|'):
        raise ArrangeError(f"bad project name {name!r}")
    folder = prefix / "drive_c/users" / os.environ.get("USER", "user") / "Music" / name
    dest = folder / f"{name}.flp"
    if dest.exists():
        raise ArrangeError(f"{dest} exists")
    tpl = template_path(prefix)
    if tpl.exists():
        data = tpl.read_bytes()
    else:
        base = sorted((prefix / "drive_c/Program Files/Image-Line").glob(
            f"FL Studio*/Data/Templates/{TEMPLATE_BASE}/*.flp"))
        if not base:
            raise ArrangeError(f"can't find FL's {TEMPLATE_BASE} template")
        data = with_bridge(base[-1].read_bytes())[0]
    if fl_running(prefix):
        if fl_untitled():
            if not discard:
                raise ArrangeError(UNTITLED + ", or pass --discard to drop it")
        else:
            _save_open(prefix)
    _log(f"arrange: new project {name}")
    folder.mkdir(parents=True)
    dest.write_bytes(data)
    restart_fl(dest, prefix)
    return dest
