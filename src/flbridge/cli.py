"""flbridge: control FL Studio from Linux.

  flbridge daemon                    mirror FL's state, serve clients (start before FL; restarts freely: the MIDI
                                     ports live in 'flbridge portd', which it starts)
  flbridge install [--port N] [--force] [--service]
                                     copy the script into FL and assign it to the flbridge ports (FL closed);
                                     --service also writes a systemd user unit for the daemon
  flbridge update-script             copy the script files and the native plugin (build: plugin/build.sh);
                                     then `flbridge call reload` (ops) or restart FL (script, plugin)
  flbridge uninstall [--force]
  flbridge template [BASE] [--default]
                                     write the "flbridge" template (File > New from template): FL's template BASE
                                     (default "Minimal/Basic with limiter"; or a .flp) with the flbridge plugin on
                                     Master; --default (FL closed) makes it what FL starts with and File > New opens
  flbridge call OP [k=v ...]         run one op in FL, e.g. flbridge call mixer.set track=1 volume=0.7
                                     (values are JSON when they parse: 1, true, [1,0], "x")
  flbridge ops                       list FL ops with their help
  flbridge state [PATH]              the daemon's live mirror, e.g. flbridge state mixer.1
  flbridge watch                     print FL's changes as they happen
  flbridge eval 'PYTHON'             run Python in FL's controller interpreter (result = value of `_`)
  flbridge status                    daemon and FL connection
  flbridge answer [ok|cancel|N]      click a button of the dialog FL waits in (no button: show the dialog's buttons)
  flbridge doctor [--json]           check every piece (daemon, ports, script, registry, plugin, template, FL,
                                     the open project) and say how to fix what's wrong
  flbridge undo [N] | redo [N]       undo/redo the last N flbridge ops that changed the project, with FL's own
                                     undo (changes made in FL since are undone too); undo --list: the ops
  flbridge add-plugin [PROJECT.flp ...]
                                     add the flbridge plugin to Master's last slot (backups kept); no file: the
                                     open project (FL saves, restarts with it)
  flbridge add-plugin --check [DIR]  which projects in FL's Projects folder (or DIR) have the plugin (reads only)
  flbridge mcp                       an MCP server (stdio) for agents and apps: claude mcp add flbridge -- flbridge mcp
  flbridge bench [N] [SIZE]          round-trip benchmark (SIZE: echo payload bytes)

Arrangement (through the project file: FL saves, flbridge edits, FL restarts with it; a backup is kept):
  flbridge arrange new NAME [--discard]
                                     start project NAME (the flbridge template) and open it; the open project is
                                     saved first (--discard: an untitled one is dropped, not saved)
  flbridge arrange show              the pattern/audio clips on the playlist (as of the last save)
  flbridge arrange place PAT:TRACK:BAR[:BARS] ... [--replace]
                                     put pattern clips on the playlist, e.g. 1:1:1 2:2:5:4
                                     (FLBRIDGE_FL_START: the command that starts FL, default "fl")
  flbridge arrange undo              undo the last project-file edit (arrange, automate, express, slide,
                                     add-plugin): the open project's newest backup goes back; again = redo

Expression and automation (automation clips and note properties, through the project file like arrange):
  flbridge express CHANNEL [--style wind|voice|guitar|strings|synth] [--no-pitch] [--dynamics volume|ccN|
        param:NAME|none] [--depth CENTS] [--rate HZ] [--seed N] [--level DB]
                                     play the channel's line like a player: vibrato that blooms late and drifts,
                                     scoops, falls, note swells and phrase arcs, as automation clips
                                     "<channel> pitch" / "<channel> dynamics" over the whole song (rerun: replaced)
  flbridge automate target SPEC      what SPEC moves, by FL's name, and its value now. SPEC: CHANNEL:pitch|volume|
                                     pan|cutoff|resonance|ccN|param:NAME, mixer:TRACK:volume|pan|stereo,
                                     mixer:TRACK:SLOT:param:NAME, tempo, main volume
  flbridge automate show             the automation clips in the saved project (target, points)
  flbridge automate write FILE.json  clips [{name, target, points: [[beat, value 0..1], ...], items: [{track, bar}]}]
  flbridge automate remove NAME ...  delete clips (the last channels only)
  flbridge score CHANNEL             the channel's notes as the song plays them (from the saved project)
  flbridge slide CHANNEL PATTERN POS[,POS...] [--off]
                                     make the notes starting at these beats slide notes (FL glides into them)

Listening and plugin development:
  flbridge listen [--from BAR] [--bars N] [--tail S] [--sections N] [--json] [--again: the last take]
                                     play the song silently (Master fader down, restored after) and report
                                     loudness (LUFS), sections, spectrum, insert and reverb levels, and how
                                     the effects ring out for S seconds after the stop (default 3)
  flbridge plugin test [RATE SECONDS HZ DB]
                                     build the native plugin and run it in the headless test host (no FL):
                                     pass-through, meters, editor open/close, a capture in build/host/ui.png

Commander (actions: one-click scripts, in the flbridge plugin's command panel, the palette, MCP):
  flbridge actions [WORDS]           the action library by category (--json; --api: the scripting API)
  flbridge run ACTION|FILE.py [k=v]  run one (an id from the list, words from its title, or your own script)
  flbridge actions --new "TITLE"     a starter action in ~/.config/flbridge/actions/ (shows up under Yours)
  flbridge palette                   a searchable menu of every action (walker, fuzzel, rofi or wofi): bind it
                                     to a key in your desktop

Plugins:
  flbridge plugins [WORDS] [--instruments|--effects]
                                     the plugins FL can load (its plugin database: FL's own, VST, VST3, CLAP)
  flbridge plugins --missing         plugin files FL hasn't scanned, and Linux-only plugins it can't load

Sounds: parameters, presets, adapters (docs/adapters.md). TARGET: a channel ("9") or mixer track:slot ("15:0"):
  flbridge params TARGET [MATCH]     a plugin's parameters with their values as it shows them
  flbridge params set TARGET NAME VALUE [--raw]
                                     set by the value the plugin shows: "6 kHz", "-6 dB", "250ms", "3:1", 80,
                                     an option ("Original"); NAME: exact, unique part, index or glob ("TONE*
                                     CUTOFF*" sets all); --raw: VALUE is 0..1
  flbridge params options TARGET NAME   the texts a parameter steps through
  flbridge presets search WORDS [--plugin P] [--kind generators|effects|channel] [--all]
                                     FL's factory presets, yours and the adapters' (~7,600)
  flbridge presets load CHANNEL|new|TRACK:new WORDS [--plugin P]
                                     load the one preset WORDS means into a channel, a new channel, or a new
                                     effect slot on a mixer track
  flbridge presets of TARGET [WORDS] the plugin's own preset list (FL plugins: factory presets; VSTs: programs)
  flbridge presets pick TARGET NAME|#N  go to one of them (exact name, words in one name, or index)
  flbridge presets save TARGET NAME [--overwrite]
                                     save the sound of any plugin (FL's, VST2, VST3) on TARGET as your preset
                                     (FL's browser lists it; presets load finds it). FL saves the project first
  flbridge lab capture CHANNEL LABEL   keep a VST's state (saves the open project: use a scratch one)
  flbridge lab list [PLUGIN]         the captures
  flbridge lab diff A B              what changed: format, byte runs read as numbers, XML, records, params
  flbridge lab find TEXT PATH...     a sound's name in bank files (with record spacing)
  flbridge lab locate A B PATH...    where the changed bytes come from in bank files (the layout's offset)
  flbridge lab try TEMPLATE LAYOUT FILE:OFF CHANNEL
                                     load the sound at FILE:OFF on CHANNEL through a learned layout (a test)
  flbridge lab learn A=FILE:OFF B=FILE:OFF ... [--size N] [--out LAYOUT.json]
                                     per state key, the bank record offset and encoding giving its value in
                                     every pair (record states, like the JV's): the adapter's layout

  flbridge jv1080 patches [MATCH]    the JV-1080's patches, e.g. flbridge jv1080 patches piano
  flbridge jv1080 load CHANNEL|new PATCH  put the JV-1080 with PATCH ("PR-D 005", "PR-D:5" or a name) on
                                     CHANNEL, or on a new channel
  flbridge jv1080 template [--refresh]  the saved JV state used as the template (found in your FL files)
  flbridge dexed voices [MATCH]      Dexed's voices, from every cartridge (~1,000), e.g. flbridge dexed voices rhodes
  flbridge dexed load new VOICE      a new channel with Dexed playing VOICE ("DL RHODES4", "SynprezFM_08:1")
  flbridge surge patches [MATCH]     Surge XT's patches (~3,000), e.g. flbridge surge patches brass
  flbridge surge load CHANNEL|new PATCH  Surge XT with PATCH ("Vocal Lead", "Brass/OB-8 Jump") on a channel
                                     (VST3 adapters take their template from a state the plugin saved: add the
                                     plugin to a project and save it once)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import client


def _val(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _opt(rest: list[str], name: str, default=None):
    if name in rest:
        k = rest.index(name)
        if k + 1 < len(rest):
            v = rest[k + 1]
            del rest[k:k + 2]
            return v
        sys.exit(f"{name} needs a value")
    return default


def _expression_cmd(cmd: str, rest: list[str]) -> None:
    from . import arrange, automation, expression, score

    try:
        if cmd == "express":
            style = _opt(rest, "--style", "wind")
            dyn = _opt(rest, "--dynamics", "volume")
            depth, rate, seed = _opt(rest, "--depth"), _opt(rest, "--rate"), int(_opt(rest, "--seed", 1))
            level = float(_opt(rest, "--level", 0))
            pitch_on = "--no-pitch" not in rest
            rest = [a for a in rest if a != "--no-pitch"]
            if len(rest) != 1:
                sys.exit("usage: flbridge express CHANNEL [--style S] [--no-pitch] [--dynamics volume|ccN|"
                         "param:NAME|none] [--depth CENTS] [--rate HZ] [--seed N]")
            _print(expression.express(rest[0], style, pitch_on, None if dyn == "none" else dyn, seed,
                                      depth=float(depth) if depth else None, rate=float(rate) if rate else None,
                                      level=level))
        elif cmd == "automate":
            sub = rest[0] if rest else "show"
            if sub == "target" and len(rest) == 2:
                _print(automation.target(rest[1]))
            elif sub == "show":
                for c in automation.clips_in(arrange.project_path().read_bytes()):
                    pts = c["points"]
                    print(json.dumps({"name": c["name"], "channel": c["channel"], "rec": c["rec"],
                                      "target": automation._ev(f"mixer.getEventIDName({c['rec']})") if c["rec"]
                                      is not None else None, "points": len(pts),
                                      "beats": round(pts[-1][0], 3) if pts else 0}, ensure_ascii=False))
            elif sub == "write" and len(rest) == 2:
                _print(automation.write(json.loads(Path(rest[1]).read_text())))
            elif sub == "remove" and len(rest) > 1:
                _print(arrange.rewrite(lambda b: automation.remove(b, rest[1:]), "automation: clips removed"))
            else:
                sys.exit("usage: flbridge automate target SPEC | show | write FILE.json | remove NAME ...")
        elif cmd == "score" and len(rest) == 1:
            index = automation._channel_index(rest[0])
            for n in score.song_notes(arrange.project_path().read_bytes(), index):
                print(json.dumps({k: round(v, 4) if isinstance(v, float) else v for k, v in n.items()}))
        elif cmd == "slide" and len(rest) >= 3:
            on = "--off" not in rest
            rest = [a for a in rest if a != "--off"]
            index, pat = automation._channel_index(rest[0]), int(rest[1])
            beats = [float(x) for x in rest[2].split(",")]

            def change(b):
                q = score.ppq(b)
                ticks = [x * q for x in beats]  # the nearest note within a 32nd (notes are humanized)
                return score.edit(b, pat, index, lambda n: n.update(slide=on)
                                  if any(abs(n["pos"] - t) <= q / 8 for t in ticks) else None)

            _print(arrange.rewrite(change, f"slide: {len(beats)} notes"))
        else:
            sys.exit(__doc__)
    except (automation.AutomationError, arrange.ArrangeError) as e:
        sys.exit(f"{cmd}: {e}")


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "mcp":
            from .mcp import main as serve

            serve()
            return
        if cmd in ("daemon", "hub"):
            from .daemon import main as run

            run()
        elif cmd == "listen":
            from . import listen as ls

            def opt(name, default):
                return float(rest[rest.index(name) + 1]) if name in rest else default

            take = ls.last_take() if "--again" in rest else ls.record(start_bar=opt("--from", 1), bars=opt("--bars", None),
                                                                tail=opt("--tail", 3.0))
            a = ls.analyse(take, section_bars=int(opt("--sections", 4)))
            print(json.dumps(a, indent=1) if "--json" in rest else ls.report(a))
        elif cmd == "plugin" and rest[:1] == ["test"]:
            import subprocess
            from pathlib import Path

            root = Path(__file__).resolve().parents[2]
            for script in ("plugin/build.sh", "plugin/host/build.sh"):
                subprocess.run([str(root / script)], check=True, stdout=subprocess.DEVNULL)
            import os

            from .install import default_prefix, hardware_dir

            env = dict(os.environ, FBHOST_CATALOG=str(hardware_dir(default_prefix()) / "actions.tsv"))
            sys.exit(subprocess.run([str(root / "plugin/host/run.sh"), *rest[1:]], env=env).returncode)
        elif cmd == "portd":  # the port holder (the daemon starts it): see ports.py
            from .ports import serve

            serve()
        elif cmd == "template":
            from . import arrange

            args = [a for a in rest if not a.startswith("--")]
            try:
                _print(arrange.make_template(*args[:1]))
                if "--default" in rest:
                    _print(arrange.set_default_template())
            except arrange.ArrangeError as e:
                sys.exit(f"flbridge template: {e}")
        elif cmd in ("install", "uninstall", "update-script"):
            from . import install as inst

            force = "--force" in rest
            if cmd == "install":
                port = int(rest[rest.index("--port") + 1]) if "--port" in rest else None
                _print(inst.install(port=port, force=force))
                from . import arrange

                _print(arrange.make_template())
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
                elif sub == "new" and len(rest) in (2, 3) and rest[2:] in ([], ["--discard"]):
                    print(arrange.new_project(rest[1], discard=rest[2:] == ["--discard"]))
                elif sub == "place" and len(rest) > 1:
                    specs = [a for a in rest[1:] if not a.startswith("--")]
                    clips = []
                    for a in specs:
                        f = [int(x) for x in a.split(":")]
                        clips.append({"pattern": f[0], "track": f[1], "bar": f[2], **({"bars": f[3]} if len(f) > 3 else {})})
                    _print(arrange.place(clips, replace="--replace" in rest))
                elif sub == "undo":
                    _print(arrange.undo_file())
                else:
                    sys.exit("usage: flbridge arrange new NAME | show | place PAT:TRACK:BAR[:BARS] ... [--replace] | undo")
            except arrange.ArrangeError as e:
                sys.exit(f"arrange: {e}")
        elif cmd == "answer":
            res = client.request({"local": "answer", "button": rest[0] if rest else None}, timeout=60)
            _print(res)
            sys.exit(0 if res.get("ok") else 1)
        elif cmd == "doctor":
            from . import doctor

            if "--json" in rest:
                print(json.dumps([dict(zip(("status", "what", "fix"), c)) for c in doctor.checks()], indent=1))
            else:
                text, code = doctor.report()
                print(text)
                sys.exit(code)
        elif cmd in ("undo", "redo"):
            n = int(rest[0]) if rest and rest[0] != "--list" else 1
            res = client.call("undo.list") if "--list" in rest else client.call(cmd, n=n)
            _print(res)
            sys.exit(0 if res.get("ok") else 1)
        elif cmd == "add-plugin":
            from pathlib import Path

            from . import arrange

            try:
                if "--check" in rest:
                    dirs = [Path(a) for a in rest if a != "--check"]
                    _print(arrange.check_projects(dirs[0] if dirs else None))
                else:
                    _print(arrange.add_plugin([Path(a) for a in rest]))
            except arrange.ArrangeError as e:
                sys.exit(f"add-plugin: {e}")
        elif cmd in ("express", "automate", "score", "slide"):
            _expression_cmd(cmd, rest)
        elif cmd == "actions":
            from . import commander as cm

            if "--new" in rest:
                title = " ".join(a for a in rest if a != "--new") or "My action"
                print(cm.new_user_action(title))
            elif "--api" in rest:
                print(cm.__doc__.strip())
            elif "--tsv" in rest:
                print("\n".join(cm.catalog_lines()))
                for e in cm.errors():
                    print(f"skipped {e}", file=sys.stderr)
            else:
                words = [a.lower() for a in rest if not a.startswith("--")]
                acts = [a for a in cm.all_actions()
                        if all(w in f"{a.title} {a.id} {a.category} {a.help}".lower() for w in words)]
                if "--json" in rest:
                    _print([a.row() for a in acts])
                else:
                    cat = None
                    for a in acts:
                        if a.category != cat:
                            cat = a.category
                            print(f"\n{cat}")
                        tags = ("  [beginner]" if a.level == "beginner" else "") + ("  [restarts FL]" if a.restarts else "") \
                            + ("  [plays]" if a.plays else "")
                        opts = " ".join(f"{k}={v}" for k, v in a.params.items())
                        print(f"  {a.id:<30} {a.help}{tags}" + (f"\n  {'':<30} options: {opts}" if opts and words else ""))
                    print(f"\n({len(acts)} actions; flbridge run ID [option=value]; yours: {cm.USER_DIR})", file=sys.stderr)
                for e in cm.errors():
                    print(f"skipped {e}", file=sys.stderr)
        elif cmd == "run":
            from . import commander as cm

            if not rest:
                sys.exit("usage: flbridge run ACTION|FILE.py [option=value ...]")
            args = {k: _val(v) for k, v in (a.split("=", 1) for a in rest[1:] if "=" in a)}
            res = cm.run(rest[0], args, out=lambda s: print(f"  {s}", file=sys.stderr, flush=True))
            _print(res)
            sys.exit(0 if res["ok"] else 1)
        elif cmd == "palette":
            from . import palette

            palette.main(rest)
        elif cmd == "plugins":
            from . import plugins as pl

            if "--missing" in rest:
                got = pl.missing()
                if got["not_scanned"]:
                    print("In FL's prefix but not scanned (run `fl scan-plugins`):")
                    for p in got["not_scanned"]:
                        print(f"  {'/'.join(p['formats']):<14} {p['name']}" + (f" ({p['count']} plugins)" if p["count"] > 1 else ""))
                if got["linux_only"]:
                    print("Linux builds only (FL under Wine needs the Windows build, installed into its prefix):")
                    for p in got["linux_only"]:
                        print(f"  {'/'.join(p['formats']):<14} {p['name']}" + (f" ({p['count']} plugins)" if p["count"] > 1 else ""))
                if not any(got.values()):
                    print("FL knows every plugin installed here")
            else:
                kind = "generators" if "--instruments" in rest else "effects" if "--effects" in rest else None
                words = [a for a in rest if not a.startswith("--")]
                hits = [p for p in pl.catalog(kind=kind) if all(w.lower() in p["name"].lower() for w in words)]
                for p in hits:
                    print(f"{'instrument' if p['kind'] == 'generator' else 'effect':<10} {p['family']:<6} {p['name']}")
                print(f"({len(hits)})", file=sys.stderr)
        elif cmd == "params":
            from .adapters import params as pm

            raw = "--raw" in rest
            rest = [a for a in rest if a != "--raw"]
            if rest[:1] == ["set"] and len(rest) == 4:
                for r in pm.set_value(rest[1], rest[2], rest[3], raw=raw):
                    print(f"{r['param']:>5} {r['name']}: {r['text'].strip()}  ({r['value']:.4f})"
                          + (f"  [{r['note']}]" if r.get("note") else ""))
            elif rest[:1] == ["options"] and len(rest) == 3:
                prm = pm.find(rest[1], rest[2])
                if len(prm) != 1:
                    sys.exit("options: name one parameter")
                for o in pm.options(rest[1], prm[0]["param"]):
                    print(f"  {o['text']!r:<24} {o['from']:.3f}..{o['to']:.3f}")
            elif rest and rest[0] not in ("set", "options"):
                for r in pm.all_params(rest[0], match=rest[1] if len(rest) > 1 else ""):
                    print(f"{r['param']:>5} {r['name'][:40]:<40} {r['text'].strip()}")
            else:
                sys.exit(__doc__.strip())
        elif cmd == "presets":
            from . import presets as pr

            def opt(name):
                if name in rest:
                    i = rest.index(name)
                    v = rest[i + 1]
                    del rest[i:i + 2]
                    return v
                return None

            plugin, kind = opt("--plugin"), opt("--kind")
            show_all = "--all" in rest
            rest = [a for a in rest if a != "--all"]
            if rest[:1] == ["search"]:
                hits = pr.search(" ".join(rest[1:]), plugin, kind, limit=None if show_all else 40)
                for e in hits:
                    cat = f"{e['category']}/" if e["category"] else ""
                    print(f"{e['plugin'][:22]:<22} {cat}{e['name']}")
                print(f"({len(hits)}{'' if show_all or len(hits) < 40 else '+, --all for all'})", file=sys.stderr)
            elif rest[:1] == ["of"] and len(rest) >= 2:
                try:
                    got = pr.own(rest[1], " ".join(rest[2:]))
                except pr.PresetError as e:
                    sys.exit(f"presets of: {e}")
                for p in got["presets"]:
                    print(f"{'>' if p['name'] == got['current'] else ' '} #{p['index']:<4} {p['name']}")
                print(f"({got['plugin']}: {got['found']} of {got['total']}, now {got['current']!r})", file=sys.stderr)
            elif rest[:1] == ["pick"] and len(rest) >= 3:
                try:
                    _print(pr.go_to(rest[1], " ".join(rest[2:])))
                except pr.PresetError as e:
                    sys.exit(f"presets pick: {e}")
            elif rest[:1] == ["save"] and len(rest) >= 3:
                over = "--overwrite" in rest
                rest = [a for a in rest if a != "--overwrite"]
                try:
                    _print(pr.save(rest[1], " ".join(rest[2:]), overwrite=over))
                except pr.PresetError as e:
                    sys.exit(f"presets save: {e}")
            elif rest[:1] == ["load"] and len(rest) >= 3:
                e = pr.pick(" ".join(rest[2:]), plugin, kind)
                _print({"preset": f"{e['plugin']}: {e['category'] + '/' if e['category'] else ''}{e['name']}",
                        **pr.load(rest[1], e)})
            else:
                sys.exit(__doc__.strip())
        elif cmd == "lab":
            from .adapters import lab

            sub = rest[0] if rest else "list"
            if sub == "capture" and len(rest) == 3:
                _print(lab.capture(int(rest[1]), rest[2]))
            elif sub == "list":
                for c in lab.captures(rest[1] if len(rest) > 1 else None):
                    print(f"{c['plugin']}/{c['label']}  {c['size']} bytes  {c['format']}  {c['time']}")
            elif sub == "diff" and len(rest) == 3:
                _print(lab.diff(rest[1], rest[2]))
            elif sub == "find" and len(rest) >= 3:
                _print(lab.find_text(rest[1], rest[2:]))
            elif sub == "locate" and len(rest) >= 4:
                _print(lab.locate(rest[1], rest[2], rest[3:]))
            elif sub == "learn" and len(rest) >= 3:
                size = 32768
                if "--size" in rest:
                    i = rest.index("--size")
                    size = int(rest[i + 1])
                    del rest[i:i + 2]
                out = None
                if "--out" in rest:
                    i = rest.index("--out")
                    out = rest[i + 1]
                    del rest[i:i + 2]
                pairs = []
                for spec in rest[1:]:
                    ref, _, where = spec.partition("=")
                    path, _, off = where.rpartition(":")
                    pairs.append((ref, path, int(off)))
                learned = lab.learn(pairs, size)
                if out:
                    learned["saved"] = str(lab.save_layout(learned, out, size))
                _print(learned)
            elif sub == "try" and len(rest) == 5:
                bank, _, off = rest[3].rpartition(":")
                _print(lab.try_layout(rest[1], rest[2], bank, int(off), int(rest[4])))
            else:
                sys.exit(__doc__.strip())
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
        elif cmd in ("dexed", "surge"):
            from .adapters import dexed, surge, vst3

            mod = dexed if cmd == "dexed" else surge
            sub = rest[0] if rest else ("voices" if cmd == "dexed" else "patches")
            try:
                if sub in ("voices", "patches"):
                    for v in mod.voices(" ".join(rest[1:]) or None) if cmd == "dexed" else \
                            mod.patches(" ".join(rest[1:]) or None):
                        print(f"{v['cartridge']}:{v['program'] + 1}  {v['name']}" if cmd == "dexed"
                              else surge.describe(v))
                elif sub == "load" and len(rest) >= 3:
                    _print(mod.load(None if rest[1] == "new" else int(rest[1]), " ".join(rest[2:])))
                else:
                    sys.exit(f"usage: flbridge {cmd} {'voices' if cmd == 'dexed' else 'patches'} [MATCH] | "
                             f"load {'new' if cmd == 'dexed' else 'CHANNEL|new'} SOUND")
            except vst3.AdapterError as e:
                sys.exit(f"{cmd}: {e}")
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
    except Exception as e:  # noqa: BLE001 - flbridge's own errors are messages for people, not tracebacks
        if type(e).__name__.endswith("Error") and type(e).__module__.startswith("flbridge"):
            sys.exit(f"flbridge {cmd}: {e}")
        raise


if __name__ == "__main__":
    main()
