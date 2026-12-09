---
name: flbridge
description: Control FL Studio (running under Wine on Linux) through flbridge - mixer, channels, plugins and their parameters, presets, notes, patterns, playlist, tempo, automation, silent listening, undo. Use whenever the user asks to do anything in FL Studio, make or change a beat/track/mix in FL, load a sound or preset, write notes or drums, set levels/EQ/effects, check loudness, or undo something flbridge did.
---

# flbridge: driving FL Studio

flbridge = a daemon on Linux (systemd user service `flbridge`) + a controller script inside FL + a native
plugin ("flbridge") on FL's Master. Everything goes through the `flbridge` CLI. Repo and full docs:
~/Projects/flbridge (README.md, docs/control-plane.md, docs/adapters.md, docs/expression.md).

## Before anything

1. `flbridge doctor` checks every piece and prints the fix for what's wrong: run it first when something
   doesn't work. `flbridge status`: `"fl": {"connected": true}` means FL is up with the script. If the daemon isn't running:
   `systemctl --user start flbridge`. If FL isn't running, ask before starting it (it plays sound and takes the
   screen). It must start after the daemon. Start it with plain `fl` (the user's launcher, sandboxed): the
   fl-studio-linux's Hyprland rules open FL on its own workspace (`FL_STUDIO_WORKSPACE` in hyprland.lua)
   without switching the user's view. Don't launch it another way or move its windows. After any start or
   restart, check `hyprctl clients` that no `fl64.exe` window is on the user's active workspace.
2. `flbridge call bridge.ping` checks the native plugin. Notes, loading plugins and presets, `meters`, `listen`
   and `project.path` need it. New projects have it: the default template carries it. An old project doesn't:
   `flbridge add-plugin` (open project; FL saves and restarts) or `flbridge add-plugin FILE.flp` (closed files).
3. The user may be working in FL right now. Ask before anything that restarts FL, saves the project, or plays
   sound aloud. Reads, mixer and parameter changes, and notes are fine to do when asked.

## Conventions (get these right)

- Mixer tracks are 0-based (0 = Master). Effect slots are 0-9 (FL shows 1-10). Channels use the rack's global
  index (0-based). Patterns and playlist tracks are 1-based, like FL shows them.
- Mixer volume is FL's fader 0..1 and 0.8 = 0 dB; or pass `db=`. Pan is -1..1. Colors are "#RRGGBB".
- `TARGET` in `params`/`presets` is a channel (`"9"`) or `track:slot` (`"0:9"`).
- `flbridge call OP k=v ...` values are JSON when they parse: `notes='[{"key":"C5","pos":0,"len":1}]'`.
- `flbridge ops` lists every op with its arguments. Start there rather than guessing.

## What to reach for

| Want | Use |
|---|---|
| See the project | `flbridge state` (live mirror, instant), `flbridge state mixer.1`, `call mixer.list`, `call channels.list`, `call patterns.list` |
| Levels, pan, routing, EQ | `call mixer.set track= volume=/db= pan= mute= name=`, `call mixer.route track= to= level=`, `call mixer.eq` |
| A sound | `flbridge presets search WORDS`, then `flbridge presets load new WORDS`; `call channels.add name=PLUGIN`; adapters: `flbridge jv1080|dexed|surge load new NAME` |
| Effects | `call plugins.add_effect track= name=` (`call plugins.catalog kind=effects match=`) |
| A plugin's own presets | `flbridge presets of TARGET [WORDS]`, then `flbridge presets pick TARGET NAME` (any plugin that lists presets: FL's synths, VST programs) |
| Keep a sound | `flbridge presets save TARGET NAME`: any plugin's current sound as the user's preset (FL saves the project first: ask; refused for a never-saved project) |
| Which plugins | `flbridge plugins [WORDS]` (what FL can load), `--missing` (not scanned: `fl scan-plugins`; Linux-only builds FL can't load) |
| Plugin knobs | `flbridge params TARGET [MATCH]`, then `flbridge params set TARGET NAME "6 kHz"` (by the value it shows) |
| Notes | `call notes.add channel= pattern= notes=[...] replace=true` (beats by default; vel 0..1). The piano roll can't be read back: `flbridge score CHANNEL` reads the saved project |
| Drums on steps | `call channels.steps channel= steps=[1,0,0,0,...] pattern=` |
| Song structure | `flbridge arrange place PAT:TRACK:BAR[:BARS]` (edits the file, restarts FL ~17 s) |
| Feel / automation | `flbridge express CHANNEL --style voice`, `flbridge automate ...`, `flbridge slide ...` (file edits, restart FL) |
| Hear the mix | `flbridge listen --bars 8` plays silently (Master fader down, then restored) and reports LUFS, spectrum, per-insert levels and the reverb ring-out. Use it to judge a mix; don't play aloud |
| One-click musical moves | `flbridge actions [WORDS]` (the commander's library: grooves, progressions, bass from chords, melody, arps, mix A/B, mono check, explain my mix...), `flbridge run ID opt=value` (prints what it did; `undo_steps` = how many `flbridge undo` takes it back; `flbridge run undo-last-action` does that). Prefer an action when one fits the ask; flagged `plays` ones make sound and `restarts` ones restart FL: ask first. New ones: `flbridge actions --new "TITLE"` then edit ~/.config/flbridge/actions/*.py (docs/commander.md) |
| Tempo / transport | `call tempo.set bpm=`, `call transport.play|stop|seek bars=` (play is audible: ask) |

## Undo

- `flbridge undo [N]` / `flbridge redo [N]` step back and forth through flbridge's own changes. They use FL's
  undo history, plus old values flbridge kept for what FL doesn't record (mute, solo, names, colors, EQ,
  plugin parameters, steps, pattern and playlist-track settings). Changes the user made in FL after that op
  are undone too: say so if the user has been working. `flbridge undo --list` shows the steps. Opening a
  project clears them.
- File edits (arrange, automate, express, slide, add-plugin) are undone with `flbridge arrange undo`: it puts
  back the newest backup and restarts FL. Running it again redoes. Backups: ~/.cache/flbridge/backups/.
- Not undoable: `eval`, transport, and things `undo --list` doesn't show (channels.add, plugins.load,
  add_effect: remove those in FL or via undo in FL itself).

