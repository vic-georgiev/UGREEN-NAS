#!/bin/bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
modprobe it87_wdt timeout=60
for _ in $(seq 20); do
    grep -qs "^IT87" /sys/class/watchdog/watchdog*/identity && break
    sleep 0.5
done
systemctl stop nas-watchdog.service 2>/dev/null || true
systemctl reset-failed nas-watchdog.service 2>/dev/null || true
systemd-run --unit=nas-watchdog --description="UGREEN hardware watchdog feeder" \
    --property=Restart=always --property=RestartSec=5 \
    /usr/bin/python3 -I "$DIR/watchdog-feeder.py"
echo "nas-panel: hardware watchdog held by nas-watchdog.service (60 s timeout, reset every 10 s)"
