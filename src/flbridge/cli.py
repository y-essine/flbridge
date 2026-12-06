"""flbridge command line.

  flbridge hub                      own the MIDI ports and serve clients (start before FL)
  flbridge call OP [k=v ...]        send one request to the FL script, e.g. flbridge call hello
  flbridge eval 'PYTHON'            run Python in FL's controller interpreter (research), result = `_`
  flbridge status                   hub state and recent FL events
  flbridge bench [n] [mode] [size]  round-trip benchmark (mode: idle | wake | direct; nowake to skip the CC)
"""

from __future__ import annotations

import asyncio
import json
import sys

from . import hub


def _val(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    cmd, rest = args[0], args[1:]
    if cmd == "hub":
        asyncio.run(hub.serve())
        return
    if cmd == "call":
        req = {"op": rest[0], **{k: _val(v) for k, v in (a.split("=", 1) for a in rest[1:])}}
    elif cmd == "eval":
        req = {"op": "eval", "src": rest[0], "timeout": 5}
    elif cmd == "status":
        req = {"local": "status"}
    elif cmd == "bench":
        req = {"local": "bench", "n": int(rest[0]) if rest else 200, "mode": rest[1] if len(rest) > 1 else "idle",
               "size": int(rest[2]) if len(rest) > 2 and rest[2].isdigit() else 0, "wake": "nowake" not in rest}
    else:
        sys.exit(f"unknown command {cmd!r}\n\n{__doc__.strip()}")
    print(json.dumps(hub.request(req), indent=2))