## Traps

- FL dialogs block FL. While one is open (a Confirm, a warning, an error, Save As), requests fail at once
  with "FL is waiting for an answer in its 'X' dialog (buttons) on workspace N". `flbridge status` shows it
  (`waiting`, `dialogs`), and the user gets a desktop notification when an flbridge request is stuck. Tell
  the user what it is and where. Don't retry in a loop, and don't answer it for them: they can click it in FL
  or on the notification. Only when they tell you to: `flbridge answer` (lists the buttons), then
  `flbridge answer ok|cancel` (`close` = Cancel for a form without buttons, like FL's "Save as"). Once it's answered, the
  bridge reconnects by itself, and the activity log says how the stuck op ended ("... finished after all").
- `patterns.clear` always opens such a dialog ("The selected pattern is about to be cleared"). It refuses
  without `confirm=ok` or `ask=true`. `confirm=ok` makes the daemon click Ok itself and the call returns once
  the pattern is cleared: use it only when the user asked to clear that pattern (it deletes every channel's
  notes and steps there; `flbridge undo` brings them back). `ask=true` leaves the click to the user. To empty
  one channel's notes, use `notes.add ... replace=true` with the new notes.
- Notes go to the selected channel. `notes.add` selects `channel=` itself. An empty notes list does nothing.
- Ops that restart FL (`arrange`, `automate write`, `express`, `slide`, `add-plugin` without a file) save the
  project first. An untitled project may open a Save As dialog instead: have the user save it once first.
- Mute/solo/enabled show up in FL ~30 ms after the op returns. The op's result already has the values set.
- `eval` runs Python inside FL's sandboxed interpreter (no file writes outside the script folder). It's for
  probing; prefer real ops.
- A screenshot of FL while its workspace isn't on screen can show a stale frame (FL doesn't repaint there).
  Prefer reading state through ops. If a picture is really needed, ask the user to look at FL's workspace.
- FL rewrites its settings when it exits. Registry edits (`flbridge install`, `template --default`) only work
  while FL is closed.
