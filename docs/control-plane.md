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
running and reconnects by itself). The daemon can restart while FL runs: the MIDI ports FL is bound to live in a
small separate process, `flbridge portd` (src/flbridge/ports.py), which the daemon starts on demand and which
relays raw MIDI over `$XDG_RUNTIME_DIR/flbridge/ports.sock`. Only `portd` must not restart while FL runs (Wine
binds to an ALSA port's address once); it holds no state, so it never needs to.

## Ops (FL 26.1.7, scripting API 45)

| Area | Ops |
|---|---|
| Transport | `transport.get`, `.play`, `.stop`, `.record on=`, `.loop mode=pattern\|song`, `.seek ms=\|seconds=\|bars=\|ticks=\|pos=`, `tempo.set bpm=` |
| Mixer | `mixer.list`, `mixer.get track=` (state, sends, EQ), `mixer.set track= volume= db= pan= sep= mute= solo= arm= enabled= name= color=`, `mixer.route track= to= on= level=`, `mixer.eq track= band= gain= freq= bw=`, `mixer.slots track=`, `mixer.slot track= slot= mix= enabled= color=` (or `all_enabled=`) |
| Channels | `channels.list`, `channels.get channel= steps=`, `channels.set channel= volume= pan= mute= solo= name= color= track=`, `channels.steps channel= steps=[..] start=`, `channels.select` |
| Plugins | `plugins.info`, `plugins.params offset= limit= match=`, `plugins.get param=`, `plugins.set param= value=`, `plugins.preset dir=`; target `channel=` or `track= slot=`; `param` is an index or a name. `plugins.catalog kind= match=` (FL's plugin database) |
| Playlist | `playlist.list start= count= used=`, `playlist.set track= name= color= mute= solo= selected=`, `playlist.selection start= end= (bars) \| clear=`, `markers.list`, `markers.add bar= name=`, `markers.jump` |
| Channels, arrangement | `channels.add name=\|path= name_as= track=` (a new channel with a plugin, a preset, or an audio file in a Sampler), `patterns.clear pattern= confirm=ok|ask=true` (FL asks for a confirmation and blocks until it's answered: the daemon answers it, or the user does), `project.path`; `flbridge arrange new NAME\|show\|place PAT:TRACK:BAR[:BARS] [--replace]` (a new project; pattern clips on the playlist; see below) |
| Meters | `meters` (what the plugin hears on Master: RMS ~300 ms and peak per side, 20 bands 40 Hz..16 kHz, dB) |
| Native plugin | `notes.add channel= pattern= notes=[{key, pos, len, vel, pan, color, pitch}] unit=beats\|steps\|ticks replace=`, `plugins.load channel= name=\|path=` (generator, replaces the channel's), `plugins.add_effect track= name=` (next free slot), `playlist.clip path=` (audio clip), `bridge.ping` |
| Patterns, project | `patterns.list`, `patterns.select pattern=`, `patterns.set pattern= name= color= length=`, `project.get` |
| Adapters | `flbridge jv1080 patches\|load\|template` ([adapters.md](adapters.md)); `plugins.load path=` also takes a path relative to the script folder |
| Plumbing | `batch ops=[...]`, `snapshot`, `watch`, `hello`, `stats`, `ping`, `echo`, `eval src=`, `reload`, `ops` |

Indices: mixer tracks 0-based (0 = Master), mixer slots 0-based, channels by global rack index, patterns,
playlist tracks and bars 1-based. Values: faders 0..1 (mixer 0.8 = 0 dB; `db=` sets by dB from a measured table of
FL's fader law, state also has `db`), pan -1..1, colors `#RRGGBB`. Setters take explicit values and are
idempotent, so retrying is safe (not `markers.add`, `plugins.add_effect`, `playlist.clip`: they add).

## FL's dialogs (src/flbridge/dialogs.py)

A dialog FL opens and waits on (a "Confirm" before `patterns.clear`, a warning on save, an error) holds the
thread that opened it: the script call that opened it doesn't return, and every request after it times out.
The daemon watches Hyprland's event socket (`.socket2.sock`: windows opening, closing, retitled) for FL
windows (class `fl64.exe`). For a titled one that isn't FL's main window it runs `fl windows`
(fl-studio-linux: FL's Win32 windows from inside its sandbox). A Win32 class `TMsgForm` (FL's message boxes)
or `#32770` (standard dialogs) makes it a dialog, and its buttons are read left to right.
- FL draws the texts of its message boxes itself: the message (`TQuickMemo`) and the buttons
  (`TQuickFocusBtn`) answer neither GetWindowText nor WM_GETTEXT. So a dialog is reported by its title, the
  op that was running when it opened, and its buttons where known (`dialogs.KNOWN_BUTTONS`: "Confirm" is
  Ok / Cancel).
- When a request is stuck behind a dialog (it timed out while one was open, or the dialog opened while it
  ran), later requests are answered at once with `"waiting": true` and an error naming the dialog, its
  buttons and its workspace. `flbridge status` has `waiting` and `dialogs`; subscribers get
  `{"ev": "dialog", "opened"|"closed": ...}`; the activity log (the plugin's window) gets "FL waits: ...";
  `notify-send` says so on the desktop (`FLBRIDGE_NOTIFY=0`: no notification). A dialog the user opened
  themselves blocks nothing of flbridge's and is only listed.
- When it's answered: the daemon re-syncs, and the stuck op's own answer (which arrives late) is logged:
  "patterns.clear finished after all: ok".
- `flbridge answer` lists the open dialog's buttons; `flbridge answer ok|cancel|N` clicks one (by label, or
  1-based from the left), with fl-studio-linux's fbclick.exe: `fbclick TITLE --list` gives the buttons' places,
  a synchronous click at a button's center works on Image-Line's controls (standard buttons get posted
  messages). The notification has the same buttons (`notify-send --action`, it doesn't expire while FL waits);
  one clicked there is clicked in FL, and the notification is closed when the dialog is answered in FL.
- `confirm=BUTTON` on any request: the first dialog that request makes FL open is answered with that button
  by the daemon (no notification; the request's timeout becomes 20 s, so its answer arrives normally). A
  second dialog, or one the click fails on, is handled like any other.
- Without Hyprland or `fl` nothing is detected: requests time out as before. Checked on FL 26.1.7 with the
  pattern-clear Confirm (detection, both answers, a daemon restart while the dialog was open).

## Status bars and `flbridge doctor`

`$XDG_RUNTIME_DIR/flbridge/bar.json` (rewritten on each change and every 5 s): `connected`, `fl` (version),
`reason` (why not), `waiting` (the dialog message), `dialog` (title, buttons, workspace, address, op),
`recent` (the last 6 activity lines), `window` (FL's main window address, for a click that goes to FL). A
file older than ~15 s means the daemon is gone. An end-4 illogical-impulse (Quickshell) widget reading it: a
piano icon while FL is connected, the dialog's title in red while FL waits, a popup with the last ops.

`flbridge doctor` checks the daemon and its service, the MIDI ports, FL, the script (installed and current),
FL's MIDI settings for it, the native plugin, the default template, what dialog detection needs, and with FL
running: the connection, a dialog FL waits in, the plugin in the open project. Each problem comes with its
fix; exit code 1 if something blocks flbridge (`--json` for tools).

## Undo (`flbridge undo|redo [N]`, `undo --list`; ops `undo`, `redo`, `undo.list`, `undo.record`)

FL records most changes the scripting API makes in its own undo history, and `general.restoreUndoLevel(n)`
goes to n entries before the newest. So the script adds nothing to that history: before each request that may
change the project (not reads, transport, `eval`, or requests sent with `"undo": false`) it remembers where FL
is in it, and `undo` goes back there. What FL measured on 26.1.7:
- Recorded (one or more entries): mixer volume, pan, stereo separation, routing, slot mix/enabled; everything
  `channels.set` changes; tempo; markers; notes (`notes.add`, through the native plugin).
- Not recorded: mixer mute, solo, arm, enabled, name, color; `playlist.set`; `patterns.set`; `mixer.eq`;
  plugin parameters; steps. For these the script keeps the old values before the op and sets them back on undo
  (redo runs the request again). Fields FL records are left to FL: setting them would add an entry and drop
  FL's redo. `flbridge params set` searches by setting the parameter many times; its probes go with
  `"undo": false` and it records one step (`undo.record`) from the value before to the one set.
- `general.saveUndo(name, flags)` adds an entry, but with `UF_Plugin` or `UF_SS` it doesn't capture plugin
  parameters or steps: going back to it changes neither.
- The history is a ring (100 entries by default: `UndoCapacitySelect` in the registry): `getUndoHistoryPos()` is the
  newest entry's place in it (1..N, wrapping once full), `getUndoHistoryLast()` how far back FL is now.
  A change made after an undo drops the undone entries (count and pos go back, then on). A mark is a ring place
  plus the number of entries seen so far, so one older than the ring is refused rather than mistaken.
- Undo goes to the state before the op, so changes made in FL after it are undone too. Opening a project
  clears the marks. Not undone: ops FL doesn't record that have no stored old values (`channels.add`,
  `plugins.load`, `plugins.add_effect`, `playlist.clip`).
- tests/test_undo.py runs the marks against a model of that ring.

Project-file edits (arrange, automate, express, slide, `add-plugin` on the open project) restart FL, which
clears the marks. `flbridge arrange undo` puts the open project's newest backup (~/.cache/flbridge/backups)
back and reopens it; the file it replaces becomes the newest backup, so running it again redoes.
`flbridge add-plugin --check [DIR]` lists which projects (FL's Projects folder, or DIR) have the plugin, reading
only. `flbridge add-plugin FILE.flp ...` adds the plugin to closed projects in place (backups too); without a file
it does the open project through a restart.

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

Once, in FL: Options > Manage plugins > Find installed plugins. Then start projects from the `flbridge` template
(File > New from template), which `flbridge install` and `flbridge template` write: FL's "Basic with limiter"
with the plugin in Master's last slot, after the limiter (`flbridge template BASE` for another base).
`flbridge template --default`, with FL closed, makes it FL's default (registry `General\Template`), so every
new project has the plugin. Older projects: put "flbridge" in any Master slot by hand. A new build needs FL
restarted.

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

## The plugin's window and meters (plugin/ui.h, plugin/dsp.h)

The plugin is an effect: it passes Master's audio through untouched and measures it; its window (a light panel,
one black screen: spectrum, L/R meters, RMS readout, the last ops; dials for ops, rms, peak, link) is drawn in
software into a DIB (anti-aliased shapes from signed distances, text via GDI: Space Grotesk / JetBrains Mono if
installed). The daemon appends one line per op that changes something to `activity.log` in the script folder
(`{"local": "log", "text": ...}` adds one); the window shows the last three.
- To listen without sound, pull the Master fader down: the plugin sits before it.
- FL doesn't pass the script's `setParamValue` to an effect that processes audio (only to a NoProcess/visual
  plugin): requests are triggered by reading the parameter's text (`getParamValueString` -> `GetName`) instead,
  served once per id. The parameter flip stays as a fallback for older builds.
- `FHD_WantIdle` takes 2 for "always" (0 disables idle calls).
- FL destroys its plugin window on close, with ours inside: on hide the plugin takes its window out
  (`SetParent(hwnd, NULL)`) and never leaves `EditorHandle` pointing at a dead window, else FL shows "Invalid
  editor window handle" the next time.
- FL never sent `FPD_SetSampleRate` here: the plugin measures the rate from the samples arriving (it reads
  44.1 kHz: FL mixes at 44.1 and the output is resampled to 48).

## Testing the plugin without FL (plugin/host)

`flbridge plugin test [RATE SECONDS HZ DB]` builds the plugin and runs it in `fbhost.exe`, a headless stand-in
for FL (plugin/host/fbhost.cpp, built like the plugin; the SDK host class's methods are stubbed from the header at
build time). Under Wine, in its own prefix (`~/.cache/flbridge/test-prefix`), it feeds a sine in real time (the
meters run on the wall clock) and checks: FHD_WantIdle 2, bit-exact pass-through (also in place), the `meters`
request through the same files the script uses, five editor open/close cycles with the form destroyed each time
(FL's behaviour), and captures the editor (WM_PRINTCLIENT, no window shown) to `build/host/ui.png`. About 2.5 s
a run once the wineserver is up. `FLBRIDGE_PLUGIN=1 pytest tests/test_plugin_host.py` checks the meter values
(a -12 dBFS sine reads -15 dB RMS, the 1 kHz band) at 44.1 and 48 kHz.

## Listening without sound (`flbridge listen`, src/flbridge/listen.py)

`flbridge listen [--from BAR] [--bars N] [--tail S]` plays the song in song mode with the Master fader at 0 and
measures it, then puts back the fader, loop mode and song position (also after a crash: a note in
`~/.cache/flbridge/listen.restore` is applied by the next listen).
- The plugin records one frame per 100 ms (`listen.rec action=start|stop` -> `listen.bin`): BS.1770 K-weighted
  power, RMS and peak per side, 20 bands. From these: integrated loudness (gated), loudness range, momentary and
  short-term maxima, peak (sample peak, not true peak), crest, L/R balance, per-section loudness, spectrum.
- Meanwhile `mixer.peaks` reads FL's insert meters ~10 times a second: each insert's level while sounding, and
  against the mix's peaks over the same ~400 ms (FL's meters hold and lag, so a window, not the instant). Inserts
  with a reverb or delay are flagged as returns.
- After the stop it keeps recording `--tail` seconds (3 by default): the ring-out times to -20/-40/-60 dB show
  how long the reverbs are.
- Notes are rules of thumb ("peaks reach -0.6 dBFS", "Hall: 9 dB under the mix peaks, present"), for judgment.
- `--again` re-analyses the last take (`~/.cache/flbridge/last_listen.json`); `--json` for tools.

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
