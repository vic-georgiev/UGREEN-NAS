#!/bin/bash
# Compile-check rgb.patch against any local kernel headers (not the NAS kernel; this only proves the
# patch applies to UGREEN's pinned source and compiles). Usage: tests/build-led-patch.sh [headers-dir]
set -euo pipefail
ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
eval "$(grep -E '^UG_(COMMIT|SHA256)=' "$ROOT/ugreen-leds/build.sh")"
UG_URL="https://raw.githubusercontent.com/ugreen-opensource/kernel-6.12/${UG_COMMIT}/drivers/ugreen/dxp68a88/leds-mcu-68a88.c"
HEADERS="${1:-$(ls -d /usr/src/linux-headers-*-generic 2>/dev/null | head -1)}"
[ -d "$HEADERS" ] || { echo "no kernel headers found; pass a headers directory" >&2; exit 1; }
W="$ROOT/tests/.cache/ledbuild"
rm -rf "$W" && mkdir -p "$W"
curl -fsSL "$UG_URL" -o "$W/leds-mcu-68a88.c"
echo "$UG_SHA256  $W/leds-mcu-68a88.c" | sha256sum -c -
(cd "$W" && patch -p1 --forward --quiet < "$ROOT/ugreen-leds/rgb.patch")
printf "obj-m := leds-mcu-68a88.o\nccflags-y += -Wno-error\n" > "$W/Kbuild"
make -s -C "$HEADERS" M="$W" modules 2>&1 | grep -E "error" || true
modinfo "$W/leds-mcu-68a88.ko" | grep -E "ugreen_rgb|parm"
echo "patch v$(modinfo -F ugreen_rgb "$W/leds-mcu-68a88.ko") compiles against $HEADERS"
