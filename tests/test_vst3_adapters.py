"""VST3 state framing and the Dexed / Surge adapters, offline (synthetic states, no plugin data)."""

import base64
import re
import struct

import pytest

from flbridge.adapters import dexed, surge, vst3


def fl_state(component: bytes, ids: int = 3) -> bytes:
    head = struct.pack("<II", 1, 1) + bytes(72)
    return (head + struct.pack("<IQ", 3, len(component)) + component
            + struct.pack("<IQ", 4, 4 + 4 * ids) + struct.pack("<I", ids) + bytes(4 * ids))


def test_blocks_and_component_swap():
    st = fl_state(b"old component")
    assert vst3.component(st) == b"old component"
    new = vst3.with_component(st, b"a much longer component")
    assert vst3.component(new) == b"a much longer component"
    assert vst3.blocks(new)[1][1] == vst3.blocks(st)[1][1]  # the id list is kept
    with pytest.raises(vst3.AdapterError):
        vst3.blocks(st[:-3])


def test_juce_xml_round_trip():
    comp = b"VC2!" + struct.pack("<I", 7) + b"<root/>" + b"\0JUCEPrivateData"
    xml, rest = vst3.juce_xml(comp)
    assert xml == "<root/>" and rest == b"\0JUCEPrivateData"
    assert vst3.juce_component("<root a='1'/>", rest)[4:8] == struct.pack("<I", 13)


def packed_voice(name: str) -> bytes:
    v = bytearray(128)
    for k in range(6):  # op6 first
        o = k * 17
        v[o:o + 4] = bytes([10 + k, 20, 30, 40])        # rates
        v[o + 4:o + 8] = bytes([99, 90, 80, 0])         # levels
        v[o + 11] = 1 | (2 << 2)                        # lc=1 rc=2
        v[o + 12] = 3 | (10 << 3)                       # rate scaling 3, detune 10 (= +3)
        v[o + 13] = 2 | (5 << 2)                        # ams 2, velocity 5
        v[o + 14] = 70 + k
        v[o + 15] = 1 | (4 << 1)                        # fixed, coarse 4
        v[o + 16] = 7
    v[110], v[111], v[116], v[117] = 4, 5 | 8, 1 | (2 << 1) | (3 << 4), 24 + 12
    v[118:128] = name.encode().ljust(10)
    return bytes(v)


def test_dexed_unpack():
    p = dexed.unpack(packed_voice("E.PIANO 1"))
    assert p["algorithm"] == 5 and p["feedback"] == 5 and p["oscKeySync"] == 1
    assert p["op6egRate1"] == 10 and p["op1egRate1"] == 15  # the DX7 stores op6 first
    assert p["op1detune"] == 3 and p["op1rateScaling"] == 3 and p["op1keyVelocity"] == 5
    assert p["op1mode"] == 1 and p["op1frequencyCoarse"] == 4 and p["op1outputLevel"] == 75
    assert p["lfoWaveform"] == 2 and p["pitchModSens"] == 3 and p["transpose"] == 12


def test_dexed_state_for(tmp_path):
    cart = bytes([0xF0, 0x43, 0, 9, 0x20, 0]) + packed_voice("INIT VOICE") + packed_voice("E.PIANO 1") * 31 \
        + bytes([0, 0xF7])
    (tmp_path / "rom.syx").write_bytes(cart)
    names = list(dexed.unpack(packed_voice("x")))
    xml = ("<?xml version=\"1.0\"?> <root><parameters>"
           + "".join(f'<PARAM id="{n}" value="0.0"/>' for n in names + ["cutoff"])
           + '</parameters><cartridge program="0" voiceName="INIT VOICE" sysex="AA=="/></root>')
    base = fl_state(vst3.juce_component(xml, b"\0tail"))
    voice = {"path": str(tmp_path / "rom.syx"), "program": 1, "name": "E.PIANO 1"}
    out, rest = vst3.juce_xml(vst3.component(dexed.state_for(voice, base)))
    assert rest == b"\0tail"
    assert 'program="1" voiceName="E.PIANO 1"' in out
    assert base64.b64decode(re.search(r'sysex="([^"]+)"', out).group(1)) == cart
    assert '<PARAM id="algorithm" value="5.0"/>' in out and '<PARAM id="cutoff" value="0.0"/>' in out


def test_surge_chunk():
    chunk = b"sub3" + bytes(28) + b"<?xml?><patch/>"
    fxp = b"CcnK" + struct.pack(">i", 52 + len(chunk)) + b"FPCh" + bytes(16) + bytes(28) + struct.pack(">i", len(chunk))
    assert len(fxp) == 60
    assert surge.chunk(fxp + chunk) == chunk
    with pytest.raises(vst3.AdapterError):
        surge.chunk(b"CcnK" + bytes(100))
