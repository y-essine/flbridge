"""flbridge operations: what the daemon can ask FL to do. Runs inside FL's controller-script interpreter.

Conventions:
- Mixer tracks are 0-based (0 = Master); channels use the rack's global index (0-based); patterns are 1-based
  like FL's own numbering; mixer effect slots 0-9.
- Setters take explicit values and are idempotent (toggles are only called when the state differs), so the
  daemon may retry them.
- Volumes are FL's 0..1 fader values (mixer 0.8 = 0 dB); state also carries the dB value FL reports.
- Colors are "#RRGGBB".
Signatures were checked against FL 26.1.7 (API 45), see docs/fl-api-26.1.7.json.
"""

try:
    import channels, general, midi, mixer, patterns, plugins, transport, ui  # noqa: E401
except ImportError:  # outside FL (fake_fl, tests)
    channels = general = midi = mixer = patterns = plugins = transport = ui = None
try:
    import arrangement, playlist  # noqa: E401
except ImportError:
    arrangement = playlist = None

import os
import time

try:
    from time import perf_counter as _clock, sleep as _sleep
except ImportError:  # pragma: no cover
    _clock = _sleep = None

OPS = {}
SLOTS = 10
CHANNEL_TYPES = {0: "sampler", 1: "hybrid", 2: "plugin", 3: "layer", 4: "audio_clip", 5: "automation_clip"}


class OpError(Exception):
    pass


def op(name, main=False):
    """Register an op. main=True: always served from OnIdle on FL's main thread (native-plugin calls)."""
    def deco(fn):
        fn.main = main
        OPS[name] = fn
        return fn
    return deco


def _need(r, key):
    if key not in r:
        raise OpError("missing argument %r" % key)
    return r[key]


def _color_out(c):
    return "#%06X" % (c & 0xFFFFFF)


def _color_in(v):
    if isinstance(v, str):
        v = int(v.lstrip("#"), 16)
    v = (v & 0xFFFFFF) | 0xFF000000
    return v - (1 << 32)  # FL stores colors as signed 32-bit ARGB


def _settle(read, want, timeout=0.1):
    """Transport changes show up ~5 ms later (an audio buffer, measured on 26.1.7): wait for them so the op
    returns the real state and a following op doesn't act on a stale one."""
    if _clock is None:
        return
    end = _clock() + timeout
    while bool(read()) != want and _clock() < end:
        _sleep(0.001)


def _track(r, key="track"):
    i = int(_need(r, key))
    if not 0 <= i < mixer.trackCount():
        raise OpError("no mixer track %d (0..%d)" % (i, mixer.trackCount() - 1))
    return i


def _channel(r, key="channel"):
    i = int(_need(r, key))
    if not 0 <= i < channels.channelCount(1):
        raise OpError("no channel %d (0..%d)" % (i, channels.channelCount(1) - 1))
    return i


# ------------------------------------------------------------------ state readers (also used for events)

def transport_state():
    return {
        "playing": bool(transport.isPlaying()),
        "recording": bool(transport.isRecording()),
        "loop": "song" if transport.getLoopMode() else "pattern",
        "tempo": round(mixer.getCurrentTempo(1), 3),
        "pattern": patterns.patternNumber(),
    }


def track_state(i):
    return {
        "name": mixer.getTrackName(i),
        "volume": round(mixer.getTrackVolume(i), 4),
        "db": round(mixer.getTrackVolume(i, 1), 2),
        "pan": round(mixer.getTrackPan(i), 4),
        "sep": round(mixer.getTrackStereoSep(i), 4),
        "mute": bool(mixer.isTrackMuted(i)),
        "solo": bool(mixer.isTrackSolo(i)),
        "arm": bool(mixer.isTrackArmed(i)),
        "enabled": bool(mixer.isTrackEnabled(i)),
        "color": _color_out(mixer.getTrackColor(i)),
        "slots": {str(s): plugins.getPluginName(i, s) for s in range(SLOTS) if mixer.isTrackPluginValid(i, s)},
    }


def channel_state(i):
    st = {
        "name": channels.getChannelName(i, True),
        "type": CHANNEL_TYPES.get(channels.getChannelType(i, True), "other"),
        "volume": round(channels.getChannelVolume(i, False, True), 4),
        "db": round(channels.getChannelVolume(i, True, True), 2),
        "pan": round(channels.getChannelPan(i, True), 4),
        "mute": bool(channels.isChannelMuted(i, True)),
        "solo": bool(channels.isChannelSolo(i, True)),
        "color": _color_out(channels.getChannelColor(i, True)),
        "track": channels.getTargetFxTrack(i, True),
        "selected": bool(channels.isChannelSelected(i, True)),
    }
    st["plugin"] = plugins.getPluginName(i, -1, False, True) if plugins.isValid(i, -1, True) else None
    return st


def pattern_list():
    cur = patterns.patternNumber()
    out = {}
    for p in range(1, patterns.patternMax() + 1):
        if p == cur or not patterns.isPatternDefault(p):
            out[str(p)] = {"name": patterns.getPatternName(p), "length": patterns.getPatternLength(p),
                           "color": _color_out(patterns.getPatternColor(p))}
    return out


def project_state():
    return {"title": general.getProjectTitle(), "author": general.getProjectAuthor(),
            "genre": general.getProjectGenre(), "changed": bool(general.getChangedFlag()),
            "ppq": general.getRecPPQ()}


def snapshot():
    return {
        "transport": transport_state(),
        "project": project_state(),
        "mixer": [track_state(i) for i in range(mixer.trackCount())],
        "channels": [channel_state(i) for i in range(channels.channelCount(1))],
        "patterns": pattern_list(),
    }


@op("snapshot")
def op_snapshot(r):
    """Everything the daemon mirrors: transport, project, mixer tracks, channels, patterns."""
    return snapshot()


# ------------------------------------------------------------------ transport and tempo

@op("transport.get")
def op_transport_get(r):
    """Transport state plus song position (ms, bars, ticks)."""
    st = transport_state()
    st.update(pos_ms=transport.getSongPos(midi.SONGLENGTH_MS), pos_bars=transport.getSongPos(midi.SONGLENGTH_BARS),
              pos_ticks=transport.getSongPos(midi.SONGLENGTH_ABSTICKS), pos=round(transport.getSongPos(), 6))
    return st


@op("transport.play")
def op_play(r):
    """Start playback (no-op if already playing)."""
    if not transport.isPlaying():
        transport.start()
        _settle(transport.isPlaying, True)
    return transport_state()


@op("transport.stop")
def op_stop(r):
    """Stop playback (position returns to the start of the loop/song)."""
    transport.stop()
    _settle(transport.isPlaying, False)
    return transport_state()


