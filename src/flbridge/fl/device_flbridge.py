# name=flbridge
# url=https://github.com/y-essine/flbridge
"""flbridge controller script: the daemon's requests arrive as SysEx on the flbridge MIDI port.

Installed by `flbridge install` into FL's Settings/Hardware/flbridge/ along with flbridge_ops.py and
flbridge_wire.py (a copy of src/flbridge/wire.py). Measured on FL 26.1.7 (docs/spike.md):
- OnSysEx runs on FL's MIDI thread and the API works there: requests are served straight from it (~0.4 ms).
  A request with "main": true is queued and served from OnIdle on the main thread (~50 ms tick).
- OnIdle fires about every 50 ms: changes FL reports (OnDirtyMixerTrack, OnDirtyChannel, OnRefresh) are
  collected and the changed state is pushed to the daemon from there, as {"ev": "state", "d": {...}}.
"""

try:
    import device, general, midi, mixer, channels, plugins, patterns, transport, ui, playlist  # noqa: E401
except ImportError:  # outside FL (fake_fl, tests)
    device = general = midi = mixer = channels = plugins = patterns = transport = ui = playlist = None

try:
    import flbridge_wire as wire  # installed copy
except ImportError:
    from flbridge import wire  # running from the repo (fake_fl)

import flbridge_ops as ops

try:
    import importlib
    importlib.reload(wire)
    importlib.reload(ops)  # FL's "reload script" doesn't re-import helper modules
except Exception:  # noqa: BLE001
    pass

try:
    from _thread import allocate_lock
except Exception:  # pragma: no cover
    allocate_lock = None

try:
    from time import time as _time
except Exception:  # pragma: no cover
    def _time():
        return 0.0

VERSION = "0.1.0"
INSTANCE = "%x" % int(_time() * 1000)  # changes each time FL (re)loads the script: the daemon re-syncs


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


lock = allocate_lock() if allocate_lock else _NoLock()  # OnSysEx (MIDI thread) and OnIdle (main) both send
stats = {"idle": 0, "sysex": 0, "served": 0, "bad": 0, "events": 0, "unsafe": 0}
main_queue = []
watching = [False]
dirty = {"transport": False, "project": False, "patterns": False, "mixer": set(), "channels": set(),
         "mixer_all": False, "channels_all": False}
cache = {}  # what the daemon has been told: key -> state
recheck = {}  # ("mixer"|"channels", index) -> idle ticks left: some writes reach FL's state ~30 ms late
RECHECK_TICKS = 4


def _write(frame):
    if device is not None:
        device.midiOutSysex(frame)


outbox = wire.Outbox(_write, tag=INSTANCE + ".")
inbox = wire.Inbox(_write)


def send(ftype, obj):
    with lock:
        outbox.send(ftype, obj)


def event(name, **fields):
    fields["ev"] = name
    stats["events"] += 1
    send(wire.T_EVT, fields)


# ---------------------------------------------------------------- built-in ops

def _hello(r=None):
    info = {"script": VERSION, "proto": wire.PROTO, "instance": INSTANCE, "watching": watching[0]}
    try:
        info.update(api=general.getVersion(), fl=ui.getVersion(), ppq=general.getRecPPQ(),
                    port=device.getPortNumber(), name=device.getName())
    except Exception as e:  # noqa: BLE001
        info["err"] = repr(e)
    return info


def _probe(r):
    found = {}
    for name in ("_thread", "threading", "socket", "select", "ctypes", "time", "os", "importlib", "random"):
        try:
            __import__(name)
            found[name] = True
        except BaseException as e:  # noqa: BLE001 - FL's sandbox raises odd things
            found[name] = "%s: %s" % (type(e).__name__, e)
    import sys
    return {"python": sys.version, "modules": found}


def _watch(r):
    """Start/stop pushing state changes (on= true|false). Starting returns the full snapshot that later
    changes are relative to: the daemon's mirror."""
    watching[0] = bool(r.get("on", True))
    cache.clear()
    for key in ("mixer", "channels"):
        dirty[key].clear()
    if not watching[0]:
        return {"watching": False}
    snap = ops.snapshot()
    _seed_cache(snap)
    return {"watching": True, "snapshot": snap}


EVAL_NS = {}


