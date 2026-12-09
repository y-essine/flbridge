"""Harmony: chord progressions, a bass that follows them (and the kick), arpeggios and melodies, in a key the
actions share (fl.recall("key"))."""

from __future__ import annotations

from ..commander import action
from ._common import FL, instrument, key_of, lengthen, name_of, progression, scale, voice_lead

# name -> (roman numerals, mode, help)
PROGRESSIONS = {
    "Axis (pop)": ("I V vi IV", "major", "the four chords behind a thousand pop songs"),
    "Royal road (city pop)": ("IVmaj7 V7 iii7 vi7", "major", "Japanese city pop and anime's favourite"),
    "Sad trap": ("i VI III VII", "minor", "dark and wide: trap, emo rap, film"),
    "Andalusian": ("i VII VI V", "harmonic minor", "flamenco's walk down, dramatic"),
    "Lo-fi": ("ii7 V7 Imaj7 vi7", "major", "the jazzy ii-V-I, warm sevenths"),
    "Phonk": ("i i VI VII", "minor", "minor, heavy, for drift phonk"),
    "Epic": ("vi IV I V", "major", "the anthem turn: build-ups and choruses"),
    "Dorian groove": ("i7 IV7 i7 IV7", "dorian", "funk, house, smooth vamps"),
    "Doo-wop": ("I vi IV V", "major", "50s ballads and every 'oldies' song"),
    "Neo soul": ("IVmaj7 iii7 ii7 Imaj7", "major", "lush falling sevenths, D'Angelo-ish"),
}
KEYS = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


def _resolve(fl: FL, prog: str | None, key: str | None) -> tuple[str, str, list[list[int]]]:
    name = prog if prog in PROGRESSIONS else None
    if prog and not name:  # roman numerals given
        romans, mode = prog, None
    else:
        name = name or fl.rng.choice(list(PROGRESSIONS))
        romans, mode = PROGRESSIONS[name][0], PROGRESSIONS[name][1]
    if key:
        k = key
    elif mode and fl.recall("key") and fl.recall("key").split(" ", 1)[1:] == [mode]:
        k = fl.recall("key")
    elif mode:
        k = f"{fl.rng.choice(KEYS)} {mode}"
    else:
        k = key_of(fl, None)
    fl.remember("key", k)
    return name or romans, k, progression(romans, k, octave=4)


@action("Chord progression", "Harmony", "A famous progression in a key, voiced smoothly, on a keys channel",
        level="beginner")
