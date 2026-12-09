"""Listening without sound: play part of the song with the Master fader down and measure it.

The flbridge plugin sits on Master before the fader, so it hears the full mix while nothing reaches the speakers.
It records one frame per 100 ms of audio (K-weighted power, RMS and peak per side, 20 bands); meanwhile FL's own
insert meters are read ~10 times a second. Afterwards the frames give loudness as BS.1770 / EBU R128 defines it
(momentary 400 ms, short-term 3 s, integrated with gating, loudness range), per-section levels, the spectral
balance, and how loud each insert (and each reverb or delay return) sits against the mix.

The fader always comes back: in a `finally`, and from a note in ~/.cache/flbridge if the process died mid-way.
Sample peaks only (no oversampled true peak), so allow ~0.5 dB.
"""

from __future__ import annotations

import json
import math
import struct
import time
from pathlib import Path

from . import client
from .install import default_prefix, hardware_dir

RESTORE = Path.home() / ".cache/flbridge/listen.restore"
LAST_TAKE = Path.home() / ".cache/flbridge/last_listen.json"  # `flbridge listen --again` re-analyses it
FRAME_VALUES = 25
BAND_LO, BAND_HI, BANDS = 40.0, 16000.0, 20
BAND_FREQS = [BAND_LO * (BAND_HI / BAND_LO) ** (i / (BANDS - 1)) for i in range(BANDS)]
REGIONS = (("sub", 40, 60), ("low", 60, 250), ("low-mid", 250, 800), ("mid", 800, 2500), ("high-mid", 2500, 6000),
           ("air", 6000, 16001))
FX_WORDS = ("reverb", "reeverb", "delay", "convolver", "verb", "echo")


class ListenError(Exception):
    pass


def _ev(src: str):
    r = client.call("eval", src="_=" + src)
    if not r.get("ok"):
        raise ListenError(f"FL: {r.get('err')}")
    return r.get("ret")


def _call(op: str, **args) -> dict:
    r = client.call(op, **args)
    if not r.get("ok"):
        raise ListenError(f"{op}: {r.get('err')}")
    return r.get("ret", r)


def db(x: float, floor: float = -120.0) -> float:
    return 10 * math.log10(x) if x > 1e-12 else floor


def db_amp(x: float) -> float:
    return 20 * math.log10(x) if x > 1e-6 else -120.0


def restore_pending() -> None:
    """Bring the Master fader back if an earlier listen died before it could."""
    if RESTORE.exists():
        try:
            vol = float(json.loads(RESTORE.read_text())["volume"])
            _ev(f"mixer.setTrackVolume(0, {vol})")
        finally:
            RESTORE.unlink(missing_ok=True)


# ------------------------------------------------------------------ the session

def record(start_bar: float = 1, bars: float | None = None, poll: float = 0.1, tail: float = 3.0,
           mode: str = "song") -> dict:
    """Play from start_bar for `bars` bars (default: to the end of the song) in song mode, silently, then stop and
    keep listening for `tail` seconds (FL keeps running the effects: reverb and delay tails ring out).
    mode="pattern": the current pattern, looped, from its start (bars default: twice its length); "auto": the mode
    FL is in (what Play would play). Returns the raw take: frames, insert peaks over time, track names and
    effects, tempo."""
    restore_pending()
    state = _call("transport.get")
    bpm = float(state["tempo"])
    # read the mode from FL itself: the mirror can be stale (a mode set by eval), and a wrong guess flips it
    was_song, pos = bool(_ev("transport.getLoopMode()")), float(_ev("transport.getSongPos()"))
    song = mode == "song" or (mode == "auto" and was_song)
    if song:
        song_bars = float(_ev("transport.getSongLength(midi.SONGLENGTH_BARS)"))
        if bars is None:
            bars = max(1.0, song_bars - (start_bar - 1))
    else:
        start_bar = 1
        if bars is None:
            steps = float(_ev("patterns.getPatternLength(patterns.patternNumber())"))
            bars = max(2.0, 2 * steps / 16.0)
    seconds = bars * 240.0 / bpm  # 4/4
    tracks = _inserts()
    vol = float(_ev("mixer.getTrackVolume(0)"))
    RESTORE.parent.mkdir(parents=True, exist_ok=True)
    RESTORE.write_text(json.dumps({"volume": vol}))
    peaks: list[tuple[float, dict]] = []
    try:
        _ev("transport.stop()")
        _ev("mixer.setTrackVolume(0, 0.0)")
        if was_song != song:
            _ev("transport.setLoopMode()")
        if song:
            _call("transport.seek", bars=start_bar)
        else:
            _ev("transport.setSongPos(0)")
        where = f"bars {start_bar:g}-{start_bar + bars:g}" if song else f"the pattern, {bars:g} bars"
        client.request({"local": "log", "text": f"listen: {where}, master fader down"})
        _call("listen.rec", action="start")
        _ev("transport.start()")
        t0 = time.monotonic()
        while (t := time.monotonic() - t0) < seconds:
            p = _call("mixer.peaks", tracks=list(tracks))["peaks"]
            peaks.append((t, {int(k): v for k, v in p.items()}))
            time.sleep(max(0.0, poll - (time.monotonic() - t0 - t)))
        _ev("transport.stop()")
        time.sleep(tail)
        n = _call("listen.rec", action="stop")["frames"]
    finally:
        try:
            _ev("transport.stop()")
        finally:
            for _ in range(5):  # put the fader back, and check it took
                _ev(f"mixer.setTrackVolume(0, {vol})")
                if abs(float(_ev("mixer.getTrackVolume(0)")) - vol) < 0.01:
                    break
                time.sleep(0.2)
            RESTORE.unlink(missing_ok=True)
            if bool(_ev("transport.getLoopMode()")) != was_song:
                _ev("transport.setLoopMode()")
            _ev(f"transport.setSongPos({pos})")
    rate, frame_len, frames = read_frames(hardware_dir(default_prefix()) / "listen.bin")
    if len(frames) != n:
        raise ListenError(f"listen.bin has {len(frames)} frames, the plugin said {n}")
    played = int(round(seconds * rate / frame_len))
    take = {"start_bar": start_bar, "bars": bars, "bpm": bpm, "rate": rate, "frame_s": frame_len / rate,
            "frames": frames[:played], "tail": frames[played:], "peaks": peaks, "tracks": tracks}
    LAST_TAKE.write_text(json.dumps(take))
    return take


