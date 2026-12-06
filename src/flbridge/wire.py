"""SysEx framing shared with fl/device/flbridge/device_flbridge.py (keep the two in step).

Frame: F0 7D 46 42 <ver> <type> <ASCII JSON> F7. JSON uses ensure_ascii so every byte is 7-bit.
Messages over CHUNK JSON chars are split into TYPE_CHUNK frames: {"id","t","seq","of","d"}.
"""

from __future__ import annotations

import json
import os

MAGIC = bytes((0x7D, 0x46, 0x42))
PROTO = 1
T_REQ, T_RES, T_EVT, T_CHUNK = 1, 2, 3, 4
CHUNK = int(os.environ.get("FLBRIDGE_CHUNK", "240"))  # spike: override to test big single frames
WAKE = bytes((0xBF, 119, 1))  # CC 119 on channel 16


def encode(ftype: int, obj: dict) -> list[bytes]:
    text = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    head = b"\xf0" + MAGIC + bytes((PROTO,))
    if len(text) <= CHUNK:
        return [head + bytes((ftype,)) + text.encode("ascii") + b"\xf7"]
    parts = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)]
    mid = obj.get("id", 0)
    return [
        head
        + bytes((T_CHUNK,))
        + json.dumps({"id": mid, "t": ftype, "seq": i, "of": len(parts), "d": p}, separators=(",", ":")).encode("ascii")
        + b"\xf7"
        for i, p in enumerate(parts)
    ]


class Decoder:
    def __init__(self) -> None:
        self._chunks: dict[int, dict[int, str]] = {}

    def feed(self, raw: bytes | list[int]) -> tuple[int, dict] | None:
        b = bytes(raw)
        if len(b) < 7 or b[0] != 0xF0 or b[-1] != 0xF7 or b[1:4] != MAGIC or b[4] != PROTO:
            return None
        ftype, obj = b[5], json.loads(b[6:-1].decode("ascii"))
        if ftype != T_CHUNK:
            return ftype, obj
        parts = self._chunks.setdefault(obj["id"], {})
        parts[obj["seq"]] = obj["d"]
        if len(parts) < obj["of"]:
            return None
        del self._chunks[obj["id"]]
        return obj["t"], json.loads("".join(parts[i] for i in range(obj["of"])))
