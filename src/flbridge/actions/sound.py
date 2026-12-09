"""Sound: presets and happy accidents on the selected channel, new instruments."""

from __future__ import annotations

import time

from ..commander import CommanderError, action
from ._common import FL, INSTRUMENTS, eight_oh_eight, instrument


def _synth(fl: FL):
    ch = fl.selected
    if not ch.info.get("plugin"):
        raise CommanderError(f"{ch.info['name']} plays a sample, not a plugin: select a synth's channel first")
    return ch


@action("Dice: random preset", "Sound", "A random preset for the selected channel's plugin", level="beginner")
def dice(fl: FL):
    from .. import presets

    ch = _synth(fl)
    plugin = ch.info["plugin"]
    files = presets.search("", plugin=plugin, limit=None)  # FL's preset files: quick, even for Harmor's thousands
    if files:
        e = fl.rng.choice(files)
        ch.load(e)
        fl.say(f"{ch.info['name']}: {e['category']}/{e['name']}")
        return {"preset": e["name"]}
    own = fl.call("plugins.presets", channel=ch.index, limit=100000, timeout=30.0)
    names = [p["name"] for p in own["presets"] if p["name"] != own["current"]]
    if not names:
        raise CommanderError(f"{plugin} has no presets to roll")
    pick = fl.rng.choice(names)
    ch.preset(pick)
    fl.say(f"{ch.info['name']}: {pick}")
    return {"preset": pick}


@action("Next preset", "Sound", "The selected channel's plugin: its next preset")
def next_preset(fl: FL):
    ch = _synth(fl)
    fl.say(f"{ch.info['name']}: {ch.step_preset('next') or '(no name)'}")


@action("Previous preset", "Sound", "The selected channel's plugin: its previous preset")
def prev_preset(fl: FL):
    ch = _synth(fl)
    fl.say(f"{ch.info['name']}: {ch.step_preset('prev') or '(no name)'}")


SKIP = ("volume", "master", "output", "gain", "level", "tune", "pitch", "polyphony", "voices", "midi", "bypass")


@action("Mutate the sound", "Sound", "Nudge a few of the selected channel's knobs at random (undo if you hate it)",
        level="beginner")
def mutate_sound(fl: FL, knobs: int = 5, amount: float = 0.15):
    ch = _synth(fl)
    params = [p for p in fl.call("plugins.params", channel=ch.index, limit=1000)["params"]
              if not any(w in p["name"].lower() for w in SKIP)]
    if not params:
        raise CommanderError(f"{ch.info['name']} has no knobs to nudge")
    done = []
    for p in fl.rng.sample(params, min(knobs, len(params))):
        v = max(0.0, min(1.0, p["value"] + fl.rng.uniform(-amount, amount)))
        r = fl.call("plugins.set", channel=ch.index, param=p["param"], value=v)
        done.append(f"{p['name']} {r['text'].strip()}")
    fl.say("nudged " + ", ".join(done))
    return done


@action("Save this sound", "Sound", "The selected channel's sound as one of your presets (FL saves the project first)")
def save_sound(fl: FL, name: str | None = None):
    from .. import presets

    ch = _synth(fl)
    nm = name or f"{ch.info['name']} {time.strftime('%Y-%m-%d %H.%M')}"
    r = presets.save(str(ch.index), nm)
    fl.say(f"saved {r['plugin']}: {r['name']}")
    return r


def _adder(role: str, title: str, hlp: str):
    def run(fl: FL):
        default = INSTRUMENTS[role][0] if role != "808" else "808"
        names = {c.info["name"].lower() for c in fl.channels}
        n, name = 1, default
        while name.lower() in names:
            n += 1
            name = f"{default} {n}"
        ch = eight_oh_eight(fl) if role == "808" else instrument(fl, role, name)
        ch.select()
        return {"channel": ch.index, "name": ch.info["name"]}

    run.__name__ = "add_" + role
    action(title, "Sound", hlp, level="beginner", id="add-" + role)(run)


_adder("keys", "Add keys", "An electric piano channel")
_adder("pad", "Add a pad", "A warm pad channel")
_adder("bass", "Add a bass", "A sub bass channel")
_adder("808", "Add an 808", "A long 808 (FLEX) channel")
_adder("lead", "Add a lead", "A lead synth channel")
_adder("pluck", "Add a pluck", "A pluck channel, for arps")
