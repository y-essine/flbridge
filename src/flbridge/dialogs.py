"""Notice when FL Studio opens a dialog that waits for an answer (a "Confirm" before clearing a pattern, a warning,
an error, a Save As box).

While such a dialog is open, FL's thread that opened it is stuck in it: a script call that opened it doesn't
return, so flbridge requests time out until someone answers. The daemon uses this module to say so instead.

How: Hyprland's event socket (.socket2.sock) reports every window that opens, closes or changes title, at
once. For a new titled FL window (class "fl64.exe") that isn't FL's main window, `fl windows` (fl-studio-linux:
lists FL's Win32 windows from inside its sandbox) tells whether it's a dialog: Win32 class TMsgForm (FL's
message boxes) or #32770 (Windows' standard dialogs), and gives its buttons. The message itself is drawn by
FL (its own controls answer neither GetWindowText nor WM_GETTEXT), so it can't be read: the daemon names the
op that opened the dialog instead, and the buttons where they're known.
Without Hyprland or `fl`, nothing is detected and the daemon behaves as before.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

DIALOG_CLASSES = ("TMsgForm", "#32770")
MAIN_TITLE = re.compile(r"^(.+ - )?FL Studio( \d+)?$")
_TOP = re.compile(r"^TOP \S+ .*?class='([^']*)' text='([^']*)'")
_CHILD = re.compile(r"^\s+child \S+ .*?vis=1 .*?class='([^']*)' text='([^']*)'")
BUTTON_CLASSES = ("TButton", "Button", "TBitBtn", "TQuickFocusBtn")
# FL draws its message boxes' texts itself (TQuickMemo, TQuickFocusBtn answer neither GetWindowText nor
# WM_GETTEXT): the buttons of the ones seen, left to right
KNOWN_BUTTONS = {("Confirm", 2): ["Ok", "Cancel"]}


def _socket_path() -> Path | None:
    run = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "hypr"
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if sig and (run / sig / ".socket2.sock").exists():
        return run / sig / ".socket2.sock"
    # a systemd user service may not have the variable: the newest Hyprland instance
    found = sorted(run.glob("*/.socket2.sock"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def _fl() -> str | None:
    return shutil.which("fl") or next((str(p) for p in [Path.home() / ".local/bin/fl"] if p.exists()), None)


def win32_dialogs(run=subprocess.run) -> dict[str, list[str]]:
    """FL's visible dialog windows as `fl windows` lists them: {title: [button texts]}."""
    fl = _fl()
    if not fl:
        return {}
    try:
        out = run([fl, "windows"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return parse_wenum(out)


def parse_wenum(out: str) -> dict[str, list[str]]:
    """`fl windows` output -> {dialog title: [button texts, left to right]} ("button 1".. when FL drew them)."""
    found: dict[str, list[tuple[int, str]]] = {}
    current = None
    # any window FL's main window waits on: while a modal form is up the main window is disabled, and the form
    # (owned by it) is the one enabled window (FL 26's "Save as" is a TNewProjForm, not a message box)
    main = next((m for m in re.finditer(r"^TOP (\S+) .*?en=(\d) .*?class='TFruityLoopsMainForm'", out, re.M)), None)
    modal_owner = main.group(1) if main and main.group(2) == "0" else None
    for line in out.splitlines():
        if m := _TOP.match(line):
            owned = (modal_owner is not None and f"owner={modal_owner}" in line and " vis=1 " in line
                     and " en=1 " in line and m.group(2))
            current = m.group(2) if m.group(1) in DIALOG_CLASSES or owned else None
            if current is not None:
                found[current] = []
        elif current is not None and (m := _CHILD.match(line)) and m.group(1) in BUTTON_CLASSES:
            x = re.search(r"rect=(-?\d+),", line)
            found[current].append((int(x.group(1)) if x else 0, m.group(2).replace("&", "")))
    out_ = {}
    for title, buttons in found.items():
        texts = [t for _, t in sorted(buttons)]
        if not all(texts):
            texts = KNOWN_BUTTONS.get((title, len(texts)), [f"button {n + 1}" for n in range(len(texts))])
        out_[title] = texts
    return out_


_LISTED = re.compile(r"^(\S+) '([^']*)' at (-?\d+),(-?\d+) size (\d+)x(\d+)$")


class AnswerError(Exception):
    pass


def _fbclick() -> str | None:
    """fl-studio-linux's fbclick.exe (a click inside Wine, no pointer or focus), next to the `fl` it ships with."""
    fl = _fl()
    for d in ([Path(os.path.realpath(fl)).parent.parent / "lib/fl"] if fl else []) + [Path.home() / ".local/lib/fl"]:
        if (d / "fbclick.exe").exists():
            return str(d / "fbclick.exe")
    return None


def button_places(title: str, run=subprocess.run) -> list[tuple[str, int, int, str]]:
    """The visible buttons of FL's dialog `title`, left to right: (label, x, y of the center in the window's
    client coordinates, class)."""
    fl, tool = _fl(), _fbclick()
    if not (fl and tool):
        raise AnswerError("needs fl-studio-linux's `fl` and fbclick.exe")
    out = run([fl, "wine", tool, title, "--list"], capture_output=True, text=True, timeout=20).stdout
    found = []
    for line in out.replace("\r", "").splitlines():
        m = _LISTED.match(line.strip())
        if m and m.group(1) in BUTTON_CLASSES:
            x, y, w, h = (int(m.group(n)) for n in range(3, 7))
            found.append((m.group(2).replace("&", ""), x + w // 2, y + h // 2, m.group(1)))
    found.sort(key=lambda b: b[1])
    if found and not all(b[0] for b in found):
        labels = KNOWN_BUTTONS.get((title, len(found)), [f"button {n + 1}" for n in range(len(found))])
        found = [(lab, x, y, c) for lab, (_, x, y, c) in zip(labels, found)]
    return found


def answer(title: str, which: str, run=subprocess.run) -> str:
    """Click a button of FL's dialog `title`: by label ("ok", "cancel", "yes", case ignored) or 1-based
    position from the left; "close" (or "cancel" when it has no Cancel button) closes the window, which FL takes
    as Cancel. Returns the label clicked."""
    want = which.strip().lower()
    buttons = button_places(title, run)
    if want == "close" or (want == "cancel" and not any(b[0].lower() == "cancel" for b in buttons)):
        if run([_fl(), "wine", _fbclick(), title, "--close"], capture_output=True, text=True, timeout=20).returncode:
            raise AnswerError(f"couldn't close '{title}' (is it still open?)")
        return "close"
    if not buttons:
        raise AnswerError(f"no buttons found in '{title}': `close` (= Cancel) closes it")
    pick = next((b for b in buttons if b[0].lower() == want), None)
    if pick is None and want.isdigit() and 1 <= int(want) <= len(buttons):
        pick = buttons[int(want) - 1]
    if pick is None:
        raise AnswerError(f"'{title}' has " + ", ".join(b[0] for b in buttons) + f": no {which!r}")
    label, x, y, cls = pick
    # Image-Line's own controls act only on a click sent synchronously; standard buttons take posted messages
    args = [_fl(), "wine", _fbclick(), title, str(x), str(y)] + (["post"] if cls == "Button" else [])
    if run(args, capture_output=True, text=True, timeout=20).returncode != 0:
        raise AnswerError(f"couldn't click {label} in '{title}'")
    return label


class DialogWatch(threading.Thread):
    """Calls on_change(dialogs) whenever the set of open FL dialogs changes; dialogs: [{title, buttons,
    workspace, address, since}]."""

    def __init__(self, on_change: Callable[[list[dict]], None], classify=win32_dialogs):
        super().__init__(daemon=True, name="flbridge-dialogs")
        self.on_change, self.classify = on_change, classify
        self.windows: dict[str, dict] = {}  # FL windows: address -> {title, workspace}
        self.dialogs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def main_window(self) -> str | None:
        """FL's main window ("0x..." address), if it's open."""
        return next(("0x" + a for a, w in list(self.windows.items()) if MAIN_TITLE.match(w["title"])), None)

    def current(self) -> list[dict]:
        with self.lock:
            return sorted(self.dialogs.values(), key=lambda d: d["since"])

    # ---------------------------------------------------------------- Hyprland events

    def run(self) -> None:
        while True:
            path = _socket_path()
            if path is None:
                time.sleep(10)
                continue
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(str(path))
                    self._seed()
                    buf = b""
                    while chunk := s.recv(65536):
                        buf += chunk
                        *lines, buf = buf.split(b"\n")
                        for line in lines:
                            self.handle(line.decode(errors="replace"))
            except OSError:
                pass
            time.sleep(2)  # Hyprland restarted or isn't up yet

    def _seed(self) -> None:
        """Windows already open when the watch starts (a daemon restart while FL shows a dialog)."""
        try:
            clients = json.loads(subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True,
                                                timeout=5).stdout or "[]")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return
        self.windows = {c["address"].removeprefix("0x"): {"title": c.get("title", ""),
                                                          "workspace": c.get("workspace", {}).get("name", "")}
                        for c in clients if c.get("class") == "fl64.exe"}
        if any(self._candidate(w["title"]) for w in self.windows.values()):
            self._recheck()

    @staticmethod
    def _candidate(title: str) -> bool:
        return bool(title.strip()) and not MAIN_TITLE.match(title)

    def handle(self, line: str) -> None:
        name, _, data = line.partition(">>")
        if name == "openwindow":
            addr, ws, cls, title = (data.split(",", 3) + ["", "", ""])[:4]
            if cls == "fl64.exe":
                self.windows[addr] = {"title": title, "workspace": ws}
                if self._candidate(title):
                    self._recheck()
        elif name == "closewindow":
            if self.windows.pop(data, None) is not None:
                with self.lock:
                    gone = self.dialogs.pop(data, None)
                if gone:
                    self.on_change(self.current())
        elif name == "windowtitlev2":
            addr, _, title = data.partition(",")
            if addr in self.windows:
                self.windows[addr]["title"] = title
                if self._candidate(title):
                    self._recheck()
        elif name == "movewindowv2":
            addr, _, rest = data.partition(",")
            if addr in self.windows:
                self.windows[addr]["workspace"] = rest.partition(",")[2]
                with self.lock:
                    if addr in self.dialogs:
                        self.dialogs[addr]["workspace"] = self.windows[addr]["workspace"]

    def _recheck(self) -> None:
        threading.Thread(target=self._classify, daemon=True).start()

    def _classify(self) -> None:
        time.sleep(0.15)  # FL fills its controls in right after mapping the window
        found = self.classify()
        with self.lock:
            changed = False
            for addr, w in list(self.windows.items()):
                if w["title"] in found and addr not in self.dialogs:
                    self.dialogs[addr] = {"title": w["title"], "buttons": found[w["title"]],
                                          "workspace": w["workspace"], "address": "0x" + addr, "since": time.time()}
                    changed = True
        if changed:
            self.on_change(self.current())
