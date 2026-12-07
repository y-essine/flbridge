"""The adapter lab's offline parts: formats, diffs, finding and locating (no FL)."""

import json
import struct
import zlib

import pytest

from flbridge.adapters import lab


@pytest.fixture(autouse=True)
def lab_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "LAB", tmp_path / "lab")
    return tmp_path / "lab"


def save(label, state, params=None, plugin="Synth"):
    d = lab.LAB / plugin
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{label}.bin").write_bytes(state)
    (d / f"{label}.json").write_text(json.dumps({"plugin": plugin, "label": label, "size": len(state), "time": 0,
                                                 "format": lab.describe(state)["format"], "params": params or {}}))


def records(values: dict[int, int]) -> bytes:
    return b"HEAD!" + b"".join(struct.pack(">II", k, v) for k, v in sorted(values.items()))


def fxp(chunk: bytes, program="Init") -> bytes:
    # CcnK, size, FPCh, version, plugin id, plugin version, programs, name[28], chunk size, chunk
    head = b"CcnK" + struct.pack(">i", 52 + len(chunk)) + b"FPCh" + struct.pack(">i", 1) + b"Abcd"
    head += struct.pack(">ii", 1, 1) + program.encode().ljust(28, b"\0") + struct.pack(">i", len(chunk))
    return head + chunk


def test_formats():
    assert lab.describe(fxp(b"\x01\x02"))["format"].startswith("fxp/fxb (FPCh)")
    assert lab.describe(fxp(b"\x01\x02", "Bass 1"))["program"] == "Bass 1"
    assert lab.describe(b"VC2!" + struct.pack("<I", 9) + b"<a b='1'>")["format"].startswith("juce")
    assert lab.describe(zlib.compress(b"<x/>" * 20))["format"] == "zlib at 0 > xml"
    rec = lab.describe(records({0x03E0_0000 + i: i for i in range(100)}))
    assert rec["format"].startswith("u32 key/value records (big-endian, from byte 5)")
    assert lab.describe(bytes(range(256)) * 3)["format"] == "opaque"


def test_diff_records_and_params():
    base = {0x03E0_0000 + i: 10 for i in range(100)} | {0x0FFF_C010: 0}
    save("a", records(base), {"CUTOFF": [0.5, "64"], "LEVEL": [1.0, "127"]})
    save("b", records(base | {0x03E0_0005: 77, 0x0FFF_C010: 3}), {"CUTOFF": [0.25, "32"], "LEVEL": [1.0, "127"]})
    d = lab.diff("a", "b")
    assert d["records"]["changed"] == 2
    assert d["records"]["by_group"] == {"03e0": 1, "0fff": 1}
    assert ["03e0:0005", 10, 77] in d["records"]["first"]
    assert d["params"] == {"changed": 1, "first": {"CUTOFF": ["64", "32"]}}


def test_diff_inside_an_fxp_with_xml():
    save("x", fxp(b'<state><osc wave="saw" level="0.5"/></state>'))
    save("y", fxp(b'<state><osc wave="sqr" level="0.5"/></state>', "Lead"))
    d = lab.diff("x", "y")
    assert d["program"] == ["Init", "Lead"]
    assert d["xml"]["first"] == {"state/osc@wave": ["saw", "sqr"]}


def test_runs_merge_small_gaps():
    a, b = bytes(20), bytearray(20)
    b[2] = b[4] = b[15] = 1
    assert lab.runs(a, bytes(b)) == [(2, 5), (15, 16)]


def test_find_reports_record_spacing(tmp_path):
    bank = b"HDR" + b"".join(f"Patch {i:02d}".encode().ljust(100, b"\0") for i in range(5))
    (tmp_path / "bank.bin").write_bytes(bank)
    (tmp_path / "u16.bin").write_bytes(b"\0" * 7 + "Warm Pad".encode("utf-16-le"))
    hits = {h["encoding"]: h for h in lab.find_text("patch", [tmp_path])}
    assert hits["ascii"]["hits"] == 5 and hits["ascii"]["spacing"] == [100]
    assert lab.find_text("warm pad", [tmp_path])[0]["encoding"] == "utf-16"


def test_locate_finds_the_shift(tmp_path):
    recs = [bytes((n * 7 + k) % 251 for k in range(64)) for n in range(8)]
    (tmp_path / "bank.bin").write_bytes(b"H" * 25 + b"".join(recs))
    save("p1", b"S" * 40 + recs[1] + b"T" * 40)
    save("p2", b"S" * 40 + recs[6] + b"T" * 40)
    r = lab.locate("p1", "p2", [tmp_path])
    best = r["shifts"][0]
    assert best["state_minus_file"] == 40 - (25 + 6 * 64)


def test_learn_a_record_layout(tmp_path):
    # a plugin whose state keys 0x00010000+i hold record byte 10+i (byte), and key 0x00020000 a 7-bit pair at 2
    def record(seed):
        r = bytearray((seed * 31 + k * 7) % 128 for k in range(64))
        return bytes(r)

    bank = b"".join(record(s) for s in range(3))
    (tmp_path / "bank.bin").write_bytes(bank)
    for s, label in enumerate(("s0", "s1", "s2")):
        r = record(s)
        vals = {0x0001_0000 + i: r[10 + i] for i in range(20)} | {0x0002_0000: r[2] << 7 | r[3]}
        save(label, records(vals | {0x0003_0000 + i: 0 for i in range(40)}))
    out = lab.learn([(f"s{s}", str(tmp_path / "bank.bin"), 64 * s) for s in range(3)], size=64)
    layout = {l.split()[0]: (int(l.split()[1]), l.split()[2]) for l in out["layout"]}
    assert layout["00020000"] == (2, "2n")
    assert all(layout[f"{0x0001_0000 + i:08x}"] == (10 + i, "1") for i in range(20) if f"{0x0001_0000 + i:08x}" in layout)
    assert out["learned"] >= 15


def test_xml_behind_a_binary_header():
    # FL's VST3 wrapper puts ~100 bytes before a JUCE plugin's XML (Dexed), and some bytes after it
    state = bytes(100) + b'<?xml version="1.0"?> <root><PARAM id="cutoff" value="1.0"/></root>' + b"\0" * 9
    d = lab.describe(state)
    assert d["format"] == "xml at byte 100"
    assert d["body"].endswith(b"</root>") and len(d["after"]) == 9


def test_vst3_states_in_a_project():
    from flbridge import flfile

    def wrapper(name: str, magic: bytes, state: bytes) -> bytes:
        recs = [(1, bytes(20)), (50, bytes(16)), (52, magic), (54, name.encode()), (53, state)]
        return flfile.encode(flfile.WRAPPER, flfile.pack_records(b"\x0c\0\0\0", recs))

    data = (wrapper("Dexed", b"\x01\xef\xcd\xab" + b"VST3classid!", b"<dexed/>")
            + wrapper("JV-1080", b"1sdV" + bytes(12), b"jv state")
            + wrapper("Dexed", b"\x01\xef\xcd\xab" + b"VST3classid!", b"<dexed 2/>"))
    head = b"FLhd" + struct.pack("<I", 6) + bytes(6)
    project = flfile.join(head, data)
    assert flfile.find_vst_states(project, "Dexed") == [b"<dexed/>", b"<dexed 2/>"]
    assert flfile.find_vst_states(project, "JV-1080") == [b"jv state"]
