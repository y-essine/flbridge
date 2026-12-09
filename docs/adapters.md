# Plugin adapters (2026-12-07)

Many VSTs keep their presets inside themselves: no FL preset per sound, no parameter that picks one, and FL
eats MIDI program change before a plugin sees it (it uses them to select rack channels). An adapter gets round
that by writing the plugin's own state: FL saves each VST's state (its VST chunk) in projects and presets, and
`plugins.load path=` loads any `.fst` into a channel. So if a plugin's state can be built for a given sound,
flbridge can load that sound.

## JV-1080 (Roland Cloud)

```sh
flbridge jv1080 patches piano          # 640 patches in PR-A..PR-E, e.g. "PR-A 020  Nylon EPiano"
flbridge jv1080 load 4 "PR-D 005"      # channel 4 becomes a JV-1080 playing D-50 EP (also "PR-D:5", "D-50 EP")
flbridge jv1080 template               # where the template state came from
```

From Python: `from flbridge.adapters import jv1080; jv1080.load(4, "Nylon EPiano")`. The channel is named after
the patch ("PR-A 020 Nylon EPiano").

How it works (src/flbridge/adapters/jv1080.py):
- The state is a list of big-endian `u32 key, u32 value` records (131 KB, after a 5-byte head). Keys are
  `group << 16 | index`: `0fff:c010`/`c014` hold the selected bank (0 = PR-A) and patch (0-based); group `03e0`
  is the current patch's parameters (common, effects, 4 tones), `0400` more of them; `03e4` (14,102 keys) never
  changed between patches.
- Selecting alone changes only the label: the JV restores the patch parameters from the state. So the adapter
  copies them in from the bank file: `ProgramData/Roland Cloud/JV-1080/PR-X.bin` is a 25-byte header, then 128
  records of 23,255 bytes (name at 0, parameters from 84). `jv1080_layout.json` maps each of 2,101 state keys to
  a record offset and an encoding: a byte, 2 or 4 nibbles (`08 00 01 06` -> `0x8016`), or two 7-bit name
  characters.
- Groups `0404`/`0408` vary with the plugin's history, not with the patch (two different patches saved the same
  values), so they stay as the template has them.
- The template is a state the JV saved on this machine (found in your projects/presets, cached in
  `~/.cache/flbridge/jv1080/`); nothing of Roland's is in this repo. The preset is written next to the FL
  script under `presets/jv1080/<content hash>/`: FL reuses a preset it already loaded from the same path, so a
  different content needs a different path.
- Checked: built states for PR-C 017 and PR-E 100 equal the plugin's own saves on all 2,101 patch keys
  (PR-E 100 was not used for learning); the display shows the patch and its category.

## Before an adapter: parameters and presets

