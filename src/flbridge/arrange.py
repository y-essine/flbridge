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


def rewrite(change, what: str, prefix: Path | None = None) -> dict:
    """Save the open project, run change(flp bytes) -> (new bytes, result) on it, write it back (a backup in the
    cache first) and reopen it in FL. Restarts FL. Returns {project, backup, result}."""
    t = time.time()
    res = client.request({"op": "eval", "main": True, "src": "_=transport.globalTransport(midi.FPT_Save, 1)"})
    if not res.get("ok"):
        raise ArrangeError(f"FL didn't save: {res.get('err')}")
    time.sleep(1.5)
    path = project_path(prefix, saved_since=t)
    BACKUPS.mkdir(parents=True, exist_ok=True)
    backup = BACKUPS / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.flp"
    shutil.copyfile(path, backup)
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


def new_project(name: str, prefix: Path | None = None) -> Path:
    """Start a new project `name` from FL's empty template, with the flbridge plugin where the open project has
    it (Master, same slot), and open it in FL (which restarts). The open project is saved first."""
    prefix = prefix or default_prefix()
    if not name or any(c in name for c in '\\/:*?"<>|'):
        raise ArrangeError(f"bad project name {name!r}")
    folder = prefix / "drive_c/users" / os.environ.get("USER", "user") / "Music" / name
    dest = folder / f"{name}.flp"
    if dest.exists():
        raise ArrangeError(f"{dest} exists")
    templates = sorted((prefix / "drive_c/Program Files/Image-Line").glob(
        "FL Studio*/Data/Templates/Minimal/Empty/Empty.flp"))
    if not templates:
        raise ArrangeError("can't find FL's Minimal/Empty template")
    t = time.time()
    res = client.request({"op": "eval", "main": True, "src": "_=transport.globalTransport(midi.FPT_Save, 1)"})
    if not res.get("ok"):
        raise ArrangeError(f"FL didn't save the open project: {res.get('err')}")
    time.sleep(1.5)
    found = _bridge_slot(list(flfile.events(flfile.split(project_path(prefix, saved_since=t).read_bytes())[1])))
    if found is None:
        raise ArrangeError("the open project has no flbridge plugin in its mixer to copy")
    slot, plugin = found
    header, data = flfile.split(templates[-1].read_bytes())
    evs = list(flfile.events(data))
    master = next((n for n, (e, _) in enumerate(evs) if e == 236), None)  # the first insert is Master
    at = next((n for n in range(master + 1, len(evs)) if evs[n] == (98, struct.pack("<H", slot))), None) \
        if master is not None else None
    if at is None:
        raise ArrangeError("unexpected template layout (no Master slots)")
    evs[at:at] = plugin  # a slot's plugin events come before its `98 <slot>`
    _log(f"arrange: new project {name}")
    folder.mkdir(parents=True)
    dest.write_bytes(flfile.join(header, b"".join(flfile.encode(e, v) for e, v in evs)))
    restart_fl(dest, prefix)
    return dest
