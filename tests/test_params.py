"""Parameters by displayed value, against fake plugins (no FL)."""

import math

import pytest

from flbridge.adapters import params as pm


def hz(v):  # 20 Hz..20 kHz, log, shown like FL: "220Hz", "8.0kHz"
    f = 20 * 1000 ** v
    return f"{f / 1000:.1f}kHz" if f >= 1000 else f"{f:.0f}Hz"


def seconds(v):  # 1 ms..10 s, log: "20ms", "2.6sec"
    t = 0.001 * 10000 ** v
    return f"{t:.1f}sec" if t >= 1 else f"{t * 1000:.0f}ms"


PARAMS = {
    0: ("High cut", hz),
    1: ("TONE1 TVF CUTOFF FREQ", lambda v: f"{round(v * 127)} "),
    2: ("TONE2 TVF CUTOFF FREQ", lambda v: f"{round(v * 127)} "),
    3: ("Decay time", seconds),
    4: ("Stereo separation", lambda v: ["Mono", "Narrow", "Original", "Wide"][min(3, int(v * 4))]),
    5: ("Ratio", lambda v: f"{1 + v * 19:.1f}:1"),
    6: ("Gain", lambda v: f"{-24 + 48 * v:.1f}dB"),
    7: ("Low cut", lambda v: "Off" if v == 0 else f"{20 + 2980 * v:.0f}Hz"),  # like Reeverb 2: "Off" at 0
}


class FakePlugin:
    """FL's view of a plugin: values 0..1, a text per value, and (like a VST) text that lags a set by one call."""

    def __init__(self):
        self.values = {k: 0.5 for k in PARAMS}
        self.shown = {k: PARAMS[k][1](0.5) for k in PARAMS}

    def info(self, k):
        return {"param": k, "name": PARAMS[k][0], "value": self.values[k], "text": self.shown[k]}

    def __call__(self, op, **a):
        for k in PARAMS:  # FL passes values on between calls
            self.shown[k] = PARAMS[k][1](self.values[k])
        if op == "plugins.params":
            ps = [self.info(k) for k in PARAMS if a.get("match", "").lower() in PARAMS[k][0].lower()]
            return {"ok": True, "ret": {"total": len(PARAMS), "next": None, "params": ps}}
        if op == "plugins.get":
            return {"ok": True, "ret": self.info(a["param"])}
        if op == "plugins.set":
            self.values[a["param"]] = a["value"]
            return {"ok": True, "ret": self.info(a["param"])}  # stale text, like a VST
        if op == "undo.record":
            self.undo_steps = getattr(self, "undo_steps", []) + [(a["back"], a["again"])]
            return {"ok": True, "ret": {}}
        raise AssertionError(op)


class LaggyPlugin(FakePlugin):
    """Like a VST in FL: the text follows a set 30 ms later, whatever calls come between."""

    def __init__(self):
        super().__init__()
        self.set_at = {}

    def __call__(self, op, **a):
        import time

        if op == "plugins.set":
            self.values[a["param"]] = a["value"]
            self.set_at[a["param"]] = time.monotonic()
            return {"ok": True, "ret": self.info(a["param"])}
        now = time.monotonic()
        for k in PARAMS:
            if now - self.set_at.get(k, 0) >= 0.03:
                self.shown[k] = PARAMS[k][1](self.values[k])
        if op == "plugins.get":
            return {"ok": True, "ret": self.info(a["param"])}
        return super().__call__(op, **a)


@pytest.fixture(autouse=True)
def fresh_lags():
    pm.Probe.LAGS.clear()


@pytest.fixture
def fl():
    return FakePlugin()


def test_parse():
    assert pm.parse("6.0kHz")[:2] == (6000.0, "hz")
    assert pm.parse("250ms")[0] == pytest.approx(0.25)
    assert pm.parse("-6 dB")[:2] == (-6.0, "db")
    assert pm.parse("3:1")[:2] == (3.0, "ratio")
    assert pm.parse("Original") is None


def test_frequency_with_and_without_unit(fl):
    before = fl.values[next(k for k in PARAMS if PARAMS[k][0] == "High cut")]
    r = pm.set_value("15:0", "High cut", "6 kHz", call=fl)[0]
    (back, again), = fl.undo_steps  # the whole search is one undo step, from the value before to the one set
    assert again["value"] == r["value"] and back["value"] == before != r["value"]
    assert pm.parse(r["text"])[0] == pytest.approx(6000, rel=0.01)
    r = pm.set_value("15:0", "High cut", 800, call=fl)[0]  # bare: Hz, even while it shows kHz
    assert pm.parse(r["text"])[0] == pytest.approx(800, rel=0.01)


def test_bare_number_takes_the_unit_shown(fl):
    fl.values[3] = 0.85  # shows seconds now
    r = pm.set_value(9, "Decay time", 1.8, call=fl)[0]
    assert r["text"] == "1.8sec"
    r = pm.set_value(9, "Decay time", "30ms", call=fl)[0]
    assert r["text"] == "30ms"


def test_integer_values_and_globs(fl):
    out = pm.set_value(9, "TONE* TVF CUTOFF FREQ", 80, call=fl)
    assert [r["text"].strip() for r in out] == ["80", "80"]


def test_options(fl):
    r = pm.set_value(9, "Stereo separation", "original", call=fl)[0]
    assert r["text"] == "Original"
    before = fl.values[4]
    with pytest.raises(pm.ParamError, match="Wide"):
        pm.set_value(9, "Stereo separation", "very wide", call=fl)
    opts = pm.options(9, 4, call=fl)
    assert [o["text"] for o in opts] == ["Mono", "Narrow", "Original", "Wide"]
    assert fl.values[4] == before  # put back, after the failed set and after the scan


def test_ratio_db_and_clamping(fl):
    assert pm.set_value(9, "Ratio", "4:1", call=fl)[0]["text"] == "4.0:1"
    assert pm.set_value(9, "Gain", "-6 dB", call=fl)[0]["text"] == "-6.0dB"
    assert pm.set_value(9, "Gain", "+40 dB", call=fl)[0]["value"] == 1.0  # past the end: the end


def test_ambiguous_and_missing_names(fl):
    with pytest.raises(pm.ParamError, match="2 parameters"):
        pm.set_value(9, "CUTOFF", 10, call=fl)
    with pytest.raises(pm.ParamError, match="no parameter"):
        pm.set_value(9, "Resonance", 10, call=fl)
    assert math.isclose(pm.set_value(9, 6, 0.25, call=fl, raw=True)[0]["value"], 0.25)


def test_a_number_never_matches_an_option_by_substring(fl):
    r = pm.set_value(9, "Low cut", 150, call=fl)[0]  # not "1509Hz", and "Off" at 0 isn't on the scale
    assert pm.parse(r["text"])[0] == pytest.approx(150, abs=2)
    assert pm.set_value(9, "Low cut", 5, call=fl)[0]["text"] == "20Hz"  # under the scale: its lowest number


def test_a_lagging_vst():
    vst = LaggyPlugin()
    r = pm.set_value(9, "TONE1 TVF CUTOFF FREQ", 80, call=vst)[0]
    assert r["text"].strip() == "80"
    assert pm.Probe.LAGS[("9", 1)] > 0.03


def test_a_unit_must_fit_the_scale(fl):
    with pytest.raises(pm.ParamError, match="plain numbers"):
        pm.set_value(9, "TONE1 TVF CUTOFF FREQ", "6 kHz", call=fl)
    assert pm.parse("+0.00 semitone")[1] == pm.parse("+5.00 semitones")[1] == "st"
