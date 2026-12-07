"""flbridge: control FL Studio from Linux.

  flbridge daemon                    own the MIDI ports, mirror FL's state, serve clients (start before FL)
  flbridge install [--port N] [--force] [--service]
                                     copy the script into FL and assign it to the flbridge ports (FL closed);
                                     --service also writes a systemd user unit for the daemon
  flbridge update-script             copy the script files and the native plugin (build: plugin/build.sh);
                                     then `flbridge call reload` (ops) or restart FL (script, plugin)
  flbridge uninstall [--force]
  flbridge call OP [k=v ...]         run one op in FL, e.g. flbridge call mixer.set track=1 volume=0.7
                                     (values are JSON when they parse: 1, true, [1,0], "x")
  flbridge ops                       list FL ops with their help
  flbridge state [PATH]              the daemon's live mirror, e.g. flbridge state mixer.1
  flbridge watch                     print FL's changes as they happen
  flbridge eval 'PYTHON'             run Python in FL's controller interpreter (result = value of `_`)
  flbridge status                    daemon and FL connection
  flbridge bench [N] [SIZE]          round-trip benchmark (SIZE: echo payload bytes)

Arrangement (through the project file: FL saves, flbridge edits, FL restarts with it; a backup is kept):
  flbridge arrange new NAME          start project NAME (FL's empty template + the flbridge plugin) and open it
  flbridge arrange show              the pattern/audio clips on the playlist (as of the last save)
  flbridge arrange place PAT:TRACK:BAR[:BARS] ... [--replace]
                                     put pattern clips on the playlist, e.g. 1:1:1 2:2:5:4
                                     (FLBRIDGE_FL_START: the command that starts FL, default "fl")

Plugin adapters (presets a plugin keeps inside itself; docs/adapters.md):
  flbridge jv1080 patches [MATCH]    the JV-1080's patches, e.g. flbridge jv1080 patches piano
  flbridge jv1080 load CHANNEL|new PATCH  put the JV-1080 with PATCH ("PR-D 005", "PR-D:5" or a name) on
                                     CHANNEL, or on a new channel
  flbridge jv1080 template [--refresh]  the saved JV state used as the template (found in your FL files)
"""

from __future__ import annotations

import json
import sys

from . import client


def _val(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    cmd, rest = args[0], args[1:]
    try:
        if cmd in ("daemon", "hub"):
            from .daemon import main as run

            run()
        elif cmd in ("install", "uninstall", "update-script"):
            from . import install as inst

            force = "--force" in rest
            if cmd == "install":
                port = int(rest[rest.index("--port") + 1]) if "--port" in rest else None
                _print(inst.install(port=port, force=force))
                if "--service" in rest:
                    path = inst.write_service()
                    print(f"wrote {path}\nenable it with: systemctl --user enable --now flbridge")
            elif cmd == "update-script":
                _print(inst.update_script())
            else:
                _print(inst.uninstall(force=force))
        elif cmd == "call":
            if not rest:
                sys.exit("usage: flbridge call OP [k=v ...]")
            res = client.request({"op": rest[0], **{k: _val(v) for k, v in (a.split("=", 1) for a in rest[1:])}})
            _print(res)
            sys.exit(0 if res.get("ok") else 1)
        elif cmd == "ops":
            res = client.call("ops")
            if not res.get("ok"):
                _print(res)
                sys.exit(1)
            for name, doc in res["ret"].items():
                print(f"{name:18} {' '.join(doc.split())}")
        elif cmd == "eval":
            _print(client.call("eval", src=rest[0], timeout=5))
        elif cmd == "state":
            _print(client.request({"local": "state", "path": rest[0] if rest else None}))
        elif cmd == "watch":
            for ev in client.subscribe():
                if ev.get("ev") == "sync":
                    ev = {"ev": "sync", "mixer": len(ev["state"].get("mixer", [])),
                          "channels": len(ev["state"].get("channels", []))}
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        elif cmd == "arrange":
            from . import arrange

            sub = rest[0] if rest else "show"
            try:
                if sub == "show":
                    for c in arrange.clips():
                        print(json.dumps(c))
                elif sub == "new" and len(rest) == 2:
                    print(arrange.new_project(rest[1]))
                elif sub == "place" and len(rest) > 1:
                    specs = [a for a in rest[1:] if not a.startswith("--")]
                    clips = []
                    for a in specs:
                        f = [int(x) for x in a.split(":")]
                        clips.append({"pattern": f[0], "track": f[1], "bar": f[2], **({"bars": f[3]} if len(f) > 3 else {})})
                    _print(arrange.place(clips, replace="--replace" in rest))
                else:
                    sys.exit("usage: flbridge arrange new NAME | show | place PAT:TRACK:BAR[:BARS] ... [--replace]")
            except arrange.ArrangeError as e:
                sys.exit(f"arrange: {e}")
        elif cmd == "jv1080":
            from .adapters import jv1080

            sub = rest[0] if rest else "patches"
            try:
                if sub == "patches":
                    for p in jv1080.patches(match=" ".join(rest[1:]) or None):
                        print(f"{p['patch']}  {p['name']}")
                elif sub == "load" and len(rest) >= 3:
                    _print(jv1080.load(None if rest[1] == "new" else int(rest[1]), " ".join(rest[2:])))
                elif sub == "template":
                    st = jv1080.template(refresh="--refresh" in rest)
                    src = jv1080.CACHE / "template.source"
                    _print({"bytes": len(st), "from": src.read_text() if src.exists() else None})
                else:
                    sys.exit("usage: flbridge jv1080 patches [MATCH] | load CHANNEL PATCH | template [--refresh]")
            except jv1080.AdapterError as e:
                sys.exit(f"jv1080: {e}")
        elif cmd == "status":
            _print(client.request({"local": "status"}))
        elif cmd == "bench":
            _print(client.request({"local": "bench", "n": int(rest[0]) if rest else 200,
                                   "size": int(rest[1]) if len(rest) > 1 else 0}, timeout=600))
        else:
            sys.exit(f"unknown command {cmd!r}\n\n{__doc__.strip()}")
    except client.DaemonNotRunning as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        pass
