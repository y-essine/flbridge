"""Mix: routing, snapshots to compare mixes, mono and loudness checks, a reverb bus, gain staging."""

from __future__ import annotations

from ..commander import CommanderError, action
from ._common import FL

ROLE_COLORS = [  # (words, color): the first match colors a channel and its insert
    (("kick", "808", "sub"), "#E8453C"), (("snare", "clap", "rim"), "#F08A24"),
    (("hat", "cymbal", "crash", "ride", "shaker", "perc", "cowbell", "conga", "tom"), "#F2C641"),
    (("bass",), "#9B59D0"), (("chord", "keys", "piano", "rhodes", "pad"), "#3C8DE8"),
    (("lead", "melody", "arp", "pluck", "synth"), "#2FB67C"), (("vox", "vocal", "voice"), "#E85A9B"),
    (("fx", "riser", "sweep", "noise"), "#8A8F98"),
]


def _role_color(name: str) -> str | None:
    n = name.lower()
    return next((c for words, c in ROLE_COLORS if any(w in n for w in words)), None)


@action("Own mixer track for each channel", "Mix",
        "Route every channel that goes straight to Master to a free insert, named and colored like it",
        level="beginner")
def own_tracks(fl: FL):
    mix = fl.call("mixer.list")
    taken = {c.info["track"] for c in fl.channels if c.info.get("track")}
    free = [i for i in range(1, len(mix)) if i not in taken and mix[i]["name"].lower().startswith("insert")
            and not mix[i].get("slots")]
    done = []
    for c in fl.channels:
        if c.info.get("track"):
            continue
        if not free:
            fl.say("no free inserts left")
            break
        t = free.pop(0)
        c.track = t
        color = _role_color(c.info["name"]) or c.info["color"]
        fl.call("mixer.set", track=t, name=c.info["name"], color=color)
        done.append(f"{c.info['name']} -> {t}")
    fl.say("routed " + (", ".join(done) if done else "nothing: every channel has its own track"))
    return done


@action("Color by role", "Mix", "Drums red/orange/yellow, bass purple, keys blue, leads green: channels and inserts",
        level="beginner")
def color_by_role(fl: FL):
    n = 0
    for c in fl.channels:
        col = _role_color(c.info["name"])
        if not col:
            continue
        c.color = col
        if c.info.get("track"):
            fl.call("mixer.set", track=c.info["track"], color=col)
        n += 1
    fl.say(f"colored {n} channels")
    return n


@action("Name mixer tracks", "Mix", "Each insert takes the name and color of the channel(s) that play into it")
def name_tracks(fl: FL):
    by_track: dict[int, list] = {}
    for c in fl.channels:
        if c.info.get("track"):
            by_track.setdefault(c.info["track"], []).append(c.info)
    for t, cs in by_track.items():
        name = cs[0]["name"] if len(cs) == 1 else f"{cs[0]['name']} +{len(cs) - 1}"
        fl.call("mixer.set", track=t, name=name, color=_role_color(cs[0]["name"]) or cs[0]["color"])
    fl.say(f"named {len(by_track)} tracks")
    return len(by_track)


def _snapshot(fl: FL) -> dict:
    return {"channels": [{k: c[k] for k in ("name", "volume", "pan", "mute")} for c in fl.call("channels.list")],
            "mixer": [{k: m[k] for k in ("name", "volume", "pan", "mute", "sep")} for m in fl.call("mixer.list")]}


def _restore(fl: FL, snap: dict):
    chs, mix = fl.call("channels.list"), fl.call("mixer.list")
    for i, s in enumerate(snap["channels"][:len(chs)]):
        if any(chs[i][k] != s[k] for k in ("volume", "pan", "mute")):
            fl.call("channels.set", channel=i, volume=s["volume"], pan=s["pan"], mute=s["mute"])
    for i, s in enumerate(snap["mixer"][:len(mix)]):
        if any(mix[i][k] != s[k] for k in ("volume", "pan", "mute", "sep")):
            fl.call("mixer.set", track=i, volume=s["volume"], pan=s["pan"], mute=s["mute"], sep=s["sep"])


