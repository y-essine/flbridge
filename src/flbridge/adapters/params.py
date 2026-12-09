"""Any plugin's parameters by name and by the value it displays: "TONE1 TVF CUTOFF FREQ" to 80, "High cut" to
"6 kHz", "Stereo separation" to "Original", "TONE* TVF CUTOFF FREQ" (all four tones at once).

FL sets parameters as 0..1 and shows each plugin's own text for the value. To reach a displayed value, set and
read back: a plugin's text maps onto 0..1 monotonically (numbers) or in steps (options). Read-backs must come in a
separate call: a VST's text updates only after FL has passed the value on (same call: the old text).

Targets: "9" is channel 9, "15:0" is mixer track 15 slot 0.
A value: a number with or without a unit ("6k", "6 kHz", "250ms", "-6 dB", "3:1"), an option's text, or with
raw=True a plain 0..1. A number without a unit is read in the unit the parameter displays now (Decay "2.6sec":
1.8 means 1.8 s; Predelay "20ms": 30 means 30 ms), except frequencies, always in Hz.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable

from .. import client


class ParamError(Exception):
    pass


Call = Callable[..., dict]


def fl_call(op: str, **args) -> dict:
    """client.call with a 10 s wait: some plugins block FL for seconds while they rebuild a sound (Sytrus at an
    extreme Master pitch), which the probing here does on purpose."""
    return client.request({"op": op, "timeout": 10.0, **args})

_NUM = re.compile(r"([-+]?\d+(?:[.,]\d+)?)\s*(?::\s*(\d+(?:[.,]\d+)?))?\s*([a-zA-Zµ%°]*)")
_SCALE = {"": 1, "k": 1e3, "khz": 1e3, "hz": 1, "mhz": 1e6, "ms": 1e-3, "s": 1, "sec": 1, "secs": 1, "msec": 1e-3,
          "us": 1e-6, "µs": 1e-6, "db": 1, "%": 1, "st": 1, "semi": 1, "ct": 1, "cents": 1, "x": 1}
_FAMILY = {"k": "hz", "khz": "hz", "hz": "hz", "mhz": "hz", "ms": "s", "s": "s", "sec": "s", "secs": "s", "msec": "s",
           "us": "s", "µs": "s", "semitone": "st", "semitones": "st", "semi": "st", "st": "st", "cent": "ct",
           "cents": "ct", "ct": "ct", "db": "db", "%": "%", "x": "x"}
_SCALE.update({"semitone": 1, "semitones": 1, "cent": 1, "secs": 1})


def parse(text: str) -> tuple[float, str, float] | None:
    """'6.0kHz' -> (6000.0, 'hz', 1000.0): the value in base units, its unit family, and the display scale.
    '3:1' -> 3.0 (a ratio). None when the text holds no number."""
    m = _NUM.search(text.strip())
    if not m:
        return None
    a = float(m.group(1).replace(",", "."))
    if m.group(2):
        b = float(m.group(2).replace(",", "."))
        return (a / b if b else a), "ratio", 1.0
    unit = m.group(3).lower()
    scale = _SCALE.get(unit, 1.0)
    family = _FAMILY.get(unit, unit[:-1] if unit.endswith("s") and len(unit) > 3 else unit)  # "steps" = "step"
    return a * scale, family, scale


def target_args(target: str | int) -> dict:
    t = str(target)
    if ":" in t:
        track, slot = t.split(":", 1)
        return {"track": int(track), "slot": int(slot)}
    return {"channel": int(t)}


def _ok(call: Call, op: str, **args) -> dict:
    r = call(op, **args)
    if not r.get("ok"):
        raise ParamError(f"{op}: {r.get('err')}")
    return r["ret"]


def all_params(target, call: Call = fl_call, match: str = "") -> list[dict]:
    out, off = [], 0
    while off is not None:
        r = _ok(call, "plugins.params", **target_args(target), offset=off, limit=500, match=match)
        out += r["params"]
        off = r["next"]
    return out


def find(target, name: str | int, call: Call = fl_call) -> list[dict]:
    """Parameters matching `name`: an index, an exact name (case ignored), a glob ("TONE* CUTOFF*"), or a
    unique substring."""
    if isinstance(name, int) or str(name).isdigit():
        return [_ok(call, "plugins.get", **target_args(target), param=int(name))]
    ps = all_params(target, call)
    n = str(name).lower()
    if any(c in n for c in "*?["):
        hits = [p for p in ps if fnmatch.fnmatch(p["name"].lower(), n)]
    else:
        hits = [p for p in ps if p["name"].lower() == n] or [p for p in ps if n in p["name"].lower()]
        if len(hits) > 1:
            raise ParamError(f"{len(hits)} parameters match {name!r}: " + ", ".join(p["name"] for p in hits[:10])
                             + " (use the exact name, a glob, or the index)")
    if not hits:
        raise ParamError(f"no parameter matches {name!r}")
    return hits


class Probe:
    """Set a parameter and read what it shows. Native plugins show the new text at once; a VST's text follows
    ~50 ms later (FL passes it on with its idle timer), so the lag is measured once and waited out."""

    LAGS: dict = {}  # (target, param) -> seconds, per process

    def __init__(self, target, param: int, call: Call = fl_call):
        self.key = (str(target), param)
        self.args, self.param, self.call, self.cache = target_args(target), param, call, {}

    def _get(self) -> dict:
        return _ok(self.call, "plugins.get", **self.args, param=self.param)

    def _put(self, v: float) -> None:
        # probes aren't undo steps: set_value records one for the whole search
        _ok(self.call, "plugins.set", **self.args, param=self.param, value=v, undo=False)

    def lag(self) -> float:
        if self.key not in self.LAGS:
            self.LAGS[self.key] = self._measure()
        return self.LAGS[self.key]

    def _measure(self) -> float:
        import time

        first = self._get()
        lag = 0.0
        for v in (0.0, 1.0):
            before = self._get()["text"]
            self._put(v)
            t0 = time.monotonic()
            changed = False
            while time.monotonic() - t0 < 0.4:
                if self._get()["text"] != before:
                    changed = True
                    break
                time.sleep(0.005)
            if changed:
                lag = max(lag, time.monotonic() - t0)
                break
        self._put(first["value"])
        return 0.0 if lag < 0.004 else lag * 1.5 + 0.01

    def text(self, v: float) -> str:
        import time

        v = round(min(1.0, max(0.0, v)), 6)
        if v not in self.cache:
            wait = self.lag()
            self._put(v)
            if wait:
                time.sleep(wait)
            self.cache[v] = self._get()["text"].strip()
        return self.cache[v]

    def set(self, v: float) -> dict:
        import time

        self._put(min(1.0, max(0.0, v)))
        if self.LAGS.get(self.key):
            time.sleep(self.LAGS[self.key])
        return self._get()


def options(target, param: int, call: Call = fl_call, samples: int = 65) -> list[dict]:
    """The distinct texts a parameter shows over 0..1, with the range of values showing each (sampled; the
    parameter is put back afterwards)."""
    p = Probe(target, param, call)
    before = _ok(call, "plugins.get", **p.args, param=param)["value"]
    try:
        return options_of(p, samples)
    finally:
        p.set(before)


def _wanted(value) -> tuple[str, tuple[float, str, float] | None]:
    s = str(value).strip()
    return s, parse(s)


def set_value(target, name: str | int, value, call: Call = fl_call, raw: bool = False) -> list[dict]:
    """Set every parameter matching `name` to `value` (see the module doc). Returns each one's final state."""
    out = []
    for prm in find(target, name, call):
        try:
            out.append(_set_one(target, prm, value, call, raw))
        except ParamError:
            Probe(target, prm["param"], call).set(prm["value"])  # the search moved it: put it back
            raise
        at = dict(target_args(target), param=prm["param"])
        call("undo.record", name="plugins.set", back=dict(at, value=prm["value"]), again=dict(at, value=out[-1]["value"]))
    return out


