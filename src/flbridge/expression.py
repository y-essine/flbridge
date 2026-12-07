"""Performance curves from a melody: what a player does between and inside the notes.

Notes alone give a synth or wind lead nothing between note-ons, which is what makes it sound robotic. These turn a
note list into the continuous gestures a player adds, as automation curves for `automation.write`:

- pitch (cents): delayed vibrato that fades in, drifts in rate and varies in depth from note to note, scoops
  into notes (after a leap up, at phrase starts), falls off phrase ends, a little intonation per note;
- dynamics (0..1): each note's onset and swell (long notes crescendo then taper: messa di voce), the phrase
  arc, the last note dying away.

Notes are dicts {pos, len (beats, song time), key, vel?}. Curves are [(beat, value)] in song beats, then mapped
to a target's 0..1 (`cents_to_value` for channel pitch, `scaled` for volumes) and thinned (`simplify`).
Deterministic for a seed.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

EPS = 0.004  # beats: two points this close make a step


@dataclass
class Vibrato:
    rate: float = 5.3          # Hz
    depth: float = 20.0        # cents, peak deviation, at full depth
    delay: float = 0.22        # s after the note starts before it begins
    rise: float = 0.5          # s from start to full depth
    min_len: float = 0.42      # s: shorter notes get none
    rate_drift: float = 0.07   # how far the rate wanders (relative)
    depth_vary: float = 0.3    # per-note depth variation (relative)
    final: float = 1.35        # depth on a phrase's last note (players lean on it)
    steps: int = 10            # points per cycle


@dataclass
class Scoop:
    cents: float = -80.0       # start this far below the note
    time: float = 0.075        # s to reach it
    leap: int = 3              # scoop a note this many semitones above the one before...
    chance: float = 0.55       # ...with this chance; phrase starts too
    vary: float = 0.35


@dataclass
class Fall:
    cents: float = -220.0      # at the end of a phrase's last note
    time: float = 0.16         # s before the note ends that it starts
    min_len: float = 0.3       # s: only notes this long
    chance: float = 0.6


@dataclass
class Dynamics:
    onset: float = 0.72        # level a note starts at (of its peak)
    attack: float = 0.11       # s to reach the peak on short notes
    long: float = 0.7          # s: notes this long swell and taper
    taper: float = 0.82        # a long note's end level
    final_taper: float = 0.55  # the phrase's last long note dies to this
    arc: float = 0.12          # phrase arc: the middle this much above the ends
    rest: float = 0.8          # level between phrases
    slur: float = 0.92         # onset of a note slurred from the one before (no gap: no new breath)
    velocity: float = 0.35     # how much note velocity (0..1, 0.78 = neutral) moves the peak


@dataclass
class Style:
    vibrato: Vibrato | None = field(default_factory=Vibrato)
    scoop: Scoop | None = field(default_factory=Scoop)
    fall: Fall | None = field(default_factory=Fall)
    intonation: float = 4.0    # cents of random pitch offset per note
    phrase_gap: float = 0.5    # beats of silence that end a phrase


def phrases(notes: list[dict], gap: float = 0.5) -> list[list[dict]]:
    ns = sorted(notes, key=lambda n: (float(n["pos"]), -int(n.get("key", 60))))
    out: list[list[dict]] = []
    for n in ns:
        if out and float(n["pos"]) - max(float(m["pos"]) + float(m["len"]) for m in out[-1]) < gap:
            out[-1].append(n)
        else:
            out.append([n])
    return out


def _mono(phrase: list[dict]) -> list[dict]:
    """The top line of a phrase: one note at a time (chords/overlaps keep the highest note)."""
    out: list[dict] = []
    for n in phrase:
        if out and abs(float(n["pos"]) - float(out[-1]["pos"])) < 1e-6:
            continue
        out.append(n)
    return out


def pitch(notes: list[dict], bpm: float, style: Style | None = None, seed: int = 1) -> list[tuple[float, float]]:
    """The pitch gesture in cents, [(beat, cents)]: 0 = as written."""
    st = style or Style()
    rng = random.Random(seed)
    spb = 60.0 / bpm  # seconds per beat
    pts: list[tuple[float, float]] = [(0.0, 0.0)]
    phase = 0.0
    for ph in phrases(notes, st.phrase_gap):
        line = _mono(ph)
        for i, n in enumerate(line):
            s, ln = float(n["pos"]), float(n["len"])
            nxt = float(line[i + 1]["pos"]) if i + 1 < len(line) else None
            e = min(s + ln, nxt) if nxt is not None else s + ln
            last = i == len(line) - 1
            base = rng.gauss(0, st.intonation / 2) if st.intonation else 0.0
            # the onset: a scoop from below, or straight to the note
            sc = st.scoop
            leap = i > 0 and int(n.get("key", 60)) - int(line[i - 1].get("key", 60)) >= (sc.leap if sc else 99)
            if sc and (i == 0 or leap) and rng.random() < sc.chance:
                depth = sc.cents * (1 + rng.uniform(-sc.vary, sc.vary))
                t1 = s + sc.time / spb
                pts += [(s, base + depth), (s + 0.45 * (t1 - s), base + depth * 0.3), (t1, base)]
            else:
                pts.append((s, base))
            # vibrato, between the onset and the end (or the fall)
            fl = st.fall
            falls = fl is not None and last and (e - s) * spb >= fl.min_len and rng.random() < fl.chance
            v = st.vibrato
            vend = e - (fl.time / spb if falls else 0.06 / spb)
            if v and (e - s) * spb >= v.min_len and vend > s + v.delay / spb:
                depth = v.depth * (1 + rng.uniform(-v.depth_vary, v.depth_vary)) * (v.final if last else 1.0)
                rate = v.rate * (1 + rng.uniform(-v.rate_drift, v.rate_drift))
                t = s + v.delay / spb
                pts.append((t, base))
                step = 1.0 / (rate * v.steps) / spb
                wob = rng.uniform(0, 2 * math.pi)
                t += step
                while t < vend:
                    sec = (t - s) * spb
                    env = min(1.0, max(0.0, (sec - v.delay) / max(1e-3, v.rise - v.delay))) ** 1.6
                    env *= min(1.0, (vend - t) * spb / 0.08)  # out over the last 80 ms
                    r = rate * (1 + v.rate_drift * math.sin(wob + 1.3 * sec))
                    phase += 2 * math.pi * r * step * spb
                    pts.append((t, base + depth * env * math.sin(phase)))
                    t += step
                pts.append((vend, base))
            # the fall, then back to the note's pitch once it's over
            if falls:
                amount = fl.cents * (1 + rng.uniform(-0.3, 0.3))
                t0 = e - fl.time / spb
                pts += [(t0, base), (t0 + 0.5 * (e - t0), base + amount * 0.25), (e, base + amount)]
                back = e + 0.35 / spb
                pts.append((back, 0.0))
            elif last:
                pts.append((e, base))
                pts.append((e + 0.05 / spb, 0.0))
            else:
                pts.append((e - EPS, base))
    return _ordered(pts)


def dynamics(notes: list[dict], bpm: float, dyn: Dynamics | None = None, gap: float = 0.5,
             seed: int = 1) -> list[tuple[float, float]]:
    """The level gesture 0..1 (1 = the loudest point of the line), [(beat, level)]."""
    d = dyn or Dynamics()
    rng = random.Random(seed + 7)
    spb = 60.0 / bpm
    pts: list[tuple[float, float]] = [(0.0, d.rest)]
    for ph in phrases(notes, gap):
        line = _mono(ph)
        m = len(line)
        for i, n in enumerate(line):
            s, ln = float(n["pos"]), float(n["len"])
            nxt = float(line[i + 1]["pos"]) if i + 1 < m else None
            e = min(s + ln, nxt) if nxt is not None else s + ln
            arc = 1 - d.arc + d.arc * math.sin(math.pi * (i + 0.5) / m)
            vel = float(n.get("vel", 0.78))
            peak = max(0.2, min(1.0, arc * (1 + d.velocity * (vel - 0.78)) * (1 + rng.uniform(-0.04, 0.04))))
            dur = (e - s) * spb
            last = i == m - 1
            slurred = i > 0 and float(line[i - 1]["pos"]) + float(line[i - 1]["len"]) >= s - 0.02
            pts.append((s, peak * (max(d.onset, d.slur) if slurred else d.onset)))
            if dur >= d.long:
                end = d.final_taper if last else d.taper
                pts += [(s + 0.42 * (e - s), peak), (e - EPS, peak * end)]
            else:
                pts += [(min(e - EPS, s + d.attack / spb), peak), (e - EPS, peak * (0.9 if not last else 0.8))]
        end = float(line[-1]["pos"]) + float(line[-1]["len"])
        pts.append((end + 0.3 / spb, d.rest))
    return _ordered(pts)


def _ordered(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Points in time order; a point at or before the previous one moves just after it."""
    out: list[tuple[float, float]] = []
    for t, v in pts:
        if out and t <= out[-1][0]:
            t = out[-1][0] + EPS / 4
        out.append((t, v))
    return out


