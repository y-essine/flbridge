"""Install the flbridge controller script into FL Studio and assign it to the daemon's MIDI ports.

FL rewrites its MIDI device settings when it exits, so the registry is written only while FL is closed.
What FL needs (found in the spike, docs/spike.md): under HKCU\\Software\\Image-Line\\FL Studio <N>\\Devices,
  MIDI input\\flbridge - to-fl:    Enabled=1, Port=<p>, ScriptFolder=flbridge, Type=-3 (a user script)
  MIDI output\\flbridge - from-fl: Port=<p>
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .link import PORT_IN, PORT_OUT

HERE = Path(__file__).resolve().parent
SCRIPT_FILES = {"device_flbridge.py": HERE / "fl/device_flbridge.py", "flbridge_ops.py": HERE / "fl/flbridge_ops.py",
                "flbridge_wire.py": HERE / "wire.py"}
FOLDER = "flbridge"


def default_prefix() -> Path:
    return Path(os.environ.get("FL_PREFIX", Path.home() / ".local/share/wineprefixes/fl-studio"))


def user_data(prefix: Path) -> Path:
    """FL's user data folder (Documents/Image-Line/...). The `fl` launcher mounts ~/Music/FL as Documents."""
    music = Path(os.environ.get("FL_MUSIC", Path.home() / "Music/FL"))
    if (music / "Image-Line").is_dir():
        return music
    return prefix / "drive_c/users" / os.environ.get("USER", "user") / "Documents"


def hardware_dir(prefix: Path) -> Path:
    return user_data(prefix) / "Image-Line/FL Studio/Settings/Hardware" / FOLDER


def plugin_dll() -> Path:
    """The native plugin to install: $FLBRIDGE_PLUGIN_DLL, else a local build (plugin/build.sh, in a clone),
    else the prebuilt copy the PyPI package carries."""
    if env := os.environ.get("FLBRIDGE_PLUGIN_DLL"):
        return Path(env).expanduser()
    built = HERE.parents[1] / "build/plugin/flbridge_x64.dll"
    return built if built.exists() else HERE / "plugin/flbridge_x64.dll"


def fl_program_dir(prefix: Path) -> Path | None:
    found = sorted((prefix / "drive_c/Program Files/Image-Line").glob("FL Studio*/FL64.exe"))
    return found[-1].parent if found else None


def install_plugin(prefix: Path, dll: Path | None = None) -> str | None:
    """Copy the native plugin into FL's Plugins/Fruity/Effects/flbridge (by rename, so it's safe while FL has
    the old one loaded; FL uses the new one after a restart). FL lists it after Options > Manage plugins >
    Find installed plugins; then add it to a mixer slot once (and keep it in your template)."""
    dll = dll or plugin_dll()
    fl = fl_program_dir(prefix)
    if fl is None or not dll.exists():
        return None
    dest = fl / "Plugins/Fruity/Effects/flbridge"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / ".flbridge_x64.dll.new"
    shutil.copyfile(dll, tmp)
    tmp.replace(dest / "flbridge_x64.dll")
    (dest / "Plugin.nfo").write_text("ps_vendorname=flbridge\r\n")
    return str(dest / "flbridge_x64.dll")


def fl_running(prefix: Path) -> bool:
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = cmdline.read_bytes().split(b"\0")
        except OSError:
            continue
        if any(a.endswith(b"FL64.exe") or a.endswith(b"FL.exe") for a in args) and str(prefix).encode() in b" ".join(args):
            return True
    return False


def fl_key(prefix: Path) -> str:
    """The registry key of the newest FL version that has run in this prefix, e.g. 'FL Studio 26'."""
    text = (prefix / "user.reg").read_text(errors="replace")
    versions = sorted({int(v) for v in re.findall(r"\[Software\\\\Image-Line\\\\FL Studio (\d+)\\\\", text)})
    if not versions:
        raise SystemExit(f"no FL Studio settings in {prefix}/user.reg: run FL once first")
    return f"FL Studio {versions[-1]}"


