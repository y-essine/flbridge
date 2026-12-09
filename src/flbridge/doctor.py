"""`flbridge doctor`: check every piece flbridge needs, in the order they depend on each other, and say how to
fix what's wrong. Each check is (status, what, fix): status "ok", "warn" (works, but something is missing) or
"fail" (flbridge can't work until it's fixed); "info" for facts.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from . import client
from .install import (SCRIPT_FILES, default_prefix, fl_key, fl_program_dir, fl_running, hardware_dir,
                      plugin_dll)
from .link import PORT_IN, PORT_OUT

Check = tuple[str, str, str]


def _reg_section(text: str, key: str) -> str | None:
    """The body of `[key]` in a Wine .reg file (key with single backslashes)."""
    m = re.search(r"^\[" + re.escape(key.replace("\\", "\\\\")) + r"\][^\n]*\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
    return m.group(1) if m else None


def _reg_value(section: str | None, name: str) -> str | None:
    m = re.search(r'^"' + re.escape(name) + r'"="((?:[^"\\]|\\.)*)"', section or "", re.M)
    return m.group(1).replace("\\\\", "\\") if m else None


def _alsa_ports() -> set[str]:
    try:
        text = Path("/proc/asound/seq/clients").read_text()
    except OSError:
        return set()
    out, client_name = set(), None
    for line in text.splitlines():
        if m := re.match(r'Client\s+\d+ : "([^"]*)"', line):
            client_name = m.group(1)
        elif (m := re.match(r'\s+Port\s+\d+ : "([^"]*)"', line)) and client_name:
            out.add(f"{client_name} - {m.group(1)}")
    return out


def _same(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def checks(prefix: Path | None = None) -> list[Check]:
    prefix = prefix or default_prefix()
    out: list[Check] = []
    add = lambda status, what, fix="": out.append((status, what, fix))  # noqa: E731

    # --- the daemon
    try:
        st = client.request({"local": "status"}, timeout=3)
        add("ok", f"daemon running (up {st.get('uptime', 0)} s)")
    except client.DaemonNotRunning:
        st = None
        add("fail", "daemon not running", "systemctl --user start flbridge (or: flbridge daemon)")
    unit = subprocess.run(["systemctl", "--user", "is-enabled", "flbridge"], capture_output=True, text=True).stdout.strip()
    if unit == "enabled":
        add("ok", "systemd user service enabled (starts at login, before FL)")
    else:
        add("warn", f"systemd user service: {unit or 'not installed'}",
            "flbridge install --service, then systemctl --user enable --now flbridge")
    ports = _alsa_ports()
    missing = [p for p in (PORT_IN, PORT_OUT) if p not in ports]
    if missing:
        add("fail", "MIDI ports missing: " + ", ".join(missing), "they come with the daemon: restart it")
    else:
        add("ok", f"MIDI ports '{PORT_IN}' / '{PORT_OUT}'")

    # --- FL and what's installed into it
    fl = fl_program_dir(prefix)
    if fl is None:
        add("fail", f"no FL Studio in {prefix}", "install FL with fl-studio-linux (fl install ...), or set FL_PREFIX")
        return out
    add("ok", f"FL Studio at {fl.name}")
    dest = hardware_dir(prefix)
    if not dest.is_dir():
        add("fail", "controller script not installed", "flbridge install (FL closed)")
    else:
        stale = [n for n, src in SCRIPT_FILES.items() if not _same(src, dest / n)]
        if stale:
            add("warn", "controller script out of date: " + ", ".join(stale),
                "flbridge update-script, then restart FL (or `flbridge call reload` if only flbridge_ops.py)")
        else:
            add("ok", "controller script installed and current")
    try:
        text = (prefix / "user.reg").read_text(errors="replace")
        key = fl_key(prefix)
    except (OSError, SystemExit):
        text, key = "", "FL Studio"
    dev = _reg_section(text, f"Software\\Image-Line\\{key}\\Devices\\MIDI input\\{PORT_IN}")
    if dev is None or _reg_value(dev, "Type") != "-3" or _reg_value(dev, "Enabled") != "1":
        add("fail", "FL isn't set to run the script on the flbridge port (MIDI settings)", "flbridge install (FL closed)")
    else:
        add("ok", f"FL runs the script on '{PORT_IN}' (port {_reg_value(dev, 'Port')})")
    dll, installed = plugin_dll(), fl / "Plugins/Fruity/Effects/flbridge/flbridge_x64.dll"
    if not installed.exists():
        add("fail", "native plugin not installed", "flbridge update-script, then restart FL")
    elif dll.exists() and not _same(dll, installed):
        add("warn", "native plugin differs from the build", "flbridge update-script, then restart FL")
    else:
        add("ok", "native plugin installed")
    from .arrange import template_path

    tpl = template_path(prefix)
    default = _reg_value(_reg_section(text, f"Software\\Image-Line\\{key}\\General"), "Template") or ""
    if not tpl.exists():
        add("warn", "no flbridge template", "flbridge template --default (FL closed)")
    elif not default.lower().endswith("\\flbridge\\flbridge.flp"):
        add("warn", "new projects don't start with the plugin (FL's default template is another one)",
            "flbridge template --default (FL closed)")
    else:
        add("ok", "new projects start from the flbridge template")

    # --- dialogs (needs fl-studio-linux's `fl windows` and Hyprland)
    from .dialogs import _fl, _socket_path

    if not _fl():
        add("warn", "`fl` launcher not found: FL's dialogs can't be detected", "install fl-studio-linux")
    if _socket_path() is None:
        add("warn", "no Hyprland event socket: FL's dialogs can't be detected", "")

    # --- FL running, connected, the open project
    if not fl_running(prefix):
        add("info", "FL isn't running", "start it with `fl` (after the daemon)")
        return out
    if st is None:
        return out
    if st.get("waiting"):
        add("warn", st["waiting"], "answer it in FL, or: flbridge answer ok|cancel")
    elif st["fl"].get("connected"):
        add("ok", f"FL connected: {st['fl'].get('fl', '?')}, script {st['fl'].get('script', '?')}")
    else:
        add("fail", f"FL runs but doesn't answer: {st['fl'].get('reason', '?')}",
            "if FL started before the daemon, restart FL; else check FL's MIDI settings (flbridge install)")
        return out
    if not st.get("waiting"):
        ping = client.call("bridge.ping")
        if ping.get("ok"):
            r = ping["ret"]
            add("ok", f"native plugin in the open project (track {r.get('track')}, slot {r.get('slot')})")
        else:
            add("warn", "the open project has no flbridge plugin (notes, loading sounds, listen need it)",
                "flbridge add-plugin (FL saves and restarts with it)")
        from . import plugins

        try:
            miss = plugins.missing(prefix)
        except plugins.PluginError:
            miss = None
        if miss and miss["not_scanned"]:
            names = ", ".join(p["name"] for p in miss["not_scanned"][:6])
            add("warn", f"{len(miss['not_scanned'])} plugin(s) installed in FL's prefix that FL hasn't scanned: {names}",
                "fl scan-plugins (then flbridge plugins lists them)")
        elif miss is not None:
            add("ok", "FL has scanned every plugin in its prefix")
    return out


MARK = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL", "info": "    "}


def report(prefix: Path | None = None, color: bool | None = None) -> tuple[str, int]:
    color = os.isatty(1) if color is None else color
    paint = {"ok": "32", "warn": "33", "fail": "31", "info": "2"}
    lines, worst = [], 0
    for status, what, fix in checks(prefix):
        mark = MARK[status]
        if color:
            mark = f"\033[{paint[status]}m{mark}\033[0m"
        lines.append(f"{mark} {what}")
        if fix and status != "ok":
            lines.append(f"       -> {fix}")
        worst = max(worst, {"fail": 1}.get(status, 0))
    return "\n".join(lines), worst
