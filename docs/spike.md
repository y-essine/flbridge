# Spike results (2026-12-06)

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
  the hub must run before FL and must not restart while FL runs (a restarted client gets a new ALSA address).

## To measure with FL
- Which callbacks fire (OnIdle on FL 2026?), on which thread, and the round trip in `idle` / `wake` / `direct`
  serving modes: `flbridge bench 500 idle`, `... wake`, `... direct nowake`.
- The embedded Python's modules: `flbridge call probe`.
- The largest SysEx frame FL's script receives intact.
