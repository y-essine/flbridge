# Control plane (2026-12-07)

```
clients (CLI, MCP server, apps)
   │  JSON lines on $XDG_RUNTIME_DIR/flbridge/daemon.sock
   ▼
flbridge daemon ── live mirror of FL's state, request queue + retries, event fan-out
   │  SysEx over ALSA: "flbridge - to-fl" / "flbridge - from-fl" (windowed chunks + ACKs)
   ▼
FL controller script (Settings/Hardware/flbridge/): ops served from OnSysEx, changes pushed from OnIdle
   │  file request + a parameter change (only for what the scripting API can't do)
   ▼
flbridge native plugin (an effect in a mixer slot): FL host calls for notes, plugin loading, audio clips
```

## Use

```sh
flbridge daemon &               # before FL (Wine only sees ALSA ports that exist when FL opens MIDI)
flbridge install                # FL closed: copies the script, writes the MIDI assignment (Type=-3, port 1)
fl                              # start FL: the daemon connects within ~1 s and mirrors the project
flbridge ops                    # every op with its arguments
flbridge call mixer.set track=1 volume=0.7 mute=true
flbridge call batch ops='[{"op":"tempo.set","bpm":128},{"op":"transport.play"}]'
flbridge state mixer.1          # from the mirror: no round trip to FL
flbridge watch                  # changes as they happen (also those made in FL's own UI)
```

`flbridge install --service` also writes a systemd user unit so the daemon is up before FL. While FL runs,
`flbridge update-script` copies changed script files and `flbridge call reload` re-imports `flbridge_ops.py`
without restarting FL; a change to `device_flbridge.py` or `wire.py` needs FL restarted (the daemon keeps
running and reconnects by itself). The daemon itself must not restart while FL runs.

## Ops (FL 26.1.7, scripting API 45)

