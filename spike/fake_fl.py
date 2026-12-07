"""Stand-in for FL: loads the real device script and wires it to the daemon's ports, to test the daemon and
the protocol without FL (only ops that need no FL module work: ping, echo, hello, stats, eval). OnIdle runs every 20 ms like FL's (documented) idle timer; pass --no-idle to mimic FL 2026.

    uv run python spike/fake_fl.py [--no-idle]
"""

import importlib.util
import sys
import threading
import time
from pathlib import Path

import rtmidi

SCRIPT = Path(__file__).resolve().parents[1] / "src/flbridge/fl/device_flbridge.py"
sys.path.insert(0, str(SCRIPT.parent))  # flbridge_ops, like FL's script folder

spec = importlib.util.spec_from_file_location("device_flbridge", SCRIPT)
dev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev)

api = rtmidi.API_LINUX_ALSA
out = rtmidi.MidiOut(api, name="fakefl")
inp = rtmidi.MidiIn(api, name="fakefl")
inp.ignore_types(sysex=False)


def port_index(m, name):
    for i, p in enumerate(m.get_ports()):
        if name in p:
            return i
    sys.exit(f"no port {name!r}; is the daemon running? ports: {m.get_ports()}")


out.open_port(port_index(out, "flbridge:from-fl"))
inp.open_port(port_index(inp, "flbridge:to-fl"))


class FakeDevice:
    @staticmethod
    def midiOutSysex(b):
        out.send_message(list(b))

    @staticmethod
    def getPortNumber():
        return 1

    @staticmethod
    def getName():
        return "fake"


class Ev:
    def __init__(self, raw):
        self.sysex = bytes(raw)
        self.status = raw[0]
        self.data1 = raw[1] if len(raw) > 1 else 0
        self.data2 = raw[2] if len(raw) > 2 else 0
        self.handled = False


dev.device = FakeDevice
lock = threading.Lock()


def on_midi(msg, _):
    raw = msg[0]
    with lock:
        (dev.OnSysEx if raw[0] == 0xF0 else dev.OnMidiMsg)(Ev(raw))


inp.set_callback(on_midi)
with lock:
    dev.OnInit()
print("fake FL running", "(no OnIdle)" if "--no-idle" in sys.argv else "(OnIdle every 20 ms)", flush=True)
while True:
    time.sleep(0.02)
    if "--no-idle" not in sys.argv:
        with lock:
            dev.OnIdle()
