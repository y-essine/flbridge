"""Live tests against a running FL Studio (daemon running, FL connected). They change the open project and
put every value back. Run with: FLBRIDGE_LIVE=1 uv run pytest tests/test_live_fl.py -v"""

import os
import time

import pytest

from flbridge import client

pytestmark = pytest.mark.skipif(os.environ.get("FLBRIDGE_LIVE") != "1", reason="needs FL: set FLBRIDGE_LIVE=1")


def ok(op, **args):
    r = client.call(op, **args)
    assert r.get("ok"), r
    return r["ret"]


def mirror(path):
    return client.request({"local": "state", "path": path})["state"]


def eventually(path, want, timeout=1.0):
    """The script pushes changes from OnIdle (~50 ms): wait for the mirror to show `want`."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = mirror(path)
        if got == want:
            return
        time.sleep(0.02)
    assert mirror(path) == want, f"mirror {path}"


@pytest.fixture(scope="module", autouse=True)
def connected():
    st = client.request({"local": "status"})
    if not st["fl"].get("connected"):
        pytest.skip("FL not connected to the daemon")


def test_ops_listed():
    names = ok("ops")
    for n in ("mixer.set", "channels.set", "plugins.set", "transport.play", "tempo.set", "batch"):
        assert n in names


def test_tempo():
    before = ok("transport.get")["tempo"]
    assert ok("tempo.set", bpm=97.5)["tempo"] == 97.5
    eventually("transport.tempo", 97.5)
    assert ok("tempo.set", bpm=before)["tempo"] == before
    eventually("transport.tempo", before)
    assert not client.call("tempo.set", bpm=5)["ok"]


def test_transport_play_stop_loop():
    ok("transport.stop")
    assert ok("transport.play")["playing"] is True
    eventually("transport.playing", True)
    assert ok("transport.play")["playing"] is True  # idempotent
    assert ok("transport.stop")["playing"] is False
    eventually("transport.playing", False)
    mode = ok("transport.get")["loop"]
    other = "song" if mode == "pattern" else "pattern"
    assert ok("transport.loop", mode=other)["loop"] == other
    assert ok("transport.loop", mode=mode)["loop"] == mode


def test_transport_seek():
    ok("transport.stop")
    assert ok("transport.seek", ms=0)["pos_ms"] == 0
    assert ok("transport.seek", bars=1)["pos_bars"] == 1


def test_mixer_set_and_restore():
    t = 2
    before = ok("mixer.get", track=t)
    st = ok("mixer.set", track=t, volume=0.5, pan=-0.25, mute=True, solo=False, name="flbridge test", color="#FF8000")
    assert (st["volume"], st["pan"], st["mute"], st["name"], st["color"]) == (0.5, -0.25, True, "flbridge test", "#FF8000")
    eventually(f"mixer.{t}.name", "flbridge test")
    eventually(f"mixer.{t}.mute", True)
    ok("mixer.set", track=t, mute=True)  # idempotent: stays muted
    assert ok("mixer.get", track=t)["mute"] is True
    st = ok("mixer.set", track=t, volume=before["volume"], pan=before["pan"], mute=before["mute"],
            name=before["name"] if before["name"] != f"Insert {t}" else "", color=before["color"])
    assert (st["volume"], st["pan"], st["mute"], st["color"]) == \
           (before["volume"], before["pan"], before["mute"], before["color"])
    eventually(f"mixer.{t}.volume", before["volume"])


def test_mixer_solo_arm():
    t = 3
    assert ok("mixer.set", track=t, solo=True)["solo"] is True
    assert ok("mixer.set", track=t, solo=False)["solo"] is False
    arm = ok("mixer.get", track=t)["arm"]
    assert ok("mixer.set", track=t, arm=not arm)["arm"] is (not arm)
    assert ok("mixer.set", track=t, arm=arm)["arm"] is arm


def test_mixer_route():
    src, dst = 4, 5
    was = ok("mixer.route", track=src, to=dst, on=True, level=0.5)
    assert was["on"] and was["level"] == 0.5
    assert any(s["to"] == dst for s in ok("mixer.get", track=src)["sends"])
    assert ok("mixer.route", track=src, to=dst, on=False)["on"] is False
    assert not any(s["to"] == dst for s in ok("mixer.get", track=src)["sends"])


def test_mixer_eq():
    before = ok("mixer.get", track=1)["eq"][1]
    band = ok("mixer.eq", track=1, band=1, gain=0.75)
    assert band["gain"] == 0.75 and band["gain_db"] > 0
    assert ok("mixer.eq", track=1, band=1, gain=before["gain"])["gain"] == before["gain"]


def test_mixer_bad_track():
    r = client.call("mixer.set", track=999, volume=0.1)
    assert not r["ok"] and "no mixer track" in r["err"]


def test_channels_set_and_restore():
    c = 0
    before = ok("channels.get", channel=c)
    st = ok("channels.set", channel=c, volume=0.5, pan=0.5, mute=True, name="flbridge kick", track=3)
    assert (st["volume"], st["pan"], st["mute"], st["name"], st["track"]) == (0.5, 0.5, True, "flbridge kick", 3)
    eventually(f"channels.{c}.name", "flbridge kick")
    st = ok("channels.set", channel=c, volume=before["volume"], pan=before["pan"], mute=before["mute"],
            name=before["name"], track=before["track"])
    assert (st["volume"], st["pan"], st["mute"], st["name"], st["track"]) == \
           (before["volume"], before["pan"], before["mute"], before["name"], before["track"])


def test_channels_steps():
    c = 1
    before = ok("channels.get", channel=c, steps=8)["steps"]
    assert ok("channels.steps", channel=c, steps=[1, 0, 1, 0, 1, 1, 0, 0]) == [1, 0, 1, 0, 1, 1, 0, 0]
    assert ok("channels.get", channel=c, steps=8)["steps"] == [1, 0, 1, 0, 1, 1, 0, 0]
    assert ok("channels.steps", channel=c, steps=before) == before


def test_patterns():
    cur = ok("transport.get")["pattern"]
    name = ok("patterns.list")[str(cur)]["name"]
    assert ok("patterns.set", pattern=cur, name="flbridge pat")["name"] == "flbridge pat"
    assert ok("patterns.set", pattern=cur, name=name)["name"] == name


def test_batch():
    res = ok("batch", ops=[{"op": "ping", "t": 1}, {"op": "mixer.get", "track": 0}, {"op": "nope"}])
    assert res[0] == {"ok": True, "ret": {"t": 1}}
    assert res[1]["ok"] and res[1]["ret"]["name"]
    assert not res[2]["ok"]


def test_main_thread_request():
    r = client.request({"op": "ping", "t": 5, "main": True})
    assert r["ok"] and r["via"] == "OnIdle"


def test_big_response():
    r = client.request({"op": "echo", "data": "z" * 50_000, "timeout": 5})
    assert r["ok"] and len(r["ret"]["data"]) == 50_000


def _first_plugin():
    for i, ch in enumerate(mirror("channels")):
        if ch.get("plugin"):
            return {"channel": i}
    for t, tr in enumerate(mirror("mixer")):
        for s in tr.get("slots", {}):
            return {"track": t, "slot": int(s)}
    pytest.skip("no plugin loaded in the project")


def test_plugins_params():
    target = _first_plugin()
    info = ok("plugins.info", **target)
    assert info["params"] > 0
    page = ok("plugins.params", **target, limit=5)
    assert page["params"]
    p = page["params"][0]
    new = 0.25 if abs(p["value"] - 0.25) > 0.01 else 0.75
    got = ok("plugins.set", **target, param=p["param"], value=new)
    assert abs(got["value"] - new) < 0.01
    by_name = ok("plugins.get", **target, param=p["name"])
    assert by_name["param"] == p["param"]
    ok("plugins.set", **target, param=p["param"], value=p["value"])


# ------------------------------------------------------------------ playlist, markers, slots, dB, native plugin

def test_mixer_db():
    t = 6
    before = ok("mixer.get", track=t)["volume"]
    for db in (-12.0, -6.0, 0.0, 3.0):
        st = ok("mixer.set", track=t, db=db)
        assert abs(st["db"] - db) < 0.1, st
    ok("mixer.set", track=t, volume=before)


def test_mixer_slot_mix_and_enable():
    slots = ok("mixer.slots", track=0)["slots"]
    s = next((x for x in slots if x["name"] != "flbridge"), None)
    if s is None:
        pytest.skip("the open project's Master has no effect besides flbridge")
    assert ok("mixer.slot", track=0, slot=s["slot"], mix=0.5)["mix"] == 0.5
    assert ok("mixer.slot", track=0, slot=s["slot"], enabled=False)["enabled"] is False
    time.sleep(0.15)
    now = next(x for x in ok("mixer.slots", track=0)["slots"] if x["slot"] == s["slot"])
    assert (now["mix"], now["enabled"]) == (0.5, False)
    ok("mixer.slot", track=0, slot=s["slot"], mix=s["mix"], enabled=s["enabled"])
    assert not client.call("mixer.slot", track=0, slot=8, mix=0.5)["ok"]  # empty slot


def test_playlist_tracks():
    t = 3
    before = ok("playlist.list", start=t, count=1)["tracks"][0]
    st = ok("playlist.set", track=t, name="flbridge pl", color="#00FF00", mute=True)
    assert (st["name"], st["color"], st["mute"]) == ("flbridge pl", "#00FF00", True)
    assert any(x["track"] == t for x in ok("playlist.list", used=True)["tracks"])
    ok("playlist.set", track=t, name=before["name"], color=before["color"], mute=before["mute"])
    time.sleep(0.1)
    assert ok("playlist.list", start=t, count=1)["tracks"][0] == before
    assert not client.call("playlist.set", track=0, name="x")["ok"]  # 1-based


def test_playlist_selection():
    sel = ok("playlist.selection", start=2, end=4)
    ppq = ok("project.get")["ppq"]
    assert sel == {"active": True, "start": 4 * ppq, "end": 12 * ppq}
    assert ok("playlist.selection", clear=True)["active"] is False


def test_plugins_catalog():
    cat = ok("plugins.catalog", match="3x osc")
    assert [x["name"] for x in cat["generators"]] == ["3x Osc"]
    assert len(ok("plugins.catalog")["effects"]) > 50


def bridge_present():
    if not any(x["name"] == "flbridge" for t in mirror("mixer") for x in [{"name": n} for n in t.get("slots", {}).values()]):
        pytest.skip("the flbridge plugin isn't in a mixer slot")


def call_selecting(op, **args):
    """An op that selects a channel: skip when FL's rack filter hides it (no API can reset the filter)."""
    r = client.call(op, **args)
    if not r.get("ok") and "rack's filter" in r.get("err", ""):
        pytest.skip(r["err"])
    assert r.get("ok"), r
    return r["ret"]


