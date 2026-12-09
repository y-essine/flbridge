"""The command panel's side of the daemon: the flbridge plugin's COMMANDS page and `flbridge palette` run actions
(commander.py) through it, one at a time, in the background.

Files in the FL script's folder (the plugin reads and writes them, as it does activity.log):
  actions.tsv       the catalog: "category \\t id \\t title \\t help \\t flags" (b beginner, a advanced, r restarts FL,
                    p plays); rewritten at start and whenever your actions folder changes
  commands.txt      the plugin's clicks, its last few: "TOKEN SEQ ACTION-ID" per line (TOKEN: the plugin window's
                    own, so a reopened window starts again; SEQ counts up)
  action_state.txt  what runs now and how the last ones ended, one "ID STATE text" a line (STATE: queued, running,
                    ok, err): the plugin lights its buttons from it

Everything runs as `python -m flbridge run ID` (a fresh process: an edited action file needs no daemon restart).
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

from . import commander

POLL = 0.15


class CommandBus:
    def __init__(self, activity) -> None:
        self.activity = activity  # the daemon's activity(line)
        self.queue: asyncio.Queue = asyncio.Queue()
        self.states: dict[str, tuple[str, str, float]] = {}  # id -> (state, text, when)
        self.seen: dict[str, int] = {}  # token -> last seq
        self.dir: Path | None = None
        self._sig = None
        self._cmd_mtime = None
        self.running: str | None = None

    def folder(self) -> Path | None:
        if self.dir is None:
            from .install import default_prefix, hardware_dir

            self.dir = hardware_dir(default_prefix())
        return self.dir if self.dir.is_dir() else None

    # ------------------------------------------------------------ catalog
    def _signature(self):
        sig = []
        for d in (Path(commander.__file__).parent / "actions", commander.USER_DIR):
            try:
                sig += [(p.name, p.stat().st_mtime_ns) for p in sorted(d.glob("*.py"))]
            except OSError:
                pass
        return tuple(sig)

    async def write_catalog(self, force: bool = False) -> None:
        sig = self._signature()
        if (sig == self._sig and not force) or not (d := self.folder()):
            return
        self._sig = sig
        p = await asyncio.create_subprocess_exec(sys.executable, "-m", "flbridge", "actions", "--tsv",
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate()
        if p.returncode:
            self.activity("actions: couldn't build the catalog: " + err.decode(errors="replace").strip()[-90:])
            return
        tmp = d / "actions.tsv.tmp"
        tmp.write_bytes(out)
        tmp.replace(d / "actions.tsv")
        for line in err.decode(errors="replace").splitlines():
            if line.startswith("skipped"):
                self.activity("actions: " + line[:110])

    # ------------------------------------------------------------ clicks
    def _read_commands(self, initial: bool = False) -> list[str]:
        d = self.folder()
        if not d:
            return []
        p = d / "commands.txt"
        try:
            st = p.stat().st_mtime_ns
        except OSError:
            return []
        if st == self._cmd_mtime:
            return []
        self._cmd_mtime = st
        new = []
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        for line in lines:
            f = line.split()
            if len(f) < 3 or not f[1].isdigit():
                continue
            token, seq = f[0], int(f[1])
            if seq > self.seen.get(token, 0):
                self.seen[token] = seq
                if not initial:
                    new.append(" ".join(f[2:]))
        return new

    def enqueue(self, spec: str, notify: bool = False) -> int:
        aid = spec.split()[0]
        self.states[aid] = ("queued", "", time.time())
        self.write_states()
        self.queue.put_nowait((spec, notify))
        return self.queue.qsize()

    def write_states(self) -> None:
        d = self.folder()
        if not d:
            return
        now = time.time()
        self.states = {k: v for k, v in self.states.items() if v[0] in ("queued", "running") or now - v[2] < 60}
        lines = [f"{k} {s} {t}".rstrip() for k, (s, t, _w) in sorted(self.states.items(), key=lambda kv: kv[1][2])]
        try:
            tmp = d / "action_state.txt.tmp"
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(d / "action_state.txt")
        except OSError:
            pass

    async def _worker(self) -> None:
        import json
        import shlex

        while True:
            spec, notify = await self.queue.get()
            parts = shlex.split(spec)
            aid = parts[0]
            self.running = aid
            self.states[aid] = ("running", "", time.time())
            self.write_states()
            t0 = time.time()
            p = await asyncio.create_subprocess_exec(sys.executable, "-m", "flbridge", "run", *parts,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await p.communicate()
            try:
                res = json.loads(out)
            except ValueError:
                res = {"ok": False, "title": aid, "error": (err.decode(errors="replace").strip().splitlines() or ["?"])[-1]}
            secs = time.time() - t0
            if res.get("ok"):
                self.states[aid] = ("ok", f"{secs:.1f}s", time.time())
                self.activity(f"done: {res.get('title', aid)} ({secs:.1f} s)")
            else:
                msg = str(res.get("error") or "failed").replace("\n", " ")[:100]
                self.states[aid] = ("err", msg, time.time())
                self.activity(f"{res.get('title', aid)}: {msg}")
            self.running = None
            self.write_states()
            if notify:  # from the palette: the person isn't looking at FL
                said = [ln.strip() for ln in err.decode(errors="replace").splitlines() if ln.startswith("  ")]
                body = "\n".join(said[-3:]) if res.get("ok") else str(res.get("error"))
                await asyncio.create_subprocess_exec("notify-send", "-a", "flbridge", "-i", "audio-x-generic",
                                                     str(res.get("title", aid)), body or "done")

    async def run(self) -> None:
        asyncio.create_task(self._worker())
        self._read_commands(initial=True)  # clicks from before this daemon started stay unanswered
        await self.write_catalog(force=True)
        self.write_states()
        n = 0
        while True:
            await asyncio.sleep(POLL)
            for spec in self._read_commands():
                self.enqueue(spec)
            n += 1
            if n % 13 == 0:  # ~2 s
                await self.write_catalog()
                if not self.running and self.queue.empty():
                    self.write_states()  # old results fade out
