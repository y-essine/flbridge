# Spike results (2026-12-06)

Historical record. Since then the hub became `flbridge daemon` and the script moved to `src/flbridge/fl/`;
see [control-plane.md](control-plane.md).

Machine: Ryzen 5 5500U, Linux 7.2, Wine 11.23-staging (Kron4ek wow64), inside the `fl` bubblewrap sandbox
(no network namespace access; /dev/snd/seq and the user's Music folder shared).

## Transport floor, no FL involved

| Path | Payload | p50 | p95 | p99 | Losses |
|---|---|---|---|---|---|
| hub -> ALSA seq -> Python stand-in for FL -> back | ping | 0.08 ms | 0.13 ms | 0.16 ms | 0/300 |
| same, 3 KB chunked into 240-char frames | 3 KB | 0.94 ms | | | 0/50 |
| hub -> ALSA seq -> **Wine winmm** (Winelib echo) -> back | ping (~40 B) | **0.036 ms** | 0.062 ms | 0.093 ms | 0/500 |
| same, one SysEx frame | 200 B | 0.052 ms | 0.098 ms | 0.125 ms | 0/200 |
| same, one SysEx frame | 1 KB | 0.105 ms | 0.229 ms | 0.299 ms | 0/100 |
| same, one SysEx frame | 3 KB | 0.286 ms | 0.427 ms | 0.456 ms | 0/50 |
| **Winsock AF_UNIX** (Wine) <-> Linux Unix socket in a shared folder | 64 B | **0.052 ms** | 0.068 ms | 0.106 ms | 0/2000 |

Conclusions:
- Wine adds nothing measurable to MIDI SysEx; the bridge's latency will be whatever FL's own dispatch to the
  controller script costs (next: measure with FL).
- Single SysEx frames of 3 KB pass through winealsa intact (the echo queues 4 KB input buffers; FL picks its own
  buffer size, so keep frames small until FL is measured).
- AF_UNIX works across the sandbox boundary (the wine-staging ws2_32-af_unix patchset is in this build), at
  ~50 us per round trip: the native plugin's link to the daemon.
- Wine sees the hub's ports as `flbridge - to-fl` and `flbridge - from-fl`, enumerated once at process start:
  the hub must run before FL and must not restart while FL runs (a restarted client gets a new ALSA address). Later solved by `flbridge portd`, which holds the ports for the daemon.

## To measure with FL
- Which callbacks fire (OnIdle on FL 2026?), on which thread, and the round trip in `idle` / `wake` / `direct`
  serving modes: `flbridge bench 500 idle`, `... wake`, `... direct nowake`.
- The embedded Python's modules: `flbridge call probe`.
- The largest SysEx frame FL's script receives intact.

## With FL (2026-12-07): FL Studio Producer Edition 26.1.7 [build 5654], scripting API 45

Script `fl/device/flbridge/` copied to `~/Music/FL/Image-Line/FL Studio/Settings/Hardware/flbridge/`; hub started
before FL; input "flbridge - to-fl" and output "flbridge - from-fl" on port 1.

Callbacks and threads:
- **OnIdle does fire** on FL 2026 (thread 36 = main thread), about every 50 ms.
- OnSysEx and OnMidiMsg run on another thread (424, FL's MIDI thread). Mixer reads and writes work from it
  (`mixer.setTrackVolume` from OnSysEx took effect and read back).
- OnInit's `hello` event never reached the hub (sent before the output port was ready?): don't rely on it; the
  daemon should ask (`hello`) instead.

Round trip, 300 requests each, 0 failures:

| Mode | Served by | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| idle, no wake CC | OnIdle | 49.7 ms | 51.3 ms | 52.6 ms | 55.5 ms |
| idle + wake CC | OnMidiMsg | 0.51 ms | 1.15 ms | 2.13 ms | 2.76 ms |
| wake | OnMidiMsg | 0.49 ms | 0.78 ms | 0.97 ms | 1.38 ms |
| direct | OnSysEx | 0.41 ms | 1.07 ms | 1.63 ms | 1.85 ms |

(idle: back-to-back requests sync to the ~50 ms idle tick, so each waits a full tick.)

Embedded Python (`flbridge call probe`): CPython 3.12.1 (MSC, 64-bit), run in a **subinterpreter**.
`_thread`, `threading`, `socket`, `select`, `mmap`, `os`, `struct`, `zlib`, `queue`, `msvcrt`, `_winapi` import;
`ctypes` doesn't ("_ctypes does not support loading in subinterpreters"). So the earlier research (no
socket/threading, OnIdle never fires) doesn't hold on 26.1.7: a socket link from the script is worth trying.

Message size: the limit is ALSA's per-client **input pool, 200 cells** (`/proc/asound/seq/clients`), not FL.
- FL -> hub: replies up to 4 KB pass (chunked or as one frame); 6 KB+ bursts overflow the hub's input pool
  (peak 200/200, rtmidi "MIDI input buffer overrun"), and the reply is lost.
- hub -> FL: requests up to 6 KB pass, 10 KB fail (Wine's input pool, also 200 cells; can't be resized from
  outside).
- A single 4 KB SysEx frame reaches FL intact. The control plane needs flow control (windowed chunks with
  acks, or pacing) for anything over ~4 KB, rather than bigger frames.
- Wine's MIDI input only accepts events from the port it subscribed to (the hub's `to-fl`); a second ALSA
  client sending to `WINE ALSA Input` is dropped silently.

MIDI assignment: the script is attached by `Type="-3"` (a user script; FL saved this after it was picked in
F10). The installer writes, while FL is closed (FL rewrites them on exit):
- `Devices\MIDI input\flbridge - to-fl`: `Enabled=1`, `Port=1`, `ScriptFolder=flbridge`, `Type=-3`,
  `IDString=-`, `ConnectionCounter=1`
- `Devices\MIDI output\flbridge - from-fl`: `Port=1`, `IDString=-`, `SendAllNotesOff=1`, `Sync=0`
With `Type=0` (what the spike first wrote) FL opens the ports but shows "(generic controller)": no script.
