"""The commander (commander.py, actions/, commandbus.py, palette.py): music helpers, the drum grid, the action
registry and runs, the built-in library's catalog, the plugin's command files: offline, with a fake FL."""

import asyncio
import json

import pytest

from flbridge import commander as cm
from flbridge import commandbus, palette
from flbridge.actions import beats, harmony


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No real user actions, state or desktop notifications."""
    monkeypatch.setattr(cm, "USER_DIR", tmp_path / "actions")
    monkeypatch.setattr(cm, "STATE", tmp_path / "state.json")
    monkeypatch.setenv("FLBRIDGE_NOTIFY", "0")
    monkeypatch.setattr(cm.client, "request", lambda *a, **k: {"ok": True})  # fl.say's log line
    yield


class FakeFL:
    """Channels, patterns and an undo counter: just enough FL for the actions here."""

    def __init__(self, names=("808 Kick", "808 Clap", "808 HiHat", "808 Snare", "Openhat")):
        self.chs = [{"name": n, "volume": 0.78, "pan": 0.0, "mute": False, "solo": False, "color": "#808080",
                     "track": 0, "type": "sampler", "plugin": None, "selected": i == 0} for i, n in enumerate(names)]
        self.notes, self.steps, self.made, self.tempo, self.pattern, self.calls = {}, {}, 0, 120.0, 1, []
        self.patterns = {"1": {"name": "Pattern 1", "length": 16}}

    def __call__(self, op, **kw):
        self.calls.append((op, kw))
        if op not in ("undo.list", "channels.list", "channels.get", "transport.get", "patterns.list"):
            self.made += 1
        r = self._ret(op, kw)
        return {"ok": True, "ret": r}

    def _ret(self, op, kw):
        if op == "channels.list":
            return self.chs
        if op == "channels.get":
            return dict(self.chs[kw["channel"]], index=kw["channel"])
        if op == "channels.set":
            self.chs[kw["channel"]].update({k: v for k, v in kw.items() if k != "channel"})
            return {}
        if op == "channels.steps":
            self.steps[kw["channel"]] = kw["steps"]
            return {}
        if op == "notes.add":
            self.notes[kw["channel"]] = kw["notes"]
            return {"added": len(kw["notes"])}
        if op == "transport.get":
            return {"tempo": self.tempo, "pattern": self.pattern, "playing": False}
        if op == "tempo.set":
            self.tempo = kw["bpm"]
            return {}
        if op == "patterns.list":
            return self.patterns
        if op == "patterns.set":
            self.patterns.setdefault(str(kw["pattern"]), {}).update({k: v for k, v in kw.items() if k != "pattern"})
            return {}
        if op == "undo.list":
            return {"done": [], "undone": [], "made": self.made}
        raise AssertionError(op)


def fl_for(fake):
    return cm.FL(call=fake, out=lambda s: None)


# ------------------------------------------------------------------ music


def test_notes_scales_chords():
    assert cm.note("C5") == 60 and cm.note("A4") == 57 and cm.note("Bb3") == 46
    assert cm.scale("A minor", 4) == [57, 59, 60, 62, 64, 65, 67]
    assert [k % 12 for k in cm.chord("Am7")] == [9, 0, 4, 7]
    assert [k % 12 for k in cm.chord("C/E")][0] == 4  # slash chord: E in the bass
    prog = cm.progression("I V vi IV", "C major")
    assert [[k % 12 for k in c] for c in prog] == [[0, 4, 7], [7, 11, 2], [9, 0, 4], [5, 9, 0]]
    sevenths = cm.progression("ii7 V7 Imaj7", "C major")
    assert [harmony._chord_name(c) for c in sevenths] == ["Dm7", "G7", "Cmaj7"]


def test_voice_leading_moves_little():
    chords = cm.voice_lead(cm.progression("I V vi IV", "C major"), around=64)
    for a, b in zip(chords, chords[1:]):
        assert sum(abs(x - y) for x, y in zip(sorted(a), sorted(b))) <= 6


def test_flat_keys_are_spelled_with_flats():
    assert cm.flat_key("F minor") and cm.flat_key("Eb major") and cm.flat_key("D minor")
    assert not cm.flat_key("E major") and not cm.flat_key("A minor") and not cm.flat_key("C# minor")
    assert cm.name_of(70, flats=True) == "Bb5" and cm.name_of(70) == "A#5"


# ------------------------------------------------------------------ the drum grid


def test_grid_writes_notes_with_rolls_accents_and_swing():
    fake = FakeFL()
    used = fl_for(fake).grid("""
        kick  X---x---
        hat   x-2-x-x-
    """, swing=0.5)
    assert used == ["808 Kick", "808 HiHat"]
    kick = fake.notes[0]
    assert [n["pos"] for n in kick] == [0, 4] and kick[0]["vel"] == 1.0 and kick[1]["vel"] == 0.78
    hat = fake.notes[2]
    assert [n["pos"] for n in hat] == [0, 2, 2.5, 4, 6]  # the roll: two hits in step 3
    assert fake.steps[0] == [0] * 64  # the step grid cleared: notes only
    swung = fl_for(FakeFL()).grid("hat x x x x", swing=0.5)
    assert swung == ["808 HiHat"]


def test_grid_repeats_to_bars():
    fake = FakeFL()
    fl_for(fake).grid("kick x---", bars=2)
    assert [n["pos"] for n in fake.notes[0]] == list(range(0, 32, 4))


def test_every_groove_is_whole_bars_of_known_roles():
    for name, (tempo, swing, help_, grid) in beats.GROOVES.items():
        assert 60 <= tempo <= 180 and 0 <= swing < 1 and help_
        for line in grid.strip().splitlines():
            who, pat = line.split(None, 1)
            assert who in cm.ROLES, (name, who)
            assert len(pat.replace(" ", "")) % 16 == 0, (name, who)
            assert set(pat.replace(" ", "")) <= set("xXo-234"), (name, who)


# ------------------------------------------------------------------ actions


def test_the_library_loads_with_unique_ids_and_a_clean_catalog():
    acts = cm.all_actions()
    ids = [a.id for a in acts]
    assert len(ids) == len(set(ids)) and len(ids) >= 60
    assert not cm.errors()
    cats = {a.category for a in acts}
    assert {"Start", "Beats", "Harmony", "Sound", "Mix", "Live", "Learn"} <= cats
    lines = cm.catalog_lines()
    assert len(lines) == len(acts)
    for line in lines:
        f = line.split("\t")
        assert len(f) == 5 and f[1] in ids and set(f[4]) <= set("barp")


def test_run_a_groove_counts_its_undo_steps_and_remembers_it():
    fake = FakeFL()
    res = cm.run("groove-house", {}, fl=fl_for(fake))
    assert res["ok"], res
    assert fake.tempo == 124 and res["undo_steps"] > 0
    assert cm.last_action()["action"] == "groove-house" and cm.recent()[0] == "groove-house"
    g = json.loads(cm.STATE.read_text())["memory"][""]["groove"]
    assert g["name"] == "House"


def test_errors_come_back_as_results_not_tracebacks():
    res = cm.run("dice-random-preset", {}, fl=fl_for(FakeFL()))
    assert not res["ok"] and "plays a sample" in res["error"]


def test_user_actions_load_run_and_bad_files_are_skipped():
    cm.USER_DIR.mkdir(parents=True)
    f = cm.new_user_action("Night drive")
    (cm.USER_DIR / "bad.py").write_text("def broken(:\n")
    acts = cm.load(reload=True)
    assert "night-drive" in acts and acts["night-drive"].category == "Yours" and acts["night-drive"].params == {"bars": 1}
    assert any("bad.py" in e for e in cm.errors())
    fake = FakeFL()
    res = cm.run(str(f), {"bars": "2"}, fl=fl_for(fake))
    assert res["ok"], res
    assert fake.tempo == 128 and len(fake.notes[0]) == 8  # 4 kicks a bar, 2 bars


def test_find_by_words():
    assert cm.find("royal road").id == "chords-royal-road-city-pop"
    with pytest.raises(cm.CommanderError):
        cm.find("no such thing at all")


# ------------------------------------------------------------------ the plugin's files and the palette


def test_command_bus_runs_each_click_once(tmp_path):
    bus = commandbus.CommandBus(lambda line: None)
    bus.dir = tmp_path
    (tmp_path / "commands.txt").write_text("tokA 1 old-click\n")
    assert bus._read_commands(initial=True) == []  # from before the daemon: not run
    (tmp_path / "commands.txt").write_text("tokA 1 old-click\ntokA 2 tempo-up\n")
    assert bus._read_commands() == ["tempo-up"]
    (tmp_path / "commands.txt").write_text("tokA 1 old-click\ntokA 2 tempo-up\ntokB 1 tempo-down\n ")
    assert bus._read_commands() == ["tempo-down"]  # a new plugin window counts from 1 again
    bus.enqueue("tempo-down")
    assert (tmp_path / "action_state.txt").read_text().split()[:2] == ["tempo-down", "queued"]


def test_command_bus_writes_the_catalog(tmp_path, monkeypatch):
    bus = commandbus.CommandBus(lambda line: None)
    bus.dir = tmp_path
    asyncio.run(bus.write_catalog(force=True))
    lines = (tmp_path / "actions.tsv").read_text().splitlines()
    assert len(lines) >= 60 and lines[0].count("\t") == 4


def test_palette_lists_recent_first():
    cm.run("tempo-up", {}, fl=fl_for(FakeFL()))
    menu = palette.lines()
    assert menu[0][1] == "tempo-up" and "Tempo +5" in menu[0][0]
    assert len(menu) == len(cm.all_actions())
