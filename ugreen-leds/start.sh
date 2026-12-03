#!/bin/bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KO="$DIR/modules/$(uname -r)/leds-mcu-68a88.ko"

systemctl stop ugreen-leds.service 2>/dev/null || true
systemctl reset-failed ugreen-leds.service 2>/dev/null || true

loaded_ver() {
    if [ -e /sys/class/leds/disk1/state ]; then echo 3
    elif [ -e /sys/module/leds_mcu_68a88/parameters/linux_brightness ]; then echo 2
    elif [ -e /sys/class/leds/disk1/rgb ]; then echo 1
    else echo 0
    fi
}
if grep -q '^leds_mcu_68a88 ' /proc/modules && [ -f "$KO" ]; then
    built=$(modinfo -F ugreen_rgb "$KO" 2>/dev/null || true)
    if [ -n "$built" ] && [ "$built" -gt "$(loaded_ver)" ]; then
        echo "ugreen-leds: reloading the driver (loaded patch v$(loaded_ver), built v$built)"
        rmmod leds_mcu_68a88
        sleep 1
    fi
fi
if ! grep -q '^leds_mcu_68a88 ' /proc/modules; then
    if [ ! -f "$KO" ]; then
        echo "ugreen-leds: $KO not found; run $DIR/build.sh for this kernel" >&2
        exit 1
    fi
    insmod "$KO"
fi
for _ in $(seq 50); do
    [ -e /sys/class/leds/disk8 ] && break
    sleep 0.2
done
[ -e /sys/class/leds/disk8 ] || { echo "ugreen-leds: LED controller did not appear" >&2; exit 1; }
echo "ugreen-leds: driver patch v$(loaded_ver) loaded (built: v$(modinfo -F ugreen_rgb "$KO" 2>/dev/null || echo none))"

ENVARGS=()
[ -f "$DIR/leds.env" ] && ENVARGS=(--property=EnvironmentFile="$DIR/leds.env")
systemd-run --unit=ugreen-leds --description="UGREEN front panel LEDs" \
    --property=Restart=on-failure --property=RestartSec=10 \
    "${ENVARGS[@]}" /usr/bin/python3 -I "$DIR/ugreen-leds.py"
echo "ugreen-leds: started (sudo journalctl -u ugreen-leds -f to watch)"