def used_ports(prefix: Path, key: str) -> set[int]:
    """MIDI port numbers other devices already use (so ours doesn't collide)."""
    text = (prefix / "user.reg").read_text(errors="replace")
    used = set()
    for m in re.finditer(r"\[Software\\\\Image-Line\\\\" + re.escape(key) + r"\\\\Devices\\\\MIDI (?:input|output)"
                         r"\\\\([^\]]+)\][^\[]*?\"Port\"=\"(-?\d+)\"", text):
        if not m.group(1).startswith("flbridge"):
            used.add(int(m.group(2)))
    return used


def reg(prefix: Path, *args: str) -> None:
    env = dict(os.environ, FL_PREFIX=str(prefix), WINEPREFIX=str(prefix), WINEDEBUG="-all")
    cmd = ["fl", "reg", *args] if shutil.which("fl") else ["wine", "reg", *args]
    subprocess.run(cmd, env=env, check=True, stdout=subprocess.DEVNULL)


def install(prefix: Path | None = None, port: int | None = None, force: bool = False) -> dict:
    prefix = prefix or default_prefix()
    if not (prefix / "user.reg").exists():
        raise SystemExit(f"no Wine prefix at {prefix} (set FL_PREFIX)")
    if fl_running(prefix) and not force:
        raise SystemExit("FL Studio is running: close it first (it rewrites its MIDI settings on exit)")
    dest = hardware_dir(prefix)
    dest.mkdir(parents=True, exist_ok=True)
    for name, src in SCRIPT_FILES.items():
        shutil.copyfile(src, dest / name)
    key = fl_key(prefix)
    if port is None:
        port = next(p for p in range(1, 256) if p not in used_ports(prefix, key))
    base = f"HKCU\\Software\\Image-Line\\{key}\\Devices"
    values_in = {"ConnectionCounter": "1", "Enabled": "1", "IDString": "-", "Port": str(port),
                 "ScriptFolder": FOLDER, "Type": "-3"}
    values_out = {"IDString": "-", "Port": str(port), "SendAllNotesOff": "1", "Sync": "0"}
    for sub, values in ((f"MIDI input\\{PORT_IN}", values_in), (f"MIDI output\\{PORT_OUT}", values_out)):
        for name, value in values.items():
            reg(prefix, "add", f"{base}\\{sub}", "/v", name, "/d", value, "/f")
    plugin = install_plugin(prefix)
    return {"script": str(dest), "registry": f"{base}\\MIDI input|output", "port": port, "fl": key,
            "plugin": plugin or f"not installed: no plugin at {plugin_dll()} (plugin/build.sh, or set FLBRIDGE_PLUGIN_DLL)"}


def update_script(prefix: Path | None = None) -> dict:
    """Copy the script files only (safe while FL runs; reload the script in FL to pick them up)."""
    dest = hardware_dir(prefix or default_prefix())
    if not dest.is_dir():
        raise SystemExit(f"{dest} doesn't exist: run `flbridge install` first")
    for name, src in SCRIPT_FILES.items():
        shutil.copyfile(src, dest / name)
    return {"script": str(dest), "plugin": install_plugin(prefix or default_prefix())}


def uninstall(prefix: Path | None = None, force: bool = False) -> dict:
    prefix = prefix or default_prefix()
    if fl_running(prefix) and not force:
        raise SystemExit("FL Studio is running: close it first")
    dest = hardware_dir(prefix)
    if dest.is_dir():
        shutil.rmtree(dest)
    fl = fl_program_dir(prefix)
    if fl and (fl / "Plugins/Fruity/Effects/flbridge").is_dir():
        shutil.rmtree(fl / "Plugins/Fruity/Effects/flbridge")
    base = f"HKCU\\Software\\Image-Line\\{fl_key(prefix)}\\Devices"
    for sub in (f"MIDI input\\{PORT_IN}", f"MIDI output\\{PORT_OUT}"):
        try:
            reg(prefix, "delete", f"{base}\\{sub}", "/f")
        except subprocess.CalledProcessError:
            pass
    return {"removed": str(dest)}


SERVICE = """[Unit]
Description=flbridge daemon (FL Studio control bridge; must start before FL)

[Service]
ExecStart={exe} daemon
Restart=on-failure
# the daemon starts the port holder (flbridge portd), which must outlive daemon restarts: FL stays bound to its ports
KillMode=process

[Install]
WantedBy=default.target
"""


def write_service() -> Path:
    exe = shutil.which("flbridge") or "flbridge"
    path = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user/flbridge.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SERVICE.format(exe=exe))
    return path