def _set_one(target, prm: dict, value, call: Call, raw: bool) -> dict:
    p = Probe(target, prm["param"], call)
    if raw:
        return p.set(float(value))
    want, wnum = _wanted(value)
    grid = [i / 16 for i in range(17)]
    pts = [(v, parse(p.text(v))) for v in grid]
    nums = [(v, n) for v, n in pts if n is not None]
    if wnum is not None and len({n[0] for _v, n in nums}) >= 2 and all(_same_family(wnum, n) for _v, n in nums[:1]):
        return _set_number(p, wnum, prm, _edges(p, pts, nums))
    if wnum is not None and len(nums) >= 2:
        raise ParamError(f"{prm['name']}: shows {nums[0][1][1] or 'plain numbers'}, not {want!r}")
    return _set_option(p, want, prm)


def _edges(p: Probe, pts: list, nums: list) -> list:
    """Where the numbers start and end, when an end shows a word ("Off" at 0): between the last word and the first
    number of the grid, bisect for the first value that shows a number."""
    first, last = nums[0][0], nums[-1][0]
    out = list(nums)
    if first > 0:
        a, b = max(v for v, n in pts if v < first and n is None), first  # a: a word, b: a number
        for _ in range(14):
            m = (a + b) / 2
            if parse(p.text(m)) is None:
                a = m
            else:
                b = m
        out.insert(0, (b, parse(p.text(b))))
    if last < 1:
        a, b = last, min(v for v, n in pts if v > last and n is None)
        for _ in range(14):
            m = (a + b) / 2
            if parse(p.text(m)) is None:
                b = m
            else:
                a = m
        out.append((a, parse(p.text(a))))
    return out


