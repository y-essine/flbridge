"""flbridge daemon: the one process that talks to FL. Clients (CLI, MCP server, apps) connect to its socket.

Socket: $XDG_RUNTIME_DIR/flbridge/daemon.sock, one JSON object per line.
  {"op": "mixer.set", "track": 1, "volume": 0.7}   -> run in FL, answered {"ok", "ret"|"err", "rtt_ms", ...}
       optional "timeout" (s, default 2), "main": true (serve on FL's main thread)
  {"local": "status"}                              -> connection, FL versions, counters
  {"local": "state", "path": "mixer.1.volume"}     -> the live mirror (whole, or the part at path)
  {"local": "subscribe"}                           -> {"ok": true} then one event per line, forever:
       {"ev": "state", "d": {...}}   changes, as the FL script reports them (merged into the mirror first)
       {"ev": "sync", "state": {...}} the full mirror after (re)connecting to FL
       {"ev": "fl", "connected": bool, ...}
       {"ev": "dialog", "dialogs": [...], "opened"|"closed": {...}}  FL opened or closed a dialog (dialogs.py)
  {"local": "sync"}                                -> re-read everything from FL now
  {"local": "bench", "n": 200, "size": 0}          -> round-trip benchmark
  {"local": "midi", "msgs": [[0xC0, 5], ...]}       -> send plain MIDI to FL (the selected channel gets it)
  {"local": "log", "text": "..."}                   -> a line for the activity log
  {"local": "answer", "button": "ok"|"cancel"|N}    -> click a button of FL's open dialog (dialogs.answer);
       no button: the dialog and its buttons
  {"local": "run", "action": "song-idea k=v ..."}   -> queue an action (commandbus.py): the plugin's command panel
       and `flbridge palette` run them this way, one at a time

Every op that changes something is also written, one line each, to activity.log in the FL script folder: the
flbridge plugin's window shows the last ones.

$XDG_RUNTIME_DIR/flbridge/bar.json is a summary for status bars (the ii bar's FL widget): connected, FL's
version, the dialog FL waits in, the last activity lines; rewritten on each change and every 5 s ("ts": a file
older than ~15 s means the daemon is gone).

While FL shows a dialog that a request is stuck behind (FL's thread waits in it), requests are answered at
once with an error naming the dialog, its buttons and its workspace, instead of each timing out; status shows
it, subscribers get a "dialog" event, the activity log (the plugin's window) and a desktop notification say
FL is waiting. A dialog the user opened themselves only shows in status and events.

Requests are serialized (FL is single-threaded anyway). A request FL refuses with "operation unsafe at
current time" is retried, first on FL's main thread, then with backoff up to ~1 s; ops are idempotent.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import statistics
import subprocess
import threading
import time
from pathlib import Path

from . import dialogs as dlg
from .dialogs import DialogWatch
from .link import PORT_IN, PORT_OUT, Link

RUN = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "flbridge"
SOCK = RUN / "daemon.sock"
RETRY_DELAYS = (0, 0.02, 0.05, 0.1, 0.2, 0.5)
# ops that only read: not written to the activity log the plugin's window shows
QUIET = ("hello", "ping", "echo", "watch", "snapshot", "eval", "bridge.ping", "project.path", "meters")
QUIET_SUFFIX = (".get", ".list", ".catalog", ".params", ".presets", ".info", ".slots", ".selection")
ACTIVITY_MAX = 64 * 1024


def describe(req: dict, res: dict) -> str:
    """One line for the activity log: the op and its short arguments, e.g. 'notes.add channel=8 pattern=2 notes=24'."""
    parts = [req["op"]]
    for k, v in req.items():
        if k in ("op", "main", "timeout", "id", "undo"):
            continue
        if isinstance(v, (list, tuple)):
            v = len(v)
        elif isinstance(v, str):
            v = v.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]  # a path: its file name
            v = v if len(v) <= 24 else v[:23] + "~"
        elif isinstance(v, float):
            v = round(v, 3)
        elif isinstance(v, dict):
            continue
        parts.append(f"{k}={v}")
    line = " ".join(str(x) for x in parts)
    if not res.get("ok"):
        line = "x " + line + " : " + str(res.get("err", ""))[:40]
    return line  # after "unsafe": first retry goes to FL's main thread
POLL_CONNECTED, POLL_DISCONNECTED = 5.0, 1.0


def merge(mirror: dict, d: dict) -> None:
    """Apply a script "state" event to the mirror."""
    for key in ("transport", "project", "patterns"):
        if key in d:
            mirror[key] = d[key]
    for kind in ("mixer", "channels"):
        items = mirror.setdefault(kind, [])
        n = d.get(kind + "_n")
        if n is not None:
            del items[n:]
            items.extend({} for _ in range(n - len(items)))
        for i, st in d.get(kind, {}).items():
            i = int(i)
            if i >= len(items):
                items.extend({} for _ in range(i + 1 - len(items)))
            items[i] = st


def at_path(obj, path: str | None):
    for part in (path or "").split("."):
        if not part:
            continue
        if isinstance(obj, list):
            obj = obj[int(part)]
        elif isinstance(obj, dict):
            obj = obj[part]
        else:
            raise KeyError(path)
    return obj


class Daemon:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.link = Link(self._on_event_thread)
        self.req_lock = threading.Lock()
        self.mirror: dict = {}
        self.fl: dict = {"connected": False}
        self.subscribers: set[asyncio.Queue] = set()
        self.started = time.time()
        self.counts = {"requests": 0, "retries": 0, "timeouts": 0, "events": 0, "syncs": 0}
        self.resync = asyncio.Event()
        self.activity_path: Path | None = None
        self.dialogs: list[dict] = []
        self.stuck = False  # a request timed out while a dialog was open: FL waits in it
        self.inflight: tuple[str, float, str | None] | None = None  # (op, since, confirm=): the request served
        self.timed_out: dict[int, str] = {}  # request id -> op, for answers that come late
        self.notification: str | None = None  # id of the "FL is waiting" notification shown
        self.recent: list[str] = []  # the last activity lines, for bar.json
        from .commandbus import CommandBus

        self.commands = CommandBus(self.activity)
        self.dialog_watch = DialogWatch(self._on_dialogs_thread)

    # ------------------------------------------------------------ talking to FL (blocking, worker threads)

    def waiting(self) -> str | None:
        """Why FL can't answer now, if it's a dialog."""
        if not self.dialogs:
            return None
        d = self.dialogs[0]
        asked = f", opened by {d['op']}" if d.get("op") else ""
        buttons = " / ".join(d["buttons"]) or "no buttons: `flbridge answer close` cancels it"
        return (f"FL is waiting for an answer in its '{d['title']}' dialog ({buttons}) on workspace "
                f"{d['workspace']}{asked}: nothing runs in FL until someone answers it")

    def request(self, req: dict) -> dict:
        req = dict(req)
        # confirm=BUTTON: the dialog this request makes FL open is answered with that button by the daemon
        confirm = str(req["confirm"]) if req.get("confirm") else None
        timeout = float(req.pop("timeout", 20.0 if confirm else 2.0))
        if self.stuck and self.dialogs:
            return {"ok": False, "err": self.waiting(), "dialog": self.dialogs[0], "waiting": True}
        with self.req_lock:
            self.inflight = (req.get("op", ""), time.time(), confirm)
            self.counts["requests"] += 1
            for attempt, delay in enumerate(RETRY_DELAYS):
                if delay:
                    time.sleep(delay)
                res, ms = self.link.call(req, timeout)
                rid = res.pop("id", None)
                res["rtt_ms"] = round(ms, 3)
                if res.get("timeout"):
                    self.counts["timeouts"] += 1
                if not res.get("unsafe"):
                    break
                self.counts["retries"] += 1
                req["main"] = True
            if attempt:
                res["attempts"] = attempt + 1
            self.inflight = None
        if res.get("timeout"):
            self.timed_out[rid] = req.get("op", "")
            while len(self.timed_out) > 100:
                self.timed_out.pop(next(iter(self.timed_out)))
            if self.dialogs:
                self._stuck_behind_dialog()
                res.update(err=self.waiting(), dialog=self.dialogs[0], waiting=True)
        op = req.get("op", "")
        if op and op not in QUIET and not op.endswith(QUIET_SUFFIX):
            self.activity(describe(req, res))
        return res

    def write_bar(self) -> None:
        """bar.json for status bars (see the module doc)."""
        d = self.dialogs[0] if self.dialogs else None
        data = {"ts": round(time.time(), 1), "connected": bool(self.fl.get("connected")), "fl": self.fl.get("fl"),
                "reason": None if self.fl.get("connected") else self.fl.get("reason"), "waiting": self.waiting(),
                "dialog": {k: d.get(k) for k in ("title", "buttons", "workspace", "address", "op")} if d else None,
                "recent": self.recent[-6:], "window": self.dialog_watch.main_window()}
        try:
            tmp = RUN / "bar.json.tmp"
            tmp.write_text(json.dumps(data))
            tmp.replace(RUN / "bar.json")
        except OSError:
            pass

    def activity(self, line: str) -> None:
        """Append to activity.log in the FL script folder: the flbridge plugin's window shows the last lines."""
        self.recent = (self.recent + [time.strftime("%H:%M ") + line.replace("\n", " ")[:80]])[-6:]
        if self.loop:
            self.loop.call_soon_threadsafe(self.write_bar)
        try:
            if self.activity_path is None:
                from .install import default_prefix, hardware_dir

                self.activity_path = hardware_dir(default_prefix()) / "activity.log"
            p = self.activity_path
            if not p.parent.is_dir():
                return
            with p.open("a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + line.replace("\n", " ")[:120] + "\n")
            if p.stat().st_size > ACTIVITY_MAX:
                keep = p.read_bytes()[-ACTIVITY_MAX // 4:]
                p.write_bytes(keep[keep.find(b"\n") + 1:])
        except OSError:
            pass

    # ------------------------------------------------------------ FL's dialogs (dialogs.py)

    def _on_dialogs_thread(self, dialogs: list[dict]) -> None:
        if self.loop:
            self.loop.call_soon_threadsafe(self._on_dialogs, dialogs)

    def _on_dialogs(self, dialogs: list[dict]) -> None:
        before = {d["address"]: d for d in self.dialogs}
        now = {d["address"]: d for d in dialogs}
        self.dialogs = list(now.values())
        for addr, d in now.items():
            if addr in before:
                d["op"] = before[addr].get("op")
                continue
            # opened while a request was being served (or just after it timed out): flbridge asked for it
            if self.inflight and time.time() - self.inflight[1] < 5:
                d["op"] = self.inflight[0]
                if self.inflight[2]:
                    d["confirm"] = self.inflight[2]
                    self.inflight = (*self.inflight[:2], None)  # one dialog per request
                    self.loop.run_in_executor(None, self._confirm, d)
            if d.get("op") and not d.get("confirm"):
                self._stuck_behind_dialog()
            self.broadcast({"ev": "dialog", "opened": d, "dialogs": list(now.values())})
        for addr, d in before.items():
            if addr not in now:
                if d.get("op") or self.stuck:
                    self.activity(f"FL's '{d['title']}' dialog was answered")
                self.broadcast({"ev": "dialog", "closed": d, "dialogs": list(now.values())})
        self.write_bar()
        if not self.dialogs:
            self._close_notification()
        if not self.dialogs and self.stuck:
            self.stuck = False
            self.resync.set()  # requests may have been lost meanwhile: re-read FL

    def _confirm(self, d: dict) -> None:
        """Answer the dialog a confirm= request opened; if that fails it's a dialog like any other."""
        try:
            label = dlg.answer(d["title"], d["confirm"])
            self.activity(f"answered {label} in '{d['title']}' ({d['op']} confirm={d['confirm']})")
        except (dlg.AnswerError, OSError, subprocess.SubprocessError) as e:
            self.activity(f"couldn't answer '{d['title']}' for {d['op']}: {e}"[:120])
            d.pop("confirm", None)
            if self.loop:
                self.loop.call_soon_threadsafe(self._stuck_behind_dialog)

    def _stuck_behind_dialog(self) -> None:
        if self.stuck or not self.dialogs:
            return
        self.stuck = True
        msg = self.waiting()
        print(f"flbridge: {msg}", flush=True)
        self.activity("FL waits: '" + self.dialogs[0]["title"] + "', answer it in FL (ws "
                      + str(self.dialogs[0]["workspace"]) + ")")
        if os.environ.get("FLBRIDGE_NOTIFY", "1") != "0" and shutil.which("notify-send"):
            threading.Thread(target=self._notify, args=(dict(self.dialogs[0]),), daemon=True).start()

    def _notify(self, d: dict) -> None:
        """The "FL is waiting" notification, with the dialog's buttons: one clicked there is clicked in FL. It
        doesn't expire while FL waits, and is closed when the dialog is answered in FL."""
        actions = [f"--action={n + 1}={b}" for n, b in enumerate(d["buttons"])] or ["--action=close=Cancel"]
        body = (f"'{d['title']}' on workspace {d['workspace']}" + (f", asked by {d['op']}" if d.get("op") else "")
                + ": answer it here or in FL")
        try:
            p = subprocess.Popen(["notify-send", "-a", "flbridge", "-i", "dialog-question", "-t", "0", "-p", *actions,
                                  "FL Studio is waiting for you", body],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            return
        self.notification = (p.stdout.readline() or "").strip() or None
        if not actions:
            return
        choice = (p.stdout.readline() or "").strip()  # an action's name, or nothing once it's closed
        p.wait()
        if (choice.isdigit() or choice == "close") and any(x["address"] == d["address"] for x in self.dialogs):
            try:
                label = dlg.answer(d["title"], choice)
                self.activity(f"answered {label} in '{d['title']}' from the notification")
            except (dlg.AnswerError, OSError, subprocess.SubprocessError) as e:
                self.activity(f"couldn't answer '{d['title']}': {e}"[:120])

    def _close_notification(self) -> None:
        nid, self.notification = self.notification, None
        if nid and shutil.which("gdbus"):
            subprocess.Popen(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                              "--object-path", "/org/freedesktop/Notifications",
                              "--method", "org.freedesktop.Notifications.CloseNotification", nid],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def answer(self, button: str | None) -> dict:
        d = self.dialogs[0] if self.dialogs else None
        title = d["title"] if d else next(iter(dlg.win32_dialogs()), None)
        if title is None:
            return {"ok": False, "err": "FL shows no dialog"}
        if not button:
            return {"ok": True, "dialog": title, "buttons": [b[0] for b in dlg.button_places(title)]}
        try:
            label = dlg.answer(title, str(button))
        except (dlg.AnswerError, OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "err": str(e)}
        self.activity(f"answered {label} in '{title}'")
        return {"ok": True, "dialog": title, "clicked": label}

    def bench(self, n: int = 200, size: int = 0) -> dict:
        rtts, vias, fails = [], {}, 0
        for i in range(n):
            r = self.request({"op": "echo", "data": "x" * size} if size else {"op": "ping", "t": i})
            if not r.get("ok"):
                fails += 1
                continue
            rtts.append(r["rtt_ms"])
            vias[r.get("via")] = vias.get(r.get("via"), 0) + 1
        if not rtts:
            return {"n": 0, "fails": fails}
        rtts.sort()
        q = lambda p: round(rtts[min(len(rtts) - 1, int(p * len(rtts)))], 3)  # noqa: E731
        return {"size": size, "n": len(rtts), "fails": fails, "via": vias, "min": rtts[0], "p50": q(0.5),
                "p95": q(0.95), "p99": q(0.99), "max": rtts[-1], "mean": round(statistics.fmean(rtts), 3)}

    # ------------------------------------------------------------ events and the mirror (event loop thread)

    def _on_event_thread(self, ev: dict) -> None:
        if self.loop:
            self.loop.call_soon_threadsafe(self._on_event, ev)

    def _on_event(self, ev: dict) -> None:
        self.counts["events"] += 1
        name = ev.get("ev")
        if name == "state":
            merge(self.mirror, ev.get("d", {}))
        elif name == "hello" and ev.get("instance") != self.fl.get("instance"):
            self.resync.set()
        elif name == "bye":
            self._set_connected(False, reason="script unloaded")
        elif name == "project_load":
            pass  # the script marks everything dirty and pushes the changes itself
        elif name == "late":  # the answer to a request that timed out, e.g. one FL sat in a dialog for
            res = ev.get("res", {})
            op = self.timed_out.pop(res.get("id"), None)
            if op and op not in QUIET:
                self.activity(f"{op} finished after all: " + ("ok" if res.get("ok") else str(res.get("err"))[:40]))
                ev = {"ev": "late", "op": op, "res": res}
        self.broadcast(ev)

    def broadcast(self, ev: dict) -> None:
        for q in list(self.subscribers):
            if q.qsize() > 1000:  # a stuck client: drop it rather than grow forever
                self.subscribers.discard(q)
                q.put_nowait(None)
            else:
                q.put_nowait(ev)

    def _set_connected(self, connected: bool, **info) -> None:
        was = self.fl.get("connected")
        if connected:
            self.fl = {"connected": True, **info}
        else:
            self.fl = {**self.fl, "connected": False, **info}
        if was != connected:
            print(f"flbridge: FL {'connected' if connected else 'disconnected'} {info}", flush=True)
            self.broadcast({"ev": "fl", **self.fl})
        self.write_bar()

    async def sync(self) -> bool:
        """(Re)attach to the script: hello, start watching, take the snapshot it returns as the mirror."""
        loop = asyncio.get_running_loop()
        hello = await loop.run_in_executor(None, self.request, {"op": "hello", "timeout": 1.0})
        if not hello.get("ok"):
            self._set_connected(False, reason=hello.get("err"))
            return False
        res = await loop.run_in_executor(None, self.request, {"op": "watch", "on": True, "timeout": 5.0})
        if not res.get("ok"):
            self._set_connected(False, reason=res.get("err"))
            return False
        self.mirror = res["ret"]["snapshot"]
        self.counts["syncs"] += 1
        self._set_connected(True, **hello["ret"])
        self.broadcast({"ev": "sync", "state": self.mirror})
        return True

    async def watch_fl(self) -> None:
        """Keep the connection to FL alive: poll hello, re-sync when FL (re)loads the script."""
        while True:
            try:
                await asyncio.wait_for(self.resync.wait(),
                                       POLL_CONNECTED if self.fl.get("connected") else POLL_DISCONNECTED)
            except TimeoutError:
                pass
            forced = self.resync.is_set()
            self.resync.clear()
            if forced or not self.fl.get("connected"):
                await self.sync()
                continue
            loop = asyncio.get_running_loop()
            hello = await loop.run_in_executor(None, self.request, {"op": "hello", "timeout": 1.0})
            if not hello.get("ok"):
                self._set_connected(False, reason=hello.get("err"))
            elif hello["ret"].get("instance") != self.fl.get("instance") or not hello["ret"].get("watching"):
                await self.sync()

    # ------------------------------------------------------------ clients

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        loop = asyncio.get_running_loop()

        async def send(obj) -> None:
            writer.write(json.dumps(obj).encode() + b"\n")
            await writer.drain()

        try:
            while line := await reader.readline():
                try:
                    req = json.loads(line)
                    local = req.get("local")
                    if local == "subscribe":
                        await self._stream(send)
                        return
                    if local == "status":
                        out = {"ok": True, "fl": self.fl, "dialogs": self.dialogs, "waiting": self.waiting(), "uptime": round(time.time() - self.started),
                               "counts": self.counts, "subscribers": len(self.subscribers),
                               "ports": {"fl_input": PORT_IN, "fl_output": PORT_OUT},
                               "link": self.link.stats()}
                    elif local == "state":
                        out = {"ok": True, "connected": self.fl.get("connected", False),
                               "state": at_path(self.mirror, req.get("path"))}
                    elif local == "sync":
                        out = {"ok": await self.sync(), "fl": self.fl}
                    elif local == "bench":
                        kw = {k: int(req[k]) for k in ("n", "size") if k in req}
                        out = {"ok": True, "bench": await loop.run_in_executor(None, lambda: self.bench(**kw))}
                    elif local == "log":  # a client's own line for the activity log (e.g. "arrange: 4 clips")
                        self.activity(str(req["text"]))
                        out = {"ok": True}
                    elif local == "answer":
                        out = await loop.run_in_executor(None, self.answer, req.get("button"))
                    elif local == "run":
                        out = {"ok": True, "queued": self.commands.enqueue(str(req["action"]), bool(req.get("notify")))}
                    elif local == "midi":
                        self.link.send_midi(req["msgs"])
                        out = {"ok": True}
                    elif "op" in req:
                        out = await loop.run_in_executor(None, self.request, req)
                    else:
                        out = {"ok": False, "err": "expected 'op' or 'local'"}
                except (KeyError, IndexError, ValueError) as e:
                    out = {"ok": False, "err": f"{type(e).__name__}: {e}"}
                await send(out)
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            writer.close()

    async def _bar_heartbeat(self) -> None:
        while True:
            self.write_bar()
            await asyncio.sleep(5)

    async def _stream(self, send) -> None:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(q)
        try:
            await send({"ok": True, "fl": self.fl})
            while (ev := await q.get()) is not None:
                await send(ev)
        finally:
            self.subscribers.discard(q)

    async def serve(self) -> None:
        self.loop = asyncio.get_running_loop()
        RUN.mkdir(mode=0o700, parents=True, exist_ok=True)
        SOCK.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(self.handle, path=str(SOCK), limit=64 * 1024 * 1024)
        os.chmod(SOCK, 0o600)
        print(f"flbridge daemon: ports '{PORT_IN}' / '{PORT_OUT}' (held by flbridge portd), socket {SOCK}", flush=True)
        self.dialog_watch.start()
        watcher = asyncio.create_task(self.watch_fl())
        asyncio.create_task(self._bar_heartbeat())
        asyncio.create_task(self.commands.run())
        try:
            async with server:
                await server.serve_forever()
        finally:
            watcher.cancel()


def main() -> None:
    try:
        asyncio.run(Daemon().serve())
    except KeyboardInterrupt:
        pass
