"""The listening analysis, on synthetic frames (no FL)."""

import math
import struct

import pytest

from flbridge import listen as ls


def frame(lufs: float, peak: float = 0.5, band: int = 8) -> list[float]:
    kpow = 10 ** ((lufs + 0.691) / 10)
    bands = [1e-9] * ls.BANDS
    bands[band] = kpow
    return [kpow, kpow / 2, kpow / 2, peak, peak] + bands


def take(frames, peaks=None, tracks=None, bpm=120.0):
    return {"start_bar": 1, "bars": len(frames) * 0.1 / 2.0, "bpm": bpm, "rate": 44100.0, "frame_s": 0.1,
            "frames": frames, "peaks": peaks or [], "tracks": tracks or {}}


def test_integrated_of_a_steady_signal_is_its_loudness():
    assert ls.integrated([frame(-18)[0]] * 50) == pytest.approx(-18, abs=0.01)


def test_gating_ignores_silence_and_quiet_parts():
    k = [frame(-14)[0]] * 50 + [frame(-80)[0]] * 50 + [frame(-40)[0]] * 50
    # the 400 ms blocks that straddle the edge into silence pass the gates and pull it down a little, as in BS.1770
    assert ls.integrated(k) == pytest.approx(-14, abs=0.2)


def test_loudness_range():
    k = [frame(-20)[0]] * 100 + [frame(-10)[0]] * 100
    assert ls.loudness_range(k) == pytest.approx(10, abs=0.5)
    assert ls.loudness_range([frame(-20)[0]] * 100) == pytest.approx(0, abs=0.01)


def test_sections_follow_bars():
    # 120 bpm: a bar is 2 s = 20 frames; 4-bar sections of 80 frames
    a = ls.analyse(take([frame(-20)] * 80 + [frame(-12)] * 80))
    assert [s["bars"] for s in a["sections"]] == ["1-5", "5-9"]
    assert [s["lufs"] for s in a["sections"]] == [pytest.approx(-20, abs=0.1), pytest.approx(-12, abs=0.1)]


def test_spectrum_is_relative_to_the_loudest_band():
    a = ls.analyse(take([frame(-14, band=3)] * 40))
    assert max(s["db"] for s in a["spectrum"]) == 0
    assert a["spectrum"][3]["db"] == 0


def test_peaks_and_clipping():
    a = ls.analyse(take([frame(-14, peak=0.5)] * 39 + [frame(-14, peak=1.0)]))
    assert a["loudness"]["peak"] == pytest.approx(0, abs=0.01)
    assert a["loudness"]["clipped_frames"] == 1
    assert any("clipping" in n for n in a["notes"])


def test_reverb_return_against_the_mix():
    frames = [frame(-14, peak=0.5)] * 40  # mix peaks at -6 dBFS
    rev = 0.5 * 10 ** (-12 / 20)  # the return peaks 12 dB under that
    peaks = [(i * 0.1, {3: [rev, rev], 4: [0.4, 0.4]}) for i in range(40)]
    tracks = {3: {"name": "Verb", "effects": ["Fruity Reeverb 2"], "return": True},
              4: {"name": "Drums", "effects": [], "return": False}}
    a = ls.analyse(take(frames, peaks, tracks))
    verb = next(x for x in a["inserts"] if x["name"] == "Verb")
    assert verb["vs_mix"] == pytest.approx(-12, abs=0.1)
    assert a["inserts"][0]["name"] == "Drums"  # loudest first
    assert any("Verb" in n and "present" in n for n in a["notes"])


def test_read_frames(tmp_path):
    rows = [frame(-14), frame(-20)]
    p = tmp_path / "listen.bin"
    p.write_bytes(struct.pack("<4i", 0x314C4246, 48000, 4800, 2)
                  + struct.pack(f"<{2 * ls.FRAME_VALUES}f", *[v for r in rows for v in r]))
    rate, flen, frames = ls.read_frames(p)
    assert (rate, flen, len(frames)) == (48000.0, 4800, 2)
    assert frames[1][0] == pytest.approx(rows[1][0], rel=1e-6)
    assert math.isclose(ls.lufs(frames[0][0]), -14, abs_tol=0.01)


def test_ring_out_times_the_decay():
    played = [frame(-14)] * 20
    tail = [frame(-14 - 10 * (i + 1)) for i in range(10)]  # 10 dB per 100 ms
    t = ls.ring_out(played, tail, 0.1)
    assert (t["t20"], t["t40"], t["t60"]) == (0.2, 0.4, 0.6)


def test_ring_out_after_silence_says_so():
    assert "silence" in ls.ring_out([frame(-90)] * 10, [frame(-90)] * 10, 0.1)["note"]