@op("transport.record")
def op_record(r):
    """Arm/disarm recording: on=true|false."""
    want = bool(r.get("on", True))
    if bool(transport.isRecording()) != want:
        transport.record()
        _settle(transport.isRecording, want)
    return transport_state()


@op("transport.loop")
def op_loop(r):
    """Pattern or song mode: mode="pattern"|"song"."""
    want = 1 if _need(r, "mode") == "song" else 0
    if transport.getLoopMode() != want:
        transport.setLoopMode()
        _settle(transport.getLoopMode, bool(want))
    return transport_state()


@op("transport.seek")
def op_seek(r):
    """Move the song position: one of ms=, seconds=, bars= (1-based, like FL's display), ticks=, or pos= (0..1
    of the song)."""
    if "bars" in r:  # through ticks: FL's own bar mode can land bars off (bar 13 -> 22 seen, FL 26.1.7)
        transport.setSongPos(int(round(max(0.0, float(r["bars"]) - 1) * 4 * general.getRecPPQ())),
                             midi.SONGLENGTH_ABSTICKS)
        return op_transport_get(r)
    for key, mode in (("ms", "SONGLENGTH_MS"), ("seconds", "SONGLENGTH_S"), ("ticks", "SONGLENGTH_ABSTICKS")):
        if key in r:
            transport.setSongPos(r[key], getattr(midi, mode))
            return op_transport_get(r)
    transport.setSongPos(float(_need(r, "pos")))
    return op_transport_get(r)


@op("tempo.set")
def op_tempo(r):
    """Set the project tempo: bpm=."""
    bpm = float(_need(r, "bpm"))
    if not 10 <= bpm <= 522:
        raise OpError("bpm out of range 10..522")
    general.processRECEvent(midi.REC_Tempo, int(round(bpm * 1000)), midi.REC_Control | midi.REC_UpdateControl)
    return {"tempo": round(mixer.getCurrentTempo(1), 3)}


# ------------------------------------------------------------------ mixer

@op("mixer.list")
def op_mixer_list(r):
    """All mixer tracks (0 = Master)."""
    return [track_state(i) for i in range(mixer.trackCount())]


@op("mixer.get")
def op_mixer_get(r):
    """One track in full: state, sends (to, level), EQ bands. track=."""
    i = _track(r)
    st = track_state(i)
    st["index"] = i
    st["sends"] = [{"to": d, "level": _route_level(i, d)}
                   for d in range(mixer.trackCount()) if d != i and mixer.getRouteSendActive(i, d)]
    st["eq"] = [{"gain": round(mixer.getEqGain(i, b), 4), "gain_db": round(mixer.getEqGain(i, b, 1), 2),
                 "freq": round(mixer.getEqFrequency(i, b), 4), "freq_hz": round(mixer.getEqFrequency(i, b, 1), 1),
                 "bw": round(mixer.getEqBandwidth(i, b), 4)} for b in range(mixer.getEqBandCount())]
    return st


@op("mixer.set")
def op_mixer_set(r):
    """Set any of volume= (0..1, 0.8 = 0 dB) or db= (-inf..+5.6), pan= (-1..1), sep= (-1..1), mute=, solo=, arm=, enabled=,
    name=, color= on track=. Mute/solo/arm/enabled reach FL's state ~30 ms later (applied by its main thread
    after the script returns): the result shows the values set, the mirror follows when FL reports them."""
    i = _track(r)
    if "db" in r:
        r = dict(r, volume=db_to_fader(float(r["db"])))
    if "volume" in r:
        mixer.setTrackVolume(i, max(0.0, min(1.0, float(r["volume"]))))
    if "pan" in r:
        mixer.setTrackPan(i, max(-1.0, min(1.0, float(r["pan"]))))
    if "sep" in r:
        mixer.setTrackStereoSep(i, max(-1.0, min(1.0, float(r["sep"]))))
    deferred = {}
    # solo first: FL solos by muting the other tracks, and un-soloing restores every track's mute state, which
    # can undo a mute set just before it (seen 1 in 10). Un-solo only a soloed track for the same reason.
    if "solo" in r and (r["solo"] or mixer.isTrackSolo(i)):
        mixer.soloTrack(i, 1 if r["solo"] else 0)
    if "solo" in r:
        deferred["solo"] = bool(r["solo"])
    for key, fn in (("mute", mixer.muteTrack), ("arm", mixer.armTrack), ("enabled", mixer.enableTrack)):
        if key in r:
            fn(i, 1 if r[key] else 0)  # explicit value: idempotent
            deferred[key] = bool(r[key])
    if "name" in r:
        mixer.setTrackName(i, str(r["name"]))
    if "color" in r:
        mixer.setTrackColor(i, _color_in(r["color"]))
    st = track_state(i)
    st.update(deferred)
    return st


# FL 26.1.7's mixer fader law, measured (fader value, dB): no simple formula fits, so interpolate
FADER_DB = [(0.0, -200.0), (0.025, -42.179), (0.05, -35.827), (0.075, -31.969), (0.1, -29.131), (0.125, -26.849),
            (0.15, -24.918), (0.175, -23.227), (0.2, -21.711), (0.225, -20.329), (0.25, -19.05), (0.275, -17.854),
            (0.3, -16.727), (0.325, -15.656), (0.35, -14.633), (0.375, -13.651), (0.4, -12.703), (0.425, -11.785),
            (0.45, -10.894), (0.475, -10.026), (0.5, -9.179), (0.525, -8.349), (0.55, -7.536), (0.575, -6.737),
            (0.6, -5.951), (0.625, -5.177), (0.65, -4.413), (0.675, -3.658), (0.7, -2.912), (0.725, -2.174),
            (0.75, -1.443), (0.775, -0.719), (0.8, 0.0), (0.825, 0.713), (0.85, 1.422), (0.875, 2.126), (0.9, 2.826),
            (0.925, 3.522), (0.95, 4.214), (0.975, 4.904), (1.0, 5.59)]


def db_to_fader(db):
    if db <= FADER_DB[0][1]:
        return 0.0
    for (v0, d0), (v1, d1) in zip(FADER_DB, FADER_DB[1:]):
        if db <= d1:
            return v0 + (v1 - v0) * (db - d0) / (d1 - d0)
    return 1.0


def _route_level(i, d):
    try:
        return round(mixer.getRouteToLevel(i, d), 4)
    except RuntimeError:  # FL raises for a send that is off
        return None


@op("mixer.route")
def op_mixer_route(r):
    """Send track= to to=: on=true|false (default true), optional level= (0..1)."""
    i, d = _track(r), _track(r, "to")
    on = bool(r.get("on", True))
    if bool(mixer.getRouteSendActive(i, d)) != on:
        mixer.setRouteTo(i, d, on)
        mixer.afterRoutingChanged()
    if on and "level" in r:
        mixer.setRouteToLevel(i, d, max(0.0, min(1.0, float(r["level"]))))
    return {"track": i, "to": d, "on": bool(mixer.getRouteSendActive(i, d)), "level": _route_level(i, d)}


