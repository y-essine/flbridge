"""Live: transport and tempo moves, and performance tricks timed to the tempo while the song plays."""

from __future__ import annotations

import time

from ..commander import CommanderError, action
from ._common import FL


@action("Play / stop", "Live", "Start or stop playback (this one makes sound!)", level="beginner", plays=True)
def play_stop(fl: FL):
    if fl.playing:
        fl.stop()
        fl.say("stopped")
    else:
        fl.play()
        fl.say("playing")


def _tempo(title: str, aid: str, hlp: str, f):
    def run(fl: FL):
        t = fl.tempo
        fl.tempo = round(max(10.0, min(522.0, f(t))), 2)
        fl.say(f"tempo {t:g} -> {fl.tempo:g}")

    run.__name__ = "tempo_" + "".join(c for c in title.lower() if c.isalnum())
    action(title, "Live", hlp, id=aid)(run)


_tempo("Tempo +5", "tempo-up", "Five bpm faster", lambda t: t + 5)
_tempo("Tempo -5", "tempo-down", "Five bpm slower", lambda t: t - 5)
_tempo("Half time", "half-time", "Half the tempo: everything at half speed", lambda t: t / 2)
_tempo("Double time", "double-time", "Twice the tempo", lambda t: t * 2)


def _beats(fl: FL, n: float) -> float:
    return 60.0 / fl.tempo * n


def _drums_and_bass(fl: FL):
    keep = ("kick", "808", "bass", "sub")
    return [c for c in fl.channels if any(w in c.info["name"].lower() for w in keep)]


@action("Drop: cut the low end", "Live", "Kick and bass out for one bar, then back in on the one (while playing)",
        plays=True)
def drop(fl: FL, beats: float = 4):
    if not fl.playing:
        fl.play()
    cut = [c for c in _drums_and_bass(fl) if not c.info["mute"]]
    if not cut:
        raise CommanderError("no kick or bass channel to cut")
    for c in cut:
        c.mute = True
    fl.say(f"cut {', '.join(c.info['name'] for c in cut)} for {beats:g} beats")
    time.sleep(_beats(fl, beats))
    for c in cut:
        c.mute = False
    fl.say("and back in!")


@action("Mute the drums", "Live", "Mute every drum channel; press again to bring them back")
def mute_drums(fl: FL):
    from ..commander import ROLES

    words = [w for r in ("kick", "snare", "clap", "hat", "openhat", "rim", "crash", "perc", "cowbell")
             for w in ROLES[r][0] if len(w) > 2]
    drums = [c for c in fl.channels if any(w in c.info["name"].lower() for w in words)]
    on = not any(c.info["mute"] for c in drums)
    for c in drums:
        c.mute = on
    fl.say(("muted " if on else "unmuted ") + ", ".join(c.info["name"] for c in drums))


@action("Riser: filter sweep", "Live", "A low-pass opening up over 8 beats on Master (Fruity Filter, added once)",
        plays=True)
def riser(fl: FL, beats: float = 8, down: bool = False):
    m = fl.mixer.master
    slot = m.effect("Fruity Filter")
    if slot is None:
        slot = m.add_effect("Fruity Filter")
        fl.say("added Fruity Filter to Master")
    if not fl.playing:
        fl.play()
    params = fl.call("plugins.params", track=0, slot=slot, limit=50)["params"]
    cut = next((p for p in params if "cut" in p["name"].lower()), None)
    if cut is None:
        raise CommanderError("Fruity Filter shows no cutoff")
    start, end = (0.12, 1.0) if not down else (1.0, 0.12)
    steps, dur = 48, _beats(fl, beats)
    for i in range(steps + 1):
        x = i / steps
        v = start + (end - start) * (x ** 2 if not down else 1 - (1 - x) ** 2)
        fl.call("plugins.set", track=0, slot=slot, param=cut["param"], value=v, undo=False)
        time.sleep(dur / steps)
    fl.call("plugins.set", track=0, slot=slot, param=cut["param"], value=1.0, undo=False)
    fl.say("swept " + ("down" if down else "up"))


@action("Stop everything", "Live", "Stop playback and let the sound die (the panic button)", level="beginner")
def panic(fl: FL):
    fl.stop()
    fl.say("stopped")