def _set_number(p: Probe, wnum, prm: dict, nums: list) -> dict:
    """Bisect between the two grid points around the goal; past either end, the end (texts like "Off" at an end
    are skipped: they aren't on the scale)."""
    now = parse(prm["text"] or "")
    goal = _goal(wnum, now if now is not None and now[1] == nums[0][1][1] else nums[0][1])
    vals = [n[0] for _v, n in nums]
    rising = vals[-1] > vals[0]
    for (va, na), (vb, nb) in zip(nums, nums[1:]):
        if min(na[0], nb[0]) <= goal <= max(na[0], nb[0]) and na[0] != nb[0]:
            a, b = va, vb
            break
    else:  # past the ends: the nearer end of the scale
        end = nums[-1] if (goal > max(vals)) == rising else nums[0]
        r = p.set(end[0])
        lo, hi = (nums[0], nums[-1]) if rising else (nums[-1], nums[0])
        r["note"] = f"past the scale ({p.text(lo[0]).strip()} .. {p.text(hi[0]).strip()}): set to its end"
        return r
    up = nb[0] > na[0]
    for _ in range(16):
        if b - a < 1 / 8192:
            break
        m = (a + b) / 2
        mv = parse(p.text(m))
        if mv is None:
            break
        if mv[0] == goal:
            return p.set(m)
        if (mv[0] < goal) == up:
            a = m
        else:
            b = m
    ta, tb = parse(p.text(a)), parse(p.text(b))
    ea = abs(ta[0] - goal) if ta else float("inf")
    eb = abs(tb[0] - goal) if tb else float("inf")
    return p.set(a if ea <= eb else b)


def _same_family(w, ref) -> bool:
    """A bare number fits any scale; a unit fits only the same unit (dB and % pass for each other: gains)."""
    return w[1] == "" or w[1] == ref[1] or (w[1] in ("db", "%") and ref[1] in ("db", "%"))


def _goal(w, now) -> float:
    """The wanted value in base units; a bare number takes the unit the parameter shows now (but a frequency is
    always Hz: plugins switch Hz/kHz by size)."""
    value, family, _scale = w
    if family == "" and now is not None and now[1] != "hz":
        return value * now[2]
    return value


def _set_option(p: Probe, want: str, prm: dict) -> dict:
    norm = lambda s: re.sub(r"\s+", " ", s.strip().lower())  # noqa: E731
    opts = []
    for samples in (17, 129):  # a coarse look first; a finer one if the option isn't there
        opts = options_of(p, samples)
        for test in (lambda t: norm(t) == norm(want), lambda t: norm(t).startswith(norm(want)),
                     lambda t: norm(want) in norm(t)):
            hits = [o for o in opts if test(o["text"])]
            if hits:
                o = hits[0]
                return p.set((o["from"] + o["to"]) / 2)
    raise ParamError(f"{prm['name']}: no option {want!r}; it shows " + ", ".join(repr(o["text"]) for o in opts[:16]))


def options_of(p: Probe, samples: int = 65) -> list[dict]:
    out: list[dict] = []
    for i in range(samples):
        v = i / (samples - 1)
        t = p.text(v)
        if out and out[-1]["text"] == t:
            out[-1]["to"] = v
        else:
            out.append({"text": t, "from": v, "to": v})
    return out