@op("mixer.eq")
def op_mixer_eq(r):
    """Set the track's built-in EQ: track=, band= (0..2), any of gain=, freq=, bw= (all 0..1, gain 0.5 = 0 dB)."""
    i, b = _track(r), int(_need(r, "band"))
    if not 0 <= b < mixer.getEqBandCount():
        raise OpError("no EQ band %d" % b)
    for key, fn in (("gain", mixer.setEqGain), ("freq", mixer.setEqFrequency), ("bw", mixer.setEqBandwidth)):
        if key in r:
            fn(i, b, max(0.0, min(1.0, float(r[key]))))
    return op_mixer_get({"track": i})["eq"][b]


def _slot_state(i, s):
    return {"slot": s, "name": plugins.getPluginName(i, s), "user_name": plugins.getPluginName(i, s, True),
            "mix": round(mixer.getPluginMixLevel(i, s), 4), "enabled": bool(mixer.getPluginMuteState(i, s)),
            "color": _color_out(mixer.getSlotColor(i, s))}


@op("mixer.slots")
def op_mixer_slots(r):
    """Effect slots of track=: name, mix (0..1), enabled, color; plus whether the track's slots are on."""
    i = _track(r)
    return {"enabled": bool(mixer.isTrackSlotsEnabled(i)),
            "slots": [_slot_state(i, s) for s in range(SLOTS) if mixer.isTrackPluginValid(i, s)]}


@op("mixer.slot")
def op_mixer_slot(r):
    """Set mix= (0..1 dry/wet), enabled=, color= of track= slot=; or all_enabled= (the track's slots switch)."""
    i = _track(r)
    if "all_enabled" in r:
        mixer.enableTrackSlots(i, 1 if r["all_enabled"] else 0)
        if "slot" not in r:
            return {"enabled": bool(r["all_enabled"])}
    s = int(_need(r, "slot"))
    if not (0 <= s < SLOTS and mixer.isTrackPluginValid(i, s)):
        raise OpError("track %d slot %d is empty" % (i, s))
    if "mix" in r:
        mixer.setPluginMixLevel(i, s, max(0.0, min(1.0, float(r["mix"]))))
    if "enabled" in r:
        mixer.setPluginMuteState(i, s, 1 if r["enabled"] else 0)
    if "color" in r:
        mixer.setSlotColor(i, s, _color_in(r["color"]))
    st = _slot_state(i, s)
    for key in ("mix", "enabled"):  # applied by FL's main thread after the script returns
        if key in r:
            st[key] = max(0.0, min(1.0, float(r[key]))) if key == "mix" else bool(r[key])
    return st


# ------------------------------------------------------------------ playlist and arrangement

def _pl_track(r):
    t = int(_need(r, "track"))
    if not 1 <= t <= playlist.trackCount():
        raise OpError("no playlist track %d (1..%d)" % (t, playlist.trackCount()))
    return t


def _pl_state(t):
    return {"track": t, "name": playlist.getTrackName(t), "color": _color_out(playlist.getTrackColor(t)),
            "mute": bool(playlist.isTrackMuted(t)), "solo": bool(playlist.isTrackSolo(t)),
            "selected": bool(playlist.isTrackSelected(t))}


@op("playlist.list")
def op_playlist_list(r):
    """Playlist tracks (1-based): start= (1), count= (20); used=true lists only renamed/muted/soloed ones."""
    start, count = int(r.get("start", 1)), int(r.get("count", 20))
    out = []
    for t in range(max(1, start), playlist.trackCount() + 1):
        st = _pl_state(t)
        if r.get("used") and st["name"] == "Track %d" % t and not (st["mute"] or st["solo"]):
            continue
        out.append(st)
        if len(out) >= count:
            break
    return {"total": playlist.trackCount(), "tracks": out}


@op("playlist.set")
def op_playlist_set(r):
    """Set name=, color=, mute=, solo=, selected= of playlist track= (1-based)."""
    t = _pl_track(r)
    if "name" in r:
        playlist.setTrackName(t, str(r["name"]))
    if "color" in r:
        playlist.setTrackColor(t, _color_in(r["color"]))
    if "mute" in r:
        playlist.muteTrack(t, 1 if r["mute"] else 0)
    if "solo" in r and bool(playlist.isTrackSolo(t)) != bool(r["solo"]):
        playlist.soloTrack(t)
    if "selected" in r and bool(playlist.isTrackSelected(t)) != bool(r["selected"]):
        playlist.selectTrack(t)
    st = _pl_state(t)
    for key in ("mute", "solo", "selected"):
        if key in r:
            st[key] = bool(r[key])
    return st


def _ticks(r, key):
    """A song time from key= (bars, 1-based) or key_ticks= (absolute ticks)."""
    if key + "_ticks" in r:
        return int(r[key + "_ticks"])
    bars = float(_need(r, key))
    return int(round((bars - 1) * 4 * general.getRecPPQ()))  # 4/4: the API has no time-signature getter


@op("markers.list")
def op_markers_list(r):
    """Song markers (names, in order)."""
    out = []
    for i in range(1000):
        name = arrangement.getMarkerName(i)
        if not name:
            break
        out.append(name)
    return out


@op("markers.add")
def op_markers_add(r):
    """Add a marker at bar= (1-based, 4/4) or bar_ticks=, named name=."""
    arrangement.addAutoTimeMarker(_ticks(r, "bar"), str(r.get("name", "")))
    return op_markers_list(r)


@op("markers.jump")
def op_markers_jump(r):
    """Jump to the next (dir=1) or previous (dir=-1) marker; select= true also selects up to the next one."""
    arrangement.jumpToMarker(int(r.get("dir", 1)), bool(r.get("select", False)))
    return op_transport_get(r)


@op("playlist.selection")
def op_playlist_selection(r):
    """Set the playlist time selection from start= to end= (bars, 1-based; or start_ticks=/end_ticks=);
    clear=true removes it. Returns the selection in ticks."""
    if r.get("clear"):
        arrangement.selectionClear()
    elif "start" in r or "start_ticks" in r:
        arrangement.selectionSet(_ticks(r, "start"), _ticks(r, "end"))
    return {"active": bool(arrangement.selectionIsActive()), "start": arrangement.selectionStart(),
            "end": arrangement.selectionEnd()}


# ------------------------------------------------------------------ the native plugin (piano roll, loading)