Many plugins need no adapter:
- **Parameters by displayed value** (`flbridge params`, src/flbridge/adapters/params.py): `flbridge params 2
  cutoff` lists, `flbridge params set 2 "TONE* TVF CUTOFF FREQ" 80` sets all four JV tones, `flbridge params set
  1:0 "High cut" "6 kHz"` a Reeverb 2 in mixer track 1 slot 0. Numbers with units (Hz/kHz, ms/s, dB, %, semitones,
  ratios "3:1"), options by text ("Original"). It sets and reads back: a 17-point look at the scale, then a
  bisection between the two points around the goal; words at an end ("Off") are off the scale. A VST's text
  follows a set ~45 ms later (FL's idle timer), native plugins' at once: the lag is measured per parameter. Some
  plugins stall FL for seconds at extreme values (Sytrus' Master pitch once did): the calls wait 10 s.
  The JV-1080 shows 377 named parameters (each tone's filter, envelopes, LFOs, sends): a loaded patch can be
  reshaped without touching its state.
- **Preset library** (`flbridge presets`, src/flbridge/presets.py): ~7,600 factory presets (Sytrus 984, Harmless,
  Harmor, Sakura, Kepler, the effects...) and channel presets, yours and the adapters', searched by words and
  loaded into a channel, a new channel or a new effect slot: `flbridge presets load new piano electric --plugin
  Sytrus`, `flbridge presets load 1:new large hall --plugin "Fruity Reeverb 2"`.

- **A plugin's own presets** (`flbridge presets of TARGET [WORDS]`, `flbridge presets pick TARGET NAME|#N`,
  ops `plugins.presets`/`plugins.preset`): the list FL shows in a plugin's preset menu, read with
  `plugins.getName(..., FPN_Preset, k)`; the current one is index -1. FL has no "go to preset k", only
  next/prev, and it applies a step after the call returns (the name reads stale until then; FLEX blocks FL
  while it loads its samples). So `pick` steps from the current preset the short way round, one step per
  request, waiting for the name to change. FL's synths list their factory banks (FLEX: its loaded pack, and
  your saved presets), VSTs their programs (Dexed: the cartridge's 32 voices); some VST3s list none (Surge XT
  lists one: use its adapter).
- **Saving any sound** (`flbridge presets save TARGET NAME`): FL's script API can't read a plugin's state, so
  FL saves the project (refused for a never-saved one: FL would ask where) and the state is read from the file:
  a channel's events start at `64 <global index>`, a mixer slot's end at `98 <slot>` after its insert's `236`;
  the state is event 213 (VSTs: the wrapper with its records). The preset is the plugin's database entry
  (`Presets/Plugin database/Installed/.../<plugin>.fst`: version, name, `212`) with that `213` appended,
  written to `Presets/Plugin presets/<Generators|Effects>/<plugin>/NAME.fst`, where FL's browser, the
  plugin's own preset list and `flbridge presets` find it. Checked on FLEX, Emphasizer (a mixer slot) and
  Dexed (VST3): loaded back, every parameter equal.

## Third-party plugins

FL runs under Wine, so it loads Windows builds only: a plugin installed for a Linux DAW (Bitwig's Dexed, Arch's
Surge XT) has to be installed again, Windows build, into FL's prefix. That's general FL-on-Linux work and lives
in [fl-studio-linux](https://github.com/y-essine/fl-studio-linux): `fl install SETUP.exe` for installers, copy
`.vst3` folders to `drive_c/Program Files/Common Files/VST3`, then `fl scan-plugins` registers them (FL's
Plugin Manager scan, clicked for you). After a scan, `plugins.catalog` lists them and `channels.add name=`
loads them.

Installed and scanned so far: Dexed (DX7), Surge XT and Surge XT Effects, Dragonfly Hall, Room, Plate and Early
Reflections. `flbridge plugins --missing` lists plugin files in the prefix FL hasn't scanned, and the plugins this
machine has only Linux builds of (for a Linux DAW: CLAP, VST3, VST in ~/.clap, /usr/lib/vst3...), grouped by
bundle (Airwindows' 534 are one line). `flbridge doctor` warns about unscanned ones.

VST3s are stored differently from VST2s, and the lab reads both:
- **Wrapper:** record 50 has class 8, and record 52 holds the VST3 class id, with no `1sdV` magic.
  `flfile.find_vst_states` now reads the wrapper events by name (record 54) instead of scanning for the magic.
- **State:** a ~100-byte header from FL, then the plugin's own data (for JUCE plugins, XML), then a few hundred
  bytes more. `lab diff` reports it as `xml at byte 100` and diffs the XML.

### VST3 adapters: Dexed and Surge XT (src/flbridge/adapters/vst3.py, dexed.py, surge.py)

An FL VST3 state is an 80-byte header, then blocks of `u32 type, u64 size, data`. Type 3 is the plugin's own
component state, and type 4 is a list of parameter ids with no values, so it never overrides the sound.
`vst3.py` swaps the component of a state the plugin saved on this machine (its template, cached in
`~/.cache/flbridge/vst3/`) and loads the result as a preset.

- **Dexed** (`flbridge dexed voices rhodes`, `flbridge dexed load new "DL RHODES4"`): its state is JUCE XML.
  The playing voice is held as ~180 `PARAM`s, next to `<cartridge program= voiceName= sysex=BASE64/>`, the
  whole 32-voice DX7 bank. A voice is loaded by writing its cartridge there and its parameters, unpacked from
  the DX7 packed format (VMEM), into the PARAMs. Values are the DX7's own except three: detune is raw − 7,
  algorithm raw + 1, transpose raw − 24 (checked against a state Dexed saved). It reads every `.syx` under
  `Documents/DigitalSuburban/Dexed/Cartridges` (33 cartridges, 1,056 voices; `FLBRIDGE_DEXED_CARTRIDGES` adds
  folders).
  **Only into a new channel.** Loading a state into a Dexed that is already running, or reopening its editor
  (`channels.showEditor`), leaves FL's main thread spinning inside `dexed.vst3` under Wine. It doesn't
  recover; FL has to be killed. A new channel loads in about 1 s. An open Dexed editor did it too when FL's
  window was moved to another workspace (it repaints and gets window events): close Dexed's editor, or use a
  sound that isn't Dexed (Surge's "Keys/DX EP" is an FM electric piano in the same style).
- **Surge XT** (`flbridge surge patches brass`, `flbridge surge load new "Vocal Lead"`): a `.fxp` patch is a
  60-byte VST2 program header around Surge's patch chunk (`sub3` + XML + wavetables), which is exactly
  Surge's VST3 component state. It reads the factory, third-party and user patches (3,008) and loads into a new
  or existing channel, in about 1.5 s. The patch XML is readable, so patches can be chosen by what's in them:
  mono or poly, portamento, LFO to pitch (vibrato) and its delay, velocity routings, envelope times (log2
  seconds).
- A VST3 load takes seconds, past the daemon's 2 s default: the adapters wait up to 30 s.

## Making an adapter for another plugin: the lab

`flbridge lab` (src/flbridge/adapters/lab.py) does the JV-1080 method with tools; work in a scratch project
(`flbridge arrange new adapter-lab`), since a capture saves the open project.
1. Load the plugin on a channel, pick a sound in its UI, `flbridge lab capture CH name1`; pick another sound,
   capture again (2 to 5 sounds, from different banks if it has them).
2. `flbridge lab diff name1 name2`: the state's format (FXP/FXB, JUCE XML, zlib, u32 key/value records or
   opaque), what changed (byte runs read as u32/float, XML attributes, record keys by group) and which of
   FL's parameters moved. The selection usually shows as one or two small values.
3. `flbridge lab find "Sound Name" BANK_FOLDER`: the bank file and offset of each sound's name, ASCII or UTF-16,
   with the spacing between hits (a fixed record size shows as the gap between consecutive sounds).
4. Record states: `flbridge lab learn name1=BANK:OFF name2=BANK:OFF ... --size RECORD --out layout.json`: for every
   key, the record offset and encoding (byte, 7-bit pair, nibbles, u16) that give its value in all pairs; then
   neighbours settle ambiguous keys and strided runs fill the keys between learned ones (checked against every
   capture, and skipped when two encodings fit). Other states: `flbridge lab locate name1 name2 BANKS...` looks
   for the changed bytes in bank files and reports the shift between state and file.
5. `flbridge lab try name1 layout.json BANK:OFF CH` builds a state with another sound's record written in and
   loads it: listen, capture it, and `lab diff` it against the plugin's own capture of that sound.

Checked on the JV-1080: from three captures (PR-A 020, PR-D 005, PR-C 017) `learn` finds 224 keys in 0.5 s, all
equal to the hand-made layout (none different); the selection keys are rightly not in the record. A layout grows
with captures: keys constant across the captured sounds can't be placed until a sound differs.

Other findings on the way:
- A plain MIDI message from the daemon (`{"local": "midi", "msgs": [[0x90, 60, 100]]}`) plays the selected
  channel, and a VST whose wrapper MIDI input port equals the flbridge device's port (1) gets it directly
  whatever is selected. Program change does neither: FL drops it.
- The wrapper's MIDI input port (wrapper record 1: input, output, pitch-bend range) is taken from a project,
  not from a preset; `channels.getChannelMidiInPort` doesn't report it for VSTs (-2).
- `MIDIOut` from the flbridge plugin (an effect in a mixer slot) didn't reach a VST listening on that port.
