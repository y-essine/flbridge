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

## Making an adapter for another plugin

1. Find where the plugin keeps its sounds (bank/preset files, an install folder) and whether they're readable.
2. Get its state: put it in a project, pick a sound, `transport.globalTransport(FPT_Save)` (the script can save
   the open project), and read the state with `flfile.find_vst_states(bytes, "<plugin name>")`.
3. Diff: pick another sound in the plugin's UI (one click by a person), save again, compare. What changes is the
   selection and the sound's data; look for the selection's numbers and the sound's name.
4. Match the changing values against the sound files (search for the name, then for the block offsets that
   reproduce the values in both saves) and write down the layout.
5. Check against a third sound saved by the plugin itself, ideally from another bank.

Other findings on the way:
- A plain MIDI message from the daemon (`{"local": "midi", "msgs": [[0x90, 60, 100]]}`) plays the selected
  channel, and a VST whose wrapper MIDI input port equals the flbridge device's port (1) gets it directly
  whatever is selected. Program change does neither: FL drops it.
- The wrapper's MIDI input port (wrapper record 1: input, output, pitch-bend range) is taken from a project,
  not from a preset; `channels.getChannelMidiInPort` doesn't report it for VSTs (-2).
- `MIDIOut` from the flbridge plugin (an effect in a mixer slot) didn't reach a VST listening on that port.