def last_take() -> dict:
    take = json.loads(LAST_TAKE.read_text())
    take["tracks"] = {int(k): v for k, v in take["tracks"].items()}
    take["peaks"] = [(t, {int(k): v for k, v in p.items()}) for t, p in take["peaks"]]
    return take


def _inserts() -> dict[int, dict]:
    """The inserts in use (renamed, or with effects), with their effect names."""
    rows = _ev("[(t, mixer.getTrackName(t), [plugins.getPluginName(t, s) for s in range(10) "
               "if mixer.isTrackPluginValid(t, s)]) for t in range(1, mixer.trackCount() - 1)]")
    out = {}
    for t, name, fx in rows:
        fx = [f for f in fx if f != "flbridge"]
        if name != f"Insert {t}" or fx:
            is_fx = any(w in (name + " " + " ".join(fx)).lower() for w in FX_WORDS)
            out[t] = {"name": name, "effects": fx, "return": is_fx}
    return out


def read_frames(path: Path) -> tuple[float, int, list[list[float]]]:
    data = path.read_bytes()
    magic, rate, frame_len, n = struct.unpack("<4i", data[:16])
    if magic != 0x314C4246:
        raise ListenError(f"{path} isn't a listen file")
    vals = struct.unpack(f"<{n * FRAME_VALUES}f", data[16:16 + 4 * n * FRAME_VALUES])
    return float(rate), frame_len, [list(vals[i * FRAME_VALUES:(i + 1) * FRAME_VALUES]) for i in range(n)]


# ------------------------------------------------------------------ analysis

def lufs(power: float) -> float:
    return -0.691 + db(power)


def integrated(kpow: list[float]) -> float:
    """BS.1770-4: 400 ms blocks every 100 ms, absolute gate -70 LUFS, relative gate -10 LU."""
    blocks = [sum(kpow[i:i + 4]) / 4 for i in range(0, len(kpow) - 3)]
    blocks = [b for b in blocks if lufs(b) > -70]
    if not blocks:
        return -120.0
    rel = lufs(sum(blocks) / len(blocks)) - 10
    gated = [b for b in blocks if lufs(b) > rel]
    return lufs(sum(gated) / len(gated)) if gated else -120.0


def loudness_range(kpow: list[float]) -> float:
    """EBU Tech 3342: short-term (3 s) loudness, gated at -70 LUFS and -20 LU, 10th to 95th percentile."""
    st = [lufs(sum(kpow[i:i + 30]) / 30) for i in range(0, len(kpow) - 29)]
    st = [x for x in st if x > -70]
    if not st:
        return 0.0
    rel = lufs(sum(10 ** ((x + 0.691) / 10) for x in st) / len(st)) - 20
    st = sorted(x for x in st if x > rel)
    if len(st) < 2:
        return 0.0
    pick = lambda q: st[min(len(st) - 1, int(round(q * (len(st) - 1))))]  # noqa: E731
    return pick(0.95) - pick(0.10)