def test_bridge_ping():
    bridge_present()
    assert ok("bridge.ping")["host_version"] >= 26000000


def test_notes_add():
    bridge_present()
    # the controller API can't read the piano roll back: this checks the round trip (checked by eye in docs)
    r = call_selecting("notes.add", channel=1, replace=True,
                       notes=[{"key": "C5", "pos": 0, "len": 1}, {"key": 62, "pos": 1, "len": 0.5}])
    assert r["notes"] == 2
    assert not client.call("notes.add", channel=99, notes=[])["ok"]


# These add things the API can't remove (markers, effects, plugins): FLBRIDGE_LIVE_DESTRUCTIVE=1.
destructive = pytest.mark.skipif(os.environ.get("FLBRIDGE_LIVE_DESTRUCTIVE") != "1",
                                 reason="adds markers/plugins for good: set FLBRIDGE_LIVE_DESTRUCTIVE=1")


@destructive
def test_markers_add():
    names = ok("markers.add", bar=9, name="flbridge mark")
    assert "flbridge mark" in names


@destructive
def test_add_effect_and_load_plugin():
    bridge_present()
    t = 8
    st = ok("plugins.add_effect", track=t, name="Fruity Delay 3")
    assert st["name"].lower().startswith("fruity delay 3")
    c = next(i for i, ch in enumerate(ok("channels.list")) if ch["type"] == "plugin")
    call_selecting("plugins.load", channel=c, name="3x Osc")
    time.sleep(0.3)
    assert ok("channels.get", channel=c)["plugin"] == "3x Osc"


def test_project_path():
    bridge_present()
    assert ok("project.path")["data_path"].lower().startswith("c:\\")


@destructive
def test_channels_add():
    bridge_present()
    n = len(ok("channels.list"))
    st = ok("channels.add", name="3x Osc", name_as="flbridge added", track=3)
    assert (st["name"], st["plugin"], st["track"]) == ("flbridge added", "3x Osc", 3)
    assert len(ok("channels.list")) == n + 1


@destructive
def test_channels_add_audio_file_makes_a_sampler():
    bridge_present()
    st = ok("channels.add", path="presets/silence.wav", name_as="flbridge sample")
    assert (st["name"], st["type"]) == ("flbridge sample", "sampler")
