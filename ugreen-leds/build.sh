#!/bin/bash
# Build UGREEN's own GPL front-panel LED driver (leds-mcu-68a88: DXP6800/DXP8800 series)
# for the running TrueNAS kernel, inside a throwaway Debian container.
#
# Source: github.com/ugreen-opensource/kernel-6.12, drivers/ugreen/dxp68a88/leds-mcu-68a88.c
# Pinned to an exact commit AND checked against a SHA-256, so a changed upstream file is refused.
#
# Local patch rgb.patch (next to this script) adds a free-RGB "rgb" attribute, makes one brightness
# write enough to turn an LED on at a given intensity (linux_brightness, so no "on" gets lost in the
# driver's work queue), adds a read-back "state" attribute, and quiets per-change kernel log lines;
# it is applied after the checksum check.
#
# Run on the NAS as root (needs the Apps service running, for Docker).
# Re-run after every TrueNAS update: modules are kept per kernel under modules/<kernel>/.
set -euo pipefail

UG_COMMIT=c75c5abd60dd45f45966720293ce1ee505fb8615
UG_SHA256=7f626835f9dd4b7526a6acabb216f1deed34f754dbe80e8a67b43025cee75f1e
UG_URL="https://raw.githubusercontent.com/ugreen-opensource/kernel-6.12/${UG_COMMIT}/drivers/ugreen/dxp68a88/leds-mcu-68a88.c"

repo=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
release=$(uname -r)
[[ $(uname -m) == x86_64 ]] || { echo "Only x86_64 is supported" >&2; exit 1; }
headers=$(readlink -f "/lib/modules/$release/build")
[[ -d $headers ]] || { echo "Kernel headers not found at $headers" >&2; exit 1; }
[[ $headers == /usr/src/* ]] || { echo "Expected headers under /usr/src, got $headers" >&2; exit 1; }

gcc_major=$(sed -n 's/.*gcc (Debian \([0-9]\+\)\..*/\1/p' /proc/version)
case $gcc_major in
    12) image=debian:bookworm ;;
    14) image=debian:trixie ;;
    *) echo "Unsupported kernel compiler 'gcc $gcc_major'" >&2; exit 1 ;;
esac

[[ -f $repo/rgb.patch ]] || { echo "rgb.patch missing next to build.sh" >&2; exit 1; }
out="$repo/modules/$release"
mkdir -p "$out"
tmp=$(mktemp --suffix=.ko "$repo/modules/.leds.XXXXXX")
trap 'rm -f "$tmp"' EXIT
echo "Building leds-mcu-68a88 (ugreen-opensource ${UG_COMMIT:0:7}) for $release with gcc-$gcc_major in $image"

# Kernel headers are mounted read-only from the host; the .ko comes back on stdout (fd 3); logs on stderr.
# The patch is mounted as a file too (it used to travel in an environment variable, which got the
# docker client killed on TrueNAS once the patch grew).
docker run --rm --platform linux/amd64 -v /usr/src:/usr/src:ro -v "$repo/rgb.patch:/rgb.patch:ro" \
    -e GCC="$gcc_major" -e HEADERS="$headers" -e RELEASE="$release" \
    -e UG_URL="$UG_URL" -e UG_SHA256="$UG_SHA256" \
    "$image" bash -euo pipefail -c '
        exec 3>&1 1>&2
        apt-get update -qq
        apt-get install -y -qq --no-install-recommends \
            "gcc-$GCC" make curl ca-certificates libelf-dev bc kmod patch >/dev/null </dev/null
        ln -sf "/usr/bin/gcc-$GCC" /usr/bin/gcc
        mkdir /src && cd /src
        curl -fsSL "$UG_URL" -o leds-mcu-68a88.c
        echo "$UG_SHA256  leds-mcu-68a88.c" | sha256sum -c -
        patch -p1 --forward < /rgb.patch
        grep -q "dev_attr_rgb" leds-mcu-68a88.c
        grep -q "linux_brightness" leds-mcu-68a88.c
        grep -q "dev_attr_state" leds-mcu-68a88.c
        # TrueNAS builds with warnings-as-errors; UGREEN code has 3 harmless unused-variable warnings
        printf "obj-m := leds-mcu-68a88.o\nccflags-y += -Wno-error\n" > Kbuild
        make -C "$HEADERS" M=/src CC="gcc-$GCC" modules
        vermagic=$(modinfo -F vermagic /src/leds-mcu-68a88.ko)
        [[ $vermagic == "$RELEASE "* ]] || { echo "vermagic mismatch: $vermagic" >&2; exit 1; }
        cat /src/leds-mcu-68a88.ko >&3
    ' >"$tmp"

vermagic=$(modinfo -F vermagic "$tmp")
[[ $vermagic == "$release "* ]] || { echo "vermagic mismatch on the host: $vermagic" >&2; exit 1; }
chmod 644 "$tmp"
mv "$tmp" "$out/leds-mcu-68a88.ko"
trap - EXIT
echo "Built $out/leds-mcu-68a88.ko"
