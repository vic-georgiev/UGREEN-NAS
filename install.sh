#!/bin/bash
# Install or update everything (fans, LEDs, panel, watchdog) from this repo copy onto the NAS.
# Also the step to run after every TrueNAS update: it rebuilds both kernel modules when the
# running kernel has none yet.
#
#   sudo bash /mnt/NAS/NAS/UGREEN-NAS/install.sh [tools-dir]      (default /mnt/SystemApps/tools)
#
# Safe to run again: it only rebuilds what is missing and never touches your saved settings.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
TOOLS="${1:-/mnt/SystemApps/tools}"
FAN="$TOOLS/ugreen-fan"
PANEL="$TOOLS/nas-panel"
LEDS="$TOOLS/ugreen-leds"
KREL="$(uname -r)"
# shellcheck source=/dev/null
. "$REPO/ugreen-fan/UPSTREAM"

[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }
[ -d "$(dirname "$TOOLS")" ] || { echo "$(dirname "$TOOLS") not found (is the pool imported?)" >&2; exit 1; }
mkdir -p "$TOOLS"
step() { printf '\n== %s\n' "$*"; }

step "ugreen-fan (fan regulator, upstream $UPSTREAM_COMMIT + zones.patch)"
fgit() { git -c safe.directory="$FAN" -C "$FAN" "$@"; }
if [ ! -d "$FAN/.git" ]; then
    [ -e "$FAN" ] && { echo "$FAN exists but is not a git checkout; move it away first" >&2; exit 1; }
    git clone --quiet "$UPSTREAM_REPO" "$FAN"
    fgit checkout --quiet "$UPSTREAM_COMMIT"
fi
if fgit apply --reverse --check "$REPO/ugreen-fan/zones.patch" 2>/dev/null; then
    echo "zones.patch already applied"
else
    # An older zones.patch (or none): reset the tracked files to the pinned upstream commit, then
    # apply this one. Untracked files (config.toml, modules/) are kept.
    fgit cat-file -e "$UPSTREAM_COMMIT^{commit}" 2>/dev/null || fgit fetch --quiet origin
    fgit checkout --quiet --force "$UPSTREAM_COMMIT"
    fgit apply "$REPO/ugreen-fan/zones.patch"
    echo "zones.patch applied on $UPSTREAM_COMMIT"
fi
if [ ! -f "$FAN/modules/$KREL/it87.ko" ]; then
    echo "building the it87 fan-chip module for $KREL"
    "$FAN/build.sh"
else
    echo "it87 module for $KREL present"
fi

step "nas-panel (web panel, settings applier, hardware watchdog)"
mkdir -p "$PANEL/panel" "$PANEL/settings"
cp -f "$REPO"/nas-panel/panel/{app.py,apply.py,settings_model.py,config.template.toml,index.html} "$PANEL/panel/"
cp -f "$REPO"/nas-panel/{start-panel-applier.sh,start-watchdog.sh,watchdog-feeder.py,nas-panel.yaml} "$PANEL/"
chmod 755 "$PANEL"/{start-panel-applier.sh,start-watchdog.sh}
chown 568:568 "$PANEL/settings"
if [ ! -f "$PANEL/settings/settings.json" ]; then
    echo '{}' > "$PANEL/settings/settings.json"
    chown 568:568 "$PANEL/settings/settings.json"
    echo "no saved settings yet: starting from the defaults"
fi
chmod -R a+rX "$FAN" "$PANEL"

step "ugreen-leds (front-panel LEDs)"
bash "$REPO/ugreen-leds/install.sh" "$LEDS"

step "boot scripts (System > Advanced Settings > Init/Shutdown Scripts)"
ensure_init() {  # $1 command, $2 timeout, $3 comment
    if midclt call initshutdownscript.query | python3 -c "
import json, sys
sys.exit(0 if any(s.get('command') == sys.argv[1] for s in json.load(sys.stdin)) else 1)" "$1"; then
        echo "registered: $1"
    else
        midclt call initshutdownscript.create "$(python3 -c "
import json, sys
print(json.dumps({'type': 'COMMAND', 'command': sys.argv[1], 'when': 'POSTINIT', 'enabled': True,
                  'timeout': int(sys.argv[2]), 'comment': sys.argv[3]}))" "$1" "$2" "$3")" > /dev/null
        echo "added:      $1"
    fi
}
ensure_init "$FAN/bin/ugreen-fan load" 60 "UGREEN fan regulator"
ensure_init "$PANEL/start-panel-applier.sh" 90 "NAS panel applier, LEDs, hardware watchdog"

step "hourly health check (System > Advanced Settings > Cron Jobs)"
# ugreen-fan's own check: raises a TrueNAS alert (power LED turns yellow/red) when a fan reports
# 0 rpm, the regulator is stuck or in failsafe, or the it87 module is missing after a TrueNAS update.
# Same entry as upstream's 'ugreen-fan install' creates (description "ugreen-fan").
if midclt call cronjob.query '[["description","=","ugreen-fan"]]' | python3 -c "import json,sys; sys.exit(0 if json.load(sys.stdin) else 1)"; then
    echo "registered: $FAN/bin/ugreen-fan check (hourly)"
else
    midclt call cronjob.create "$(python3 -c "
import json, sys
print(json.dumps({'user': 'root', 'command': sys.argv[1] + ' check', 'description': 'ugreen-fan',
                  'schedule': {'minute': '07', 'hour': '*', 'dom': '*', 'month': '*', 'dow': '*'},
                  'stdout': False, 'stderr': False, 'enabled': True}))" "$FAN/bin/ugreen-fan")" > /dev/null
    echo "added:      $FAN/bin/ugreen-fan check (hourly, minute 7)"
fi

step "starting the panel applier, LEDs and watchdog"
"$PANEL/start-panel-applier.sh"

step "status"
systemctl list-units --type=service --all --no-pager --no-legend | grep -E "ugreen|nas-" || true
for w in /sys/class/watchdog/watchdog*; do
    grep -qs "^IT87" "$w/identity" || continue
    # the feeder was just restarted (its clean stop disarms the timer): give it a moment to re-arm
    for _ in $(seq 10); do [ "$(cat "$w/state")" = active ] && break; sleep 1; done
    echo "watchdog: $(cat "$w/state") ($(cat "$w/timeout") s)"
done
echo
echo "Panel app: install once via Apps > Discover Apps > Install via YAML with $PANEL/nas-panel.yaml."
echo "After an update, restart the app in Apps so it loads the new panel code."
