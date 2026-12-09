"""FL dialog detection (dialogs.py) and how the daemon reports it, without FL or Hyprland."""

import time
from pathlib import Path

from flbridge import daemon as dm
from flbridge.dialogs import DialogWatch, parse_wenum

# `fl windows` while FL 26.1.7 showed "The selected pattern is about to be cleared" (patterns.clear)
CONFIRM = (Path(__file__).parent / "data/wenum-confirm.txt").read_text()
MAIN = ("TOP 0000000000020120 pid=32 vis=1 en=0 owner=0000000000000000 style=16cf0000 ex=00000100 "
        "rect=0,0 1366x768 class='TFruityLoopsMainForm' text='FL Studio 2026'\n")
STANDARD = ("TOP 0000000000040100 pid=32 vis=1 en=1 owner=0000000000020120 style=94c800c4 ex=00010101 "
            "rect=400,300 400x120 class='#32770' text='Warning'\n"
            "    child 0000000000040102 pid=32 vis=1 en=1 owner=0000000000000000 style=50010001 ex=00000004 "
            "rect=700,380 75x23 class='Button' text='&Yes'\n"
            "    child 0000000000040104 pid=32 vis=1 en=1 owner=0000000000000000 style=50010000 ex=00000004 "
            "rect=780,380 75x23 class='Button' text='&No'\n")


def test_fl_confirm_box_and_a_standard_dialog():
    assert parse_wenum(MAIN + CONFIRM) == {"Confirm": ["Ok", "Cancel"]}
    assert parse_wenum(MAIN + STANDARD) == {"Warning": ["Yes", "No"]}
    assert parse_wenum(MAIN) == {}


def watch(found):
    seen = []
    w = DialogWatch(seen.append, classify=lambda: found)
    w._recheck = w._classify  # no thread
    return w, seen


