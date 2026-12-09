# The commander: one-click actions for FL

flbridge isn't only a bridge for programs: it ships a library of **actions**, small Python scripts that do
something musical in one go: a groove, a chord progression, a bassline that follows the kick, a melody,
an A/B mix comparison, a mono check, "explain my mix". Each one is:

- a **button** on the flbridge plugin's COMMANDS page, inside FL (the plugin on Master: click the tab),
- a line in **`flbridge palette`**, a searchable menu you can bind to a key,
- a command: **`flbridge run ID [option=value ...]`**,
- an MCP tool call for agents (`fl_actions`, `fl_run`).

Your own scripts become all four as soon as you save them.

```sh
flbridge actions                      # the library, by category
flbridge actions chords               # the ones about chords, with their options
flbridge run song-idea style=Lo-fi    # a beat, chords, a bass on the kick and a melody
flbridge run chord-progression prog="i VI III VII" key="F minor" rhythm=stabs
flbridge run undo-last-action         # takes back everything the last action changed
flbridge palette                      # pick one from a menu (fuzzel, walker, rofi, wofi, bemenu, dmenu)
flbridge actions --new "Night drive"  # a starter script in ~/.config/flbridge/actions/
```

## The library

| Category | What's in it |
|---|---|
| **Start** | Make me a beat (a random groove), Song idea (beat + chords + bass + melody), What's in my project?, Drum kit (FL's 808s for any missing drum), Undo last action |
| **Beats** | Grooves with their tempo and swing: house, boom bap, trap, drill, phonk, reggaeton, lo-fi, drum & bass, afrobeats, jersey club, rock. Mutate the groove (a moved kick, ghost snares, a hat roll), Add a fill, Phonk cowbell (the Memphis riff in the song's key), Fresh pattern |
| **Harmony** | Chord progression (famous ones by name or any roman numerals, voiced smoothly; hold, stabs or pulse), one-click progressions (royal road, sad trap, lo-fi, phonk, neo soul), Bassline (on the chords' roots, hitting with the kick), Arpeggio, Melody (a motif with answers, chord tones on the strong beats), Change key |
| **Sound** | Dice (a random preset for the selected channel), Next / Previous preset, Mutate the sound (nudges a few knobs), Save this sound, Add keys / a pad / a bass / an 808 / a lead / a pluck |
| **Mix** | Own mixer track for each channel, Color by role, Name mixer tracks, Save / Recall mix A and B, Mono check, Reset the mix, Reverb bus, Loudness check, Gain-stage the inserts |
| **Arrange** | Song map markers (pop, beat or EDM form), Loop the pattern on the playlist |
| **Live** | Play / stop, Tempo ±5, Half time, Double time, Drop (kick and bass out for a bar, back on the one), Mute the drums, Riser (a filter sweep timed to the tempo), Stop everything |
| **Learn** | Explain my mix (listens silently, says what stands out), What's this sound?, Scale and chords of the key, What can flbridge do? |
| **Yours** | Make your own action, and every action you write |

Actions share what they made in a small per-project memory: the groove (so Bassline hits with the kick and
Mutate knows what to vary), the key, and the chords (so Bassline, Arpeggio and Melody follow them). Running a
follow-up first does the missing step itself: Bassline on an empty project writes chords first.

Tags in the panel and the palette: **easy** (green) for a good first click, **makes sound** (orange) for the
ones that start playback, **restarts FL** (blue) for the ones that edit the project file.

## Undo

Every action is undoable as one step: `flbridge run` counts the changes it made (flbridge's undo marks), and
**Undo last action** undoes that many. If you changed things by hand since, those are undone too (it's FL's
own undo history), so use it right after.

## Writing your own

`flbridge actions --new "Night drive"` (or the **Make your own action** button) writes
`~/.config/flbridge/actions/night_drive.py`:

```python
from flbridge.commander import action


@action("Night drive", "Yours", "What it does, in one line")
def night_drive(fl, bars: int = 1):
    fl.say("hello from Night drive")
    fl.tempo = 128
    fl.grid("""
        kick  x---x---x---x---
        clap  ----x-------x---
        hat   --x---x---x---x-
    """, bars=bars)
```

Save it and it's a button (the daemon rewrites the catalog when your folder changes), a palette line and
`flbridge run night-drive bars=2`. Keyword arguments are the action's options, with their defaults; values
given as text (`bars=2` on the command line) are converted to the default's type. A file that fails to import
is skipped and named in `flbridge actions` and in the plugin's log line. `@action(..., level="beginner")` tags
it easy, `plays=True` makes sound, `restarts=True` restarts FL. Put it in another category by naming one.

A plain script works too: `flbridge run my_script.py` runs its `run(fl)` (or `main(fl)`).

### The `fl` object

`flbridge actions --api` prints it in full. The short version:

| | |
|---|---|
| Talking | `fl.say(text)` (the plugin's status line, the activity log, `run`'s output), `fl.notify(text, title)` (a desktop notification) |
| Transport | `fl.tempo` (get/set), `fl.playing`, `fl.play()`, `fl.stop()`, `fl.pattern` (get/set) |
| Channels | `fl.channels`, `fl.channel("Bass" or 3)`, `fl.selected`, `fl.drum("kick")` (found by name, else FL's factory sample added), `fl.add_channel(sample=, preset=, plugin=, name=)` |
| A channel | `.name .volume .pan .mute .solo .color .track` (get/set), `.steps = "x---x---"`, `.notes([...], unit="steps")`, `.preset("name")`, `.load("preset words")`, `.step_preset("next")`, `.param("Cutoff", "2 kHz")` |
| Mixer | `fl.mixer[3]`: `.volume .db .pan .mute .name .color .sep`, `.effect("Fruity Filter")`, `.add_effect(name)`, `.route(to, level)`, `.param(slot, name, value)`; `fl.mixer.master` |
| Drums | `fl.grid(text, swing=0..1, bars=N)`: one line per role (kick, snare, clap, hat, openhat, rim, cowbell, crash, perc, 808) or channel name; `x` hit, `X` accent, `o` ghost, `2`/`3`/`4` a roll, `-` rest |
| Music | `fl.note("C5")` (= 60), `fl.scale("A minor")`, `fl.chord("Am7")`, `fl.progression("ii7 V7 Imaj7", "C major")`, `fl.voice_lead(chords)` |
| Ears | `fl.listen(bars=8)`: plays silently, returns loudness, spectrum, per-insert levels, notes |
| Memory | `fl.recall(key)`, `fl.remember(key, value)`: kept per project, shared by actions |
| Anything else | `fl.call("op", **args)`: every flbridge op (`flbridge ops` lists them) |
| Randomness | `fl.rng` (seeded by a `seed=` option, if given) |

Raise `CommanderError("message")` (from `flbridge.commander`) to stop with a message for the person: it's
shown on the card, not as a traceback.

## How it runs

```
plugin COMMANDS page ──click──▶ commands.txt ─┐
flbridge palette ────────────▶ daemon socket ─┼─▶ daemon queue ─▶ python -m flbridge run ID ─▶ FL
flbridge run / MCP fl_run ────────────────────┘     (one at a time)       │
                         action_state.txt, activity.log ◀───────────────┘ (buttons light up, the log line)
```

The files live in FL's script folder (`.../Settings/Hardware/flbridge/`), beside activity.log:

- `actions.tsv`: the catalog the plugin draws (category, id, title, help, tags), written by the daemon at
  start and whenever an actions folder changes.
- `commands.txt`: the plugin's last clicks, `TOKEN SEQ ID` a line. The daemon runs each new SEQ once; clicks
  from before the daemon started are ignored.
- `action_state.txt`: `ID queued|running|ok|err text`, so a card shows it's running, done (with the time
  taken) or the error.

Each action runs in a fresh process, so an edited file needs no restart, and an action that hangs or crashes
doesn't take the daemon with it.

## Ideas for your own

- A **template ritual**: your usual channels, colors, routing and tempo, in one click.
- **Practice tools**: a click track at a tempo, a scale on the keys to play along with.
- **Your signature**: your favourite drum pattern with variations, your go-to chord voicings, your mixing
  starting point (the gain staging, the reverb bus, the master chain).
- **Live performance**: drops, risers, mutes and tempo moves timed to the beat, from the palette on a hotkey.
- **Teaching**: an action that explains what it does as it builds a beat step by step (`fl.say` each move).
