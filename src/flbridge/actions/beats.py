"""Beats: grooves written onto the drum channels (made from FL's factory samples when the project has none)."""

from __future__ import annotations

from ..commander import action
from ._common import FL, lengthen

# name -> (tempo, swing, help, grid). One char per 16th: x hit, X accent, o ghost, 2/3/4 a roll, - rest.
GROOVES = {
    "House": (124, 0.0, "Four on the floor: kick every beat, claps on 2 and 4, open hats on the offbeats", """
        kick     X---x---X---x---
        clap     ----X-------X---
        openhat  --x---x---x---x-
        hat      o-o-o-o-o-o-o-o-
    """),
    "Boom bap": (90, 0.55, "Dusty 90s hip-hop: lazy swung hats, a fat snare on 2 and 4", """
        kick     X-------x-x-----X-------x--x----
        snare    ----X-------X-------X-------X--o
        hat      x-o-x-o-x-o-x-o-x-o-x-o-x-o-x-ox
    """),
    "Trap": (140, 0.0, "Half-time trap: rolling hats, a clap on 3, a bouncy kick", """
        kick     X-----x---x-----X-x-----x-----x-
        clap     --------X---------------X-------
        hat      x-x-x-x-x3x-x-x-x-x-x-x-x-x-4-x-
        openhat  --------------x-----------------
    """),
    "Drill": (142, 0.0, "UK drill: skippy kicks, snare on 3, triplet-feel hats", """
        kick     X------x--x--------x------x-----
        snare    --------X-----o---------X----o--
        hat      x--x--x-x--x--x-x--x-3x-x--x--x-
    """),
    "Phonk": (130, 0.0, "Memphis/drift phonk: punchy kick, hard clap on 3, busy hats (add Phonk cowbell on top)", """
        kick     X-------x-x-----X-------x---x---
        clap     --------X---------------X-------
        hat      x-x-x-x-x-x-x2x-x-x-x-x-x-x-x3x-
    """),
    "Reggaeton": (95, 0.0, "Dembow: kick on every beat, the snare's 3-3-2 bounce", """
        kick     X---x---X---x---
        snare    ---x--x----x--x-
        hat      x-x-x-x-x-x-x-x-
    """),
    "Lo-fi": (82, 0.6, "Lo-fi hip-hop: soft swung hats with ghosts, a sleepy kick", """
        kick     X------x--x-----X-------x-------
        snare    ----X-------X--o----X-------X---
        hat      x-o-x-o-x-o-x-oxx-o-x-o-x-o-xoo-
    """),
    "Drum & bass": (172, 0.0, "Two-step: kick on 1 and the and of 3, snare on 2 and 4", """
        kick     X---------X-----X-------x-x-----
        snare    ----X-------X-------X-------X---
        hat      x-x-x-x-x-x-x-x-x-x-x-x-x-x-x-x-
    """),
    "Afrobeats": (108, 0.15, "Afrobeats: a rolling kick, rim clicks on the 3-3-2, a shaker", """
        kick     X-----x-X-----x-
        rim      ---x--x----x--x-
        hat      x-xxx-xxx-xxx-xx
        perc     ------x-------x-
    """),
    "Jersey club": (140, 0.0, "Jersey club: the triplet-y kick run, claps on 2 and 4", """
        kick     X---x---x-x-x---X---x---x-x-x-x-
        clap     ----X-------X-------X-------X---
        hat      x-x-x-x-x-x-x-x-x-x-x-x-x-x-x-x-
    """),
    "Rock": (118, 0.0, "A straight rock beat: kick 1 and 3, snare 2 and 4, eighth hats, a crash to open", """
        crash    x---------------
        kick     X-------X-x-----
        snare    ----X-------X---
        hat      x-x-x-x-x-x-x-x-
    """),
}


def play_groove(fl: FL, name: str, keep_tempo: bool = False, swing: float | None = None, bars: int | None = None):
    tempo, sw, _help, grid = GROOVES[name]
    if not keep_tempo:
        fl.tempo = tempo
    lines = [ln.split(None, 1) for ln in grid.strip().splitlines()]
    length = max(len(p.replace(" ", "")) for _w, p in lines) // 16
    lengthen(fl, bars or length)
    used = fl.grid(grid, swing=sw if swing is None else swing, bars=bars)
    fl.call("patterns.set", pattern=fl.pattern, name=name)
    fl.remember("groove", {"name": name, "grid": grid, "swing": sw if swing is None else swing})
    fl.say(f"{name} at {fl.tempo:g} bpm on {', '.join(used)}")
    return {"groove": name, "channels": used}


def _make(name: str):
    tempo, _sw, hlp, _grid = GROOVES[name]

    def run(fl: FL, keep_tempo: bool = False, swing: float | None = None, bars: int | None = None):
        return play_groove(fl, name, keep_tempo, swing, bars)

    run.__name__ = "groove_" + name.lower().replace(" ", "_").replace("&", "and").replace("-", "_")
    level = "beginner" if name in ("House", "Boom bap", "Trap", "Lo-fi") else "any"
    action(f"{name} groove", "Beats", f"{hlp} ({tempo} bpm)", level=level, id=f"groove-{run.__name__[7:]}")(run)


