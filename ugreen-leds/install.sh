#!/bin/bash
set -euo pipefail
SRC="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
DEST="${1:-/mnt/SystemApps/tools/ugreen-leds}"
[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }
for f in ugreen-leds.py start.sh build.sh rgb.patch install.sh; do
    [ -f "$SRC/$f" ] || { echo "$f missing next to install.sh" >&2; exit 1; }
done
mkdir -p "$DEST"
if [ "$SRC" != "$(cd "$DEST" && pwd)" ]; then
    cp -f "$SRC"/{ugreen-leds.py,start.sh,build.sh,rgb.patch,install.sh} "$DEST"/
fi
chmod 755 "$DEST"/{ugreen-leds.py,start.sh,build.sh,install.sh}
chmod 644 "$DEST/rgb.patch"
chmod -R a+rX "$DEST"
echo "== installed into $DEST"
sha256sum "$DEST"/{ugreen-leds.py,start.sh,build.sh,rgb.patch} | sed "s|$DEST/||"

KO="$DEST/modules/$(uname -r)/leds-mcu-68a88.ko"
want=$(grep -o 'MODULE_INFO(ugreen_rgb, "[0-9]*")' "$DEST/rgb.patch" | grep -o '[0-9]*' | tail -1)
have=$(modinfo -F ugreen_rgb "$KO" 2>/dev/null || true)
if [ "$have" != "$want" ]; then
    echo "== building driver patch v$want (have: ${have:-none})"
    "$DEST/build.sh"
fi

echo "== starting"
since=$(date '+%Y-%m-%d %H:%M:%S')
"$DEST/start.sh"
for _ in $(seq 60); do
    journalctl -u ugreen-leds --since "$since" --no-pager -o cat | grep -q "^driver:" && break
    sleep 1
done
sleep 3

echo "== check"
fail=0
v=$(modinfo -F ugreen_rgb "$KO" 2>/dev/null || echo none)
[ "$v" = "$want" ] && echo "OK   built driver is v$v" || { echo "FAIL built driver is v$v, expected v$want"; fail=1; }
[ -e /sys/class/leds/disk1/state ] && echo "OK   loaded driver is v3 (read-back available)" || { echo "FAIL loaded driver is not v3"; fail=1; }
systemctl is-active --quiet ugreen-leds && echo "OK   ugreen-leds service running" || { echo "FAIL ugreen-leds service not running"; fail=1; }
journalctl -u ugreen-leds --since "$since" --no-pager -o cat | grep -q "read-back on" \
    && echo "OK   service uses one write per change with read-back" \
    || { echo "FAIL service did not report read-back"; fail=1; }
for led in power network_stat disk1 disk2 disk3 disk4 disk5 disk6 disk7 disk8; do
    printf '     %-13s %s\n' "$led" "$(cat /sys/class/leds/$led/state 2>/dev/null || echo unreadable)"
done
echo "     (state = mode brightness R G B; mode 0 off, 1 on)"
journalctl -u ugreen-leds --since "$since" --no-pager -o cat | tail -n 15
[ $fail = 0 ] && echo "== all good" || echo "== something is wrong; send me this output"