def test_watch_reports_open_and_close_from_hyprland_events(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    w, seen = watch({"Confirm": ["Ok", "Cancel"]})
    w.handle("openwindow>>55aa,2,fl64.exe,FL Studio 2026")
    w.handle("openwindow>>66bb,6,kitty,Confirm")  # not FL
    assert seen == []
    w.handle("openwindow>>77cc,2,fl64.exe,Confirm")
    assert [(d["title"], d["buttons"], d["workspace"], d["address"]) for d in seen[-1]] == \
        [("Confirm", ["Ok", "Cancel"], "2", "0x77cc")]
    w.handle("closewindow>>77cc")
    assert seen[-1] == []


def test_a_plugin_window_is_not_a_dialog(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    w, seen = watch({})
    w.handle("openwindow>>88dd,2,fl64.exe,Fruity Limiter (Master)")
    assert seen == [] and w.current() == []


def test_daemon_answers_at_once_while_fl_waits_in_a_dialog(monkeypatch):
    d = dm.Daemon()
    monkeypatch.setattr(d, "activity", lambda line: None)
    monkeypatch.setenv("FLBRIDGE_NOTIFY", "0")
    calls = []

    def stuck(req, timeout):
        calls.append(req["op"])
        return {"id": 7, "ok": False, "timeout": True, "err": "no answer"}, -1

    monkeypatch.setattr(d.link, "call", stuck)
    d.inflight = ("patterns.clear", time.time(), None)
    d._on_dialogs([{"title": "Confirm", "buttons": ["Ok", "Cancel"], "workspace": "2", "address": "0x1",
                    "since": time.time()}])
    assert d.stuck and d.dialogs[0]["op"] == "patterns.clear"
    res = d.request({"op": "mixer.get", "track": 1})
    assert calls == [] and res["waiting"] and "'Confirm' dialog (Ok / Cancel) on workspace 2" in res["err"]
    d._on_dialogs([])
    assert not d.stuck and d.waiting() is None and d.resync.is_set()


def test_a_dialog_the_user_opened_doesnt_block_requests(monkeypatch):
    d = dm.Daemon()
    monkeypatch.setattr(d, "activity", lambda line: None)
    monkeypatch.setattr(d.link, "call", lambda req, timeout: ({"id": 1, "ok": True, "ret": 1}, 0.4))
    d._on_dialogs([{"title": "Save As", "buttons": [], "workspace": "2", "address": "0x2", "since": time.time()}])
    assert not d.stuck
    assert d.request({"op": "mixer.get", "track": 1})["ok"]


def test_an_answer_after_the_dialog_is_logged(monkeypatch):
    d = dm.Daemon()
    lines = []
    monkeypatch.setattr(d, "activity", lines.append)
    monkeypatch.setattr(d.link, "call", lambda req, timeout: ({"id": 42, "ok": False, "timeout": True, "err": "x"}, -1))
    d.request({"op": "patterns.clear", "pattern": 1, "ask": True})
    d._on_event({"ev": "late", "res": {"id": 42, "ok": True, "ret": {"pattern": 1}}})
    assert lines[-1] == "patterns.clear finished after all: ok"


# `fbclick.exe Confirm --list` on FL 26.1.7's pattern-clear Confirm
LISTED = """TNewCaption 'Confirm' at 2,2 size 347x26\r
TVectorPanel '' at 4,119 size 343x84\r
TQuickFocusBtn '' at 275,164 size 64x31\r
TQuickFocusBtn '' at 205,164 size 64x31\r
TQuickMemo '' at 91,40 size 243x67\r
"""


class Run:
    def __init__(self):
        self.calls = []

    def __call__(self, args, **kw):
        import subprocess

        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=LISTED if "--list" in args else "", stderr="")


def test_answer_clicks_the_button_by_label_or_position(monkeypatch):
    from flbridge import dialogs

    monkeypatch.setattr(dialogs, "_fl", lambda: "/usr/bin/fl")
    monkeypatch.setattr(dialogs, "_fbclick", lambda: "/lib/fl/fbclick.exe")
    run = Run()
    assert [b[:3] for b in dialogs.button_places("Confirm", run)] == [("Ok", 237, 179), ("Cancel", 307, 179)]
    assert dialogs.answer("Confirm", "OK", run) == "Ok" and run.calls[-1][-2:] == ["237", "179"]
    assert dialogs.answer("Confirm", "2", run) == "Cancel" and run.calls[-1][-2:] == ["307", "179"]
    import pytest

    with pytest.raises(dialogs.AnswerError):
        dialogs.answer("Confirm", "yes", run)


def test_bar_json(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(dm, "RUN", tmp_path)
    d = dm.Daemon()
    d.fl = {"connected": True, "fl": "Producer Edition v26.1.7"}
    d.dialogs = [{"title": "Confirm", "buttons": ["Ok", "Cancel"], "workspace": "2", "address": "0x1",
                  "since": 1.0, "op": "patterns.clear"}]
    d.write_bar()
    bar = json.loads((tmp_path / "bar.json").read_text())
    assert bar["connected"] and bar["dialog"]["title"] == "Confirm" and "'Confirm' dialog" in bar["waiting"]


def test_confirm_answers_the_dialog_its_request_opened(monkeypatch):
    from flbridge import dialogs

    d = dm.Daemon()
    monkeypatch.setattr(d, "activity", lambda line: None)
    monkeypatch.setenv("FLBRIDGE_NOTIFY", "0")
    clicked = []
    monkeypatch.setattr(dialogs, "answer", lambda title, which: clicked.append((title, which)) or "Ok")

    class Loop:  # runs what the daemon hands its event loop at once
        def run_in_executor(self, pool, fn, *args):
            fn(*args)

        def call_soon_threadsafe(self, fn, *args):
            fn(*args)

    d.loop = Loop()
    d.inflight = ("patterns.clear", time.time(), "ok")
    confirm = {"title": "Confirm", "buttons": ["Ok", "Cancel"], "workspace": "2", "address": "0x1", "since": 1.0}
    d._on_dialogs([dict(confirm)])
    assert clicked == [("Confirm", "ok")] and not d.stuck
    # a second dialog during the same request is FL's own business: not answered
    d._on_dialogs([dict(confirm), dict(confirm, address="0x2")])
    assert clicked == [("Confirm", "ok")] and d.stuck


SAVE_AS = """TOP 00000000000402C4 pid=32 vis=1 en=1 owner=000000000002012E style=94000000 ex=00010000 rect=440,182 485x404 class='TNewProjForm' text='Save as'
    child 00000000000102DA pid=32 vis=1 en=1 owner=0000000000000000 style=56010000 ex=00010000 rect=474,653 415x23 class='TQuickEdit' text=''
TOP 0000000000050100 pid=32 vis=1 en=0 owner=000000000002012E style=94000000 ex=00010000 rect=0,0 600x400 class='TPluginForm' text='Sytrus'
TOP 000000000002012E pid=32 vis=1 en=0 owner=0000000000000000 style=9c030000 ex=00050000 rect=6,51 1354x711 class='TFruityLoopsMainForm' text='FL Studio 2026'
"""


def test_any_modal_form_counts_as_a_dialog():
    from flbridge import dialogs

    assert dialogs.parse_wenum(SAVE_AS) == {"Save as": []}
    # the same windows while the main window takes input: a plugin window isn't a dialog
    assert dialogs.parse_wenum(SAVE_AS.replace("en=0 owner=0000000000000000", "en=1 owner=0000000000000000")) == {}


def test_close_cancels_a_dialog_without_buttons(monkeypatch):
    from flbridge import dialogs

    monkeypatch.setattr(dialogs, "_fl", lambda: "/usr/bin/fl")
    monkeypatch.setattr(dialogs, "_fbclick", lambda: "/lib/fl/fbclick.exe")
    calls = []

    def run(args, **kw):
        import subprocess

        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    assert dialogs.answer("Save as", "cancel", run) == "close" and calls[-1][-2:] == ["Save as", "--close"]
