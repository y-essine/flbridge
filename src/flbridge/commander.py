"""The commander: actions (small Python scripts) that drive FL through a friendly `fl` object, run from the
flbridge plugin's command panel in FL, `flbridge run`, the desktop palette (`flbridge palette`) or MCP.

An action is a function decorated with @action, in flbridge's built-in library (flbridge/actions/) or in your
folder (~/.config/flbridge/actions/*.py, `flbridge actions --new NAME` writes a starter):

    from flbridge.commander import action

    @action("Four on the floor", "Beats", "Kick on every beat, claps on 2 and 4", level="beginner")
    def four_on_the_floor(fl):
        fl.tempo = 124
        fl.grid('''
            kick  x---x---x---x---
            clap  ----x-------x---
            hat   --x---x---x---x-
        ''')

`fl` (class FL) has: tempo, play()/stop(), pattern, channels, channel(name|index), selected, drum(role),
add_channel(sample=|preset=|plugin=), mixer[n], track(name), grid(text), say(text), notify(text), listen(),
call(op, **args) for any op (`flbridge ops`), and the music helpers: note("C5"), scale("A minor"),
chord("Am7"), progression("i VI III VII", "A minor").
Every change an action makes is one step of `flbridge undo` per op; "Undo last action" takes them all back.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import os
import pkgutil
import random
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import client

USER_DIR = Path(os.environ.get("FLBRIDGE_ACTIONS", Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
                               / "flbridge/actions"))
STATE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "flbridge/commander.json"
CATEGORIES = ["Start", "Beats", "Harmony", "Sound", "Mix", "Arrange", "Live", "Learn", "Tidy", "Yours"]


class CommanderError(Exception):
    pass


# ------------------------------------------------------------------ music


NAMES = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
SHARPS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MODES = {
    "major": [0, 2, 4, 5, 7, 9, 11], "ionian": [0, 2, 4, 5, 7, 9, 11], "minor": [0, 2, 3, 5, 7, 8, 10],
    "aeolian": [0, 2, 3, 5, 7, 8, 10], "dorian": [0, 2, 3, 5, 7, 9, 10], "phrygian": [0, 1, 3, 5, 7, 8, 10],
    "lydian": [0, 2, 4, 6, 7, 9, 11], "mixolydian": [0, 2, 4, 5, 7, 9, 10], "locrian": [0, 1, 3, 5, 6, 8, 10],
    "harmonic minor": [0, 2, 3, 5, 7, 8, 11], "pentatonic": [0, 2, 4, 7, 9], "minor pentatonic": [0, 3, 5, 7, 10],
    "blues": [0, 3, 5, 6, 7, 10],
}
CHORDS = {  # suffix -> intervals
    "": [0, 4, 7], "maj": [0, 4, 7], "m": [0, 3, 7], "min": [0, 3, 7], "dim": [0, 3, 6], "aug": [0, 4, 8],
    "7": [0, 4, 7, 10], "maj7": [0, 4, 7, 11], "m7": [0, 3, 7, 10], "m9": [0, 3, 7, 10, 14], "maj9": [0, 4, 7, 11, 14],
    "9": [0, 4, 7, 10, 14], "sus2": [0, 2, 7], "sus4": [0, 5, 7], "add9": [0, 4, 7, 14], "m7b5": [0, 3, 6, 10],
    "6": [0, 4, 7, 9], "m6": [0, 3, 7, 9], "5": [0, 7],
}


def note(n: str | int) -> int:
    """A key as FL numbers them: "C5" = 60 (FL's middle C), "A#4", "Eb3"; an int passes through."""
    if isinstance(n, int):
        return n
    m = re.fullmatch(r"\s*([A-Ga-g])([#b]?)(-?\d+)?\s*", str(n))
    if not m:
        raise CommanderError(f"not a note: {n!r}")
    k = NAMES[m.group(1).lower()] + {"#": 1, "b": -1, "": 0}[m.group(2)]
    return k + 12 * int(m.group(3) if m.group(3) is not None else 5)


FLATS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]


