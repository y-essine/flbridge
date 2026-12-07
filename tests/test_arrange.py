"""Project-file editing (arrange.py, flfile.py) on the FL projects found in the Wine prefix (skipped without)."""

import struct
from pathlib import Path

import pytest

from flbridge import arrange, flfile
from flbridge.install import default_prefix

PROJECTS = sorted((default_prefix() / "drive_c").rglob("*.flp")) + sorted((Path.home() / "Music/FL").rglob("*.flp"))
if not PROJECTS:
    pytest.skip("no FL projects in the prefix", allow_module_level=True)


def fl26(p):
    return any(e == arrange.FL_VERSION and v.startswith(b"26.") for e, v in flfile.events(flfile.split(p.read_bytes())[1]))


def with_arrangement():
    for p in PROJECTS:
        data = flfile.split(p.read_bytes())[1]
        if fl26(p) and any(e == arrange.ARRANGEMENT for e, _ in flfile.events(data)):
            return p
    pytest.skip("no project with an arrangement")


def test_every_project_parses_to_its_end_and_round_trips():
    for p in PROJECTS:
        b = p.read_bytes()
        h, data = flfile.split(b)
        evs = list(flfile.events(data))
        assert flfile.join(h, b"".join(flfile.encode(e, v) for e, v in evs)) == b, p


def test_place_and_read_back():
    b = with_arrangement().read_bytes()
    new, n = arrange.edit(b, [{"pattern": 3, "track": 7, "bar": 5, "bars": 2}, {"pattern": 1, "track": 1, "tick": 96}])
    assert n == 2
    v = [v for e, v in flfile.events(flfile.split(new)[1]) if e == arrange.PLAYLIST][0]
    ppq = struct.unpack_from("<H", flfile.split(new)[0], 12)[0]
    got = arrange.items_of(v)[-2:]
    assert got[0] == {"pattern": 3, "track": 7, "tick": 4 * 4 * ppq, "length": 2 * 4 * ppq}
    assert (got[1]["pattern"], got[1]["track"], got[1]["tick"]) == (1, 1, 96)


def test_replace_keeps_audio_clips_only():
    b = with_arrangement().read_bytes()
    once, _ = arrange.edit(b, [{"pattern": 2, "track": 3, "bar": 1}])
    twice, _ = arrange.edit(once, [{"pattern": 4, "track": 2, "bar": 2}], replace=True)
    v = [v for e, v in flfile.events(flfile.split(twice)[1]) if e == arrange.PLAYLIST][0]
    patterns = [c for c in arrange.items_of(v) if "pattern" in c]
    assert patterns == [{"pattern": 4, "track": 2, "tick": patterns[0]["tick"], "length": patterns[0]["length"]}]


def test_project_without_clips_gets_a_playlist_event():
    h, data = flfile.split(with_arrangement().read_bytes())
    bare = flfile.join(h, b"".join(flfile.encode(e, v) for e, v in flfile.events(data) if e != arrange.PLAYLIST))
    new, _ = arrange.edit(bare, [{"pattern": 1, "track": 1, "bar": 1}])
    evs = [e for e, _ in flfile.events(flfile.split(new)[1])]
    assert evs.count(arrange.PLAYLIST) == 1
    i = evs.index(arrange.PLAYLIST)
    assert arrange.ARRANGEMENT in evs[i - 3:i]


def test_paths():
    p = default_prefix() / "drive_c/users/someone/Music/x/x.flp"
    assert arrange.windows_path(p) == "C:\\users\\someone\\Music\\x\\x.flp"
    assert arrange.linux_path("C:\\users\\someone\\Music\\x\\x.flp") == p


def test_older_projects_are_refused():
    old = next((p for p in PROJECTS if not fl26(p)), None)
    if old is None:
        pytest.skip("no pre-26 project")
    with pytest.raises(arrange.ArrangeError):
        arrange.edit(old.read_bytes(), [{"pattern": 1, "track": 1, "bar": 1}])


def with_plugin(name):
    for p in PROJECTS:
        if fl26(p) and name.encode("utf-16-le") in p.read_bytes():
            evs = list(flfile.events(flfile.split(p.read_bytes())[1]))
            if arrange._plugin_slots(evs, name):
                return p, evs
    pytest.skip(f"no FL 26 project with {name} in a mixer slot")


def test_mixer_slot_layout():
    # a slot is the plugin's events, then `98 <slot>`
    p, evs = with_plugin("flbridge")
    a, b, slot = arrange._plugin_slots(evs, "flbridge")[0]
    assert evs[a][0] == 201 and evs[b][0] == 98 and 0 <= slot < 10
    assert all(e != 98 for e, _ in evs[a:b])


def test_remove_plugin():
    p, evs = with_plugin("Fruity Limiter")
    before = len(arrange._plugin_slots(evs, "Fruity Limiter"))
    new, n = arrange.remove_plugin(p.read_bytes(), "Fruity Limiter")
    assert n == before
    after = list(flfile.events(flfile.split(new)[1]))
    assert arrange._plugin_slots(after, "Fruity Limiter") == []
    assert sum(e == 98 for e, _ in after) == sum(e == 98 for e, _ in evs)  # the slots stay, empty


def test_bridge_slot_goes_into_the_template():
    p, evs = with_plugin("flbridge")
    slot, plugin = arrange._bridge_slot(evs)
    tpl = sorted((default_prefix() / "drive_c/Program Files/Image-Line").glob(
        "FL Studio*/Data/Templates/Minimal/Empty/Empty.flp"))
    if not tpl:
        pytest.skip("no FL template")
    header, data = flfile.split(tpl[-1].read_bytes())
    t = list(flfile.events(data))
    master = next(n for n, (e, _) in enumerate(t) if e == 236)
    at = next(n for n in range(master + 1, len(t)) if t[n] == (98, struct.pack("<H", slot)))
    t[at:at] = plugin
    assert arrange._bridge_slot(t)[0] == slot