for _n in GROOVES:
    _make(_n)


def _grid_lines(groove: dict) -> list[list[str]]:
    return [ln.split(None, 1) for ln in groove["grid"].strip().splitlines()]


def _write(fl: FL, lines: list[list[str]], groove: dict, label: str):
    grid = "\n".join(f"{w:8} {p}" for w, p in lines)
    fl.grid(grid, swing=groove.get("swing", 0))
    fl.remember("groove", {**groove, "grid": grid})
    fl.say(label)


@action("Mutate the groove", "Beats", "A variation of the last groove: a moved kick, ghost snares, a hat roll",
        level="beginner")
def mutate(fl: FL, amount: int = 3, seed: int | None = None):
    g = fl.recall("groove")
    if not g:
        return play_groove(fl, fl.rng.choice(list(GROOVES)))
    rng = fl.rng if seed is None else __import__("random").Random(seed)
    lines = [[w, p.replace(" ", "")] for w, p in _grid_lines(g)]
    done = []
    for _ in range(amount):
        w, p = rng.choice(lines)
        p = list(p)
        i = rng.randrange(len(p))
        if w in ("hat", "openhat") and p[i] in "xo":
            p[i] = rng.choice("23")
            done.append(f"{w} roll on step {i + 1}")
        elif w in ("snare", "clap", "rim") and p[i] == "-":
            p[i] = "o"
            done.append(f"ghost {w} on step {i + 1}")
        elif w == "kick":
            hits = [k for k, c in enumerate(p) if c in "xX" and k % 16]
            if hits:
                k = rng.choice(hits)
                to = k + rng.choice((-1, 1))
                if 0 < to < len(p) and p[to] == "-":
                    p[k], p[to] = "-", p[k]
                    done.append(f"kick {k + 1} -> {to + 1}")
        for row in lines:
            if row[0] == w:
                row[1] = "".join(p)
                break
    _write(fl, lines, g, "mutated: " + (", ".join(done) or "nothing this time, try again"))
    return done


@action("Add a fill", "Beats", "A snare roll building through the last beat of the groove", level="beginner")
def fill(fl: FL):
    g = fl.recall("groove")
    if not g:
        play_groove(fl, "Boom bap")
        g = fl.recall("groove")
    lines = [[w, p.replace(" ", "")] for w, p in _grid_lines(g)]
    who = next((r for r in lines if r[0] in ("snare", "clap")), None)
    if who is None:
        lines.append(["snare", "-" * len(lines[0][1])])
        who = lines[-1]
    p = list(who[1])
    n = len(p)
    p[n - 4:] = list("o234")
    who[1] = "".join(p)
    _write(fl, lines, g, f"fill: a {who[0]} roll on the last beat")


@action("Phonk cowbell", "Beats", "The Memphis cowbell riff, in the song's key, on an 808 cowbell", level="beginner")
def phonk_cowbell(fl: FL, key: str | None = None):
    from ._common import key_of, scale

    k = key or fl.recall("key") or "C# minor"
    if " minor" not in k:  # phonk lives in minor: the relative minor of a major key
        from ..commander import SHARPS, note as _note

        k = f"{SHARPS[(_note(k.split()[0] + '5') - 3) % 12]} minor"
    k = key_of(fl, k)
    sc = scale(k, 5)
    root = sc[0] - 12 if sc[0] > 66 else sc[0]  # stay near the sample's own pitch (C5)
    sc = [x - sc[0] + root for x in sc]
    # (step, scale degree): two bars of the classic bouncing riff
    riff = [(0, 0), (3, 0), (6, 2), (8, 4), (10, 3), (12, 2), (14, 0),
            (16, 0), (19, 0), (22, 2), (24, 6), (26, 4), (28, 3), (30, 4)]
    cb = fl.drum("cowbell")
    deg = lambda d: sc[d % 7] + 12 * (d // 7) - (12 if d == 6 else 0)  # noqa: E731
    cb.clear_steps()
    lengthen(fl, 2)
    cb.notes([{"key": deg(d), "pos": s, "len": 2, "vel": 0.9 if s % 8 == 0 else 0.75} for s, d in riff], unit="steps")
    if not fl.recall("groove"):
        play_groove(fl, "Phonk")
    fl.say(f"phonk cowbell in {k}")
    return {"key": k}


@action("Fresh pattern", "Beats", "Jump to the first empty pattern, to start something new without losing this",
        level="beginner")
def fresh_pattern(fl: FL):
    used = {int(n) for n in fl.call("patterns.list")}
    n = max(used | {fl.pattern}) + 1
    fl.pattern = n
    fl.remember("groove", None)
    fl.say(f"pattern {n}: a blank page")
    return {"pattern": n}