def flat_key(key: str) -> bool:
    """Is the key written with flats (F major, Bb major, D minor, C minor...)?"""
    root, _, mode = key.strip().partition(" ")
    if "b" in root[1:]:
        return True
    if "#" in root:
        return False
    pc = SHARPS.index(root[:1].upper())
    major_pc = (pc + {"minor": 3, "aeolian": 3, "dorian": 10, "phrygian": 8, "lydian": 7, "mixolydian": 5,
                      "locrian": 1}.get(mode.strip().lower() or "major", 0)) % 12
    return major_pc in (5, 10, 3, 8, 1, 6)  # F Bb Eb Ab Db Gb major and their modes


def name_of(k: int, flats: bool = False) -> str:
    return f"{(FLATS if flats else SHARPS)[k % 12]}{k // 12}"


def scale(key: str = "C major", octave: int = 5) -> list[int]:
    """The scale's keys from its root in `octave`: scale("A minor") -> A5 B5 C6...; one octave."""
    root, _, mode = key.strip().partition(" ")
    mode = mode.strip().lower() or "major"
    if mode not in MODES:
        raise CommanderError(f"no mode {mode!r}: " + ", ".join(MODES))
    r = note(root + str(octave)) if not re.search(r"\d", root) else note(root)
    return [r + i for i in MODES[mode]]


def chord(sym: str, octave: int = 4) -> list[int]:
    """A chord's keys: "Am7", "F#", "Cmaj9", "G/B" (slash: that bass note under it)."""
    sym, _, bass = sym.partition("/")
    m = re.fullmatch(r"([A-G][#b]?)(.*)", sym.strip())
    if not m or m.group(2) not in CHORDS:
        raise CommanderError(f"not a chord: {sym!r} (suffixes: {', '.join(k for k in CHORDS if k)})")
    root = note(m.group(1) + str(octave))
    keys = [root + i for i in CHORDS[m.group(2)]]
    if bass:
        b = note(bass + str(octave - 1))
        keys = [b] + keys
    return keys


ROMAN = {"i": 0, "ii": 1, "iii": 2, "iv": 3, "v": 4, "vi": 5, "vii": 6}


