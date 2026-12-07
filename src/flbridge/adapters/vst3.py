"""VST3 plugin states as FL saves them, and loading a built state into a channel.

FL's VST3 wrapper keeps a plugin's state (wrapper record 53) as an 80-byte header, then blocks of
`u32 type, u64 size, data`: type 3 is the plugin's component state (what the plugin itself wrote: Surge's patch
chunk, a JUCE plugin's "VC2!" XML...), type 4 a list of parameter ids (no values). An adapter swaps the component
state of a state the plugin saved on this machine (the template) and loads the result as a preset.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
from pathlib import Path

from .. import flfile
from ..install import default_prefix, hardware_dir, user_data

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "flbridge/vst3"
COMPONENT = 3


class AdapterError(Exception):
    pass


def blocks(state: bytes) -> tuple[bytes, list[tuple[int, bytes]]]:
    """FL VST3 state -> (80-byte header, [(type, data)])."""
    head, i, out = state[:80], 80, []
    while i + 12 <= len(state):
        kind, size = struct.unpack_from("<IQ", state, i)
        if size > len(state) - i - 12:
            raise AdapterError(f"not an FL VST3 state (block at {i} runs past the end)")
        out.append((kind, state[i + 12:i + 12 + size]))
        i += 12 + size
    if i != len(state) or not any(k == COMPONENT for k, _ in out):
        raise AdapterError("not an FL VST3 state")
    return head, out


def component(state: bytes) -> bytes:
    return next(d for k, d in blocks(state)[1] if k == COMPONENT)


def with_component(state: bytes, comp: bytes) -> bytes:
    head, bl = blocks(state)
    return head + b"".join(struct.pack("<IQ", k, len(comp if k == COMPONENT else d)) + (comp if k == COMPONENT else d)
                           for k, d in bl)


def juce_xml(comp: bytes) -> tuple[str, bytes]:
    """A JUCE plugin's component state ("VC2!", u32 size, XML, then JUCE's private data) -> (XML, the rest)."""
    if comp[:4] != b"VC2!":
        raise AdapterError("not a JUCE state")
    n, = struct.unpack_from("<I", comp, 4)
    return comp[8:8 + n].decode("utf-8"), comp[8 + n:]


def juce_component(xml: str, rest: bytes) -> bytes:
    x = xml.encode("utf-8")
    return b"VC2!" + struct.pack("<I", len(x)) + x + rest


# ------------------------------------------------------------------ templates and loading

def template(plugin: str, prefix: Path | None = None, refresh: bool = False) -> bytes:
    """A state `plugin` saved on this machine (cached; else the newest in your FL files). Only its framing is
    reused: adapters replace the component state."""
    cached = CACHE / f"{plugin}.bin"
    if cached.exists() and not refresh:
        return cached.read_bytes()
    prefix = prefix or default_prefix()
    roots = [p for p in (user_data(prefix), prefix / "drive_c/users") if p.is_dir()]
    ours = hardware_dir(prefix) / "presets"
    found = []
    for f, s in flfile.scan_vst_states(roots, plugin):
        if ours in f.parents:
            continue
        try:
            blocks(s)
        except AdapterError:
            continue
        found.append((f, s))
    if not found:
        raise AdapterError(f"no saved {plugin} state in your FL files yet: add {plugin} to a project once and save "
                           "it (its state is reused as a template)")
    f, state = max(found, key=lambda fs: fs[0].stat().st_mtime)
    CACHE.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(state)
    (CACHE / f"{plugin}.source").write_text(str(f))
    return state


def _db_preset(plugin: str, prefix: Path) -> bytes:
    db = user_data(prefix) / "Image-Line/FL Studio/Presets/Plugin database/Installed"
    for p in sorted(db.rglob(f"{plugin}.fst")):
        if "New" not in p.parts:
            return p.read_bytes()
    raise AdapterError(f"FL hasn't registered {plugin} (fl scan-plugins, or Options > Manage plugins)")


def write_preset(plugin: str, state: bytes, label: str, prefix: Path | None = None) -> str:
    """Write `state` as a preset next to the FL script; returns its path relative to the script folder. FL keeps
    presets it loaded by path, so the folder is named after the content."""
    prefix = prefix or default_prefix()
    data = flfile.with_state(_db_preset(plugin, prefix), state)
    tag = hashlib.sha1(data).hexdigest()[:10]
    safe = re.sub(r'[\\/:*?"<>|]', "_", label).strip() or plugin
    rel = f"presets/{re.sub(r'[^a-z0-9]+', '', plugin.lower())}/{tag}/{safe}.fst"
    dest = hardware_dir(prefix) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel


def load(channel: int | None, plugin: str, state: bytes, label: str, prefix: Path | None = None, call=None) -> int:
    """Load `plugin` with `state` into `channel` (None: a new channel, named `label`). Returns the channel."""
    from .. import client

    # a VST3 takes seconds to load (Surge: ~3 s), past the daemon's default wait
    call = call or (lambda op, **kw: client.request({"op": op, "timeout": 30.0, **kw}))
    rel = write_preset(plugin, state, label, prefix)
    if channel is None:
        res = call("channels.add", path=rel, name_as=label)
        if res.get("ok"):
            channel = len(call("channels.list")["ret"]) - 1
    else:
        res = call("plugins.load", channel=channel, path=rel)
    if not res.get("ok"):
        raise AdapterError(res.get("err", "FL refused the preset"))
    return channel