def analyse(take: dict, section_bars: int = 4) -> dict:
    frames, fs = take["frames"], take["frame_s"]
    if not frames:
        raise ListenError("no audio frames recorded (is the flbridge plugin on Master?)")
    bar_s = 240.0 / take["bpm"]
    kpow = [f[0] for f in frames]
    momentary = [lufs(sum(kpow[i:i + 4]) / 4) for i in range(0, max(1, len(kpow) - 3))]
    short = [lufs(sum(kpow[i:i + 30]) / 30) for i in range(0, max(1, len(kpow) - 29))]
    peak = max(max(f[3], f[4]) for f in frames)
    ms = [sum(f[1] for f in frames) / len(frames), sum(f[2] for f in frames) / len(frames)]
    loud = [f for f in frames if lufs(f[0]) > -60] or frames

    # spectrum: power average over the frames with sound, per band, relative to the loudest band
    band_pow = [sum(f[5 + b] for f in loud) / len(loud) for b in range(BANDS)]
    top = max(db(p) for p in band_pow)
    spectrum = [{"hz": round(BAND_FREQS[b]), "db": round(db(band_pow[b]) - top, 1)} for b in range(BANDS)]
    regions = {}
    for name, lo, hi in REGIONS:
        sel = [band_pow[b] for b in range(BANDS) if lo <= BAND_FREQS[b] < hi]
        regions[name] = round(db(sum(sel) / len(sel)) - top, 1) if sel else None

    # sections of N bars
    sections = []
    per = int(round(section_bars * bar_s / fs))
    for i in range(0, len(frames), max(1, per)):
        chunk = frames[i:i + per]
        if len(chunk) < 4:
            break
        b0 = take["start_bar"] + i * fs / bar_s
        sections.append({"bars": f"{round(b0, 1):g}-{round(b0 + len(chunk) * fs / bar_s, 1):g}",
                         "lufs": round(integrated([f[0] for f in chunk]), 1),
                         "peak": round(db_amp(max(max(f[3], f[4]) for f in chunk)), 1)})

    # inserts: FL's peak meters while the mix plays, against the mix's own peaks around the same moment. FL's
    # meters hold and fall back slowly, and the reads lag the audio a little: take the mix's highest peak over
    # the 300 ms before the read (and the frame after), else an insert reads louder than the mix it feeds
    def mix_peak_at(t: float) -> float:
        i = int(t / fs)
        window = frames[max(0, i - 3):min(len(frames), i + 2)] or frames[-1:]
        return max(max(f[3], f[4]) for f in window)

    mix_ref = [db_amp(mix_peak_at(t)) for t, _ in take["peaks"]]
    inserts = []
    for t, info in take["tracks"].items():
        vals = [db_amp(max(p[t])) for _, p in take["peaks"] if t in p]
        rel = [v - m for v, m in zip(vals, mix_ref) if v > -60 and m > -60]
        heard = [v for v in vals if v > -60]
        inserts.append({"track": t, "name": info["name"], "effects": info["effects"], "return": info["return"],
                        "peak": round(max(vals), 1) if vals else None,
                        "level": round(_power_mean(heard), 1) if heard else None,
                        "vs_mix": round(_power_mean(rel), 1) if rel else None,
                        "active": round(len(heard) / len(vals), 2) if vals else 0.0})
    inserts.sort(key=lambda x: -(x["level"] if x["level"] is not None else -999))

    return {
        "bars": f"{take['start_bar']:g}-{take['start_bar'] + take['bars']:g}", "bpm": take["bpm"],
        "seconds": round(len(frames) * fs, 1),
        "loudness": {"integrated": round(integrated(kpow), 1), "range": round(loudness_range(kpow), 1),
                     "momentary_max": round(max(momentary), 1), "short_term_max": round(max(short), 1),
                     "peak": round(db_amp(peak), 1),
                     "rms": [round(db(ms[0]), 1), round(db(ms[1]), 1)],
                     "crest": round(db_amp(peak) - db(max(ms)), 1),
                     "balance_lr": round(db(ms[0]) - db(ms[1]), 1),
                     "clipped_frames": sum(1 for f in frames if max(f[3], f[4]) >= 0.999)},
        "sections": sections, "spectrum": spectrum, "regions": regions, "inserts": inserts,
        "tail": ring_out(frames, take.get("tail") or [], fs),
        "notes": _notes(frames, kpow, peak, ms, regions, inserts),
    }


