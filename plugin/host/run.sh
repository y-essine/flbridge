#!/usr/bin/env bash
# Run the plugin in the headless test host: plugin/host/run.sh [rate] [seconds] [sine Hz] [sine dB]
# Uses its own Wine prefix (~/.cache/flbridge/test-prefix), never FL's. Writes build/host/ui.bmp (and ui.png if
# Python has PIL). Exit code: the number of failed checks.
set -euo pipefail
cd "$(dirname "$0")/../.."
WINE=${WINE_BUILD:-$HOME/.local/share/wine-builds/wine-11.23-staging-amd64-wow64}
export WINEPREFIX=${FBHOST_PREFIX:-$HOME/.cache/flbridge/test-prefix}
export WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
OUT=build/host
[[ -f $OUT/fbhost.exe ]] || plugin/host/build.sh >/dev/null
[[ -d $WINEPREFIX ]] || "$WINE/bin/wine" wineboot -i >/dev/null 2>&1
"$WINE/bin/wineserver" -p 600 2>/dev/null || true  # keep it up between runs: a second run starts in ~1 s instead of ~10
rm -f "$OUT/ui.bmp" "$OUT/ui_commands.bmp"
# the command panel's catalog: the real one (the daemon writes it in FL's script folder), if there is one
DOCS="$WINEPREFIX/drive_c/users/$USER/Documents/Image-Line/FL Studio/Settings/Hardware/flbridge"
mkdir -p "$DOCS"  # (flbridge plugin test sets FBHOST_CATALOG)
if [[ -n ${FBHOST_CATALOG:-} && -f $FBHOST_CATALOG ]]; then cp "$FBHOST_CATALOG" "$DOCS/actions.tsv"; else rm -f "$DOCS/actions.tsv"; fi
set +e
"$WINE/bin/wine" "$OUT/fbhost.exe" "Z:$(pwd)/build/plugin/flbridge_x64.dll" "Z:$(pwd)/$OUT" "$@" 2>/dev/null | tr -d '\r'
code=${PIPESTATUS[0]}
set -e
# ui.bmp (32-bit, top-down) -> ui.png, with the standard library only
for img in ui ui_commands; do
[[ -f $OUT/$img.bmp ]] && python3 - "$OUT/$img.bmp" "$OUT/$img.png" <<'PY' && echo "png $OUT/$img.png"
import struct, sys, zlib
d = open(sys.argv[1], "rb").read()
off, w, h = struct.unpack_from("<I", d, 10)[0], *struct.unpack_from("<ii", d, 18)
h = abs(h)
rows = b"".join(b"\0" + bytes(c for i in range(w) for c in (d[off + (y * w + i) * 4 + 2], d[off + (y * w + i) * 4 + 1], d[off + (y * w + i) * 4])) for y in range(h))
chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
open(sys.argv[2], "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
PY
done
exit $code
