"""Shared by the built-in actions: instrument channels made once and reused by name, the groove library, and
small musical helpers."""

from __future__ import annotations

from ..commander import FL, Channel, CommanderError, chord, name_of, note, progression, scale, voice_lead  # noqa: F401

# role -> channel name and the presets to try, in order: (words, plugin)
INSTRUMENTS = {  # role -> channel name, presets to try in order: ("Category/Name" as FL files it, plugin)
    "keys": ("Chords", [("Piano/Electric", "Sytrus"), ("Keyboard/Rhodes", "Harmor"), ("Default/Rhodes", "Sakura")]),
    "pad": ("Pad", [("Pad/Warm", "Sytrus"), ("Pad/Soft & warm", "Harmor")]),
    "bass": ("Bass", [("Bass/Sub bass", "Sytrus"), ("X Olbaid/Bass/Bass Sub", "Harmless")]),
    "pluck": ("Arp", [("Keyboards/Pluck 1 GOL", "Harmless"), ("X Olbaid/Pluck/Pluck Rhodes", "Harmor")]),
    "lead": ("Lead", [("X Nucleon/Lead/One Lead", "Harmless"), ("X Nucleon/Lead/70 Lead", "Harmless")]),
}


def _preset(spec: str, plugin: str) -> dict:
    from .. import presets

    cat, _, name = spec.rpartition("/")
    for e in presets.search(name, plugin=plugin, limit=None):
        if e["name"].lower() == name.lower() and e["category"].lower() == cat.lower():
            return e
    return presets.pick(f"{cat.replace('/', ' ')} {name}", plugin)


def instrument(fl: FL, role: str, name: str | None = None) -> Channel:
    """The channel called `name` (default: the role's), or a new one with the role's preset."""
    from .. import presets

    default, choices = INSTRUMENTS[role]
    name = name or default
    for c in fl.channels:
        if c.info["name"].lower() == name.lower():
            return c
    err = None
    for spec, plugin in choices:
        try:
            before = len(fl.call("channels.list"))
            presets.load("new", _preset(spec, plugin))
            chs = fl.call("channels.list")
            if len(chs) <= before:
                raise CommanderError("FL didn't add the channel")
            ch = Channel(fl, len(chs) - 1)
            ch.name = name
            fl.say(f"new channel {name}: {plugin} {spec}")
            return ch
        except Exception as e:  # noqa: BLE001 - the next choice
            err = e
    raise CommanderError(f"couldn't load a {role} preset: {err}")


def eight_oh_eight(fl: FL) -> Channel:
    """An "808" channel: FLEX with one of its 808s (or, without that pack, one of its basses), else a sub bass."""
    for c in fl.channels:
        if c.info["name"].lower() == "808":
            return c
    try:
        ch = fl.add_channel(plugin="FLEX", name="808")
        own = fl.call("plugins.presets", channel=ch.index, limit=500)["presets"]
        pick = [p["name"] for p in own if "808" in p["name"]] or [p["name"] for p in own if "sub" in p["name"].lower()] \
            or [p["name"] for p in own if p["name"].upper().startswith("BAS")]
        if pick:
            ch.preset(pick[0])
            fl.say(f"808: FLEX {pick[0]}")
        ch.name = "808"
        return ch
    except Exception:  # noqa: BLE001 - no FLEX: a synth
        return instrument(fl, "bass", "808")


def key_of(fl: FL, key: str | None) -> str:
    """The key to use: given, else the one the last harmony action used, else A minor."""
    k = key or fl.recall("key") or "A minor"
    fl.remember("key", k)
    return k


def lengthen(fl: FL, bars: int):
    """Make the current pattern `bars` bars long (16 steps a bar)."""
    fl.call("patterns.set", pattern=fl.pattern, length=int(bars * 16))
