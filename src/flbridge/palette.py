"""flbridge palette: every action in a searchable menu (fuzzel, walker, rofi, wofi, bemenu or dmenu; or the
command in $FLBRIDGE_PALETTE, any dmenu-style program: lines on stdin, the chosen one on stdout). The choice
runs through the daemon's queue, like a click in the plugin's command panel, and a desktop notification says
how it went. Bind it to a key in your desktop, e.g. Hyprland:  bind = SUPER ALT, F, exec, flbridge palette

  flbridge palette            pick and run
  flbridge palette --print    the menu's lines (to see them, or for your own launcher script)
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys

from . import commander

LAUNCHERS = [
    ("fuzzel", ["fuzzel", "--dmenu", "--prompt", "flbridge › ", "--width", "70", "--lines", "18"]),
    ("walker", ["walker", "--dmenu", "--placeholder", "flbridge action"]),
    ("rofi", ["rofi", "-dmenu", "-i", "-p", "flbridge"]),
    ("wofi", ["wofi", "--dmenu", "--insensitive", "--prompt", "flbridge"]),
    ("bemenu", ["bemenu", "-i", "-p", "flbridge"]),
    ("dmenu", ["dmenu", "-i", "-l", "18", "-p", "flbridge"]),
]


def launcher() -> list[str] | None:
    if os.environ.get("FLBRIDGE_PALETTE"):
        return shlex.split(os.environ["FLBRIDGE_PALETTE"])
    for exe, cmd in LAUNCHERS:
        if shutil.which(exe):
            return cmd
    return None


def lines() -> list[tuple[str, str]]:
    """(menu line, action id): the recent ones first, then by category."""
    acts = commander.all_actions()
    by_id = {a.id: a for a in acts}
    order = [by_id[i] for i in commander.recent() if i in by_id]
    order += [a for a in acts if a not in order]
    out = []
    for a in order:
        tag = " ·".join(t for t, on in ((" easy", a.level == "beginner"), (" makes sound", a.plays),
                                        (" restarts FL", a.restarts)) if on)
        out.append((f"{a.category:<8}  {a.title}  —  {a.help}" + (f"  [{tag.strip()}]" if tag else ""), a.id))
    return out


def main(argv: list[str]) -> None:
    menu = lines()
    if "--print" in argv:
        for line, aid in menu:
            print(f"{aid}\t{line}")
        return
    cmd = launcher()
    if not cmd:
        sys.exit("flbridge palette: no menu program found (fuzzel, walker, rofi, wofi, bemenu, dmenu): install one, "
                 "or set FLBRIDGE_PALETTE to a dmenu-style command")
    r = subprocess.run(cmd, input="\n".join(line for line, _ in menu), capture_output=True, text=True)
    pick = r.stdout.strip()
    if r.returncode or not pick:
        return  # closed without a choice
    aid = next((a for line, a in menu if line == pick), None)
    if aid is None:  # typed words, not a line: the best match
        try:
            aid = commander.find(pick).id
        except commander.CommanderError as e:
            subprocess.run(["notify-send", "-a", "flbridge", "flbridge", str(e)], check=False)
            sys.exit(f"flbridge palette: {e}")
    from . import client

    try:
        client.request({"local": "run", "action": aid, "notify": True}, timeout=5)
    except Exception:  # noqa: BLE001 - no daemon: run here
        res = commander.run(aid, {})
        msg = "done" if res["ok"] else res.get("error", "failed")
        subprocess.run(["notify-send", "-a", "flbridge", res.get("title", aid), str(msg)], check=False)
