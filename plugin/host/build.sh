#!/usr/bin/env bash
# Build fbhost.exe, the headless test host (plugin/host/fbhost.cpp), the same way as the plugin (plugin/build.sh).
# The host class's ~40 methods are stubbed from the SDK header at build time (the SDK stays out of git).
set -euo pipefail
cd "$(dirname "$0")/../.."
WINE=${WINE_BUILD:-$HOME/.local/share/wine-builds/wine-11.23-staging-amd64-wow64}
FLSDK=${FLSDK:-third_party/flsdk}
OUT=${OUT:-build/host}
LLD=${LLD_LINK:-$(command -v lld-link || ls "$HOME"/.rustup/toolchains/*/lib/rustlib/x86_64-unknown-linux-gnu/bin/gcc-ld/lld-link 2>/dev/null | head -1)}
[[ -f $FLSDK/fp_plugclass.h ]] || { echo "FL SDK headers not found in $FLSDK (set FLSDK)" >&2; exit 1; }
mkdir -p "$OUT"
python3 - "$FLSDK/fp_plugclass.h" > "$OUT/host_stubs.h" <<'PY'
import re, sys
src = open(sys.argv[1], encoding="latin-1").read()
body = src[src.index("class TFruityPlugHost"):]
body = body[:body.index("\n};")]
for m in re.finditer(r"virtual\s+([\w\s\*]+?)\s*_stdcall\s+(\w+)\s*\(([^)]*)\)\s*=\s*0\s*;", body):
    ret, name, args = m.group(1).strip(), m.group(2), m.group(3).strip()
    if name == "Dispatcher":
        continue
    value = "" if ret == "void" else " return {};" if "*" not in ret else " return nullptr;"
    print(f"    {ret} _stdcall {name}({args}) override {{{value}}}")
PY
clang-cl --target=x86_64-pc-windows-msvc /c /O2 /GS- /GR- /EHs-c- /Zl /W3 /std:c++17 \
  -Wno-ignored-pragma-intrinsic -Wno-microsoft-cast -Wno-pragma-pack -Wno-unused-parameter \
  /DWIN32 /D_WIN64 /DUNICODE /D_UNICODE /D_ACRTIMP= /DWINE_NO_TRACE_MSGS \
  -imsvc "$WINE/include/wine/msvcrt" -imsvc "$WINE/include/wine/windows" -I "$FLSDK" -I "$OUT" \
  /Fo"$OUT/fbhost.obj" plugin/host/fbhost.cpp
LIBS="$WINE/lib/wine/x86_64-windows"
"$LLD" /nologo /machine:x64 /nodefaultlib /entry:start /subsystem:console \
  /out:"$OUT/fbhost.exe" "$OUT/fbhost.obj" \
  "$LIBS/libkernel32.a" "$LIBS/libshell32.a" "$LIBS/libuser32.a" "$LIBS/libgdi32.a"
echo "$OUT/fbhost.exe"
