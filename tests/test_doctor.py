"""flbridge doctor's checks where things are missing (no FL, no daemon), and its readers."""

from flbridge import client, doctor

REG = r'''[Software\\Image-Line\\FL Studio 26\\Devices\\MIDI input\\flbridge - to-fl] 1796582796
"Enabled"="1"
"Port"="1"
"Type"="-3"

[Software\\Image-Line\\FL Studio 26\\General] 1796815605
"Template"="C:\\users\\me\\Documents\\Image-Line\\FL Studio\\Projects\\Templates\\flbridge\\flbridge.flp"
'''


def test_registry_readers():
    dev = doctor._reg_section(REG, r"Software\Image-Line\FL Studio 26\Devices\MIDI input\flbridge - to-fl")
    assert doctor._reg_value(dev, "Type") == "-3" and doctor._reg_value(dev, "Port") == "1"
    gen = doctor._reg_section(REG, r"Software\Image-Line\FL Studio 26\General")
    assert doctor._reg_value(gen, "Template").endswith(r"\flbridge\flbridge.flp")
    assert doctor._reg_section(REG, r"Software\Image-Line\FL Studio 26\Nope") is None


def test_no_daemon_and_no_fl(tmp_path, monkeypatch):
    def down(*a, **k):
        raise client.DaemonNotRunning("down")

    monkeypatch.setattr(client, "request", down)
    monkeypatch.setattr(doctor, "_alsa_ports", lambda: set())
    res = doctor.checks(tmp_path)
    fails = [what for status, what, _ in res if status == "fail"]
    assert fails[0] == "daemon not running" and any("MIDI ports missing" in f for f in fails)
    assert res[-1][0] == "fail" and "no FL Studio" in res[-1][1]
    text, code = doctor.report(tmp_path, color=False)
    assert code == 1 and "-> systemctl --user start flbridge" in text
