#!/usr/bin/env bash
# Build flbridge_x64.dll (a Windows PE DLL) on Linux, with no Windows SDK or MinGW:
#   clang-cl (system LLVM) + the Windows headers and import libraries that ship with Wine + lld-link (rust-lld).
# Needs the FL Studio SDK headers (fp_plugclass.h, fp_def.h) in $FLSDK (default third_party/flsdk; not in git).
set -euo pipefail
cd "$(dirname "$0")/.."
WINE=${WINE_BUILD:-$HOME/.local/share/wine-builds/wine-11.23-staging-amd64-wow64}
FLSDK=${FLSDK:-third_party/flsdk}
OUT=${OUT:-build/plugin}
LLD=${LLD_LINK:-$(command -v lld-link || ls "$HOME"/.rustup/toolchains/*/lib/rustlib/x86_64-unknown-linux-gnu/bin/gcc-ld/lld-link 2>/dev/null | head -1)}
[[ -f $FLSDK/fp_plugclass.h ]] || { echo "FL SDK headers not found in $FLSDK (set FLSDK)" >&2; exit 1; }
[[ -x $LLD ]] || { echo "no lld-link (install lld, or rustup's rust-lld)" >&2; exit 1; }
mkdir -p "$OUT"
clang-cl --target=x86_64-pc-windows-msvc /c /O2 /GS- /GR- /EHs-c- /Zl /W3 /std:c++17 \
  -Wno-ignored-pragma-intrinsic -Wno-microsoft-cast -Wno-pragma-pack \
  /DWIN32 /D_WIN64 /DUNICODE /D_UNICODE /D_ACRTIMP= /DWINE_NO_TRACE_MSGS \
  -imsvc "$WINE/include/wine/msvcrt" -imsvc "$WINE/include/wine/windows" -I "$FLSDK" \
  /Fo"$OUT/flbridge_plugin.obj" plugin/flbridge_plugin.cpp
LIBS="$WINE/lib/wine/x86_64-windows"
"$LLD" /nologo /dll /machine:x64 /nodefaultlib /entry:DllMain /subsystem:windows \
  /out:"$OUT/flbridge_x64.dll" "$OUT/flbridge_plugin.obj" \
  "$LIBS/libkernel32.a" "$LIBS/libshell32.a" "$LIBS/libuser32.a" "$LIBS/libgdi32.a"
echo "$OUT/flbridge_x64.dll"