def cents_to_value(curve, semitones: float = 2.0) -> list[tuple[float, float]]:
    """Cents -> channel pitch automation (0.5 = no bend; 0..1 spans the channel's pitch range)."""
    span = 200.0 * semitones
    return [(t, min(1.0, max(0.0, 0.5 + c / span))) for t, c in curve]


def scaled(curve, lo: float, hi: float) -> list[tuple[float, float]]:
    """0..1 -> lo..hi (e.g. a channel volume around its mix level)."""
    return [(t, lo + (hi - lo) * v) for t, v in curve]


# FL 26's channel volume knob, 0..1 -> dB (measured: channels.getChannelVolume(i, True, True))
CHANNEL_DB = [(0.0, -120.0), (0.05, -37.9), (0.1, -31.34), (0.15, -27.27), (0.2, -24.22), (0.25, -21.71),
              (0.3, -19.55), (0.35, -17.62), (0.4, -15.87), (0.45, -14.24), (0.5, -12.7), (0.55, -11.25),
              (0.6, -9.86), (0.65, -8.51), (0.7, -7.21), (0.75, -5.95), (0.8, -4.72), (0.85, -3.51), (0.9, -2.32),
              (0.95, -1.15), (1.0, 0.0)]


def _interp(x: float, table) -> float:
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return table[-1][1]


