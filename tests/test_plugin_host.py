"""The native plugin in the headless test host (plugin/host): no FL. Needs Wine, clang-cl, lld-link and the FL SDK
headers; opt in with FLBRIDGE_PLUGIN=1 (about 3 s per run once Wine is up)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get("FLBRIDGE_PLUGIN") != "1", reason="set FLBRIDGE_PLUGIN=1")


def run_host(*args: str) -> tuple[int, dict, list[str]]:
    for script in ("plugin/build.sh", "plugin/host/build.sh"):
        subprocess.run([str(ROOT / script)], check=True, capture_output=True)
    p = subprocess.run([str(ROOT / "plugin/host/run.sh"), *args], capture_output=True, text=True, timeout=120)
    values, failed = {}, []
    for line in p.stdout.splitlines():
        key, _, rest = line.partition(" ")
        if key == "FAIL":
            failed.append(rest)
        values.setdefault(key, rest)
    return p.returncode, values, failed


@pytest.mark.parametrize("rate", ["44100", "48000"])
def test_plugin_in_the_host(rate):
    code, v, failed = run_host(rate, "1.5", "1000", "-12")
    assert code == 0 and not failed, failed
    m = [int(x) / 10 for x in v["meters"].split()[2:26]]
    rms, peak, bands = m[0:2], m[2:4], m[4:24]
    assert rms[0] == pytest.approx(-15.05, abs=0.5)  # a -12 dBFS sine: RMS 3 dB under its peak
    assert rms[0] - rms[1] == pytest.approx(6.02, abs=0.3)  # the host plays R 6 dB under L
    assert peak[0] == pytest.approx(-12, abs=0.5)
    assert bands.index(max(bands)) == 10  # the band around 1 kHz
    assert (ROOT / "build/host/ui.png").stat().st_size > 10_000
