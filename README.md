# flbridge

Control FL Studio from programs: agents, scripts, apps, controllers. Linux first (FL under Wine), with
sub-millisecond round trips.

```
clients (CLI, Python, agents) ──▶ flbridge daemon (Linux; Unix socket; live mirror of FL's state)
        SysEx over ALSA MIDI ──▶ controller script inside FL   (mixer, channels, plugins, tempo, patterns)
        native FL plugin     ──▶ what the script API can't do  (notes, loading instruments and effects, ears)
```

What it does today:
- **Control:** ~40 operations on FL's mixer (with routing and EQ), channels, steps, plugin parameters,
  patterns, the playlist, markers and transport. The daemon keeps a live mirror of FL's state and streams
  changes. A round trip takes 0.4 ms.
- **Build songs:** put notes in the piano roll, load any instrument or preset onto a channel, add effects to
  mixer slots, and place pattern clips on the playlist. Two complete tracks have been composed and mixed this
  way, entirely by script.
- **Expression** (`flbridge express`, `flbridge automate`): automation clips for any parameter FL can
  automate (pitch bend, a VST's MIDI CCs, plugin and mixer parameters), slide notes, and performance curves
  generated from a line's notes: vibrato that blooms late, scoops, falls, swells and phrase arcs.
- **Listen without making a sound** (`flbridge listen`): it plays the song with the master fader down and
  reports loudness (LUFS), loudness range, spectrum and per-insert levels. It also measures how long the
  reverbs ring out.
- **Sounds:**
  - **Parameters:** set any plugin parameter by the value it shows, e.g. `"6 kHz"`, `"-6 dB"` or `"Large Hall"`.
  - **Presets:** search FL's ~7,600 presets and load one by name.
  - **Any plugin's own presets** (`flbridge presets of|pick TARGET`): the list FL shows in a plugin's preset
    menu (FL's synths' banks, a VST's programs), and going to one by name.
  - **Save any sound** (`flbridge presets save TARGET NAME`): the sound of any plugin, FL's own, VST2 or VST3,
    on a channel or in a mixer slot, as a preset of yours that FL's browser and `presets load` find.
  - **Plugins** (`flbridge plugins [WORDS] [--missing]`): what FL can load, and what it can't yet (installed but
    not scanned; Linux-only builds).
  - **Adapters:** load a plugin's internal patches by writing its saved state: all 640 JV-1080 patches, 1,056
    Dexed (DX7) voices and 3,008 Surge XT patches, by name.
  - **The lab:** a toolkit for building new adapters.
- **Undo** (`flbridge undo`, `flbridge redo`): step back and forth through what flbridge changed, with FL's own
  undo history plus the old values of what FL doesn't record (mute, names, EQ, plugin parameters, steps...).
  `flbridge arrange undo` undoes project-file edits from their backups.
- **FL's dialogs:** when FL waits in a dialog (any modal form: a Confirm, Save as...), flbridge says so (status,
  a notification with the dialog's buttons, a status-bar file) instead of timing out; `flbridge answer
  ok|cancel|close` answers it. `confirm=ok` on a request answers the dialog that request opens.
- **The commander** (`flbridge actions`, `flbridge run`, `flbridge palette`): a library of ~70 one-click
  actions in nine categories: grooves for a dozen genres, famous chord progressions, a bassline that follows
  the kick, melodies, arpeggios, dice for presets, mix snapshots A/B, a mono check, gain staging, drops and
  risers, "explain my mix". They're buttons on the plugin's COMMANDS page inside FL, a searchable menu for a
  hotkey, commands, and MCP tools. Every action is undoable in one step, and your own scripts (`flbridge
  actions --new "My idea"`) become buttons as soon as you save them. See
  [docs/commander.md](https://github.com/y-essine/flbridge/blob/main/docs/commander.md).
- **`flbridge doctor`:** checks every piece and says how to fix what's wrong.
- **Agents:** `flbridge mcp` is an MCP server (stdio, no dependencies) for any agent or app: `claude mcp add
  flbridge -- flbridge mcp`, or in Claude Desktop's / Cursor's config `{"command": "flbridge", "args":
  ["mcp"]}`. 19 tools (state, ops, parameters by value, presets, saving sounds, the action library, undo,
  dialogs, listening, doctor, and any other command). `skills/flbridge/SKILL.md` is a Claude Code skill covering the commands,
  the conventions and the traps (link it into `~/.claude/skills/`).
- **Native plugin** (`plugin/`): a no-CRT FL effect built on Linux with clang-cl. It carries the host calls the
  scripting API lacks, a small hardware-style window with two pages (meters and the operations as they run;
  the command panel), and a headless test host that runs it without FL.

It's experimental and moves fast. [ROADMAP.md](https://github.com/y-essine/flbridge/blob/main/ROADMAP.md) has what's done and what's next.

## Requirements

- FL Studio 2025 or 2026 under Wine. [fl-studio-linux](https://github.com/y-essine/fl-studio-linux) sets that up
  (sandboxed prefix, low-latency audio, plugin installs). flbridge assumes its layout: prefix in
  `~/.local/share/wineprefixes/fl-studio`, FL's Documents in `~/Music/FL`.
- Python 3.12+ and [uv](https://docs.astral.sh/uv/), plus ALSA MIDI (python-rtmidi).
- For the native plugin: clang, lld and a Wine build's headers. You also need the FL Studio SDK files
  (`fp_plugclass.h`, `fp_plugclass.cpp`, `fp_def.h`, e.g. from
  [tonikasoft/fpsdk](https://github.com/tonikasoft/fpsdk)) in `third_party/flsdk`. They're Image-Line's and
  aren't in this repo.

## Quick start

```sh
uv tool install flbridge                  # or pipx install flbridge; carries the prebuilt native plugin
flbridge install --service                # with FL closed: the controller script, its MIDI ports, the native
                                          # plugin, a systemd user unit for the daemon, the flbridge template
flbridge template --default               # (FL closed) new projects start with the plugin on Master
fl                                        # start FL; then:
flbridge status
flbridge call mixer.set track=1 volume=0.7
flbridge params set 15:0 "Decay" "1.8 s"
flbridge presets pick 4 "BAS Dark SW"     # a plugin's own preset, by name
flbridge presets save 4 "my bass"         # that sound, now one of your presets
flbridge listen --bars 8
flbridge run song-idea                    # a beat, chords, a bass and a melody, in one go
flbridge palette                          # every action in a searchable menu: bind it to a key
```

From a clone (to hack on it): `git clone https://github.com/y-essine/flbridge && cd flbridge && uv sync`, then
`uv run flbridge ...`. `plugin/build.sh` builds the native plugin yourself, and `flbridge update-script` installs
it; `FLBRIDGE_PLUGIN_DLL` points it at any other build.

`flbridge --help` lists every command. From Python, `flbridge.client.call("mixer.set", track=1, volume=0.7)`
does the same over the daemon's socket.

## Docs

- [docs/commander.md](https://github.com/y-essine/flbridge/blob/main/docs/commander.md): the action library, the
  command panel, the palette, and writing your own actions
- [docs/control-plane.md](https://github.com/y-essine/flbridge/blob/main/docs/control-plane.md): the daemon, the script, the operations, the native plugin,
  listening, and FL's limits found on the way
- [docs/expression.md](https://github.com/y-essine/flbridge/blob/main/docs/expression.md): automation clips, note properties and performance curves, and
  their file formats
- [docs/adapters.md](https://github.com/y-essine/flbridge/blob/main/docs/adapters.md): parameters by value, presets, adapters, the lab, third-party plugins
- [docs/spike.md](https://github.com/y-essine/flbridge/blob/main/docs/spike.md): latency measurements (SysEx and sockets through Wine)
- `uv run pytest` runs the offline tests. `FLBRIDGE_LIVE=1` runs the ones against a running FL, and
  `FLBRIDGE_PLUGIN=1` the plugin's test host.

## Credits

Ideas and the shape of the operation catalogue come from
[geezoria/FLStudioMCP](https://github.com/geezoria/FLStudioMCP) and
[origami-research/fl-studio-agent](https://github.com/origami-research/fl-studio-agent) (both MIT).
FL Studio is a trademark of Image-Line; this project isn't affiliated with them. Plugin adapters ship
layouts learned from a plugin's own saves, never vendor data.

## License

MIT
