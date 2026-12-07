"""JV-1080 adapter. Offline checks need the Roland Cloud JV-1080 in the FL prefix and a saved JV state (both
skipped otherwise); the live check also needs FL (FLBRIDGE_LIVE=1) with the flbridge plugin in a mixer slot."""

import os
import struct
import time

import pytest

from flbridge import flfile
from flbridge.adapters import jv1080 as jv

try:
    jv.banks()
    jv.template()
except jv.AdapterError as e:
    pytest.skip(str(e), allow_module_level=True)


def values(state):
    return {k: struct.unpack_from(">I", state, o + 4)[0] for k, o in jv._index(state).items()}


def test_patch_list():
    ps = jv.patches()
    assert len(ps) == 128 * len(jv.banks())
    assert jv.find("PR-A 001")["name"] == "128voicePno"
    assert jv.find("PR-D:5")["name"] == "D-50 EP"
    assert jv.find("Nylon EPiano")["patch"] == "PR-A 020"
    with pytest.raises(jv.AdapterError):
        jv.find("piano")  # many


def test_state_selects_and_names_the_patch():
    v = values(jv.state_for(jv.find("PR-C 017")))
    assert (v[0x0FFFC010], v[0x0FFFC014]) == (2, 16)
    name = "".join(chr(v[0x03E00000 + i] >> 7) + chr(v[0x03E00000 + i] & 0x7F) for i in (0, 2, 4, 6))
    name += "".join(chr(v[0x03E00000 + i]) for i in range(8, 12))
    assert name == "RandomVowels"


def test_state_is_deterministic_and_keeps_the_template_shape():
    a = jv.state_for(jv.find("PR-B 042"))
    assert a == jv.state_for(jv.find("PR-B 042"))
    assert len(a) == len(jv.template()) and jv._index(a).keys() == jv._index(jv.template()).keys()


def test_preset_round_trip(tmp_path):
    st = jv.state_for(jv.find("PR-E 100"))
    fst = flfile.with_state(jv._db_preset(jv.default_prefix()), st)
    assert flfile.find_vst_states(fst, "JV-1080") == [st]


@pytest.mark.skipif(os.environ.get("FLBRIDGE_LIVE") != "1", reason="needs FL: FLBRIDGE_LIVE=1")
def test_live_load():
    from flbridge import client

    chans = client.call("channels.list")["ret"]
    c = next((i for i, ch in enumerate(chans) if ch["plugin"] == "JV-1080" or ch["name"].startswith("PR-")), None)
    if c is None:
        pytest.skip("no JV-1080 channel in the project (this test only replaces one)")
    for spec in ("PR-A 020", "PR-D 005"):
        p = jv.load(c, spec)
        time.sleep(1.0)
        assert client.call("channels.get", channel=c)["ret"]["name"].startswith(p["patch"])  # named after the file
        assert client.call("plugins.info", channel=c)["ret"]["name"] == "JV-1080"
