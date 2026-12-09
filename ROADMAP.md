# flbridge roadmap

Low-latency control of FL Studio (mixer, channels, plugins, tempo, notes) from agents, apps and controllers.
Linux/Wine first. Reuses ideas and MIT code from geezoria/FLStudioMCP and origami-research/fl-studio-agent.

```
agents (MCP) / apps / controllers ──▶ flbridge daemon (Linux, Unix socket, live state mirror)
        SysEx over ALSA MIDI ──▶ in-FL controller script   (mixer, routing, params, tempo, patterns)
        AF_UNIX via Wine     ──▶ native FL plugin (FL SDK) (notes, effect/instrument loading, render capture)
```

## Done (2026-12-06)
- Research: FL's Python API limits (sandboxed Python 3.12: no socket/threading/ctypes; OnIdle may never fire on
  FL 2026), native SDK host calls (`FHD_AddNotesToPR`, `FHD_LoadInChannel`), Wine MIDI and socket internals,
  existing FL MCP projects.
- Spike code: `flbridge hub` (owns ALSA ports `flbridge - to-fl` / `flbridge - from-fl`, Unix socket API, bench),
  SysEx codec with chunking (`src/flbridge/wire.py`), FL controller script (`fl/device/flbridge/`), a Python
  stand-in for FL, and Winelib test programs (`spike/`).
- Measured (details in [docs/spike.md](docs/spike.md)): SysEx through Wine 0.036 ms p50 (3 KB frame 0.29 ms),
  Winsock AF_UNIX from Wine to Linux 0.052 ms p50, zero losses. Wine adds nothing measurable.