def channel_db(v: float) -> float:
    return _interp(max(0.0, min(1.0, v)), CHANNEL_DB)


def channel_volume(db: float) -> float:
    return max(0.0, min(1.0, _interp(db, [(d, v) for v, d in CHANNEL_DB])))


def simplify(points, tol: float = 0.002) -> list[tuple[float, float]]:
    """Drop points that a straight line through their neighbours already gives within tol (in value units)."""
    pts = list(points)
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (ta, va), (tb, vb) = pts[a], pts[b]
        worst, at = 0.0, -1
        for k in range(a + 1, b):
            t, v = pts[k]
            line = va + (vb - va) * ((t - ta) / (tb - ta) if tb > ta else 0)
            dev = abs(v - line)
            if dev > worst:
                worst, at = dev, k
        if worst > tol:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(pts, keep) if k]


# --- styles and writing them into a song ----------------------------------------------------------------------

STYLES: dict[str, Style] = {
    # sax, trumpet, flute: vibrato that blooms late, scoops into leaps, falls off phrase ends
    "wind": Style(),
    # a singer: wider, slower vibrato, more scoops, softer falls
    "voice": Style(vibrato=Vibrato(rate=5.0, depth=28, delay=0.18, rise=0.55, final=1.25),
                   scoop=Scoop(cents=-110, time=0.09, chance=0.7), fall=Fall(cents=-160, chance=0.45)),
    # a guitarist's finger vibrato on long notes, bends up into some notes, the odd slide-off
    "guitar": Style(vibrato=Vibrato(rate=5.6, depth=16, delay=0.3, rise=0.6, min_len=0.55, final=1.5),
                    scoop=Scoop(cents=-100, time=0.11, leap=4, chance=0.3), fall=Fall(cents=-300, chance=0.25),
                    intonation=2.0),
    # a string section/solo: quick continuous vibrato, no scoops or falls
    "strings": Style(vibrato=Vibrato(rate=5.8, depth=14, delay=0.08, rise=0.25, min_len=0.3, final=1.1),
                     scoop=None, fall=None, intonation=3.0),
    # a synth lead played with a mod wheel: steadier vibrato, rare scoops
    "synth": Style(vibrato=Vibrato(rate=5.5, depth=18, delay=0.35, rise=0.7, rate_drift=0.03, depth_vary=0.15),
                   scoop=Scoop(cents=-60, chance=0.3), fall=Fall(cents=-200, chance=0.35), intonation=1.0),
}
DYNAMICS: dict[str, Dynamics] = {
    "wind": Dynamics(), "voice": Dynamics(onset=0.7, arc=0.15),
    "guitar": Dynamics(onset=1.0, attack=0.01, long=99, taper=0.85, final_taper=0.75, arc=0.08, slur=1.0),
    "strings": Dynamics(onset=0.6, attack=0.25, long=0.5, taper=0.8, arc=0.18),
    "synth": Dynamics(onset=0.85, arc=0.1, final_taper=0.7),
}