def progression(romans: str, key: str = "C major", octave: int = 4, sevenths: bool = False) -> list[list[int]]:
    """Chords from roman numerals in a key: progression("i VI III VII", "A minor"). Built from the key's own
    notes (stacked thirds); the case sets the third (upper = major, lower = minor), ° = diminished, + =
    augmented, 7 (or sevenths=True) adds the key's seventh, "bVII"/"#iv" move the root a semitone."""
    root_name, _, mode = key.strip().partition(" ")
    if len(MODES.get(mode.strip().lower() or "major", [])) != 7:
        raise CommanderError(f"progressions need a 7-note key, not {key!r}")
    sc = scale(key, octave)
    out = []
    for r in romans.split():
        m = re.fullmatch(r"(b|#)?([ivIV]+)(°|dim|\+)?(maj7|7)?", r)
        if not m or m.group(2).lower() not in ROMAN:
            raise CommanderError(f"not a roman numeral: {r!r}")
        deg, shift = ROMAN[m.group(2).lower()], {"b": -1, "#": 1, None: 0}[m.group(1)]
        tone = lambda k: sc[(deg + k) % 7] + 12 * ((deg + k) // 7)  # noqa: E731
        root = tone(0) + shift
        third = 4 if m.group(2).isupper() else 3
        fifth = {"°": 6, "dim": 6, "+": 8}.get(m.group(3), 7)
        iv = [0, third, fifth]
        if m.group(4) == "maj7":
            iv.append(11)
        elif m.group(4) == "7" or sevenths:
            iv.append((tone(6) - tone(0)) % 12 if not shift else 10)
        out.append([root + i for i in iv])
    return out


def voice_lead(chords: list[list[int]], around: int = 62) -> list[list[int]]:
    """Each chord inverted to sit near the one before (and near `around` for the first): smooth pads."""
    out, prev = [], None
    for c in chords:
        best = None
        for inv in range(len(c)):
            v = sorted(c[inv:] + [k + 12 for k in c[:inv]])
            for shift in (-24, -12, 0, 12, 24):
                cand = [k + shift for k in v]
                target = prev if prev else [around] * len(cand)
                cost = sum(abs(a - b) for a, b in zip(sorted(cand), sorted(target)))
                cost += abs(sum(cand) / len(cand) - around) * 0.3
                if best is None or cost < best[0]:
                    best = (cost, cand)
        prev = best[1]
        out.append(best[1])
    return out


# ------------------------------------------------------------------ the fl object


def _ok(r: dict) -> object:
    if not r.get("ok"):
        raise CommanderError(r.get("err") or json.dumps(r)[:300])
    return r.get("ret")


ROLES = {  # role -> (name words, a factory sample under Data/Patches/Packs/Drums)
    "kick": (["kick", "bd", "bassdrum"], "Kicks/808 Kick.wav"),
    "snare": (["snare", "sd"], "Snares/808 Snare.wav"),
    "clap": (["clap"], "Percussion/909 Clap.wav"),
    "hat": (["hihat", "hi-hat", "hat", "ch", "closed"], "Hats/808 CH.wav"),
    "openhat": (["open hat", "openhat", "oh", "open"], "Hats/808 OH.wav"),
    "rim": (["rim"], "Snares/808 Rim.wav"),
    "cowbell": (["cowbell", "bell"], "Percussion/808 Cowbell.wav"),
    "crash": (["crash", "cymbal"], "Cymbals/808 Crash.wav"),
    "perc": (["perc", "conga", "tom"], "Percussion/808 Conga.wav"),
    "808": (["808 bass", "sub", "bass"], "Kicks/808 Kick.wav"),
}


class Channel:
    def __init__(self, fl: "FL", index: int, info: dict | None = None):
        self.fl, self.index, self._info = fl, index, info

    def __repr__(self):
        return f"<channel {self.index} {self.name!r}>"

    @property
    def info(self) -> dict:
        if self._info is None:
            self._info = self.fl.call("channels.get", channel=self.index)
        return self._info

    def _set(self, **kw):
        self.fl.call("channels.set", channel=self.index, **kw)
        self._info = None

    name = property(lambda s: s.info["name"], lambda s, v: s._set(name=v))
    volume = property(lambda s: s.info["volume"], lambda s, v: s._set(volume=v))
    pan = property(lambda s: s.info["pan"], lambda s, v: s._set(pan=v))
    mute = property(lambda s: s.info["mute"], lambda s, v: s._set(mute=bool(v)))
    solo = property(lambda s: s.info["solo"], lambda s, v: s._set(solo=bool(v)))
    color = property(lambda s: s.info["color"], lambda s, v: s._set(color=v))
    track = property(lambda s: s.info["track"], lambda s, v: s._set(track=int(v)))
    plugin = property(lambda s: s.info.get("plugin") or s.info.get("type"))

    @property
    def steps(self) -> list[int]:
        return self.fl.call("channels.get", channel=self.index, steps=64)["steps"]

    @steps.setter
    def steps(self, v):
        """ "x---x---" or [1,0,0,0,...]; the pattern is lengthened to fit."""
        bits = [0 if c in "-._ " else 1 for c in v.replace(" ", "")] if isinstance(v, str) else [1 if b else 0 for b in v]
        self.fl.call("channels.steps", channel=self.index, steps=bits)

    def clear_steps(self, n: int = 64):
        self.fl.call("channels.steps", channel=self.index, steps=[0] * n)

    def notes(self, notes: list, replace: bool = True, unit: str = "beats", pattern: int | None = None):
        """notes: [(key, pos, len[, vel]) or {key, pos, len, vel, pan, pitch}]; keys as 60 or "C5"."""
        out = []
        for n in notes:
            if isinstance(n, dict):
                out.append(n)
            else:
                d = {"key": n[0] if isinstance(n[0], int) else note(n[0]), "pos": n[1], "len": n[2]}
                if len(n) > 3:
                    d["vel"] = n[3]
                out.append(d)
        args = {"channel": self.index, "notes": out, "replace": replace, "unit": unit}
        if pattern is not None:
            args["pattern"] = pattern
        return self.fl.call("notes.add", **args)

    def select(self):
        self.fl.call("channels.select", channel=self.index)

    def _keeping_name(self, fn):
        """FL names a channel after each preset it loads: keep the name it had."""
        name = self.fl.call("channels.get", channel=self.index)["name"]
        try:
            return fn()
        finally:
            self._info = None
            if self.fl.call("channels.get", channel=self.index)["name"] != name:
                self._set(name=name)

    def preset(self, spec: str):
        """One of the plugin's own presets, by name or "#N" (the channel keeps its name)."""
        from . import presets

        return self._keeping_name(lambda: presets.go_to(str(self.index), spec))

    def step_preset(self, direction: str = "next") -> str:
        """The plugin's next or previous preset (the channel keeps its name); returns the preset's name."""
        import time

        name = self.fl.call("channels.get", channel=self.index)["name"]
        before = self.fl.call("plugins.presets", channel=self.index, limit=0)["current"]
        self.fl.call("plugins.preset", channel=self.index, dir=direction)
        cur = before
        for _ in range(20):  # FL steps after the call returns
            time.sleep(0.15)
            cur = self.fl.call("plugins.presets", channel=self.index, limit=0)["current"]
            if cur != before and self.fl.call("channels.get", channel=self.index)["name"] != name:
                break
        time.sleep(0.1)
        self._info = None
        if self.fl.call("channels.get", channel=self.index)["name"] != name:
            self._set(name=name)
        return cur

    def load(self, words: str | dict, plugin: str | None = None):
        """A preset file into this channel: words (presets search) or an entry from presets.search
        (the channel keeps its name)."""
        from . import presets

        e = words if isinstance(words, dict) else presets.pick(words, plugin)
        return self._keeping_name(lambda: presets.load(str(self.index), e))

    def param(self, name: str, value=None, raw: bool = False):
        """Read a parameter (value None) or set it by the value it shows ("6 kHz") or raw 0..1."""
        from .adapters import params as pm

        if value is None:
            return pm.find(str(self.index), name)
        return pm.set_value(str(self.index), name, value, raw=raw)


class Track:
    def __init__(self, fl: "FL", index: int):
        self.fl, self.index = fl, index

    def __repr__(self):
        return f"<mixer track {self.index} {self.name!r}>"

    @property
    def info(self) -> dict:
        return self.fl.call("mixer.get", track=self.index)

    def _set(self, **kw):
        self.fl.call("mixer.set", track=self.index, **kw)

    name = property(lambda s: s.info["name"], lambda s, v: s._set(name=v))
    volume = property(lambda s: s.info["volume"], lambda s, v: s._set(volume=v))
    db = property(lambda s: s.info["db"], lambda s, v: s._set(db=v))
    pan = property(lambda s: s.info["pan"], lambda s, v: s._set(pan=v))
    mute = property(lambda s: s.info["mute"], lambda s, v: s._set(mute=bool(v)))
    solo = property(lambda s: s.info["solo"], lambda s, v: s._set(solo=bool(v)))
    color = property(lambda s: s.info["color"], lambda s, v: s._set(color=v))
    sep = property(lambda s: s.info.get("sep", 0.0), lambda s, v: s._set(sep=v))

    @property
    def effects(self) -> list[dict]:
        return self.fl.call("mixer.slots", track=self.index)["slots"]

    def effect(self, name: str) -> int | None:
        """The slot of the first effect whose name holds `name`, or None."""
        return next((s["slot"] for s in self.effects if name.lower() in s["name"].lower()), None)

    def add_effect(self, name: str) -> int:
        """Add a plugin (by its name in `flbridge plugins`) to the first free slot; returns the slot."""
        before = {s["slot"] for s in self.effects}
        self.fl.call("plugins.add_effect", track=self.index, name=name, timeout=30.0)
        new = [s["slot"] for s in self.effects if s["slot"] not in before]
        if not new:
            raise CommanderError(f"FL didn't add {name} to track {self.index}")
        return new[0]

    def route(self, to: int, level: float | None = None, on: bool = True):
        self.fl.call("mixer.route", track=self.index, to=to, on=on, **({"level": level} if level is not None else {}))

    def param(self, slot: int, name: str, value=None, raw: bool = False):
        from .adapters import params as pm

        t = f"{self.index}:{slot}"
        return pm.find(t, name) if value is None else pm.set_value(t, name, value, raw=raw)


class Mixer:
    def __init__(self, fl: "FL"):
        self.fl = fl

    def __getitem__(self, i: int) -> Track:
        return Track(self.fl, int(i))

    def __iter__(self):
        return (Track(self.fl, i) for i in range(len(self.list())))

    def list(self) -> list[dict]:
        return self.fl.call("mixer.list")

    @property
    def master(self) -> Track:
        return Track(self.fl, 0)


class FL:
    """What an action gets. Every method raises CommanderError with FL's message when FL refuses."""

    def __init__(self, call: Callable[..., dict] | None = None, out: Callable[[str], None] | None = None,
                 args: dict | None = None):
        self._call = call or (lambda op, **kw: client.request({"op": op, "timeout": 10.0, **kw},
                                                              timeout=float(kw.get("timeout", 10.0)) + 5))
        self._out = out or (lambda s: print(s, flush=True))
        self.args = args or {}  # k=v given to `flbridge run`
        self.mixer = Mixer(self)
        self.rng = random.Random(self.args.get("seed"))
        self._project: str | None = None if call is None else ""  # a fake FL: no window to read

    # --- memory shared by actions (the key, the last chords, the last groove...), kept across runs
    @property
    def project(self) -> str:
        """The open project's file name (from FL's window title), "" if unknown: what recall/remember are kept by."""
        if self._project is None:
            self._project = _project_name()
        return self._project

    def recall(self, key: str, default=None):
        """What an action remembered in this project (the groove, the key, the chords...)."""
        return _state().get("memory", {}).get(self.project, {}).get(key, default)

    def remember(self, key: str, value):
        st = _state()
        st.setdefault("memory", {}).setdefault(self.project, {})[key] = value
        _save_state(st)

    # --- raw
    def call(self, op: str, **args):
        return _ok(self._call(op, **args))

    # --- talking back
    def say(self, text: str):
        """A line on the plugin's screen, in the activity log and in `flbridge run`'s output."""
        self._out(text)
        try:
            client.request({"local": "log", "text": text}, timeout=2)
        except Exception:  # noqa: BLE001 - no daemon: the print is enough
            pass

    def notify(self, text: str, title: str = "flbridge"):
        import shutil
        import subprocess

        self.say(text)
        if shutil.which("notify-send") and os.environ.get("FLBRIDGE_NOTIFY", "1") != "0":
            subprocess.Popen(["notify-send", "-a", "flbridge", title, text],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # --- transport
    @property
    def tempo(self) -> float:
        return self.call("transport.get")["tempo"]

    @tempo.setter
    def tempo(self, bpm: float):
        self.call("tempo.set", bpm=float(bpm))

    @property
    def playing(self) -> bool:
        return bool(self.call("transport.get").get("playing"))

    def play(self):
        self.call("transport.play")

    def stop(self):
        self.call("transport.stop")

    @property
    def pattern(self) -> int:
        return int(self.call("transport.get")["pattern"])

    @pattern.setter
    def pattern(self, n: int):
        self.call("patterns.select", pattern=int(n))

    # --- channels
    @property
    def channels(self) -> list[Channel]:
        return [Channel(self, i, c) for i, c in enumerate(self.call("channels.list"))]

    def channel(self, spec: int | str) -> Channel:
        if isinstance(spec, int) or str(spec).isdigit():
            return Channel(self, int(spec))
        chs = self.channels
        for test in (lambda n: n.lower() == spec.lower(), lambda n: spec.lower() in n.lower()):
            hits = [c for c in chs if test(c.info["name"])]
            if hits:
                return hits[0]
        raise CommanderError(f"no channel named {spec!r}")

    @property
    def selected(self) -> Channel:
        for c in self.channels:
            if c.info.get("selected"):
                return c
        raise CommanderError("no channel is selected in FL's channel rack")

    def drum(self, role: str, create: bool = True) -> Channel | None:
        """The channel playing `role` (kick, snare, clap, hat, openhat, rim, cowbell, crash, perc, 808), found by
        its name; with create, a new one with FL's factory sample for it."""
        words, sample = ROLES[role]
        chs = self.channels
        for c in chs:
            n = c.info["name"].lower()
            toks = re.split(r"[\s_\-]+", n)
            if any((w in n if " " in w or len(w) > 3 else w in toks) for w in words):
                if role == "hat" and any(w in n for w in ("open", " oh")):
                    continue
                if role == "kick" and "808 bass" in n:
                    continue
                return c
        if not create:
            return None
        return self.add_channel(sample=packs() / "Drums" / sample, name=role.capitalize() if role != "808" else "808")

    def add_channel(self, sample: str | Path | None = None, preset: str | None = None, plugin: str | None = None,
                    name: str | None = None, track: int | None = None) -> Channel:
        """A new channel: an audio file (into a Sampler), a preset file (`presets search` words), or a plugin."""
        before = len(self.call("channels.list"))
        if preset is not None:
            from . import presets

            presets.load("new", presets.pick(preset, plugin))
        else:
            args: dict = {"timeout": 40.0}
            if sample is not None:
                from .arrange import windows_path

                args["path"] = windows_path(Path(sample))
            elif plugin is not None:
                args["name"] = plugin
            else:
                raise CommanderError("add_channel: give sample=, preset= or plugin=")
            if name:
                args["name_as"] = name
            if track is not None:
                args["track"] = track
            self.call("channels.add", **args)
        chs = self.call("channels.list")
        if len(chs) <= before:
            raise CommanderError("FL didn't add the channel")
        c = Channel(self, len(chs) - 1)
        if name and preset is not None:
            c.name = name
        return c

    def track(self, name: str) -> Track:
        for i, t in enumerate(self.mixer.list()):
            if t["name"].lower() == name.lower():
                return Track(self, i)
        raise CommanderError(f"no mixer track named {name!r}")

    def free_track(self) -> Track:
        """The first mixer insert no channel goes to and still called "Insert N"."""
        used = {c.info["track"] for c in self.channels}
        for i, t in enumerate(self.mixer.list()):
            if i and i not in used and t["name"].lower().startswith("insert") and not t.get("slots"):
                return Track(self, i)
        raise CommanderError("no free mixer track")

    # --- drums from text
    def grid(self, text: str, swing: float = 0.0, create: bool = True, bars: int | None = None):
        """Drums from a text grid, one line per drum role (or channel name), one char per 16th step:
        x hit, X accent, o ghost, - rest, 2/3/4 a roll of that many hits in the step. Written as notes (FL can't
        clear notes, so steps would leave old notes behind); the channel's steps are cleared. swing: 0..1 of a
        16th, pushing the off-16ths late."""
        lines = [l.split(None, 1) for l in text.strip().splitlines() if l.strip() and not l.strip().startswith("#")]
        done = []
        for who, pat in lines:
            pat = pat.replace(" ", "").replace("|", "")
            ch = self.drum(who, create=create) if who in ROLES else self.channel(who)
            if bars:
                pat = (pat * (bars * 16 // len(pat) + 1))[:bars * 16]
            notes = []
            for i, c in enumerate(pat):
                if c in "-.":
                    continue
                hits, vel = {"x": (1, 0.78), "X": (1, 1.0), "o": (1, 0.42)}.get(c, (int(c) if c.isdigit() else 1, 0.7))
                for h in range(hits):
                    pos = i + h / hits + (swing * 0.5 if i % 2 else 0)
                    notes.append({"key": 60, "pos": round(pos, 4), "len": round(1 / hits, 4),
                                  "vel": round(vel * (1.0 if h == 0 else 0.85), 3)})
            ch.clear_steps()
            if notes:
                ch.notes(notes, unit="steps")
            done.append(ch.info["name"])
        return done

    # --- listening
    def listen(self, bars: float | None = 8, start_bar: float = 1, mode: str = "auto") -> dict:
        """Play silently (Master fader down, put back after) and analyse: loudness, spectrum, per-insert levels.
        mode auto: what Play would play (the pattern in pattern mode, the song in song mode)."""
        from . import listen as ls

        a = ls.analyse(ls.record(start_bar=start_bar, bars=bars, mode=mode))
        if a["loudness"]["integrated"] < -100:
            raise CommanderError("heard nothing: " + ("the song is silent there (empty playlist?)" if
                                                      self.call("transport.get").get("loop") == "song" else
                                                      "this pattern is empty") + ". Put some sound in first")
        return a

    # music helpers, also as methods
    note = staticmethod(note)
    scale = staticmethod(scale)
    chord = staticmethod(chord)
    progression = staticmethod(progression)
    voice_lead = staticmethod(voice_lead)


def packs() -> Path:
    from .install import default_prefix, fl_program_dir

    prog = fl_program_dir(default_prefix())
    if not prog:
        raise CommanderError("can't find FL's program folder")
    return prog / "Data/Patches/Packs"


# ------------------------------------------------------------------ actions


@dataclass
class Action:
    id: str
    title: str
    category: str
    help: str
    fn: Callable
    level: str = "any"  # beginner | any | advanced
    restarts: bool = False  # restarts FL (file edits)
    plays: bool = False  # makes sound / starts playback
    source: str = ""
    params: dict = field(default_factory=dict)  # name -> default, from the function's keyword arguments

    def row(self) -> dict:
        return {"id": self.id, "title": self.title, "category": self.category, "help": self.help,
                "level": self.level, "restarts": self.restarts, "plays": self.plays, "params": self.params,
                "source": self.source}


_REGISTRY: dict[str, Action] = {}


def action(title: str, category: str = "Yours", help: str = "", level: str = "any", restarts: bool = False,
           plays: bool = False, id: str | None = None):
    """Make a function an action. Its keyword arguments are its options (`flbridge run ID bars=2`)."""

    def wrap(fn):
        aid = re.sub(r"[^a-z0-9]+", "-", (id or title).lower().replace("'", "")).strip("-")
        sig = inspect.signature(fn)
        params = {k: (None if p.default is inspect.Parameter.empty else p.default)
                  for k, p in list(sig.parameters.items())[1:]}
        mod = sys.modules.get(fn.__module__)
        src = getattr(mod, "__file__", "") or ""
        _REGISTRY[aid] = Action(aid, title, category, help or (fn.__doc__ or "").strip().split("\n")[0], fn, level,
                                restarts, plays, src, params)
        fn.flbridge_action = aid
        return fn

    return wrap


_loaded = False
_errors: list[str] = []


def load(reload: bool = False) -> dict[str, Action]:
    """Built-in actions (flbridge.actions.*) and the user's (USER_DIR/*.py); a user action with a built-in's id
    replaces it. Files that fail to import are skipped (listed by errors())."""
    global _loaded
    if _loaded and not reload:
        return _REGISTRY
    if reload:  # (a module imported before the first load has registered its actions already: keep them)
        _REGISTRY.clear()
    _errors.clear()
    from . import actions as pkg

    for m in pkgutil.iter_modules(pkg.__path__):
        name = f"{pkg.__name__}.{m.name}"
        try:
            if reload and name in sys.modules:
                importlib.reload(sys.modules[name])
            else:
                importlib.import_module(name)
        except Exception as e:  # noqa: BLE001
            _errors.append(f"{name}: {e}")
    if USER_DIR.is_dir():
        for f in sorted(USER_DIR.glob("*.py")):
            if f.name.startswith("_"):
                continue
            spec = importlib.util.spec_from_file_location(f"flbridge_user_actions.{f.stem}", f)
            mod = importlib.util.module_from_spec(spec)
            try:
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
            except Exception as e:  # noqa: BLE001
                _errors.append(f"{f}: {type(e).__name__}: {e}")
    _loaded = True
    return _REGISTRY


def errors() -> list[str]:
    return list(_errors)


def all_actions() -> list[Action]:
    order = {c: i for i, c in enumerate(CATEGORIES)}
    return sorted(load().values(), key=lambda a: (order.get(a.category, len(order)), a.category, a.title.lower()))


def find(spec: str) -> Action:
    acts = load()
    if spec in acts:
        return acts[spec]
    words = spec.lower().split()
    hits = [a for a in acts.values() if all(w in (a.title + " " + a.id).lower() for w in words)]
    exact = [a for a in hits if a.title.lower() == spec.lower()]
    if len(exact) == 1 or len(hits) == 1:
        return (exact or hits)[0]
    raise CommanderError(f"{len(hits)} actions match {spec!r}" + (": " + ", ".join(a.id for a in hits[:10]) if hits else
                                                                    " (flbridge actions lists them)"))


def _coerce(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def _state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(st: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=1))


def _project_name() -> str:
    import subprocess

    try:
        out = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=3).stdout
        titles = [c["title"] for c in json.loads(out) if c.get("class") == "fl64.exe" and c.get("title")]
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    for t in titles:
        m = re.match(r"(.+?\.flp)\b", t)
        if m:
            return m.group(1)
    return "untitled" if titles else ""


def _undo_depth(fl: "FL") -> int | None:
    try:
        r = fl._call("undo.list")
        return int(r["ret"]["made"]) if r.get("ok") and "made" in r["ret"] else None
    except Exception:  # noqa: BLE001
        return None


def _coerce(v, default):
    """An option's value as the type of its default ("2" -> 2 for bars=1; "yes" -> True for down=False)."""
    if not isinstance(v, str):
        return float(v) if isinstance(default, float) and isinstance(v, int) else v
    t = v.strip()
    if isinstance(default, bool):
        return t.lower() in ("1", "true", "yes", "on", "y")
    for kind in ((int,) if isinstance(default, int) else (float,) if isinstance(default, float) else
                 (int, float) if default is None else ()):
        try:
            return kind(t)
        except ValueError:
            pass
    return None if t.lower() in ("none", "null") and default is None else v


def run(spec: str, args: dict | None = None, fl: FL | None = None, out: Callable[[str], None] | None = None) -> dict:
    """Run an action (id, title words, or a .py file's actions) with options `args`. Returns {action, ok,
    result | error, seconds, undo_steps}."""
    if spec.endswith(".py") and Path(spec).is_file():
        before = set(load())
        p = Path(spec).resolve()
        s = importlib.util.spec_from_file_location(f"flbridge_run_{abs(hash(str(p)))}", p)
        mod = importlib.util.module_from_spec(s)
        sys.modules[s.name] = mod
        s.loader.exec_module(mod)
        new = [a for k, a in _REGISTRY.items() if k not in before or a.source == str(p)]
        if not new:  # a plain script: run(fl) or a module-level main(fl)
            fn = getattr(mod, "run", None) or getattr(mod, "main", None)
            if fn is None:
                raise CommanderError(f"{p.name} has no @action and no run(fl)")
            act = Action(p.stem, p.stem, "Yours", "", fn, source=str(p))
        else:
            act = new[0]
    else:
        act = find(spec)
    args = {k: v for k, v in (args or {}).items()}
    fl = fl or FL(out=out, args=args)
    known = {k: _coerce(v, act.params[k]) for k, v in args.items() if k in act.params}
    depth = _undo_depth(fl)
    t = time.time()
    try:
        result = act.fn(fl, **known)
        ok, err = True, None
    except CommanderError as e:
        result, ok, err = None, False, str(e)
    except Exception as e:  # noqa: BLE001 - a script's bug is the user's to read
        result, ok, err = None, False, f"{type(e).__name__}: {e}"
    after = _undo_depth(fl)
    steps = max(0, after - depth) if depth is not None and after is not None else None
    st = _state()
    if steps and act.id != "undo-last-action":
        st["last"] = {"action": act.id, "title": act.title, "undo_steps": steps, "time": time.time()}
    st.setdefault("recent", [])
    st["recent"] = ([act.id] + [r for r in st["recent"] if r != act.id])[:12]
    _save_state(st)
    return {"action": act.id, "title": act.title, "ok": ok, **({"result": result} if ok else {"error": err}),
            "seconds": round(time.time() - t, 2), "undo_steps": steps}


def recent() -> list[str]:
    return _state().get("recent", [])


def last_action() -> dict | None:
    return _state().get("last")


def forget_last():
    st = _state()
    st.pop("last", None)
    _save_state(st)


# ------------------------------------------------------------------ for the plugin's panel and the palette


def catalog_lines() -> list[str]:
    """actions.tsv: "category<TAB>id<TAB>title<TAB>help<TAB>flags" (flags: b beginner, a advanced, r restarts FL,
    p plays sound). The plugin's command panel reads it."""
    out = []
    for a in all_actions():
        flags = ("b" if a.level == "beginner" else "a" if a.level == "advanced" else "") + ("r" if a.restarts else "") \
            + ("p" if a.plays else "")
        clean = lambda s: re.sub(r"[\t\r\n]+", " ", s)  # noqa: E731
        out.append("\t".join([clean(a.category), a.id, clean(a.title), clean(a.help), flags]))
    return out


STARTER = '''"""My flbridge actions: each @action is a button in the flbridge plugin's command panel (category "Yours"
unless you name another), a line in `flbridge palette` and `flbridge run ID`. `fl` is documented in
`flbridge actions --api`. Save the file: the panel picks it up."""

from flbridge.commander import action


@action("{title}", "Yours", "What it does, in one line")
def {fn}(fl, bars: int = 1):
    fl.say("hello from {title}")
    fl.tempo = 128
    fl.grid("""
        kick  x---x---x---x---
        clap  ----x-------x---
        hat   --x---x---x---x-
    """, bars=bars)
'''


def new_user_action(title: str) -> Path:
    USER_DIR.mkdir(parents=True, exist_ok=True)
    fn = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_") or "my_action"
    f = USER_DIR / f"{fn}.py"
    if f.exists():
        raise CommanderError(f"{f} exists")
    f.write_text(STARTER.format(title=title, fn=fn))
    return f