| Area | Ops |
|---|---|
| Transport | `transport.get`, `.play`, `.stop`, `.record on=`, `.loop mode=pattern\|song`, `.seek ms=\|seconds=\|bars=\|ticks=\|pos=`, `tempo.set bpm=` |
| Mixer | `mixer.list`, `mixer.get track=` (state, sends, EQ), `mixer.set track= volume= db= pan= sep= mute= solo= arm= enabled= name= color=`, `mixer.route track= to= on= level=`, `mixer.eq track= band= gain= freq= bw=`, `mixer.slots track=`, `mixer.slot track= slot= mix= enabled= color=` (or `all_enabled=`) |
| Channels | `channels.list`, `channels.get channel= steps=`, `channels.set channel= volume= pan= mute= solo= name= color= track=`, `channels.steps channel= steps=[..] start=`, `channels.select` |
| Plugins | `plugins.info`, `plugins.params offset= limit= match=`, `plugins.get param=`, `plugins.set param= value=`, `plugins.preset dir=`; target `channel=` or `track= slot=`; `param` is an index or a name. `plugins.catalog kind= match=` (FL's plugin database) |
| Playlist | `playlist.list start= count= used=`, `playlist.set track= name= color= mute= solo= selected=`, `playlist.selection start= end= (bars) \| clear=`, `markers.list`, `markers.add bar= name=`, `markers.jump` |
| Channels, arrangement | `channels.add name=\|path= name_as= track=` (a new channel with a plugin, a preset, or an audio file in a Sampler), `patterns.clear pattern=`, `project.path`; `flbridge arrange new NAME\|show\|place PAT:TRACK:BAR[:BARS] [--replace]` (a new project; pattern clips on the playlist; see below) |
| Native plugin | `notes.add channel= pattern= notes=[{key, pos, len, vel, pan, color, pitch}] unit=beats\|steps\|ticks replace=`, `plugins.load channel= name=\|path=` (generator, replaces the channel's), `plugins.add_effect track= name=` (next free slot), `playlist.clip path=` (audio clip), `bridge.ping` |
| Patterns, project | `patterns.list`, `patterns.select pattern=`, `patterns.set pattern= name= color= length=`, `project.get` |
| Adapters | `flbridge jv1080 patches\|load\|template` ([adapters.md](adapters.md)); `plugins.load path=` also takes a path relative to the script folder |
| Plumbing | `batch ops=[...]`, `snapshot`, `watch`, `hello`, `stats`, `ping`, `echo`, `eval src=`, `reload`, `ops` |

Indices: mixer tracks 0-based (0 = Master), mixer slots 0-based, channels by global rack index, patterns,
playlist tracks and bars 1-based. Values: faders 0..1 (mixer 0.8 = 0 dB; `db=` sets by dB from a measured table of
FL's fader law, state also has `db`), pan -1..1, colors `#RRGGBB`. Setters take explicit values and are
idempotent, so retrying is safe (not `markers.add`, `plugins.add_effect`, `playlist.clip`: they add).

## The native plugin (plugin/)

A controller script can't write notes or load plugins, but FL's plugin host interface can (`FHD_AddNotesToPR`,
`FHD_LoadInChannel`, `FHD_LoadAudioClip`). `plugin/flbridge_plugin.cpp` is a tiny effect (no audio, no window,
no C runtime) that only relays: the script writes `plugin_req.txt` in its folder, flips the plugin's one
parameter with `plugins.setParamValue`, FL calls the plugin's `ProcessParam` synchronously, the plugin makes the
host call and writes `plugin_res.txt` (both carry a request id). Ops that use it run on FL's main thread (OnIdle),
~7 ms for a ping, 25-50 ms for notes, 300-600 ms for a plugin load.

Build and install (the FL SDK headers are not in this repo: put `fp_def.h`, `fp_plugclass.h`, `fp_plugclass.cpp`
in `third_party/flsdk/`, e.g. from github.com/tonikasoft/fpsdk):

```sh
plugin/build.sh                 # clang-cl + lld-link against Wine's headers/import libs -> build/plugin/flbridge_x64.dll
flbridge update-script          # also copies it to Plugins/Fruity/Effects/flbridge/ (install does too)
```

Once, in FL: Options > Manage plugins > Find installed plugins, then put "flbridge" in any mixer slot (Master
is fine) and keep it in your template. A new build needs FL restarted.

What FL 26.1.7 does (checked by screenshot):
- Notes go to the *selected* channel whatever `ChanNum` says, so `notes.add` selects `channel=` first; it jumps to
  `pattern=`. `replace` (`NPF_EmptyFirst`) clears only that channel in that pattern. FL ignores an empty list,
  even with replace, so there is no "clear" op, and the piano roll can't be read back. FL reads the note buffer
  after the host call returns: the plugin keeps the last 16 buffers alive (freeing at once lost notes).
- A plugin-database `.fst` loads a generator into the selected channel (replacing it). An effect `.fst` sent the
  same way lands in the first free slot of the channel's mixer track: `plugins.add_effect` points a channel at
  `track=` for the moment and puts it back.
- FL won't select a channel the rack's group filter hides (FL switches the filter to "Audio clips" when clips are
  added) and no API changes the filter: ops that need a selection fail with a message saying to set it to All.
- `FHD_LoadAudioClip` makes an audio clip channel and places it at bar 1 of the first empty playlist track,
  whatever the selection or song position.
- Note velocity and pan: the SDK's `TNoteParams` declares `Pan` and `Vol` as `int`, but FL reads them as floats
  (Vol 0..1, default 100/128; Pan -1..1). Ints there stored every note at velocity 0 (seen in the saved .flp:
  event 224, 24 bytes a note, velocity at byte 21). The plugin writes floats; the request carries thousandths.
- An audio file loaded into a channel keeps the channel's kind: into a Sampler it's a sampled instrument, into
  the audio clip channel `channels.add` starts from it stays an audio clip. So audio goes into FL's
  `Plugin database/Generators/Sampler/Sampler.fst` first (`plugins.load` too).
- No API creates a channel, but the audio clip does: `channels.add` adds a 10 ms silent clip and loads the
  plugin over its channel; FL then drops the clip from the playlist.

## Arrangement through the project file (src/flbridge/arrange.py, flfile.py)

No API places pattern clips, so `flbridge arrange place` saves the project from FL (`FPT_Save`), adds playlist
items (event 233, 88 bytes each in FL 26) to the `.flp`, keeps a backup in `~/.cache/flbridge/backups/`, and
restarts FL with it (~17 s; the daemon stays up). `FLBRIDGE_FL_START` is the command that starts FL (default
`fl`). The project is found through the plugin (`FHD_GetProjDataPath`: FL 26 keeps each project in a folder).
- FL 26 writes event 172 with 3 bytes, not 4: with that, all 177 projects on disk parse to their exact end and
  re-encode byte for byte. Pre-26 projects (other item sizes) are refused.
- Handing a file to the running FL (a second `FL64.exe` in its sandbox) was unreliable: once it opened, once
  "error reading the FLP", once nothing. And `fl FILE` while FL runs focuses FL's window. Hence the restart.
- FL draws a pattern clip at the pattern's length, whatever length the item says.
- `flbridge arrange new NAME` writes FL's `Minimal/Empty` template to `Music/NAME/NAME.flp` with the flbridge
  plugin's mixer slot copied from the open project, and opens it. Such a project (not made by FL's Save as)
  reports FL's default data folder, so flbridge remembers the project it opened (`~/.cache/flbridge/last_project`).
- A mixer slot in the file is the plugin's events (201 name, 212, 155, 128, 41, 213 state) followed by `98 <slot>`;
  an empty slot is the `98` alone. `arrange.remove_plugin` drops a plugin's events (the API can't delete one).
- `FPT_Save` doesn't write a project with no changes, and a modal dialog stalls it: a trial plugin (Vintage
  Chorus in Producer Edition) makes FL warn "will be locked" on every save. Look for a `Warning` window.
