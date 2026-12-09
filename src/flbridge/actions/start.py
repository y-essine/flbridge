"""Start: one-click ways in, for a blank project or a curious beginner."""

from __future__ import annotations

from ..commander import action, client, forget_last, last_action
from ._common import FL


@action("Make me a beat", "Start", "A random groove from the beat library, at its tempo (run it again for another)",
        level="beginner")
def make_a_beat(fl: FL, style: str | None = None):
    from .beats import GROOVES, play_groove

    names = list(GROOVES)
    last = (fl.recall("groove") or {}).get("name")
    pick = style if style in GROOVES else fl.rng.choice([n for n in names if n != last] or names)
    return play_groove(fl, pick)


@action("Song idea", "Start", "A whole sketch in one go: a beat, chords, a bassline on the kick and a melody",
        level="beginner")
def song_idea(fl: FL, style: str | None = None, key: str | None = None):
    from . import harmony
    from .beats import GROOVES, play_groove

    pairs = {"Lo-fi": "Lo-fi", "Trap": "Sad trap", "Boom bap": "Neo soul", "House": "Dorian groove",
             "Phonk": "Phonk", "Afrobeats": "Axis (pop)", "Reggaeton": "Sad trap", "Drill": "Andalusian"}
    beat = style if style in GROOVES else fl.rng.choice(list(pairs))
    play_groove(fl, beat)
    harmony.chords(fl, prog=pairs.get(beat, "Axis (pop)"), key=key,
                   rhythm="stabs" if beat in ("House", "Reggaeton") else "hold",
                   bars_per_chord=1 if beat in ("House", "Afrobeats", "Reggaeton") else 2)
    harmony.bassline(fl, style="kick")
    harmony.melody(fl)
    h = fl.recall("chords")
    fl.notify(f"{beat} idea in {h['key']}: drums, chords, bass and a melody. Press play!", "Song idea")
    return {"beat": beat, "key": h["key"], "progression": h["name"]}


@action("What's in my project?", "Start", "A quick tour: tempo, channels, patterns, mixer tracks in use, effects",
        level="beginner")
def tour(fl: FL):
    chs = fl.call("channels.list")
    mix = fl.call("mixer.list")
    pats = fl.call("patterns.list")
    t = fl.call("transport.get")
    used = sorted({c["track"] for c in chs if c.get("track")})
    fx = [(i, m["name"], list(m.get("slots", {}).values())) for i, m in enumerate(mix) if m.get("slots")]
    lines = [f"{t['tempo']:g} bpm, pattern {t['pattern']} of {len(pats) or 1}, {len(chs)} channels",
             "channels: " + ", ".join(c["name"] for c in chs)[:150],
             f"mixer: {len(used)} inserts in use" + (", effects on " + "; ".join(
                 f"{n}: {', '.join(e)}" for _i, n, e in fx[:4]) if fx else "")]
    for ln in lines:
        fl.say(ln)
    return {"tempo": t["tempo"], "channels": len(chs), "patterns": len(pats), "inserts": used}


@action("Undo last action", "Start", "Take back everything the last command panel action changed", level="beginner")
def undo_last(fl: FL):
    last = last_action()
    if not last or not last.get("undo_steps"):
        fl.say("nothing to undo from the command panel")
        return None
    r = client.call("undo", n=int(last["undo_steps"]))
    if not r.get("ok"):
        fl.say(f"couldn't undo {last['title']}: {r.get('err')}")
        return r
    forget_last()
    fl.say(f"undid {last['title']} ({last['undo_steps']} changes)")
    return {"undid": last["title"], "steps": last["undo_steps"]}


@action("Drum kit", "Start", "Make sure the project has kick, snare, clap, hats, crash: FL's 808s for what's missing",
        level="beginner")
def drum_kit(fl: FL):
    have = []
    for role in ("kick", "snare", "clap", "hat", "openhat", "crash"):
        before = len(fl.call("channels.list"))
        c = fl.drum(role)
        have.append(f"{role}: {c.info['name']}" + (" (new)" if len(fl.call("channels.list")) > before else ""))
    fl.say("; ".join(have))
    return have