def ring_out(frames: list, tail: list, fs: float) -> dict | None:
    """After the stop: how the level falls (from the last 400 ms played) and when it reaches -20, -40 and -60 dB.
    A reverb's RT60 shows as the -60 time, if the song ended on sound (a stop on silence gives nothing)."""
    if len(tail) < 5 or len(frames) < 4:
        return None
    start = lufs(sum(f[0] for f in frames[-4:]) / 4)
    if start < -50:
        return {"start": round(start, 1), "note": "the take ended on near silence"}
    lv = [lufs(f[0]) for f in tail]
    hit = {}
    for drop in (20, 40, 60):
        i = next((k for k, v in enumerate(lv) if v <= start - drop), None)
        hit[f"t{drop}"] = round((i + 1) * fs, 1) if i is not None else None
    return {"start": round(start, 1), "end": round(lv[-1], 1), "seconds": round(len(tail) * fs, 1), **hit}


def _power_mean(dbs: list[float]) -> float:
    return 10 * math.log10(sum(10 ** (d / 10) for d in dbs) / len(dbs))


def _notes(frames, kpow, peak, ms, regions, inserts) -> list[str]:
    """Rules of thumb, worded as observations: a starting point for judgment, not verdicts."""
    out = []
    i = integrated(kpow)
    if peak >= 0.999:
        out.append(f"clipping: {sum(1 for f in frames if max(f[3], f[4]) >= 0.999)} frames at 0 dBFS")
    elif db_amp(peak) > -1:
        out.append(f"peaks reach {db_amp(peak):.1f} dBFS: under -1 leaves room for encoding")
    if i > -9:
        out.append(f"very loud ({i:.1f} LUFS): streaming turns it down to about -14")
    elif i < -20:
        out.append(f"quiet ({i:.1f} LUFS): fine for a draft, a master usually sits -16..-9")
    bal = db(ms[0]) - db(ms[1])
    if abs(bal) > 1.5:
        out.append(f"leans {'left' if bal > 0 else 'right'} by {abs(bal):.1f} dB")
    if regions.get("sub") is not None and regions["sub"] > -3:
        out.append("sub (40-60 Hz) is about as strong as the loudest band: check it on small speakers")
    if regions.get("air") is not None and regions["air"] < -30:
        out.append("little above 6 kHz: dull, or deliberately dark (lo-fi, 90s)")
    if regions.get("low-mid") is not None and regions.get("mid") is not None and regions["low-mid"] - regions["mid"] > 9:
        out.append("low-mids well above the mids: can sound muddy")
    for x in inserts:
        if x["return"] and x["vs_mix"] is not None:
            v = x["vs_mix"]
            feel = "subtle" if v < -18 else "present" if v < -8 else "wet, close to the dry mix"
            out.append(f"{x['name']} ({', '.join(x['effects']) or 'return'}): {v:.1f} dB under the mix peaks, {feel}")
    return out


def report(a: dict) -> str:
    L = a["loudness"]
    lines = [f"bars {a['bars']} at {a['bpm']:g} bpm, {a['seconds']} s",
             f"loudness  {L['integrated']} LUFS integrated, range {L['range']} LU, short-term max "
             f"{L['short_term_max']}, momentary max {L['momentary_max']}",
             f"peak      {L['peak']} dBFS, rms L/R {L['rms'][0]} / {L['rms'][1]} dB, crest {L['crest']} dB"
             + (f", {L['clipped_frames']} clipped frames" if L["clipped_frames"] else ""),
             "", "sections  " + "   ".join(f"{s['bars']}: {s['lufs']} LUFS" for s in a["sections"]),
             "", "spectrum  " + "  ".join(f"{k} {v:+.0f}" for k, v in a["regions"].items() if v is not None)
             + "  (dB vs the loudest band)",
             "", "inserts (level = their peak meter while sounding; vs mix = against the mix's peaks)"]
    for x in a["inserts"]:
        if x["level"] is None:
            lines.append(f"  {x['track']:>3} {x['name'][:18]:<18} silent")
            continue
        fx = f"  [{', '.join(x['effects'])}]" if x["effects"] else ""
        lines.append(f"  {x['track']:>3} {x['name'][:18]:<18} {x['level']:>6.1f} dB  vs mix {x['vs_mix'] if x['vs_mix'] is not None else '-':>6}"
                     f"  sounding {int(x['active'] * 100):>3}%{fx}")
    t = a.get("tail")
    if t and "t20" in t:
        drops = ", ".join(f"-{d} dB at {t[f't{d}']} s" if t[f"t{d}"] is not None else f"not -{d} dB" for d in (20, 40, 60))
        lines += ["", f"ring-out  from {t['start']} LUFS: {drops} (of {t['seconds']} s)"]
    if a["notes"]:
        lines += ["", "notes"] + [f"  - {n}" for n in a["notes"]]
    return "\n".join(lines)