- Menus opened by script (`FPT_ItemMenu`) are popup windows on the user's current workspace: not used.
- The script sandbox (an audit hook): `os.listdir`/`stat`/reading any file are allowed; `scandir`/`walk`, deleting
  and writing outside the script folder are not.
- Mixer slot `mix`/`enabled` reads lag like mute (~30 ms); `mixer.slot` returns the values set.
- FL calls the plugin only when its parameter changes, so the script reads the parameter and sets the other
  value (remembering the last one broke after `reload`); request ids start from the clock for the same reason.
- FL reuses a preset it already loaded from the same path: write different content to a different path.
- Plain MIDI from the daemon (`{"local": "midi", "msgs": [...]}`) reaches FL only because the script's
  `OnMidiMsg` leaves it unhandled; without that callback FL dropped it. Program change is dropped by FL anyway.
- FL reports the bridge plugin's parameter in its own units (0..65536) and a value read right after a set is
  the old one: the script remembers the value it set and reads only after `reload`.
- Testing: a screenshot of FL on a hidden workspace shows a stale frame (it doesn't repaint there); show the
  window (on the agent's own workspace) before `cc-win shot`.

## Measured (Ryzen 5 5500U, FL hidden, machine otherwise idle)

| | p50 | p99 |
|---|---|---|
| `ping` through daemon (500) | 0.088 ms | 0.27 ms |
| 20 KB echo (20 KB each way, 40) | 27 ms | |
| `batch` of 16 `mixer.set` | 36 ms total | |
| read from the mirror | ~2 ms (CLI process start excluded) | |

In FL: full snapshot 0.57 ms, one mixer track 0.013 ms, all 18 tracks 0.24 ms; 3 s of playback sent 2 events
(play, stop). Under heavy CPU load (another build at ~8 cores) pings rose to ~0.8 ms p50 / 5 ms p99 and FL
lost some incoming SysEx frames; resends covered every one (0 failed requests).

## What the live tests found (tests/test_live_fl.py, `FLBRIDGE_LIVE=1`)

- Transport state (`isPlaying`, `isRecording`, loop mode) changes ~5 ms after the command (one audio buffer):
  transport ops wait up to 100 ms for it, so they return the real state and back-to-back ops don't act on a
  stale one.
- Mixer mute/solo/arm/enable are applied by FL's main thread ~30 ms after the script returns (polling inside
  the op never sees them). They take explicit values (`muteTrack(i, 1)`); results show the values set, and
  the script rechecks touched tracks/channels for 4 idle ticks so the mirror catches up.
- Un-soloing restores every track's mute state and can undo a mute set just before it (1 in 10): `mixer.set`
  applies solo first and only un-solos a soloed track.
- `getRouteToLevel` raises for a send that is off.
- FL (or Wine) occasionally drops incoming SysEx frames, more under load; outgoing frames were never lost.
  Hence ACKs on every chunked message (including its last window), resends after 15 ms (daemon) / each OnIdle
  (script), a window of 4 frames toward FL and 8 from FL, and the sender's window carried in each chunk header.
- Every op added in the second round (playlist, markers, slots, dB, catalog, native plugin) has a live test;
  the ones that add things for good run only with `FLBRIDGE_LIVE_DESTRUCTIVE=1`. 10 runs in a row: 0 failures.
- "Operation unsafe at current time" never happened in these tests; the daemon's retry path for it (main
  thread first, then backoff to ~1 s) is untested against FL.

## Protocol (src/flbridge/wire.py, proto 2)

Frame `F0 7D 46 42 02 <type> <ASCII JSON> F7`; types REQ 1, RES 2, EVT 3, CHUNK 4, ACK 5. A message over 240
JSON chars goes as CHUNK frames `{"k","t","s","n","w"}\n<240 chars>`; the receiver ACKs `{"k","s"}` after each
window of `w` chunks and at the end (`s = n`); the sender resends an unacknowledged window, gives up after 20.
Keys carry a per-process tag. Requests carry `id`; `"main": true` makes the script serve one from OnIdle.
Events: `{"ev": "state", "d": {transport|project|patterns: {...}, mixer|channels: {index: {...}},
mixer_n|channels_n: count}}`, `hello`, `bye`, `project_load`.
