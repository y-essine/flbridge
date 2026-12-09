"""`flbridge mcp`: an MCP server (stdio) over the daemon, for any agent or app that speaks MCP (Claude Code,
Claude Desktop, Cursor...): `claude mcp add flbridge -- flbridge mcp`.

No dependencies: JSON-RPC 2.0, one message per line. Granular tools for what agents do most (state, ops,
parameters by value, presets, the plugin's own presets, saving a sound, undo, dialogs, listening, doctor) and
`fl_cli` for every other flbridge command.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import traceback
from contextlib import redirect_stdout

from . import client

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = """flbridge controls FL Studio (under Wine on Linux): mixer, channels, plugins, presets, notes,
patterns, playlist, tempo, undo. Start with fl_status (fl.connected) and fl_ops (every op with its arguments).
Conventions: mixer tracks 0-based (0 = Master), effect slots 0-9, channels by the rack's 0-based index,
patterns and playlist tracks 1-based. Mixer volume 0..1 (0.8 = 0 dB) or db=. A TARGET is a channel ("4") or a
mixer track:slot ("0:9"). Every change can be undone with fl_undo. The user may be working in FL: ask before
anything that restarts FL, saves the project, plays sound aloud, or clears/deletes (patterns.clear confirm=ok
deletes notes). If FL waits in a dialog, calls fail fast saying so: tell the user; answer it with fl_answer only
when they say to."""


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


S, N, B, O = {"type": "string"}, {"type": "number"}, {"type": "boolean"}, {"type": "object"}
TARGET = {"type": "string", "description": 'a channel ("4") or a mixer track:slot ("0:9")'}

TOOLS = [
    ("fl_status", "The daemon and FL: connected, FL's version, a dialog FL waits in.", _schema({})),
    ("fl_ops", "Every op FL serves, with its arguments (the reference for fl_call).",
     _schema({"match": {**S, "description": "only ops whose name holds this"}})),
    ("fl_call", "Run one op in FL, e.g. op=mixer.set args={track: 1, db: -6}. See fl_ops.",
     _schema({"op": S, "args": {**O, "description": "the op's arguments"}}, ["op"])),
    ("fl_state", "The daemon's live mirror of the project (instant): mixer, channels, transport...",
     _schema({"path": {**S, "description": 'e.g. "mixer.1", "channels"; none: everything'}})),
    ("fl_plugins", "The plugins FL can load (FL's own, VST, VST3, CLAP); missing=true: installed but not scanned, "
     "and Linux-only plugins FL can't load.",
     _schema({"words": S, "kind": {"type": "string", "enum": ["generators", "effects"]}, "missing": B})),
    ("fl_params", "A plugin's parameters with the values it shows.", _schema({"target": TARGET, "match": S}, ["target"])),
    ("fl_param_set", 'Set a plugin parameter by the value it shows ("6 kHz", "-6 dB", "250ms", "3:1", an option '
     'like "Original"); name: exact, a unique part, an index or a glob ("TONE* CUTOFF*" sets all). raw: 0..1.',
     _schema({"target": TARGET, "name": S, "value": S, "raw": B}, ["target", "name", "value"])),
    ("fl_presets_search", "FL's preset files (factory, the user's, the adapters'), by words.",
     _schema({"words": S, "plugin": S, "kind": {"type": "string", "enum": ["generators", "effects", "channel"]},
              "limit": N}, ["words"])),
    ("fl_presets_load", 'Load the one preset file WORDS means into a channel ("4"), a new channel ("new") or a new '
     'effect slot on a mixer track ("3:new").',
     _schema({"where": S, "words": S, "plugin": S}, ["where", "words"])),
    ("fl_plugin_presets", "A loaded plugin's own preset list (FL plugins: factory presets; VSTs: programs).",
     _schema({"target": TARGET, "match": S}, ["target"])),
    ("fl_plugin_preset_pick", 'Go to one of the plugin\'s own presets: its name, words in one name, or "#N".',
     _schema({"target": TARGET, "preset": S}, ["target", "preset"])),
    ("fl_preset_save", "Save the sound of any plugin (FL's, VST2, VST3) as a preset of the user's, by name. FL saves "
     "the project first (ask the user).",
     _schema({"target": TARGET, "name": S, "overwrite": B}, ["target", "name"])),
    ("fl_actions", "The commander's action library (one-click musical scripts: grooves, chord progressions, "
     "bass from chords, melodies, mix snapshots, mono check, explain my mix...): id, category, title, help, "
     "options. match= filters by words.", _schema({"match": S})),
    ("fl_run", "Run one commander action by id (from fl_actions) with its options (args); its undo is one "
     "fl_undo n=<undo_steps>. Actions flagged plays make sound, restarts reopen FL: ask the user first.",
     _schema({"action": S, "args": {"type": "object"}}, ["action"])),
    ("fl_undo", "Undo flbridge's last N changes (redo=true: redo); list=true: the steps.",
     _schema({"n": N, "redo": B, "list": B})),
    ("fl_answer", "FL's open dialog: no button = its buttons; button = ok|cancel|close|N clicks it. Only when the "
     "user says so.", _schema({"button": S})),
    ("fl_listen", "Play the song silently (Master fader down, restored after) and report loudness, sections, "
     "spectrum, per-insert levels and the ring-out.",
     _schema({"from_bar": N, "bars": N, "tail": N})),
    ("fl_doctor", "Check every piece of flbridge and say how to fix what's wrong.", _schema({})),
    ("fl_cli", "Any other flbridge command (arrange, automate, express, slide, score, jv1080, dexed, surge, lab, "
     'template, add-plugin...), e.g. args=["arrange", "show"]. Commands that edit the project file restart FL: '
     "ask first.", _schema({"args": {"type": "array", "items": S}}, ["args"])),
]


def _need_ok(r: dict) -> dict:
    if not r.get("ok", True):
        raise RuntimeError(r.get("err") or json.dumps(r))
    return r


def run_tool(name: str, a: dict):
    if name == "fl_status":
        return client.request({"local": "status"})
    if name == "fl_ops":
        ops = _need_ok(client.call("ops"))["ret"]
        m = str(a.get("match", "")).lower()
        return {k: " ".join(v.split()) for k, v in ops.items() if m in k.lower()}
    if name == "fl_call":
        return client.request({"op": a["op"], **(a.get("args") or {})})
    if name == "fl_state":
        return client.request({"local": "state", "path": a.get("path")})
    if name == "fl_plugins":
        from . import plugins as pl

        if a.get("missing"):
            return pl.missing()
        words = str(a.get("words", "")).lower().split()
        return [p for p in pl.catalog(kind=a.get("kind")) if all(w in p["name"].lower() for w in words)]
    if name == "fl_params":
        from .adapters import params as pm

        return pm.all_params(a["target"], match=a.get("match", ""))
    if name == "fl_param_set":
        from .adapters import params as pm

        return pm.set_value(a["target"], a["name"], a["value"], raw=bool(a.get("raw")))
    if name == "fl_presets_search":
        from . import presets as pr

        return pr.search(a["words"], a.get("plugin"), a.get("kind"), limit=int(a.get("limit", 40)))
    if name == "fl_presets_load":
        from . import presets as pr

        e = pr.pick(a["words"], a.get("plugin"))
        return {"preset": f"{e['plugin']}: {e['name']}", **pr.load(a["where"], e)}
    if name == "fl_plugin_presets":
        from . import presets as pr

        return pr.own(a["target"], a.get("match", ""))
    if name == "fl_plugin_preset_pick":
        from . import presets as pr

        return pr.go_to(a["target"], a["preset"])
    if name == "fl_preset_save":
        from . import presets as pr

        return pr.save(a["target"], a["name"], overwrite=bool(a.get("overwrite")))
    if name == "fl_actions":
        from . import commander

        words = str(a.get("match", "")).lower().split()
        return [x.row() for x in commander.all_actions()
                if all(w in f"{x.title} {x.id} {x.category} {x.help}".lower() for w in words)]
    if name == "fl_run":
        from . import commander

        said: list[str] = []
        res = commander.run(str(a["action"]), dict(a.get("args") or {}), out=said.append)
        return dict(res, said=said)
    if name == "fl_undo":
        if a.get("list"):
            return client.call("undo.list")
        return client.call("redo" if a.get("redo") else "undo", n=int(a.get("n", 1)))
    if name == "fl_answer":
        return client.request({"local": "answer", "button": a.get("button")}, timeout=60)
    if name == "fl_listen":
        from . import listen as ls

        take = ls.record(start_bar=a.get("from_bar", 1), bars=a.get("bars"), tail=a.get("tail", 3.0))
        return ls.report(ls.analyse(take))
    if name == "fl_doctor":
        from . import doctor

        return doctor.report(color=False)[0]
    if name == "fl_cli":
        p = subprocess.run([sys.executable, "-c", "import sys; from flbridge.cli import main; main()",
                            *map(str, a["args"])], capture_output=True, text=True, timeout=900)
        out = (p.stdout + ("\n" + p.stderr if p.stderr.strip() else "")).strip()
        if p.returncode:
            raise RuntimeError(out or f"exit {p.returncode}")
        return out
    raise KeyError(name)


def handle(msg: dict) -> dict | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # a notification
        return None
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        return _result(mid, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": "flbridge", "version": "0.1"}, "instructions": INSTRUCTIONS})
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        return _result(mid, {"tools": [{"name": n, "description": d, "inputSchema": s} for n, d, s in TOOLS]})
    if method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name")
        if name not in {t[0] for t in TOOLS}:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {name!r}"}}
        try:
            with redirect_stdout(io.StringIO()):  # stdout is the protocol: nothing else may print there
                out = run_tool(name, p.get("arguments") or {})
            failed = isinstance(out, dict) and out.get("ok") is False
            text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1)
        except client.DaemonNotRunning as e:
            failed, text = True, f"{e} (systemctl --user start flbridge)"
        except Exception as e:  # noqa: BLE001 - a tool's failure is the agent's to read, not the server's
            failed = True
            text = str(e) if type(e).__module__.startswith("flbridge") or isinstance(e, (RuntimeError, KeyError)) \
                else "".join(traceback.format_exception_only(e)).strip()
        return _result(mid, {"content": [{"type": "text", "text": text}], "isError": failed})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method!r}"}}


def _result(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            out.flush()
            continue
        for m in msg if isinstance(msg, list) else [msg]:
            res = handle(m)
            if res is not None:
                out.write(json.dumps(res, ensure_ascii=False) + "\n")
                out.flush()
