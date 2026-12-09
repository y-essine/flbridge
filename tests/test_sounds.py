"""The plugin's own presets (presets.own/go_to), saving a sound (flfile.plugin_state/with_plugin_state), the
plugin inventory (plugins.missing) and the MCP server (mcp.handle): offline, with fakes."""

import json
from pathlib import Path

import pytest

from flbridge import flfile, mcp, plugins, presets


class FakeFL:
    """A plugin with a preset list whose preset changes land a little after the step, like FL's."""

    def __init__(self, names, cur=0, lag=1):
        self.names, self.cur, self.pending, self.lag, self.steps = names, cur, [], lag, 0

    def __call__(self, op, **kw):
        # each read lets one queued step land after `lag` reads
        if self.pending:
            self.pending[0][1] -= 1
            if self.pending[0][1] < 0:
                self.cur = (self.cur + self.pending.pop(0)[0]) % len(self.names)
        if op == "plugins.presets":
            return {"ok": True, "ret": {"plugin": "Fake", "total": len(self.names), "current": self.names[self.cur],
                                        "found": len(self.names),
                                        "presets": [{"index": k, "name": n} for k, n in enumerate(self.names)]}}
        if op == "plugins.preset":
            self.steps += 1
            self.pending.append([1 if kw.get("dir") == "next" else -1, self.lag])
            return {"ok": True, "ret": {}}
        raise AssertionError(op)


def test_go_to_steps_the_short_way_and_waits_for_each():
    fl = FakeFL([f"P{k}" for k in range(10)], cur=1)
    got = presets.go_to("4", "P8", call=fl)
    assert got["name"] == "P8" and fl.steps == 3  # 1 -> 0 -> 9 -> 8
    got = presets.go_to("4", "#2", call=fl)
    assert got["index"] == 2 and fl.names[fl.cur] == "P2"


def test_go_to_names_and_ambiguity():
    fl = FakeFL(["BAS Dark SW", "BAS Dark SQ", "LD Bright"])
    assert presets.go_to("1", "bright", call=fl)["name"] == "LD Bright"
    with pytest.raises(presets.PresetError, match="2 of Fake's presets match"):
        presets.go_to("1", "dark", call=fl)
    assert presets.go_to("1", "bas dark sw", call=fl)["name"] == "BAS Dark SW"  # exact wins


def _template():
    from flbridge.install import default_prefix

    found = sorted((default_prefix() / "drive_c/Program Files/Image-Line").glob(
        "FL Studio*/Data/Templates/Minimal/Basic with limiter/*.flp"))
    if not found:
        pytest.skip("no FL template")
    return found[0].read_bytes()


def test_plugin_state_and_a_preset_of_it():
    b = _template()
    evs = list(flfile.events(flfile.split(b)[1]))
    track_slots = [(t, s) for t in range(3) for s in range(10)]
    states = {}
    for t, s in track_slots:
        try:
            states[(t, s)] = flfile.plugin_state(b, track=t, slot=s)
        except ValueError:
            pass
    assert states, "the template's Master has a limiter with a state"
    (t, s), (name, state) = next(iter(states.items()))
    preset = flfile.join(flfile.split(b)[0], flfile.encode(199, b"26\0") + flfile.encode(201, name)
                         + flfile.encode(212, b"\0" * 52))
    out = flfile.with_plugin_state(preset, state)
    got = list(flfile.events(flfile.split(out)[1]))
    assert got[-1] == (213, state) and [e for e, _ in got] == [199, 201, 212, 213]
    # a second save replaces the state, doesn't add one
    again = list(flfile.events(flfile.split(flfile.with_plugin_state(out, b"x"))[1]))
    assert [e for e, _ in again] == [199, 201, 212, 213] and again[-1][1] == b"x"
    assert len(evs) > 10


def test_missing_plugins(tmp_path):
    prefix = tmp_path / "prefix"
    vst3 = prefix / "drive_c/Program Files/Common Files/VST3"
    vst3.mkdir(parents=True)
    (vst3 / "Dexed.vst3").mkdir()
    (vst3 / "Vital.vst3").mkdir()
    lin = tmp_path / "lin"
    (lin / "airwindows").mkdir(parents=True)
    for n in ("Air", "Air2", "Chamber"):
        (lin / "airwindows" / f"{n}.so").touch()
    (lin / "Odin2.clap").touch()
    (lin / "ZamComp.vst3").mkdir()
    (lin / "ZamComp-vst.so").touch()
    (lin / "Dexed.clap").touch()

    def call(op, **kw):
        return {"ok": True, "ret": {"generators": [{"name": "Dexed", "family": "VST3", "path": "x"}], "effects": []}}

    got = plugins.missing(prefix, call=call, linux_dirs=[str(lin)])
    assert [p["name"] for p in got["not_scanned"]] == ["Vital"]
    linux = {p["name"]: p for p in got["linux_only"]}
    assert set(linux) == {"airwindows", "Odin2", "ZamComp"}
    assert linux["airwindows"]["count"] == 3 and linux["ZamComp"]["formats"] == ["VST", "VST3"]


def test_mcp_protocol(monkeypatch):
    init = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-03-26", "capabilities": {}}})
    assert init["result"]["protocolVersion"] == "2025-03-26" and "tools" in init["result"]["capabilities"]
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in tools} >= {"fl_call", "fl_status", "fl_preset_save", "fl_plugin_preset_pick"}
    assert all(t["inputSchema"]["type"] == "object" for t in tools)

    sent = []
    monkeypatch.setattr(mcp.client, "request", lambda req, timeout=30.0: sent.append(req) or
                        ({"ok": True, "ret": {"track": 1}} if req.get("op") != "bad" else {"ok": False, "err": "no op"}))
    r = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "fl_call", "arguments": {"op": "mixer.set", "args": {"track": 1, "db": -6}}}})
    assert not r["result"]["isError"] and sent[-1] == {"op": "mixer.set", "track": 1, "db": -6}
    assert json.loads(r["result"]["content"][0]["text"])["ret"] == {"track": 1}
    r = mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "fl_call", "arguments": {"op": "bad"}}})
    assert r["result"]["isError"]
    assert mcp.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}})["error"]
    assert mcp.handle({"jsonrpc": "2.0", "id": 6, "method": "nope"})["error"]["code"] == -32601