def chords(fl: FL, prog: str | None = None, key: str | None = None, bars_per_chord: int = 1, rhythm: str = "hold",
           sound: str = "keys"):
    """prog: a name (flbridge actions --help chord-progression lists them) or roman numerals ("i VI III VII");
    rhythm: hold | stabs | pulse."""
    name, k, chs = _resolve(fl, prog, key)
    voiced = voice_lead(chs, around=64)
    ch = instrument(fl, sound, "Chords" if sound == "keys" else None)
    notes, beat = [], 0.0
    for c in voiced:
        span = 4.0 * bars_per_chord
        if rhythm == "stabs":  # offbeat stabs (house, reggae)
            hits = [(b + 0.5, 0.35) for b in range(int(span))]
        elif rhythm == "pulse":
            hits = [(b * 0.5, 0.4) for b in range(int(span * 2))]
        else:
            hits = [(0.0, span - 0.05)]
        for at, ln in hits:
            for i, key_ in enumerate(sorted(c)):
                notes.append({"key": key_, "pos": beat + at, "len": ln, "vel": 0.72 - 0.04 * i})
        beat += span
    bars = int(beat // 4)
    lengthen(fl, max(bars, 1))
    ch.notes(notes)
    fl.remember("chords", {"name": name, "key": k, "chords": voiced, "bars_per_chord": bars_per_chord})
    from ..commander import flat_key

    chord_names = " ".join(_chord_name(c, flat_key(k)) for c in chs)
    fl.say(f"{name} in {k}: {chord_names}")
    return {"progression": name, "key": k, "chords": chord_names}


def _chord_name(c: list[int], flats: bool = False) -> str:
    root = c[0] % 12
    iv = sorted({(k - c[0]) % 12 for k in c})
    q = {(0, 4, 7): "", (0, 3, 7): "m", (0, 3, 6): "dim", (0, 4, 8): "aug", (0, 4, 7, 10): "7", (0, 4, 7, 11): "maj7",
         (0, 3, 7, 10): "m7", (0, 3, 6, 10): "m7b5"}.get(tuple(iv), "")
    return name_of(root + 60, flats)[:-1] + q


def _need_chords(fl: FL) -> dict:
    got = fl.recall("chords")
    if not got:
        chords(fl)
        got = fl.recall("chords")
    return got


@action("Bassline", "Harmony", "A bass on the chords' roots, hitting with the kick of the last groove",
        level="beginner")
def bassline(fl: FL, style: str = "kick"):
    """style: kick (on the groove's kicks) | eighths | long."""
    h = _need_chords(fl)
    g = fl.recall("groove")
    kicks = []
    if g and style == "kick":
        for line in g["grid"].strip().splitlines():
            w, p = line.split(None, 1)
            if w == "kick":
                p = p.replace(" ", "")
                kicks = [i for i, c in enumerate(p) if c in "xX"]
                klen = len(p)
    ch = instrument(fl, "bass")
    notes, per = [], 16 * h["bars_per_chord"]
    total = per * len(h["chords"])
    for n, c in enumerate(h["chords"]):
        root = min(c) % 12 + 36  # C3..B3
        start = n * per
        if style == "eighths":
            hits = [(s, 1.6) for s in range(0, per, 2)]
        elif style == "long" or not kicks:
            hits = [(0, per - 0.2)]
        else:  # on the kick's steps (the kick line repeats), each held to the next hit
            on = [s for s in range(per) if (start + s) % klen in kicks] or [0]
            hits = [(s, (on[i + 1] if i + 1 < len(on) else per) - s - 0.3) for i, s in enumerate(on)]
        for s, ln in hits:
            notes.append({"key": root, "pos": start + s, "len": max(0.5, ln), "vel": 0.8})
    lengthen(fl, total // 16)
    ch.notes(notes, unit="steps")
    fl.say(f"bassline ({style}) under {h['name']}")
    return {"notes": len(notes)}


@action("Arpeggio", "Harmony", "The chords broken into a running 16th-note arpeggio on a pluck")
def arpeggio(fl: FL, shape: str = "up", octaves: int = 2, rate: int = 16):
    """shape: up | down | updown | random; rate: 8 | 16 (notes per bar)."""
    h = _need_chords(fl)
    ch = instrument(fl, "pluck")
    step = 16 // rate
    notes, per = [], 16 * h["bars_per_chord"]
    for n, c in enumerate(h["chords"]):
        tones = sorted(c)
        pool = [k + 12 * o for o in range(octaves) for k in tones]
        if shape == "down":
            pool = pool[::-1]
        elif shape == "updown":
            pool = pool + pool[-2:0:-1]
        for i, s in enumerate(range(0, per, step)):
            k = fl.rng.choice(pool) if shape == "random" else pool[i % len(pool)]
            notes.append({"key": k + 12, "pos": n * per + s, "len": step * 0.9, "vel": 0.8 if i % 4 == 0 else 0.62})
    lengthen(fl, len(h["chords"]) * h["bars_per_chord"])
    ch.notes(notes, unit="steps")
    fl.say(f"{shape} arpeggio over {h['name']}")
    return {"notes": len(notes)}


@action("Melody", "Harmony", "A singable lead: a rhythm motif repeated with answers, chord tones on the beats",
        level="beginner")
def melody(fl: FL, seed: int | None = None, density: float = 0.55):
    import random

    rng = random.Random(seed) if seed is not None else fl.rng
    h = _need_chords(fl)
    sc = scale(h["key"], 5)
    pool = sorted({k + 12 * o for o in (-1, 0, 1) for k in sc})
    per = 16 * h["bars_per_chord"]
    # one bar of rhythm, used for every bar: call and response (the even bars end long)
    motif = [s for s in range(16) if s == 0 or rng.random() < density * (1.2 if s % 4 == 0 else 0.6 if s % 2 else 0.9)]
    notes, prev = [], None
    for n, c in enumerate(h["chords"]):
        tones = {k % 12 for k in c}
        for bar in range(h["bars_per_chord"]):
            answer = (n * h["bars_per_chord"] + bar) % 2 == 1
            steps = motif if not answer else [s for s in motif if s < 10] + [12]
            for i, s in enumerate(steps):
                strong = s % 4 == 0
                cands = [k for k in pool if (k % 12 in tones) or not strong]
                if prev is not None:
                    cands = sorted(cands, key=lambda k: abs(k - prev) + rng.random() * 3)[:4]
                k = rng.choice(cands[:3] if cands else pool)
                nxt = steps[i + 1] if i + 1 < len(steps) else 16
                pos = n * per + bar * 16 + s
                notes.append({"key": k, "pos": pos, "len": max(1, nxt - s - (0.3 if not answer else 0)),
                              "vel": 0.82 if strong else 0.68})
                prev = k
    # end on the root
    if notes:
        root = min(pool, key=lambda k: abs(k - notes[-1]["key"]) if k % 12 == sc[0] % 12 else 99)
        notes[-1]["key"] = root
    ch = instrument(fl, "lead")
    lengthen(fl, len(h["chords"]) * h["bars_per_chord"])
    ch.notes(notes, unit="steps")
    fl.say(f"a melody in {h['key']}, {len(notes)} notes (run it again for another)")
    return {"notes": len(notes)}


@action("Change key", "Harmony", "Move the shared key (and rewrite the chords in it): key=\"F# minor\"")
def change_key(fl: FL, key: str = "random"):
    h = fl.recall("chords")
    mode = (h or {}).get("key", "A minor").split(" ", 1)[1]
    k = key if key != "random" else f"{fl.rng.choice(KEYS)} {mode}"
    fl.remember("key", k)
    if h:
        return chords(fl, prog=h["name"], key=k, bars_per_chord=h["bars_per_chord"])
    fl.say(f"key: {k}")
    return {"key": k}


def _named(name: str):
    romans, mode, hlp = PROGRESSIONS[name]

    def run(fl: FL, key: str | None = None, rhythm: str = "hold"):
        return chords(fl, prog=name, key=key, rhythm=rhythm)

    run.__name__ = "prog_" + "".join(c if c.isalnum() else "_" for c in name.lower())
    action(f"{name} chords", "Harmony", f"{romans} in {mode}: {hlp}", id="chords-" + run.__name__[5:].strip("_"))(run)


for _p in ("Royal road (city pop)", "Sad trap", "Lo-fi", "Phonk", "Neo soul"):
    _named(_p)
