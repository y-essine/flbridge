# name=flbridge
# url=https://github.com/y-essine/flbridge
"""flbridge controller script (spike): commands arrive as SysEx on the flbridge MIDI port.

Frame: F0 7D 46 42 <ver> <type> <ASCII JSON> F7. JSON is dumped with ensure_ascii, so every byte is
7-bit and no base64 is needed. Payloads over CHUNK chars travel as TYPE_CHUNK frames.

The spike measures how FL calls us: which callbacks fire (FL 2026 is reported to never call OnIdle for
controller scripts), on which thread, and how fast a request comes back in each serving mode:
  "idle":   OnSysEx queues, OnIdle answers (main thread; what fl-studio-agent does to avoid a deadlock)
  "wake":   OnSysEx queues, a wake CC (OnMidiMsg) answers
  "direct": OnSysEx answers immediately
"""

import json

try:
    import device, general, midi, mixer, channels, plugins, patterns, transport, ui, playlist  # noqa: E401
except ImportError:  # outside FL (tests)
    device = general = midi = mixer = channels = plugins = patterns = transport = ui = playlist = None

try:
    from time import perf_counter as _clock
except Exception:  # pragma: no cover
    _clock = None

try:
    from _thread import get_ident as _tid
except Exception:
    _tid = None

VERSION = "0.0.1-spike"
MAGIC = (0x7D, 0x46, 0x42)  # 0x7D = non-commercial manufacturer ID, then "FB"
PROTO = 1
T_REQ, T_RES, T_EVT, T_CHUNK = 1, 2, 3, 4
CHUNK = 240  # JSON chars per chunk frame (frame stays under 256 bytes)
WAKE_CC = 119  # on MIDI channel 16, like geezoria's wake

stats = {"idle": 0, "sysex": 0, "midimsg": 0, "served": 0, "bad": 0, "threads": {}}
mode = ["idle"]
inbox = []
chunks = {}


def _now():
    return _clock() if _clock else 0.0


def _note_thread(cb):
    if _tid is not None:
        stats["threads"].setdefault(cb, []).append(_tid()) if len(stats["threads"].get(cb, [])) < 3 else None


def encode(ftype, obj):
    text = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    if len(text) <= CHUNK:
        return [bytes([0xF0, *MAGIC, PROTO, ftype]) + text.encode("ascii") + b"\xf7"]
    parts = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)]
    mid = obj.get("id", 0)
    out = []
    for seq, part in enumerate(parts):
        env = json.dumps({"id": mid, "t": ftype, "seq": seq, "of": len(parts), "d": part},
                         separators=(",", ":"), ensure_ascii=True)
        out.append(bytes([0xF0, *MAGIC, PROTO, T_CHUNK]) + env.encode("ascii") + b"\xf7")
    return out


def decode(raw):
    b = bytes(raw)
    if len(b) < 7 or b[0] != 0xF0 or b[-1] != 0xF7 or tuple(b[1:4]) != MAGIC or b[4] != PROTO:
        return None
    ftype, obj = b[5], json.loads(b[6:-1].decode("ascii"))
    if ftype != T_CHUNK:
        return ftype, obj
    parts = chunks.setdefault(obj["id"], {})
    parts[obj["seq"]] = obj["d"]
    if len(parts) < obj["of"]:
        return None
    del chunks[obj["id"]]
    return obj["t"], json.loads("".join(parts[i] for i in range(obj["of"])))


def send(ftype, obj):
    if device is None:
        return
    for frame in encode(ftype, obj):
        device.midiOutSysex(frame)


def event(name, **fields):
    fields["ev"] = name
    send(T_EVT, fields)


# ---------------------------------------------------------------- ops

def _probe():
    found = {}
    for name in ("_thread", "threading", "socket", "_socket", "select", "mmap", "ctypes", "time", "os",
                 "struct", "array", "zlib", "base64", "datetime", "queue", "msvcrt", "_winapi"):
        try:
            __import__(name)
            found[name] = True
        except BaseException as e:  # noqa: BLE001 - FL's sandbox raises odd things
            found[name] = "%s: %s" % (type(e).__name__, e)
    import sys
    return {"python": sys.version, "modules": found, "path": list(sys.path)}


def _hello():
    info = {"script": VERSION, "mode": mode[0]}
    try:
        info.update(api=general.getVersion(), fl=ui.getVersion(), tempo=mixer.getCurrentTempo(),
                    ppq=general.getRecPPQ(), port=device.getPortNumber(), name=device.getName())
    except Exception as e:  # noqa: BLE001
        info["err"] = repr(e)
    return info


EVAL_NS = {}


def op_eval(req):
    """Research only: run Python inside FL's controller interpreter. Result = value of `_`."""
    ns = EVAL_NS
    ns.update(device=device, general=general, midi=midi, mixer=mixer, channels=channels, plugins=plugins,
              patterns=patterns, transport=transport, ui=ui, playlist=playlist, stats=stats)
    ns.pop("_", None)
    exec(req["src"], ns)
    return ns.get("_")


OPS = {
    "ping": lambda r: {"t": r.get("t")},
    "hello": lambda r: _hello(),
    "stats": lambda r: stats,
    "probe": lambda r: _probe(),
    "mode": lambda r: (mode.__setitem__(0, r["mode"]) or {"mode": mode[0]}),
    "eval": op_eval,
    "echo": lambda r: {"data": r.get("data")},
}


def serve(req, via):
    rid = req.get("id", 0)
    try:
        fn = OPS.get(req.get("op"))
        if fn is None:
            res = {"id": rid, "ok": False, "err": "unknown op %r" % req.get("op")}
        else:
            res = {"id": rid, "ok": True, "ret": fn(req)}
    except Exception as e:  # noqa: BLE001
        res = {"id": rid, "ok": False, "err": "%s: %s" % (type(e).__name__, e)}
    res["via"] = via
    stats["served"] += 1
    send(T_RES, res)


def drain(via):
    while inbox:
        serve(inbox.pop(0), via)


# ---------------------------------------------------------------- FL callbacks

def OnInit():
    event("hello", **_hello())


def OnDeInit():
    event("bye")


def OnSysEx(ev):
    stats["sysex"] += 1
    _note_thread("OnSysEx")
    try:
        got = decode(ev.sysex)
    except Exception:  # noqa: BLE001
        stats["bad"] += 1
        return
    if got is None:
        return
    ev.handled = True
    ftype, req = got
    if ftype != T_REQ:
        return
    if mode[0] == "direct" or req.get("op") == "mode":
        serve(req, "OnSysEx")
    else:
        inbox.append(req)


def OnMidiMsg(ev):
    stats["midimsg"] += 1
    _note_thread("OnMidiMsg")
    if ev.status == 0xBF and ev.data1 == WAKE_CC:  # CC on channel 16
        ev.handled = True
        drain("OnMidiMsg")


def OnIdle():
    stats["idle"] += 1
    if stats["idle"] <= 3:
        _note_thread("OnIdle")
    drain("OnIdle")
