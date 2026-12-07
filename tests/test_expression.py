"""Automation clips, the score reader and expression curves. Curves are pure; the file tests use FL projects
found in the Wine prefix (skipped without) and FL's demo projects for the clip channel template."""

import math
import struct
from pathlib import Path

import pytest

from flbridge import arrange, automation, expression as X, flfile, score
from flbridge.install import default_prefix

PROJECTS = sorted((default_prefix() / "drive_c").rglob("*.flp")) + sorted((Path.home() / "Music/FL").rglob("*.flp"))


def fake_points_event(n=2):
    head = bytes.fromhex("0100000040000000000400000003000000")
    pts = b"".join(struct.pack("<ddfI", 1.0, 0.5, 0.0, 0) for _ in range(n))
    return head + struct.pack("<I", n) + pts + b"\x01" + bytes(111)


def test_points_data_round_trip():
    v = automation.points_data([(0, 0.5), (1.5, 1.0, 0.3), (4, 0.0)], fake_points_event())
    assert len(v) == 21 + 3 * 24 + 112 and v[-112:] == fake_points_event()[-112:]
    got = automation.read_points(v)
    assert [(t, val) for t, val, _ in got] == [(0.0, 0.5), (1.5, 1.0), (4.0, 0.0)]
    assert abs(got[1][2] - 0.3) < 1e-6
    with pytest.raises(automation.AutomationError):
        automation.points_data([(2, 0), (1, 0)], fake_points_event())


def test_link_layout():
    v = automation.link(23, 0x120004)
    assert len(v) == 20 and struct.unpack("<HHIIII", v) == (0, 23, 0, 0x120004, 8, 469)


def fl26_with_arrangement():
    for p in PROJECTS:
        try:
            evs = list(flfile.events(flfile.split(p.read_bytes())[1]))
        except (ValueError, IndexError):
            continue
        if any(e == arrange.FL_VERSION and v.startswith(b"26.") for e, v in evs) and \
                any(e == arrange.ARRANGEMENT for e, _ in evs) and any(e == 64 for e, _ in evs):
            return p
    pytest.skip("no FL 26 project with channels and an arrangement")


def template():
    try:
        return automation.template()
    except automation.AutomationError:
        pytest.skip("no automation clip in FL's demo projects")


def test_clip_add_update_remove():
    b = fl26_with_arrangement().read_bytes()
    before = automation.clips_in(b)
    clip = {"name": "flbridge test clip", "rec": 0x120004, "points": [(0, 0.5), (2, 1.0)],
            "items": [{"track": 40, "tick": 0, "length": 192}]}
    one, done = automation.edit(b, [clip], template())
    assert done[0]["new"]
    idx = done[0]["channel"]
    got = [c for c in automation.clips_in(one) if c["name"] == clip["name"]]
    assert got and got[0]["rec"] == 0x120004 and [p[:2] for p in got[0]["points"]] == [(0.0, 0.5), (2.0, 1.0)]
    assert struct.unpack_from("<H", one, 10)[0] == idx + 1  # the header's channel count
    two, done = automation.edit(one, [dict(clip, rec=0x120000, points=[(0, 0.1)])], template())
    assert not done[0]["new"] and len(automation.clips_in(two)) == len(before) + 1
    items = arrange.items_of(next(v for e, v in flfile.events(flfile.split(two)[1]) if e == arrange.PLAYLIST))
    assert [c for c in items if c.get("channel") == idx] == [{"channel": idx, "track": 40, "tick": 0, "length": 192}]
    back, _ = automation.remove(one, [clip["name"]])
    assert back == b


def test_score_edit_identity_and_slide():
    for path in PROJECTS:
        try:
            b = path.read_bytes()
            pats = score.patterns(b)
        except (ValueError, IndexError, struct.error):
            continue
        if any(pats.values()):
            break
    else:
        pytest.skip("no project with notes")
    pat, notes = next((p, n) for p, n in pats.items() if n)
    ch = notes[0]["channel"]
    same, k = score.edit(b, pat, ch, lambda n: None)
    assert same == b and k == 0
    slid, k = score.edit(b, pat, ch, lambda n: n.update(slide=True))
    assert k >= 1 and all(n["slide"] for n in score.patterns(slid)[pat] if n["channel"] == ch)


MELODY = [{"pos": 0, "len": 0.5, "key": 74}, {"pos": 0.5, "len": 0.5, "key": 76}, {"pos": 1, "len": 2.5, "key": 81},
          {"pos": 4, "len": 0.5, "key": 79}, {"pos": 4.5, "len": 3, "key": 78}]


def test_pitch_vibrato_blooms_on_long_notes_only():
    p = X.pitch(MELODY, 100, X.Style(scoop=None, fall=None, intonation=0))
    assert all(a[0] < b[0] for a, b in zip(p, p[1:]))
    short = [abs(c) for t, c in p if t < 1]
    early = [abs(c) for t, c in p if 1 <= t < 1.3]   # the first 0.18 s of the long note: before the delay
    late = [abs(c) for t, c in p if 2.5 <= t < 3.3]
    assert max(short) < 1 and max(early) < 1
    assert 12 < max(late) < 30


def test_scoops_and_falls():
    st = X.Style(vibrato=None, scoop=X.Scoop(chance=1, vary=0), fall=X.Fall(chance=1), intonation=0)
    p = X.pitch(MELODY, 100, st)
    assert min(c for t, c in p if t < 0.1) == pytest.approx(-80)      # the phrase starts with a scoop
    end = [c for t, c in p if 3.2 < t <= 3.5]
    assert min(end) < -150                                              # the first phrase's last note falls
    assert p[-1][1] == 0                                                # and the pitch comes back


def test_dynamics_shape():
    d = X.dynamics(MELODY, 100)
    assert all(0 <= v <= 1 for _, v in d)
    long_note = [v for t, v in d if 1 <= t < 3.5]
    assert max(long_note) > long_note[0] and long_note[-1] < max(long_note)   # swell, then taper


def test_value_mapping_and_simplify():
    assert X.cents_to_value([(0, 0), (1, 200), (2, -400)], 2) == [(0, 0.5), (1, 1.0), (2, 0.0)]
    line = [(t / 10, t / 10) for t in range(11)]
    assert X.simplify(line) == [line[0], line[-1]]
    wave = [(t / 50, math.sin(t / 5)) for t in range(100)]
    s = X.simplify(wave, 0.01)
    assert len(s) < len(wave) and s[0] == wave[0] and s[-1] == wave[-1]
    assert X.channel_volume(X.channel_db(0.74) - 4) < 0.74