def _eval(r):
    """Run Python in FL's controller interpreter; the result is the value of `_`."""
    ns = EVAL_NS
    ns.update(device=device, general=general, midi=midi, mixer=mixer, channels=channels, plugins=plugins,
              patterns=patterns, transport=transport, ui=ui, playlist=playlist, ops=ops, stats=stats)
    ns.pop("_", None)
    exec(r["src"], ns)
    return ns.get("_")


def _ops_list(r):
    """This list."""
    return {name: (fn.__doc__ or "").strip() for name, fn in sorted(ALL_OPS.items())}


def _reload(r):
    """Re-import flbridge_ops.py after `flbridge update-script` (changes to this file need FL's own reload)."""
    import importlib
    importlib.reload(ops)
    for name in [n for n, f in ALL_OPS.items() if getattr(f, "__module__", "") == ops.__name__]:
        del ALL_OPS[name]
    ALL_OPS.update(ops.OPS)
    return sorted(ops.OPS)


def _batch(r):
    """Run ops=[{op, ...}, ...] in order in one round trip; each result is {ok, ret|err}."""
    return [_run(sub) for sub in r.get("ops", [])]


ALL_OPS = {
    "ping": lambda r: {"t": r.get("t")},
    "echo": lambda r: {"data": r.get("data")},
    "hello": _hello,
    "stats": lambda r: dict(stats, main_queue=len(main_queue), sending=len(outbox.pending), resent=outbox.resent,
                            dropped=outbox.dropped, receiving=len(inbox.partial)),
    "probe": _probe,
    "watch": _watch,
    "eval": _eval,
    "ops": _ops_list,
    "batch": _batch,
    "reload": _reload,
}
ALL_OPS.update(ops.OPS)
for _name, _doc in (("ping", "Round trip test: returns t=."), ("echo", "Returns data= (size tests)."),
                    ("hello", "Script and FL versions, instance id."), ("stats", "Script counters."),
                    ("probe", "Python modules available in FL."), ("eval", _eval.__doc__)):
    try:
        ALL_OPS[_name].__doc__ = _doc
    except AttributeError:
        pass


def _run(req):
    fn = ALL_OPS.get(req.get("op"))
    if fn is None:
        return {"ok": False, "err": "unknown op %r" % req.get("op")}
    try:
        return {"ok": True, "ret": fn(req)}
    except ops.OpError as e:
        return {"ok": False, "err": str(e)}
    except Exception as e:  # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        res = {"ok": False, "err": msg}
        if "unsafe" in msg.lower():
            res["unsafe"] = True
            stats["unsafe"] += 1
        return res


def _touched(req):
    """After a write, look at what it touched for the next few idle ticks (FL applies some changes late)."""
    op = req.get("op") or ""
    if op == "batch":
        for sub in req.get("ops", []):
            _touched(sub)
        return
    if op.startswith("mixer.") and op not in ("mixer.list", "mixer.get"):
        for key in ("track", "to"):
            if isinstance(req.get(key), int):
                recheck[("mixer", req[key])] = RECHECK_TICKS
    elif op.startswith("channels.") and op not in ("channels.list", "channels.get") and isinstance(req.get("channel"), int):
        recheck[("channels", req["channel"])] = RECHECK_TICKS
    elif op.startswith("patterns."):
        dirty["patterns"] = True


def serve(req, via):
    if req.get("undo", True):
        try:
            ops.checkpoint(req.get("op"), req)
        except Exception:  # noqa: BLE001  never in the way of the op itself
            stats["undo_errors"] = stats.get("undo_errors", 0) + 1
    res = _run(req)
    if watching[0] and res.get("ok"):
        _touched(req)
    res["id"] = req.get("id", 0)
    res["via"] = via
    stats["served"] += 1
    send(wire.T_RES, res)


# ---------------------------------------------------------------- change tracking

def _seed_cache(snap):
    cache["transport"] = snap["transport"]
    cache["project"] = snap["project"]
    cache["patterns"] = snap["patterns"]
    cache["mixer_n"] = len(snap["mixer"])
    cache["channels_n"] = len(snap["channels"])
    for i, st in enumerate(snap["mixer"]):
        cache["m%d" % i] = st
    for i, st in enumerate(snap["channels"]):
        cache["c%d" % i] = st


def _diff_list(kind, prefix, count, all_flag, indices, reader, out):
    n = count()
    if cache.get(kind + "_n") != n:
        out[kind + "_n"] = n
        cache[kind + "_n"] = n
        all_flag = True
    changed = {}
    for i in (range(n) if all_flag else sorted(x for x in indices if 0 <= x < n)):
        st = reader(i)
        if cache.get(prefix + str(i)) != st:
            cache[prefix + str(i)] = st
            changed[str(i)] = st
    if changed:
        out[kind] = changed


