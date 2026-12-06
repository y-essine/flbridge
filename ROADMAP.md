# flbridge roadmap

Low-latency control of FL Studio (mixer, channels, plugins, tempo, notes) from Claude, apps and controllers.
Linux/Wine first. Reuses ideas and MIT code from geezoria/FLStudioMCP and origami-research/fl-studio-agent.

```
Claude (MCP) / apps / controllers ──▶ flbridge daemon (Linux, Unix socket, live state mirror)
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
- `fl` launcher (fl-studio-linux, uncommitted): one sandbox per prefix (`FL_PREFIX` runs beside the main FL),
  `FL_QUANTUM=0` leaves PipeWire alone. Trial prefix created: `~/.local/share/wineprefixes/fl-trial`,
  user data `~/Music/FL-trial`.

## Next
1. **Finish the spike with FL** (needs the 1.1 GB FL trial installer in `~/Downloads/fl-trial/`): install into
   the trial prefix, assign the script to the flbridge ports (registry `HKCU\Software\Image-Line\FL Studio 26\
   Devices\MIDI input|output`), then measure: which callbacks fire and on which thread, round trip in
   idle / wake / direct modes, largest SysEx frame FL accepts, `flbridge call probe`.
2. **Control plane**: daemon with a live state mirror and change events, request queue with retries for FL's
   "operation unsafe at current time", installer that writes the MIDI assignment; ops for transport, tempo,
   mixer (levels, EQ, routing, sends, slots), channels, plugin params, patterns (port geezoria's catalogue).
3. **MCP server**: thin client on the daemon; granular tools plus a "run Python against `fl`" tool.
4. **Native plugin** (FL SDK, user-supplied, never vendored; built with clang-cl + xwin): AF_UNIX link,
   notes into any pattern/channel, preset-based effect/instrument loading, render capture.
5. **Extras**: plugin profiles (named parameter maps, e.g. JV-1080), arrangement via FL's recording,
   a control app.