def _snap_actions(slot: str):
    def save(fl: FL):
        fl.remember(f"mix_{slot}", _snapshot(fl))
        fl.say(f"mix {slot} saved: levels, pans, mutes")

    def recall(fl: FL):
        snap = fl.recall(f"mix_{slot}")
        if not snap:
            raise CommanderError(f"no mix {slot} saved yet")
        _restore(fl, snap)
        fl.say(f"mix {slot} back")

    save.__name__, recall.__name__ = f"save_mix_{slot.lower()}", f"recall_mix_{slot.lower()}"
    action(f"Save mix {slot}", "Mix", f"Remember every fader, pan and mute as mix {slot}", id=f"save-mix-{slot.lower()}")(save)
    action(f"Recall mix {slot}", "Mix", f"Put mix {slot} back, to compare it with the other",
           id=f"recall-mix-{slot.lower()}")(recall)


_snap_actions("A")
_snap_actions("B")


@action("Mono check", "Mix", "Fold Master to mono and back (press again): what disappears is phasey or too wide")
def mono_check(fl: FL):
    sep = fl.call("mixer.get", track=0).get("sep", 0.0)
    mono = sep < 0.99  # FL's stereo separation: +1 merges L and R (mono), 0 leaves it, -1 widens (measured)
    fl.call("mixer.set", track=0, sep=1.0 if mono else fl.recall("master_sep", 0.0))
    if mono:
        fl.remember("master_sep", sep)
    fl.say("Master in MONO (press again for stereo)" if mono else "Master back in stereo")
    return {"mono": mono}


@action("Reset the mix", "Mix", "Channels at default volume and centered, inserts at 0 dB, nothing muted",
        level="beginner")
def reset_mix(fl: FL):
    for i, c in enumerate(fl.call("channels.list")):
        fl.call("channels.set", channel=i, volume=0.78, pan=0.0, mute=False, solo=False)
    for i, m in enumerate(fl.call("mixer.list")):
        if m["volume"] != 0.8 or m["pan"] or m["mute"] or m.get("solo"):
            fl.call("mixer.set", track=i, volume=0.8, pan=0.0, mute=False, solo=False)
    fl.say("mix reset")


@action("Reverb bus", "Mix", "A reverb on its own insert, with every used track sending a little to it")
def reverb_bus(fl: FL, send: float = 0.25, plugin: str = "Fruity Reeverb 2"):
    mix = fl.call("mixer.list")
    bus = next((i for i, m in enumerate(mix) if m["name"].lower() == "reverb"), None)
    used = sorted({c.info["track"] for c in fl.channels if c.info.get("track")})
    if bus is None:
        free = [i for i in range(len(mix) - 1, 0, -1) if i not in used and mix[i]["name"].lower().startswith("insert")
                and not mix[i].get("slots")]
        if not free:
            raise CommanderError("every mixer insert is in use: free one (or add one in FL's mixer) for the reverb")
        bus = free[0]
        fl.call("mixer.set", track=bus, name="Reverb", color="#5B6CD8")
        fl.mixer[bus].add_effect(plugin)
        try:
            fl.mixer[bus].param(fl.mixer[bus].effect(plugin.split()[-1]) or 0, "Wet", "100%")
        except Exception:  # noqa: BLE001 - not every reverb calls it Wet
            pass
    for t in used:
        if t != bus:
            fl.call("mixer.route", track=t, to=bus, on=True, level=send)
    fl.say(f"reverb bus on insert {bus}, {len(used)} tracks sending {int(send * 100)}%")
    return {"bus": bus, "sends": len(used)}


@action("Loudness check", "Mix", "Plays 8 bars silently (Master down) and tells you the loudness and the peaks")
def loudness(fl: FL, bars: float = 8):
    a = fl.listen(bars)
    l = a["loudness"]
    verdict = ("very quiet" if l["integrated"] < -20 else "quiet, room to grow" if l["integrated"] < -14 else
               "streaming level" if l["integrated"] < -10 else "loud" if l["integrated"] < -7 else "very loud")
    fl.notify(f"{l['integrated']} LUFS ({verdict}), peak {l['peak']} dBFS, range {l['range']} LU", "Loudness")
    return l


@action("Gain-stage the inserts", "Mix", "Listen, then set each insert's fader so its peaks sit near -10 dBFS",
        level="advanced")
def gain_stage(fl: FL, target: float = -10.0, bars: float = 8):
    a = fl.listen(bars)
    done = []
    for ins in a["inserts"]:
        t, pk = ins["track"], ins["peak"]
        if not t or pk is None or pk < -60:
            continue
        cur = fl.call("mixer.get", track=t)["db"]
        new = max(-30.0, min(5.0, cur + (target - pk)))
        if abs(new - cur) >= 0.5:
            fl.call("mixer.set", track=t, db=round(new, 1))
            done.append(f"{ins['name']} {cur:+.1f} -> {new:+.1f} dB")
    fl.say("; ".join(done) or "already there")
    return done