def push_changes():
    for key in list(recheck):
        kind, i = key
        dirty[kind].add(i)
        recheck[key] -= 1
        if recheck[key] <= 0:
            del recheck[key]
    d = {}
    # transport is cheap and has no dirty callback for every change (tempo, play state): always compare it
    for key, reader in (("transport", ops.transport_state), ("project", ops.project_state),
                        ("patterns", ops.pattern_list)):
        if key == "transport" or dirty[key]:
            dirty[key] = False
            st = reader()
            if cache.get(key) != st:
                cache[key] = st
                d[key] = st
    if dirty["mixer_all"] or dirty["mixer"]:
        all_flag, idx = dirty["mixer_all"], set(dirty["mixer"])
        dirty["mixer_all"] = False
        dirty["mixer"].clear()
        _diff_list("mixer", "m", mixer.trackCount, all_flag, idx, ops.track_state, d)
    if dirty["channels_all"] or dirty["channels"]:
        all_flag, idx = dirty["channels_all"], set(dirty["channels"])
        dirty["channels_all"] = False
        dirty["channels"].clear()
        _diff_list("channels", "c", lambda: channels.channelCount(1), all_flag, idx, ops.channel_state, d)
    if d:
        event("state", d=d)


# ---------------------------------------------------------------- FL callbacks

def OnInit():
    event("hello", **_hello())


def OnDeInit():
    event("bye", instance=INSTANCE)


def OnSysEx(ev):
    stats["sysex"] += 1
    try:
        with lock:
            got = inbox.feed(ev.sysex)
    except Exception:  # noqa: BLE001
        stats["bad"] += 1
        return
    if got is None:
        return
    ev.handled = True
    ftype, obj = got
    if ftype == "ack":
        with lock:
            outbox.on_ack(obj)
    elif ftype == wire.T_REQ:
        if obj.get("main") or getattr(ALL_OPS.get(obj.get("op")), "main", False):
            main_queue.append(obj)
        else:
            serve(obj, "OnSysEx")


midi_seen = []  # last plain MIDI messages from the daemon (diagnostics)


def OnMidiMsg(ev):
    """Plain MIDI from the daemon (`local: midi`): leave it to FL, like a keyboard's."""
    stats["midi"] = stats.get("midi", 0) + 1
    midi_seen[:] = (midi_seen + [(ev.status, ev.data1, ev.data2, ev.midiId, ev.midiChan)])[-16:]
    ev.handled = False


def OnIdle():
    stats["idle"] += 1
    if outbox.pending:
        with lock:
            outbox.retry()
    while main_queue:
        serve(main_queue.pop(0), "OnIdle")
    if watching[0]:
        try:
            push_changes()
        except Exception as e:  # noqa: BLE001 - e.g. "operation unsafe" mid-edit: try again next tick
            stats["bad"] += 1
            stats["last_watch_err"] = repr(e)


def OnDirtyMixerTrack(index):
    if index < 0:
        dirty["mixer_all"] = True
    else:
        dirty["mixer"].add(index)


def OnDirtyChannel(index, flag):
    if index < 0 or flag in (0, 1, 2):  # CE_New, CE_Delete, CE_Replace: indices shift
        dirty["channels_all"] = True
    else:
        dirty["channels"].add(index)


def OnRefresh(flags):
    if midi is None:
        return
    if flags & (midi.HW_Dirty_Patterns | midi.HW_Dirty_Names | midi.HW_Dirty_Colors):
        dirty["patterns"] = True
    if flags & (midi.HW_Dirty_ChannelRackGroup | midi.HW_Dirty_ChannelRack):
        dirty["channels_all"] = True
    if flags & (midi.HW_Dirty_Mixer_Display | midi.HW_Dirty_Mixer_Controls | midi.HW_Dirty_Names
                | midi.HW_Dirty_Colors):
        dirty["mixer_all"] = True
    if flags & midi.HW_Dirty_Undo:
        dirty["project"] = True


def OnProjectLoad(status):
    ops.undo_reset()
    dirty.update(transport=True, project=True, patterns=True, mixer_all=True, channels_all=True)
    event("project_load", status=status)