def express(channel: str, style: str = "wind", pitch_on: bool = True, dynamics_to: str | None = "volume",
            seed: int = 1, track: int = 60, depth: float | None = None, rate: float | None = None,
            level: float = 0.0, prefix=None) -> dict:
    """Write pitch and dynamics automation for a channel's notes in the open song (read from its saved file).
    dynamics_to: "volume" (the channel's volume, around its current level), "ccN" (a VST's MIDI CC, 0..1),
    "param:NAME" (a plugin parameter, 0..1), or None. Clips "<channel> pitch" / "<channel> dynamics" on playlist
    tracks `track`, `track`+1, from bar 1; written again, they're replaced. level: dB to move the channel's
    volume by (dynamics on "volume" own the volume knob, so this is how to change it). Restarts FL."""
    from . import automation, arrange, score
    if style not in STYLES:
        raise automation.AutomationError(f"style {style!r}: one of {', '.join(STYLES)}")
    st = STYLES[style]
    if st.vibrato and (depth is not None or rate is not None):
        st = Style(**{**st.__dict__, "vibrato": Vibrato(**{**st.vibrato.__dict__,
                                                            **({"depth": depth} if depth is not None else {}),
                                                            **({"rate": rate} if rate is not None else {})})})
    bpm = float(automation._ev("mixer.getCurrentTempo(1)"))
    index = automation._channel_index(channel)
    name = automation._ev(f"channels.getChannelName({index})")
    targets = []
    if pitch_on:
        targets.append(("pitch", automation.target(f"{index}:pitch"), automation.pitch_range(str(index))))
    if dynamics_to:
        targets.append(("dynamics", automation.target(f"{index}:{dynamics_to}"), None))
    if not targets:
        raise automation.AutomationError("nothing to write (no pitch, no dynamics)")
    tmpl = automation.template(prefix)

    def change(flp: bytes):
        notes = score.song_notes(flp, index)
        if not notes:
            raise automation.AutomationError(f"{name!r} has no notes on the playlist (as saved)")
        end = max(n["pos"] + n["len"] for n in notes) + 2
        q = score.ppq(flp)
        # the volume to swell around: the level before any dynamics clip (a clip of ours already drives it)
        ours = [c for c in automation.clips_in(flp) if c["name"] == f"{name} dynamics"]
        base = max(v for _, v, _ in ours[0]["points"]) if ours and ours[0]["points"] else None
        clips = []
        for k, (what, tgt, rng) in enumerate(targets):
            if what == "pitch":
                pts = simplify(cents_to_value(pitch(notes, bpm, st, seed), rng), 0.0015)
            else:
                lv = dynamics(notes, bpm, DYNAMICS[style], st.phrase_gap, seed)
                top = base if base is not None else tgt["value"]
                if dynamics_to == "volume" and level:
                    top = channel_volume(channel_db(top) + level)
                pts = simplify(scaled(lv, 0, top) if dynamics_to == "volume" else lv, 0.004)
            pts = pts + [(end, pts[-1][1])] if pts[-1][0] < end else pts
            clips.append({"name": f"{name} {what}", "rec": tgt["rec"], "points": pts,
                          "items": [{"track": track + k, "tick": 0, "length": int(round(end * q))}]})
        new, done = automation.edit(flp, clips, tmpl)
        return new, [dict(d, target=t[1]["name"], points=len(c["points"])) for d, c, t in zip(done, clips, targets)]

    return arrange.rewrite(change, f"express: {name} ({style})", prefix)