- `fl` launcher ([fl-studio-linux](https://github.com/y-essine/fl-studio-linux)): one sandbox per prefix (`FL_PREFIX` runs beside the main FL),
  `FL_QUANTUM=0` leaves PipeWire alone. Prefix at: `~/.local/share/wineprefixes/fl-studio`,
  user data `~/Music/FL`.
- Spike with FL 26.1.7 (2026-12-07, [docs/spike.md](docs/spike.md#with-fl-2026-12-07-fl-studio-producer-edition-2617-build-5654-scripting-api-45)):
  round trip 0.41 ms p50 served from OnSysEx (direct), 0.49 ms via wake CC, ~50 ms via OnIdle (which does fire);
  OnSysEx/OnMidiMsg run on FL's MIDI thread and the API works there. The script's Python has socket/threading
  (no ctypes). Bursts over ~4-6 KB overflow ALSA's 200-cell input pools: big messages need flow control.
  Registry assignment works with `Type=-3`.
- Control plane (2026-12-07, [docs/control-plane.md](docs/control-plane.md)): `flbridge daemon` (live state mirror,
  change events, request queue with retries, reconnects when FL restarts), `flbridge install` (script + registry),
  37 ops (transport, tempo, mixer incl. routing/EQ, channels incl. steps, plugin params, patterns, batch), windowed
  SysEx with ACKs and resends (no failed requests under load; 300 KB messages tested with the stand-in).
  Ping 0.09 ms p50; 16 live tests against FL.
- **More ops + native plugin** (2026-12-07): playlist tracks, markers, selection; mixer slots (mix, enable),
  dB setter; plugin catalog. A no-CRT FL effect plugin (`plugin/`, built with clang-cl against Wine's headers)
  relays host calls the script can't make: piano-roll notes, generator loading, effects into mixer slots, audio
  clips. FL's limits found on the way are in docs/control-plane.md.

- **Plugin adapters** (2026-12-07, [docs/adapters.md](docs/adapters.md)): load any of a plugin's internal
  presets by writing its VST state. First: Roland Cloud JV-1080, all 640 patches (`flbridge jv1080 load 4
  "PR-D 005"`), checked equal to the plugin's own saves. Plain MIDI from the daemon to FL.

- **Channels and arrangement** (2026-12-07): `channels.add` (a channel with any plugin/preset, via a silent
  audio clip), `flbridge arrange place` (pattern clips on the playlist, by editing the saved project and
  restarting FL), an FL 26 project parser that round-trips all 177 projects on disk.

- **First tracks** (2026-12-07): a 90s news intro and a city pop instrumental, composed and mixed entirely
  by script (JV-1080 + sample-kit channels, per-insert EQ, buses, sends, velocities), with `arrange new` for
  fresh projects. Found on the way: note velocities were all 0 (SDK struct types), audio needs a Sampler.

- **Plugin window and ears** (2026-12-07): the plugin became a pass-through effect with a window in a
  hardware-instrument style (spectrum, meters, the ops as they run) and a recorder; `flbridge listen` plays
  the song with the Master fader down and reports loudness (LUFS), sections, spectrum, insert and reverb levels
  and the ring-out. The MIDI ports moved to `flbridge portd`, so the daemon restarts without restarting FL.

- **Third-party instruments** (2026-12-07): Dexed (1,056 DX7 voices) and Surge XT (3,008 patches) by name,
  through a VST3 state framing shared by both. A second city pop take with them, played rather than
  programmed: one shared swing, each part in its own pocket, a brass section of four "players", a singing
  lead with slurs, scoops and falls.

- **Expression** (2026-12-07, [docs/expression.md](docs/expression.md)): automation clips written into the
  project (any target FL can automate, by FL's own event ids; verified by reading the values back while
  playing), the saved score read back (song-time notes per channel), slide notes, and `flbridge express`:
  vibrato, scoops, falls, swells and phrase arcs from a line's notes, in five styles.

- **Everyday use** (2026-12-09): the `flbridge` template (FL's "Basic with limiter" + the plugin last on Master)
  as FL's default (`flbridge template --default`), `flbridge add-plugin` for older projects, the daemon as a
  systemd user service, undo/redo of flbridge's changes (FL's own history plus stored old values for what it
  doesn't record) and of project-file edits, a Claude Code skill (`skills/flbridge`).

- **Easier, wider** (2026-12-09): any plugin's own presets by name (`presets of|pick`), saving any plugin's
  sound as a preset (`presets save`: FL's, VST2, VST3, channels and mixer slots), `flbridge plugins` (what FL
  can load, what's installed but not scanned, what's Linux-only), `flbridge mcp` (an MCP server for any agent),
  `doctor`, `answer` and `confirm=` for FL's dialogs (any modal form), a status-bar feed, flbridge's errors
  as one line instead of tracebacks.

- **The commander** (2026-12-09, [docs/commander.md](docs/commander.md)): ~70 one-click actions in nine
  categories (grooves, progressions, bass from chords, melodies, sound dice, mix A/B, mono check, gain staging,
  drops and risers, explain my mix), as buttons on the plugin's new COMMANDS page, `flbridge palette`,
  `flbridge run` and MCP tools; one-step undo per action; user actions in ~/.config/flbridge/actions picked up
  on save; the daemon queues and runs them. Undo now covers mixer routing.

## Next
1. **MCP server**: done (`flbridge mcp`); next, resources (the live state as an MCP resource, change
   notifications from `watch`).
2. **Control plane, what's left**: port what's left of geezoria's catalogue; exercise the "unsafe"
   retry path; a way round the channel rack's group filter (UI navigation?).
3. **Plugin dev tools**: the headless test host is done (`flbridge plugin test`); next, live reload in FL (a
   fixed loader DLL that swaps the real one, LockMix around the swap).
4. **Native plugin, more**: record the master to a WAV (a render with no dialog); per-insert ears (a copy of
   the plugin on an insert); a 12-bit/low-rate "90s
   sampler" effect. Project file edits: time signature;
   porta notes and Mod X/Y targets (decoded, not yet used).
5. **More adapters**: the lab (`flbridge lab`), parameters by value and the preset library are done; next, the
   plugins you use most (Dexed and Surge XT are done: any DX7 voice, any Surge patch); a generic "capture this sound" (save, extract the state, store it under a name) for
   plugins without readable banks; expansion banks for the JV.
6. **Extras**: plugin profiles (named parameter maps), arrangement via FL's recording, a control app.
7. **Commander, more**: record a macro (the ops you run, saved as an action), actions with options in the
   panel (a key picker, a slider), a shared gallery of community actions, MIDI-controller pads mapped to
   actions.
