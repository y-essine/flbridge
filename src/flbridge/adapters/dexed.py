"""Dexed (DX7): any voice of any cartridge, by name.

Dexed's state (JUCE XML) holds the voice being played as ~180 `PARAM`s plus the whole cartridge it came from
(`<cartridge program= voiceName= sysex=BASE64/>`, the 32-voice DX7 bank). A voice is loaded by writing its
cartridge there and its parameters, unpacked from the DX7 packed voice format, into the PARAMs.
Values are the DX7's own, except detune (-7..7), algorithm (1..32) and transpose (-24..24, 0 = C3).
"""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from . import vst3
from .vst3 import AdapterError
from ..install import default_prefix, user_data

PLUGIN = "Dexed"


def cartridge_dirs(prefix: Path | None = None) -> list[Path]:
    prefix = prefix or default_prefix()
    dirs = [user_data(prefix) / "DigitalSuburban/Dexed/Cartridges"]
    if os.environ.get("FLBRIDGE_DEXED_CARTRIDGES"):
        dirs += [Path(p) for p in os.environ["FLBRIDGE_DEXED_CARTRIDGES"].split(os.pathsep)]
    return [d for d in dirs if d.is_dir()]


def _valid(b: bytes) -> bool:
    return len(b) == 4104 and b[:6] == bytes([0xF0, 0x43, 0x00, 0x09, 0x20, 0x00]) and b[-1] == 0xF7


def _name(voice: bytes) -> str:
    return voice[118:128].decode("ascii", "replace").rstrip()


def voices(match: str | None = None, prefix: Path | None = None) -> list[dict]:
    """Every voice of every cartridge: {cartridge, program (0-31), name}, filtered by words in `match`."""
    words = (match or "").lower().split()
    out = []
    for d in cartridge_dirs(prefix):
        for f in sorted(d.rglob("*.syx")):
            b = f.read_bytes()
            if not _valid(b):
                continue
            for i in range(32):
                name = _name(b[6 + i * 128:6 + (i + 1) * 128])
                v = {"cartridge": str(f.relative_to(d).with_suffix("")), "program": i, "name": name, "path": str(f)}
                if all(w in f"{v['cartridge']} {name}".lower() for w in words):
                    out.append(v)
    return out


def find(spec: str, prefix: Path | None = None) -> dict:
    """A voice by "CARTRIDGE:N" (N 1-32), exact name, or words matching exactly one voice."""
    m = re.fullmatch(r"(.+):(\d+)", spec.strip())
    if m:
        hits = [v for v in voices(None, prefix) if v["cartridge"].lower().endswith(m.group(1).lower())
                and v["program"] == int(m.group(2)) - 1]
    else:
        everything = voices(None, prefix)
        hits = [v for v in everything if v["name"].lower() == spec.strip().lower()] or voices(spec, prefix)
    if len(hits) != 1:
        some = ", ".join(f"{v['cartridge']}:{v['program'] + 1} {v['name']}" for v in hits[:8])
        raise AdapterError(f"{len(hits)} Dexed voices match {spec!r}" + (f": {some}" if hits else ""))
    return hits[0]


def unpack(v: bytes) -> dict[str, int]:
    """A DX7 packed voice (128 bytes) -> Dexed's parameter values (op1..op6; the DX7 stores op6 first)."""
    p: dict[str, int] = {}
    for k in range(6):
        o, n = v[k * 17:(k + 1) * 17], f"op{6 - k}"
        for i in range(4):
            p[f"{n}egRate{i + 1}"], p[f"{n}egLevel{i + 1}"] = o[i], o[4 + i]
        p[f"{n}breakpoint"], p[f"{n}lScaleDepth"], p[f"{n}rScaleDepth"] = o[8], o[9], o[10]
        p[f"{n}lKeyScale"], p[f"{n}rKeyScale"] = o[11] & 3, (o[11] >> 2) & 3
        p[f"{n}rateScaling"], p[f"{n}detune"] = o[12] & 7, ((o[12] >> 3) & 15) - 7
        p[f"{n}ampModeSens"], p[f"{n}keyVelocity"] = o[13] & 3, (o[13] >> 2) & 7
        p[f"{n}outputLevel"], p[f"{n}mode"], p[f"{n}frequencyCoarse"] = o[14], o[15] & 1, (o[15] >> 1) & 31
        p[f"{n}frequencyFine"] = o[16]
    for i in range(4):
        p[f"pitchEgRate{i + 1}"], p[f"pitchEgLevel{i + 1}"] = v[102 + i], v[106 + i]
    p["algorithm"], p["feedback"], p["oscKeySync"] = (v[110] & 31) + 1, v[111] & 7, (v[111] >> 3) & 1
    p["lfoRate"], p["lfoDelay"], p["lfoPmDepth"], p["lfoAmpDepth"] = v[112], v[113], v[114], v[115]
    p["lfoKeySync"], p["lfoWaveform"], p["pitchModSens"] = v[116] & 1, (v[116] >> 1) & 7, (v[116] >> 4) & 7
    p["transpose"] = v[117] - 24
    return p


def state_for(voice: dict, base: bytes) -> bytes:
    cart = Path(voice["path"]).read_bytes()
    i = voice["program"]
    params = unpack(cart[6 + i * 128:6 + (i + 1) * 128])
    xml, rest = vst3.juce_xml(vst3.component(base))

    def param(m: re.Match) -> str:
        k = m.group(1)
        return f'<PARAM id="{k}" value="{float(params[k])}"/>' if k in params else m.group(0)

    xml, n = re.subn(r'<PARAM id="([^"]+)" value="[^"]*"/>', param, xml)
    missing = set(params) - set(re.findall(r'<PARAM id="([^"]+)"', xml))
    if missing:
        raise AdapterError(f"the template Dexed state lacks {len(missing)} voice parameters: another Dexed version?")
    name = voice["name"].replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    cart_xml = f'<cartridge program="{i}" voiceName="{name}" sysex="{base64.b64encode(cart).decode()}"/>'
    xml, n = re.subn(r"<cartridge [^>]*/>", lambda _: cart_xml, xml)
    if n != 1:
        raise AdapterError("the template Dexed state has no cartridge element")
    return vst3.with_component(base, vst3.juce_component(xml, rest))


def load(channel: int | None, spec: str, prefix: Path | None = None, call=None) -> dict:
    """Put Dexed playing voice `spec` on a new channel named after the voice. Only a new channel: loading a state
    into a Dexed that is already running (or reopening its editor) leaves FL's main thread spinning inside Dexed
    under Wine (2026-12-07, Dexed 1.1.1), so `channel` must be None."""
    if channel is not None:
        raise AdapterError("Dexed loads only into a new channel (replacing a running Dexed's state hangs FL): "
                           "use 'new', then delete the old channel")
    voice = find(spec, prefix)
    state = state_for(voice, vst3.template(PLUGIN, prefix))
    ch = vst3.load(channel, PLUGIN, state, voice["name"], prefix, call)
    return {k: voice[k] for k in ("cartridge", "program", "name")} | {"channel": ch}
