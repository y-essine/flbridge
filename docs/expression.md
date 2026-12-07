# Expression: automation clips, note properties, performance curves

Notes alone don't make a performance. Between two note-ons a sustained lead (sax, voice, synth lead, strings)
needs breath, swells, vibrato and the way the pitch moves into and out of notes; a player does that
continuously. FL's scripting API and plugin SDK only write notes, so flbridge writes the rest into the project
file, the way `arrange` does: FL saves, flbridge edits the .flp (a backup goes to `~/.cache/flbridge/backups`),
FL reopens it.

## Automation clips (`flbridge automate`, `flbridge.automation`)

Any parameter FL can automate, moved over time by an automation clip on the playlist:

```sh
flbridge automate target "Lead:pitch"          # -> {"rec": 917508, "name": "Lead - Channel pitch", "value": 0.5}
flbridge automate target "Lead Vibes:cc1"      # a VST's MIDI CC #1 (mod wheel); cc2 breath, cc11 expression...
flbridge automate target "Lead:param:A Filter 1 Cutoff"
flbridge automate target "mixer:10:volume"     # mixer track volume/pan/stereo
flbridge automate target "mixer:16:0:param:Input wet"   # an effect's parameter (track 16, slot 0)
flbridge automate write clips.json             # [{name, target, points: [[beat, value], ...], items: [{track, bar}]}]
flbridge automate show
flbridge automate remove NAME ...
```

Values are FL's 0..1 for the target. Channel pitch: 0.5 = no bend, 0 and 1 = minus and plus the channel's pitch
range (2 semitones by default; FL sends it to a VST as pitch bend). Points are joined by straight lines
(verified: a ramp read back during playback follows them).

Targets are FL's REC event ids, computed by FL itself (`channels.getRecEventId(ch) + midi.REC_Chan_Pitch`, a
plugin parameter `+ 0x8000 + index`, an effect parameter `midi.REC_Plug_First + mixer.getTrackPluginId(track,
slot) + 0x8000 + index`) and named back by FL (`mixer.getEventIDName`; effect parameters it can't name, so they
are named from the plugin). VSTs expose their MIDI CCs (4096 + n), aftertouch and more as parameters.

### In the file (FL 26)

- The clip is a channel of type 5 (event 21) with its points in event 234: a 21-byte head (point count at byte
  17), 24 bytes a point (f64 beats since the previous point, f64 value, f32 tension, u32 kind: 0 for the first
  point, 0x02000000 for a single curve), a 112-byte tail. 1079 of the 1081 clips in FL's demo projects have this
  layout. A new clip channel is a copy of one in FL's demo projects (cached in `~/.cache/flbridge`), renamed.
- Its target: event 227 (after the patterns, before the channels): u16 0, u16 the clip's channel, u32 0, u32
  the REC event id, u32 8, u32 469.
- On the playlist: an item whose index (u16 at 6) is the clip's channel instead of 0x5000 + pattern.
- The file header's channel count (u16 at 10) counts the clip.

A clip is found again by name, so writing it again replaces its points, target and playlist items. Removing
works for clips at the end of the channel list (where they are added): removing a channel before others would
renumber them, and notes point at channels by index.

## Note properties (`flbridge slide`, `flbridge.score`)

The plugin SDK writes a note's position, length, key, velocity, pan, color and fine pitch. The rest (slide,
release, Mod X/Y) is in the .flp: a pattern's notes follow its event 65 in event 224, 24 bytes a note (u32
position, u16 flags: 0x0008 slide, u16 channel, u32 length, u16 key, u16 group, u8 fine pitch, u8 ?, u8 release,
u8 color, u8 pan, u8 velocity 0..128, u8 Mod X, u8 Mod Y). `score.edit(flp, pattern, channel, change)` edits
them; `flbridge slide CHANNEL PATTERN BEATS` sets slide on the notes at those beats (FL glides into a slide
note). `flbridge score CHANNEL` prints a channel's notes as the song plays them: FL's API can't read the piano
roll, the saved file can.

## Performance curves (`flbridge express`, `flbridge.expression`)

```sh
flbridge express Lead --style voice                       # pitch + dynamics on the channel volume
flbridge express "Lead Jazz Gtr" --style guitar --dynamics none
flbridge express Strings --style strings --no-pitch       # swells only
flbridge express Lead --style voice --level -3            # the same, 3 dB down
flbridge express Lead --dynamics cc11                     # dynamics on the synth's expression CC instead
```

It reads the channel's notes from the saved song (every pattern clip), and writes two clips over the whole
song, "<channel> pitch" and "<channel> dynamics":

- **pitch**: vibrato that starts after a delay and blooms in, its rate drifting and its depth varying from note
  to note (deeper on a phrase's last note), only on notes long enough to carry it, fading out before the next
  note; scoops from below into leaps and phrase starts; falls off some phrase ends; a few cents of intonation
  per note.
- **dynamics**: each note's onset (a new breath dips, a slurred note barely) and swell, long notes swelling then
  tapering, the phrase arc, the last note dying away. On "volume" it moves the channel volume up to its level
  (the clip owns the knob from then on: use `--level DB` to change it); on a CC or parameter it's 0..1.

Styles: `wind` (sax, trumpet, flute), `voice`, `guitar` (finger vibrato, bends into notes, slide-offs),
`strings` (quick continuous vibrato, swells), `synth` (steadier, a mod-wheel vibrato). `--depth CENTS` and
`--rate HZ` override the vibrato; `--seed` gives another take. Struck and plucked sounds (piano, Rhodes, vibes,
mallets) carry their expression in the attack: velocity is the tool there, not these curves.

Pitch automation moves the whole channel: it suits a monophonic line. A chord pad with vibrato wobbles as one.
