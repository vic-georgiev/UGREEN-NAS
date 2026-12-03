#!/bin/bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$DIR/settings"
chown 568:568 "$DIR/settings"
systemctl stop nas-panel-apply.path nas-panel-apply.service 2>/dev/null || true
systemctl reset-failed nas-panel-apply.path nas-panel-apply.service 2>/dev/null || true
systemd-run --unit=nas-panel-apply --description="NAS panel settings applier" \
    --path-property=PathChanged="$DIR/settings" \
    /usr/bin/python3 -I "$DIR/panel/apply.py"
/usr/bin/python3 -I "$DIR/panel/apply.py" || true
# The panel owns the LED settings, so it also makes sure the LED service is running after a boot.
LEDS="$(dirname "$DIR")/ugreen-leds/start.sh"
if [ -x "$LEDS" ]; then "$LEDS" || echo "nas-panel: ugreen-leds failed to start (see above)" >&2; fi
# Hardware watchdog: only if start-watchdog.sh is executable (chmod -x it to turn the watchdog off).
if [ -x "$DIR/start-watchdog.sh" ]; then "$DIR/start-watchdog.sh" || echo "nas-panel: watchdog not started" >&2; fi
echo "nas-panel: applier watching $DIR/settings (sudo journalctl -u nas-panel-apply to see what it applied)"