HERE = os.path.dirname(os.path.abspath(__file__))
_bridge = {"loc": None, "id": int(time.time() * 1000) % 1000000000}  # ids differ across reloads


def _find_bridge():
    loc = _bridge["loc"]
    if loc and mixer.isTrackPluginValid(*loc) and plugins.getPluginName(*loc) == "flbridge":
        return loc
    for t in range(mixer.trackCount()):
        for s in range(SLOTS):
            if mixer.isTrackPluginValid(t, s) and plugins.getPluginName(t, s) == "flbridge":
                _bridge["loc"] = (t, s)
                return t, s
    raise OpError("the flbridge plugin isn't in any mixer slot: add it once (e.g. Master, last slot)")


def _reply():
    try:
        with open(os.path.join(HERE, "plugin_res.txt"), encoding="utf-8") as f:
            head, _, out = f.read().partition("\n")
    except OSError:
        head = out = ""
    return head, out


def bridge(text):
    """Hand a request to the native plugin and return its answer (see plugin/flbridge_plugin.cpp).
    FL's Python sandbox lets the script write only in its own folder and never delete: requests and replies
    are files there, matched by id."""
    t, s = _find_bridge()
    _bridge["id"] += 1
    rid = _bridge["id"]
    with open(os.path.join(HERE, "plugin_req.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("id %d\n%s" % (rid, text))
    # Reading the parameter's text makes FL call the plugin (GetName) at once: it serves a request with a new id
    # there. A plugin that processes audio gets nothing else (FL doesn't pass the script's parameter changes to it).
    plugins.getParamValueString(0, t, s)
    head, out = _reply()
    if head.strip() != "id %d" % rid:
        # an older plugin build: move the parameter instead (FL calls ProcessParam only on a change; remember
        # what we set, since a read right after a set still returns the old value)
        last = _bridge.get("last")
        if last is None:
            last = plugins.getParamValue(0, t, s)
            if last > 1:  # FL reports our plugin's parameter in its own units (0..65536)
                last /= 65536.0
        _bridge["last"] = 0.25 if last > 0.5 else 0.75
        plugins.setParamValue(_bridge["last"], 0, t, s)
        head, out = _reply()
    if head.strip() != "id %d" % rid:
        raise OpError("the flbridge plugin didn't answer")
    out = out.strip()
    if not out.startswith("ok"):
        raise OpError("flbridge plugin: " + out)
    if out.startswith("ok text "):
        return out[len("ok text "):]
    return [int(x) for x in out.split()[1:]]


def _walk_fst(base):
    """(dirpath, filename) of every .fst under base, with listdir only (FL's sandbox blocks scandir/walk)."""
    stack = [base]
    while stack:
        d = stack.pop()
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            full = os.path.join(d, n)
            if n.lower().endswith(".fst"):
                yield d, n
            elif "." not in n[-5:] and os.path.isdir(full):
                stack.append(full)


@op("bridge.ping", main=True)
def op_bridge_ping(r):
    """Check the native plugin: where it is and FL's host version as it sees it."""
    t, s = _find_bridge()
    return {"track": t, "slot": s, "host_version": bridge("ping")[0]}


NOTE_NAMES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def note_number(key):
    """60, "C5" (FL's middle C), "F#4", "Db6" -> MIDI note number."""
    if isinstance(key, (int, float)):
        return int(key)
    k = str(key).strip()
    n = NOTE_NAMES[k[0].upper()]
    rest = k[1:]
    while rest and rest[0] in "#b":
        n += 1 if rest[0] == "#" else -1
        rest = rest[1:]
    return n + 12 * int(rest)


@op("notes.add", main=True)
def op_notes_add(r):
    """Write notes into the piano roll of channel= in pattern= (default: current). notes=[{key (60 or "C5"),
    pos, len (in unit= "beats" (default) | "steps" | "ticks"), vel (0..1, default 0.78), pan (-1..1),
    color (0..15), pitch (cents)}]; replace=true clears that channel's notes in the pattern first. There is no
    way to clear without adding (FL ignores an empty list) and the piano roll can't be read back."""
    ch = _channel(r)
    if not r.get("notes"):
        raise OpError("notes= is empty (FL ignores an empty list, even with replace)")
    pat = int(r.get("pattern", patterns.patternNumber()))
    ppq = general.getRecPPQ()
    scale = {"beats": ppq, "steps": ppq / 4.0, "ticks": 1}[r.get("unit", "beats")]
    lines = []
    for n in r.get("notes", []):
        lines.append("%d %d %d %d %d %d %d" % (
            int(round(float(n.get("pos", 0)) * scale)), max(1, int(round(float(n.get("len", 1)) * scale))),
            note_number(n.get("key", 60)), int(round(max(0.0, min(1.0, float(n.get("vel", 100 / 128.0)))) * 1000)),
            int(round(max(-1.0, min(1.0, float(n.get("pan", 0)))) * 1000)), int(n.get("color", 0)), int(n.get("pitch", 0))))
    if patterns.patternNumber() != pat:
        patterns.jumpToPattern(pat)
    _select_only(ch)  # FL puts the notes in the selected channel, whatever ChanNum says
    ret = bridge("notes %d %d %d\n%s\n" % (pat, -1, 1 if r.get("replace") else 0, "\n".join(lines)))
    return {"channel": ch, "pattern": pat, "notes": ret[1] if len(ret) > 1 else len(lines)}


def _plugin_db():
    """FL's plugin database (Presets/Plugin database/Installed in the user data folder): one .fst per plugin."""
    user = os.path.abspath(os.path.join(HERE, "..", "..", ".."))  # .../FL Studio/Settings/Hardware/flbridge
    return os.path.join(user, "Presets", "Plugin database", "Installed")


@op("plugins.catalog")
def op_plugins_catalog(r):
    """Installed plugins FL knows (its plugin database): kind= "generators"|"effects" (default both),
    match= (substring). Returns {kind: [{name, family, path}]}."""
    root, match = _plugin_db(), str(r.get("match", "")).lower()
    out = {}
    for kind in ("Generators", "Effects"):
        if r.get("kind") and r["kind"].lower() != kind.lower():
            continue
        found = []
        base = os.path.join(root, kind)
        for dirpath, f in _walk_fst(base):
            if match in f.lower():
                found.append({"name": f[:-4], "family": dirpath[len(base):].strip("\\/"),
                              "path": os.path.join(dirpath, f)})
        named = {x["name"] for x in found if x["family"] != "New"}
        found = [x for x in found if x["family"] != "New" or x["name"] not in named]  # FL's "New" copies
        out[kind.lower()] = sorted(found, key=lambda x: x["name"].lower())
    return out


def _plugin_path(r):
    if "path" in r:
        path = str(r["path"])
        if not (len(path) > 1 and path[1] == ":") and not path.startswith("\\\\"):
            path = os.path.join(HERE, path.replace("/", "\\"))  # relative: to the script folder (adapters)
        if not os.path.isfile(path):
            raise OpError("no file %s" % path)
        return path
    want = str(_need(r, "name")).lower()
    cat = op_plugins_catalog({"kind": r.get("kind")})
    items = [x for k in cat.values() for x in k]
    for x in items:
        if x["name"].lower() == want:
            return x["path"]
    hits = [x for x in items if want in x["name"].lower()]
    if len(hits) == 1:
        return hits[0]["path"]
    raise OpError("no plugin named %r" % r["name"] if not hits else
                  "%r matches %s" % (r["name"], ", ".join(x["name"] for x in hits[:8])))


def _select_only(ch):
    """Select only channel ch, for host calls that act on the selected channel (notes, loads). FL can't select
    a channel the rack's group filter hides (it switches the filter to "Audio clips" when clips are added, for
    one), and the API can't change the filter: fail clearly rather than act on another channel."""
    channels.selectOneChannel(ch, True)
    if not channels.isChannelSelected(ch, True):
        shown = channels.channelCount()
        raise OpError("FL didn't select channel %d: the channel rack's filter shows %d of %d channels; set it "
                      "to All (the drop-down at the top left of the rack)" % (ch, shown, channels.channelCount(1))
                      if shown < channels.channelCount(1) else "FL didn't select channel %d" % ch)


def _silence():
    """A 10 ms silent WAV in the script folder (the sandbox lets the script write there)."""
    path = os.path.join(HERE, "presets", "silence.wav")
    if not os.path.isfile(path):
        if not os.path.isdir(os.path.join(HERE, "presets")):
            os.mkdir(os.path.join(HERE, "presets"))
        frames = 441
        hdr = b"RIFF" + (36 + 2 * frames).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little") + \
            (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + (44100).to_bytes(4, "little") + \
            (88200).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little") + \
            b"data" + (2 * frames).to_bytes(4, "little")
        with open(path, "wb") as f:
            f.write(hdr + b"\0" * (2 * frames))
    return path


@op("meters", main=True)
def op_meters(r):
    """What the flbridge plugin hears where it sits (Master, after the effects before it, before the fader): RMS
    (~300 ms) and peak per side, and a 20-band spectrum (40 Hz..16 kHz), all in dB."""
    v = [int(x) / 10.0 for x in bridge("meters").split()]
    out = {"rms": v[0:2], "peak": v[2:4], "bands": v[4:24]}
    if len(v) >= 26:
        out["renders"], out["ticks"] = int(v[24] * 10), int(v[25] * 10)
    return out


@op("listen.rec", main=True)
def op_listen_rec(r):
    """The plugin's listening recorder: action=start (frames of 100 ms from now on) or stop (writes listen.bin in
    the script folder; returns the frame count). Used by `flbridge listen`."""
    action = _need(r, "action")
    if action not in ("start", "stop"):
        raise OpError("action is start or stop")
    v = bridge("rec " + action)
    return {"frames": v[0] if action == "stop" and v else 0}


@op("mixer.peaks")
def op_mixer_peaks(r):
    """Peak level of every insert in use right now (FL's meters, linear; 1.0 = 0 dBFS), as [L, R] by track index.
    tracks= limits it to a list."""
    want = r.get("tracks")
    out = {}
    for t in (want if want is not None else range(mixer.trackCount())):
        if t == 0 or want is not None or mixer.getTrackName(t) != "Insert %d" % t:
            out[t] = [round(mixer.getTrackPeaks(t, 0), 5), round(mixer.getTrackPeaks(t, 1), 5)]
    return {"peaks": out}


@op("project.path", main=True)
def op_project_path(r):
    """Where FL keeps the open project's data (FHD_GetProjDataPath, through the flbridge plugin); the project
    file is usually next to it, named like it."""
    return {"data_path": bridge("projpath")}


AUDIO = (".wav", ".mp3", ".ogg", ".flac", ".aif", ".aiff")


def _sampler_preset():
    """FL's Sampler in its plugin database (Program Files\\Image-Line\\FL Studio <version>\\Data)."""
    root = "C:\\Program Files\\Image-Line"
    for d in sorted(os.listdir(root), reverse=True) if os.path.isdir(root) else []:
        p = os.path.join(root, d, "Data", "Patches", "Plugin database", "Generators", "Sampler", "Sampler.fst")
        if os.path.isfile(p):
            return p
    raise OpError("can't find FL's Sampler preset under " + root)


def _load_into_selected(path):
    """Load a plugin/preset, or an audio file into a Sampler (loading audio into another kind of channel keeps
    that kind: an audio clip channel stays one)."""
    if path.lower().endswith(AUDIO):
        bridge("load " + _sampler_preset())
    bridge("load " + path)


@op("channels.add", main=True)
def op_channels_add(r):
    """Add a channel playing a plugin (name= from plugins.catalog, or path= of a .fst preset or an audio file,
    which goes into a Sampler; relative paths are in the script folder), optionally named name_as= and routed to mixer track=. No API adds a channel: FL adds
    one for an audio clip, so this adds a silent clip and loads the plugin over it (FL then drops the clip from
    the playlist). Returns the new channel's state."""
    path = _plugin_path(r)
    n = channels.channelCount(1)
    bridge("clip " + _silence())
    if channels.channelCount(1) <= n:
        raise OpError("FL didn't add a channel")
    ch = channels.channelCount(1) - 1
    _select_only(ch)
    _load_into_selected(path)
    if "name_as" in r:
        channels.setChannelName(ch, str(r["name_as"]), True)
    if "track" in r:
        channels.setTargetFxTrack(ch, int(r["track"]), True)
    return channel_state(ch)


@op("plugins.load", main=True)
def op_plugins_load(r):
    """Load a plugin (name= from plugins.catalog, or path= of any .fst preset or audio file, which goes into a
    Sampler) into channel= (replacing what the channel plays)."""
    ch = _channel(r)
    path = _plugin_path(r)
    _select_only(ch)
    _load_into_selected(path)
    return {"channel": ch, "loaded": path}


@op("plugins.add_effect", main=True)
def op_plugins_add_effect(r):
    """Add an effect (name= from plugins.catalog kind=effects, or path= of a .fst) to mixer track= in its first
    free slot. FL loads an effect sent to a channel into that channel's mixer track: a channel is pointed at
    track= for the moment (and put back), and selected."""
    t = _track(r)
    path = _plugin_path(dict(r, kind=r.get("kind", "effects")))
    before = {s for s in range(SLOTS) if mixer.isTrackPluginValid(t, s)}
    if len(before) >= SLOTS:
        raise OpError("track %d has no free slot" % t)
    n = channels.channelCount(1)
    shown = [channels.getChannelIndex(i) for i in range(channels.channelCount())]  # those the rack filter shows
    if not shown:
        raise OpError("the channel rack's filter shows no channel; set it to All")
    ch = next((c for c in shown if channels.getTargetFxTrack(c, True) == t), shown[0])
    old = channels.getTargetFxTrack(ch, True)
    selected = [c for c in range(n) if channels.isChannelSelected(c, True)]
    if old != t:
        channels.setTargetFxTrack(ch, t, True)
    try:
        _select_only(ch)
        bridge("load " + path)
    finally:
        if old != t:
            channels.setTargetFxTrack(ch, old, True)
        channels.deselectAll()
        for c in selected:
            channels.selectChannel(c, 1, True)
    added = sorted(s for s in range(SLOTS) if mixer.isTrackPluginValid(t, s) and s not in before)
    if not added:
        raise OpError("FL didn't add the effect")
    return _slot_state(t, added[0]) if added else None


@op("playlist.clip", main=True)
def op_playlist_clip(r):
    """Add an audio file (path=, as FL sees it, e.g. C:\\...\\x.wav) as an audio clip channel and put it on the
    playlist. FL 26.1.7 places it at bar 1 of the first empty track, whatever the selection or song position."""
    path = str(_need(r, "path"))
    if not os.path.isfile(path):
        raise OpError("no file %s (FL would add an empty clip)" % path)
    n = channels.channelCount(1)
    bridge("clip " + path)
    added = channels.channelCount(1)
    if added <= n:
        raise OpError("FL didn't add the clip (is the path right, as Windows sees it?)")
    return {"channel": added - 1, "name": channels.getChannelName(added - 1, True)}


# ------------------------------------------------------------------ channels

@op("channels.list")
def op_channels_list(r):
    """All channels in the rack."""
    return [channel_state(i) for i in range(channels.channelCount(1))]


@op("channels.get")
def op_channels_get(r):
    """One channel: state and its steps in the current pattern. channel=, steps= (count, default 16)."""
    i = _channel(r)
    st = channel_state(i)
    st["index"] = i
    st["steps"] = [channels.getGridBit(i, s, True) for s in range(int(r.get("steps", 16)))]
    return st


@op("channels.set")
def op_channels_set(r):
    """Set any of volume= (0..1), pan= (-1..1), mute=, solo=, name=, color=, track= (mixer target) on channel=."""
    i = _channel(r)
    if "volume" in r:
        channels.setChannelVolume(i, max(0.0, min(1.0, float(r["volume"]))), midi.PIM_None, True)
    if "pan" in r:
        channels.setChannelPan(i, max(-1.0, min(1.0, float(r["pan"]))), midi.PIM_None, True)
    if "mute" in r:
        channels.muteChannel(i, 1 if r["mute"] else 0, True)
    if "solo" in r:
        channels.soloChannel(i, 1 if r["solo"] else 0, True)
    if "name" in r:
        channels.setChannelName(i, str(r["name"]), True)
    if "color" in r:
        channels.setChannelColor(i, _color_in(r["color"]), True)
    if "track" in r:
        channels.setTargetFxTrack(i, int(r["track"]), True)
    return channel_state(i)


@op("channels.steps")
def op_channels_steps(r):
    """Set step-sequencer steps of channel= in the current pattern (or pattern=, made current for the change):
    steps=[0/1, ...] from start= (default 0)."""
    i = _channel(r)
    start = int(r.get("start", 0))
    steps = _need(r, "steps")
    cur = patterns.patternNumber()
    pat = int(r.get("pattern", cur))
    if pat != cur:
        patterns.jumpToPattern(pat)
    try:
        for n, v in enumerate(steps):
            channels.setGridBit(i, start + n, 1 if v else 0, True)
        return [channels.getGridBit(i, start + n, True) for n in range(len(steps))]
    finally:
        if pat != cur:
            patterns.jumpToPattern(cur)


@op("channels.select")
def op_channels_select(r):
    """Select only channel=."""
    i = _channel(r)
    channels.selectOneChannel(i, True)
    return {"selected": channels.selectedChannel(0, 0, 1)}


# ------------------------------------------------------------------ plugins (channel generators and mixer effects)

def _target(r):
    """(index, slot, use_global_index, label) for channel= or track= + slot=."""
    if "channel" in r:
        i = _channel(r)
        if not plugins.isValid(i, -1, True):
            raise OpError("channel %d has no plugin" % i)
        return i, -1, True, "channel %d" % i
    i = _track(r)
    s = int(_need(r, "slot"))
    if not (0 <= s < SLOTS and mixer.isTrackPluginValid(i, s)):
        raise OpError("track %d slot %d is empty" % (i, s))
    return i, s, False, "track %d slot %d" % (i, s)


def _param(r, idx, slot, g):
    p = _need(r, "param")
    if isinstance(p, int):
        return p
    want = str(p).lower()
    n = plugins.getParamCount(idx, slot, g)
    names = [(k, plugins.getParamName(k, idx, slot, g)) for k in range(n)]
    for k, name in names:  # exact name first, then substring
        if name.lower() == want:
            return k
    for k, name in names:
        if want in name.lower():
            return k
    raise OpError("no parameter named %r" % p)


def _pinfo(k, idx, slot, g):
    return {"param": k, "name": plugins.getParamName(k, idx, slot, g),
            "value": round(plugins.getParamValue(k, idx, slot, g), 6),
            "text": plugins.getParamValueString(k, idx, slot, g)}


@op("plugins.info")
def op_plugins_info(r):
    """Plugin on channel= or track= slot=: name, parameter count, preset count."""
    idx, slot, g, label = _target(r)
    return {"target": label, "name": plugins.getPluginName(idx, slot, False, g),
            "user_name": plugins.getPluginName(idx, slot, True, g),
            "params": plugins.getParamCount(idx, slot, g), "presets": plugins.getPresetCount(idx, slot, g)}


@op("plugins.params")
def op_plugins_params(r):
    """List parameters: channel= or track= slot=, offset= (0), limit= (64), named= (true: skip unnamed),
    match= (substring of the name)."""
    idx, slot, g, _label = _target(r)
    n = plugins.getParamCount(idx, slot, g)
    off, limit, named = int(r.get("offset", 0)), int(r.get("limit", 64)), r.get("named", True)
    match = str(r.get("match", "")).lower()
    out, k = [], off
    while k < n and len(out) < limit:
        name = plugins.getParamName(k, idx, slot, g)
        if (name or not named) and match in name.lower():
            out.append(_pinfo(k, idx, slot, g))
        k += 1
    return {"total": n, "next": k if k < n else None, "params": out}


@op("plugins.get")
def op_plugins_get(r):
    """One parameter: channel= or track= slot=, param= (index or name)."""
    idx, slot, g, _label = _target(r)
    return _pinfo(_param(r, idx, slot, g), idx, slot, g)


@op("plugins.set")
def op_plugins_set(r):
    """Set a parameter: channel= or track= slot=, param= (index or name), value= (0..1)."""
    idx, slot, g, _label = _target(r)
    k = _param(r, idx, slot, g)
    plugins.setParamValue(max(0.0, min(1.0, float(_need(r, "value")))), k, idx, slot, midi.PIM_None, g)
    return _pinfo(k, idx, slot, g)


def _preset_names(idx, slot, g):
    return [plugins.getName(idx, slot, midi.FPN_Preset, k, g).strip() for k in range(plugins.getPresetCount(idx, slot, g))]


def _preset_now(idx, slot, g):
    return plugins.getName(idx, slot, midi.FPN_Preset, -1, g).strip()


@op("plugins.presets")
def op_plugins_presets(r):
    """The plugin's own preset list (FL's plugins: their factory presets; VSTs: their programs): channel= or
    track= slot=, match= (words, all in the name), offset= (0), limit= (200). current: the one loaded now."""
    idx, slot, g, label = _target(r)
    names = _preset_names(idx, slot, g)
    words = str(r.get("match", "")).lower().split()
    hits = [{"index": k, "name": n} for k, n in enumerate(names) if all(w in n.lower() for w in words)]
    off, limit = int(r.get("offset", 0)), int(r.get("limit", 200))
    return {"target": label, "plugin": plugins.getPluginName(idx, slot, False, g), "total": len(names),
            "current": _preset_now(idx, slot, g), "found": len(hits), "presets": hits[off:off + limit]}


@op("plugins.preset")
def op_plugins_preset(r):
    """One step through the plugin's own presets: channel= or track= slot=, dir="next"|"prev". FL loads the
    preset after the call returns (plugins.presets' current follows a moment later): `flbridge presets pick`
    goes to one by name."""
    idx, slot, g, _label = _target(r)
    (plugins.prevPreset if r.get("dir") == "prev" else plugins.nextPreset)(idx, slot, g)
    return {"from": _preset_now(idx, slot, g)}


# ------------------------------------------------------------------ patterns and project

@op("patterns.list")
def op_patterns_list(r):
    """Patterns in use, plus the current one: {number: {name, length, color}}."""
    return pattern_list()


@op("patterns.select")
def op_patterns_select(r):
    """Make pattern= (1-based) current."""
    p = int(_need(r, "pattern"))
    if not 1 <= p <= patterns.patternMax():
        raise OpError("no pattern %d" % p)
    patterns.jumpToPattern(p)
    return {"pattern": patterns.patternNumber()}


@op("patterns.clear")
def op_patterns_clear(r):
    """Remove all notes and steps of pattern= (every channel). FL 26 asks "The selected pattern is about to be
    cleared" first and stops until someone answers, so this needs confirm=ok (the daemon clicks Ok itself and
    the call returns once the pattern is cleared) or ask=true (the call returns at once saying FL waits in that
    dialog, the daemon notifies; FL clears the pattern once someone clicks Ok)."""
    pat = int(_need(r, "pattern"))
    if not 1 <= pat <= patterns.patternMax():
        raise OpError("no pattern %d" % pat)
    if not (r.get("ask") or r.get("confirm")):
        raise OpError("FL asks for a confirmation before clearing a pattern and blocks until it's answered: "
                      "pass confirm=ok (the daemon answers it) or ask=true (someone clicks Ok in FL); "
                      "notes.add replace=true clears one channel")
    patterns.clearPattern(pat)
    return {"pattern": pat}


@op("patterns.set")
def op_patterns_set(r):
    """Set name=, color=, length= (steps) of pattern=."""
    p = int(_need(r, "pattern"))
    if "name" in r:
        patterns.setPatternName(p, str(r["name"]))
    if "color" in r:
        patterns.setPatternColor(p, _color_in(r["color"]))
    if "length" in r:
        patterns.setPatternLength(p, int(r["length"]))
    return {"name": patterns.getPatternName(p), "length": patterns.getPatternLength(p),
            "color": _color_out(patterns.getPatternColor(p))}


@op("project.get")
def op_project(r):
    """Title, author, genre, unsaved-changes flag, PPQ."""
    return project_state()


# ------------------------------------------------------------------ undo
# FL records the changes the API makes in its own undo history (26.1.7: one entry per mixer.set field, and
# general.restoreUndoLevel(n) goes back to n entries before the newest). So flbridge adds nothing to that
# history: before an op that may change the project it remembers where FL is in it, and `undo` goes back there.
# FL's history is a ring (100 entries by default): getUndoHistoryPos() is the newest entry's place in it (1..N,
# wrapping once full) and getUndoHistoryLast() how far back FL is now. A change made after an undo drops the
# undone entries (count and pos go back, then on). A mark is the ring place of the entry FL is at before the op.

# marks: [(ring place, op, age, inverse)], marks[:cur] done, marks[cur:] undone (redo). age: entries FL has added
# so far (as seen from pos at each look; a ring overwrites old entries, so a mark older than the ring is refused).
# inverse: (undo request, redo request) for what the op changes that FL's history doesn't record, or None.
UNDO = {"marks": [], "cur": 0, "age": 0, "seen": None, "made": 0}
NO_MARK = {"snapshot", "tempo.get", "mixer.peaks", "meters", "listen.rec", "bridge.ping", "project.path",
           "project.get", "plugins.catalog", "undo", "redo", "undo.list", "undo.record",
           # not ops of this module, served by the script itself
           "ping", "echo", "hello", "stats", "probe", "watch", "ops", "reload", "eval"}
READ_SUFFIXES = (".get", ".list", ".info", ".params", ".presets", ".slots", ".select", ".selection", ".jump")


def _look():
    """Read FL's history; count the entries added since the last look (pos went back with the same count: the
    ring wrapped; with fewer entries: undone ones were dropped)."""
    pos, count = general.getUndoHistoryPos(), general.getUndoHistoryCount()
    p0, c0 = UNDO["seen"] or (pos, count)
    d = pos - p0
    if d < 0:
        d = d + count if count == c0 else 0
    UNDO["age"] += d
    UNDO["seen"] = (pos, count)
    return pos, count


def _place():
    pos, count = _look()
    p = pos - general.getUndoHistoryLast()
    return p + count if p < 1 else p


# What FL's history doesn't record (probed on 26.1.7: the op adds no entry). For these flbridge keeps the old
# values and sets them back on undo; redo runs the request again. Fields FL does record are left to FL:
# setting them would add an entry and drop FL's redo.
UNRECORDED = {"mixer.set": ("mute", "solo", "arm", "enabled", "name", "color"),
              "playlist.set": ("name", "color", "mute", "solo", "selected"),
              "patterns.set": ("name", "color", "length"),
              "mixer.eq": ("gain", "freq", "bw")}


def _inverse(name, r):
    keys = [k for k in UNRECORDED.get(name, ()) if k in r]
    if name == "mixer.set" and keys:
        at = {"track": _track(r)}
        old = track_state(at["track"])
    elif name == "playlist.set" and keys:
        at = {"track": _pl_track(r)}
        old = _pl_state(at["track"])
    elif name == "patterns.set" and keys:
        at = {"pattern": int(_need(r, "pattern"))}
        old = op_patterns_set(at)
    elif name == "mixer.eq" and keys:
        at = {"track": _track(r), "band": int(_need(r, "band"))}
        old = {"gain": mixer.getEqGain(at["track"], at["band"]), "freq": mixer.getEqFrequency(at["track"], at["band"]),
               "bw": mixer.getEqBandwidth(at["track"], at["band"])}
    elif name == "mixer.route":  # FL's undo doesn't record routing
        at = {"track": _track(r), "to": _track(r, "to")}
        was = bool(mixer.getRouteSendActive(at["track"], at["to"]))
        old = {"on": was}
        new = {"on": bool(r.get("on", True))}
        if was:
            old["level"] = _route_level(at["track"], at["to"])
        if "level" in r:
            new["level"] = r["level"]
        return dict(at, op=name, **old), dict(at, op=name, **new)
    elif name == "plugins.set":
        idx, slot, g, _ = _target(r)
        k = _param(r, idx, slot, g)
        at = dict({"channel": idx} if slot == -1 else {"track": idx, "slot": slot}, param=k)
        keys, old = ["value"], {"value": plugins.getParamValue(k, idx, slot, g)}
    elif name == "channels.steps":
        cur = patterns.patternNumber()
        at = {"channel": _channel(r), "start": int(r.get("start", 0)), "pattern": int(r.get("pattern", cur))}
        keys = ["steps"]
        if at["pattern"] != cur:
            patterns.jumpToPattern(at["pattern"])
        try:
            old = {"steps": [channels.getGridBit(at["channel"], at["start"] + n, True)
                             for n in range(len(_need(r, "steps")))]}
        finally:
            if at["pattern"] != cur:
                patterns.jumpToPattern(cur)
    else:
        return None
    return dict(at, op=name, **{k: old[k] for k in keys}), dict(at, op=name, **{k: r[k] for k in keys})


def _replay(reqs):
    for q in reqs:
        OPS[q["op"]](q)


def checkpoint(name, r=None):
    """Called by the script before each request (not for ones with "undo": false)."""
    if general is None or not name or name in NO_MARK or name.endswith(READ_SUFFIXES) or name.startswith("transport."):
        return
    inv = _inverse(name, r or {})
    p = _place()
    marks = UNDO["marks"]
    del marks[UNDO["cur"]:]  # FL drops its undone entries on this change: so do we
    if marks and marks[-1][0] == p and marks[-1][3] is None:  # the op before changed nothing: this one's mark now
        marks[-1] = (p, name, marks[-1][2], inv)
    else:
        marks.append((p, name, UNDO["age"], inv))
        UNDO["made"] = UNDO.get("made", 0) + 1  # marks ever made: a client's "how many to undo" is a difference
    del marks[:-500]
    UNDO["cur"] = len(marks)


def undo_reset():
    UNDO.update(marks=[], cur=0, age=0, seen=None)


def _go(mark):
    place, _, age, _ = mark
    pos, count = _look()
    level = pos - place
    if level < 0:
        level += count
    if not 0 <= level < count or UNDO["age"] - age >= count:
        raise OpError("FL's undo history doesn't reach that far back any more")
    general.restoreUndoLevel(level)
    return level


@op("undo")
def op_undo(r):
    """Undo the last flbridge op that changed the project, with FL's own undo (so what you changed in FL since
    is undone too); n= ops at once. Again goes further back; `redo` forward. eval and transport ops don't
    count, and opening a project clears the list."""
    n = int(r.get("n", 1))
    if UNDO["cur"] < n:
        raise OpError("nothing of flbridge's to undo" if not UNDO["cur"] else
                      "only %d flbridge op(s) to undo" % UNDO["cur"])
    at = UNDO["cur"] - n
    level = _go(UNDO["marks"][at])
    _replay([m[3][0] for m in reversed(UNDO["marks"][at:UNDO["cur"]]) if m[3]])
    UNDO["cur"] = at
    return {"undone": [m[1] for m in UNDO["marks"][at:at + n]], "level": level, "left": at}


@op("redo")
def op_redo(r):
    """Redo what `undo` undid (n= ops at once)."""
    marks, n = UNDO["marks"], int(r.get("n", 1))
    if UNDO["cur"] + n > len(marks):
        raise OpError("nothing to redo" if UNDO["cur"] == len(marks) else "only %d op(s) to redo" % (len(marks) - UNDO["cur"]))
    at = UNDO["cur"] + n
    level = _go(marks[at]) if at < len(marks) else general.restoreUndoLevel(0) or 0
    _replay([m[3][1] for m in marks[at - n:at] if m[3]])
    done, UNDO["cur"] = [m[1] for m in marks[at - n:at]], at
    return {"redone": done, "level": level, "left": len(marks) - at}


@op("undo.list")
def op_undo_list(r):
    """flbridge's undo marks, oldest first: op names, done ones then undone ones (redo)."""
    return {"done": [m[1] for m in UNDO["marks"][:UNDO["cur"]]], "undone": [m[1] for m in UNDO["marks"][UNDO["cur"]:]],
            "made": UNDO.get("made", 0)}


@op("undo.record")
def op_undo_record(r):
    """Add an undo step for a change FL's history doesn't record, made by requests sent with "undo": false
    (e.g. `flbridge params set`, which searches for the value): name=, back= (the request that undoes it),
    again= (the one that redoes it). Both run as ops; give each its target and values."""
    back, again = dict(_need(r, "back")), dict(_need(r, "again"))
    name = str(r.get("name", back.get("op", "")))
    back.setdefault("op", name)
    again.setdefault("op", name)
    for q in (back, again):
        if q["op"] not in OPS:
            raise OpError("unknown op %r" % q["op"])
    p = _place()
    marks = UNDO["marks"]
    del marks[UNDO["cur"]:]
    marks.append((p, name, UNDO["age"], (back, again)))
    del marks[:-500]
    UNDO["cur"] = len(marks)
    UNDO["made"] = UNDO.get("made", 0) + 1
    return {"steps": UNDO["cur"]}
