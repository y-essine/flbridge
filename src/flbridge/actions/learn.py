"""Learn: explanations of the project, the mix, the selected sound and music theory, in plain words."""

from __future__ import annotations

from ..commander import action, all_actions
from ._common import FL, name_of, progression, scale


@action("Explain my mix", "Learn", "Listens to 8 bars silently and says what stands out, in plain words",
        level="beginner")
def explain_mix(fl: FL, bars: float = 8):
    a = fl.listen(bars)
    l, r = a["loudness"], a.get("regions", {})
    lines = [f"overall {l['integrated']} LUFS, peaks at {l['peak']} dBFS"]
    if l["peak"] > -0.5:
        lines.append("it touches 0 dB: turn the loudest tracks down a little, or put a limiter on Master")
    if l["integrated"] < -18:
        lines.append("it's quiet: that's fine while you write; loudness comes last, at mastering")
    if r.get("sub") is not None and r.get("low") is not None and max(r["sub"], r["low"]) > -3:
        lines.append("the low end dominates: check that kick and bass don't fight (cut one where the other lives)")
    if r.get("air") is not None and r["air"] < -24:
        lines.append("little top end: hats or air (a high shelf) would brighten it")
    loud = [i for i in a["inserts"] if i.get("level") is not None][:3]
    if loud:
        lines.append("loudest tracks: " + ", ".join(f"{i['name']} ({i['level']} dB)" for i in loud))
    lines += a.get("notes", [])[:3]
    for ln in lines:
        fl.say(ln)
    fl.notify(" / ".join(lines[:3]), "Your mix")
    return lines


@action("What's this sound?", "Learn", "The selected channel: what plays it, its presets, its main knobs",
        level="beginner")
def whats_this(fl: FL):
    ch = fl.selected
    info = ch.info
    out = [f"{info['name']}: {info.get('plugin') or info['type']}, to mixer track {info['track']}"]
    try:
        own = fl.call("plugins.presets", channel=ch.index, limit=0)
        out.append(f"{own['total']} presets of its own, now: {own['current'] or '(edited)'}")
        params = fl.call("plugins.params", channel=ch.index, limit=8)["params"]
        out.append("knobs: " + ", ".join(f"{p['name']} {p['text'].strip()}" for p in params))
    except Exception:  # noqa: BLE001 - a sampler
        out.append("a sample player: its sound is the audio file")
    for ln in out:
        fl.say(ln)
    return out


@action("Scale and chords of the key", "Learn", "The notes of the song's key and the chords that live in it",
        level="beginner")
def key_sheet(fl: FL, key: str | None = None):
    k = key or fl.recall("key") or "A minor"
    from ..commander import flat_key

    fl_ = flat_key(k)
    notes = " ".join(name_of(n, fl_)[:-1] for n in scale(k))
    minor = "minor" in k
    romans = "i ii° III iv v VI VII" if minor else "I ii iii IV V vi vii°"
    chs = progression(romans, k)
    from .harmony import _chord_name

    out = [f"{k}: {notes}", "chords: " + "  ".join(f"{r}={_chord_name(c, fl_)}" for r, c in zip(romans.split(), chs))]
    for ln in out:
        fl.say(ln)
    return out


@action("What can flbridge do?", "Learn", "A tour of the command panel's categories, and how to add your own",
        level="beginner")
def tour(fl: FL):
    by: dict[str, int] = {}
    for a in all_actions():
        by[a.category] = by.get(a.category, 0) + 1
    fl.say(", ".join(f"{c}: {n}" for c, n in by.items()))
    fl.say("your own: flbridge actions --new \"My idea\", edit the file, it shows up under Yours")
    return by
