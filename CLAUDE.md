# CLAUDE.md

Context for Claude working on this repo. Read README.md (what and how to install), docs/hardware.md
(measured facts), docs/research/ (sourced background, e.g. clogged-filter detection design) and
TODO.md (open work) before changing anything.

## The owner and how he works

- **Vic** owns the NAS: UGREEN DXP8800 Plus, TrueNAS 25.10.8 Community Edition, 8× 8 TB IronWolf in
  one RAIDZ2 pool (shared over SMB as `nas` → `/mnt/NAS/NAS`), apps pool `SystemApps` (WD SN550
  NVMe), boot on a Patriot P320. The NAS lives in a pantry: **noise is secondary, keeping every
  part within bounds is what matters.**
- He wants it **simple**: no predictive control, no over-engineering. **Real-time** data straight
  from `/sys`; writing data to disk to read it back for display is a design he rejects (logs are
  only for posterity). LEDs **never blink**. **US spelling.** Everything is managed **inside
  TrueNAS** (not Home Assistant).
- He works from a Mac: files go to the NAS by copying them in Finder onto the `nas` SMB share. He
  then runs commands in the TrueNAS web **Shell** (zsh, user `truenas_admin`).
  - `truenas_admin` **cannot `cd` into the share**: always give `sudo` commands with absolute paths,
    e.g. `sudo bash /mnt/NAS/NAS/UGREEN-NAS/install.sh`.
  - Deliver **complete folders or the repo**, not loose single files, and say exactly where they go.
    A file "sent" is not a file installed: confirm from his output (checksums, version lines) that
    the new code actually ran before drawing conclusions.
  - Shell commands without inline `#` comments (zsh). He types his own sudo password; never ask for
    or handle credentials.
- He expects **evidence before conclusions**. Read his output carefully (it usually contains the
  answer), say what is known and what is guessed, and own mistakes plainly.
- Before giving TrueNAS UI steps or API calls, check the current 25.10 docs
  (truenas.com/docs, api.truenas.com/v25.10).

## Architecture

```
TrueNAS POSTINIT 1: ugreen-fan/bin/ugreen-fan load ── insmod it87 ─ systemd-run ugreen-fan.service (every 10 s:
                                                       max over sources of curve(temp), 2 C hysteresis)
TrueNAS POSTINIT 2: nas-panel/start-panel-applier.sh
   ├─ systemd-run nas-panel-apply.path (PathChanged settings/) → panel/apply.py (root):
   │     validate settings.json → render ugreen-fan/config.toml (from config.template.toml, checked with
   │     ugreen-fan's own parser) and ugreen-leds/leds.env → reload only what changed, keep *.prev
   ├─ ugreen-leds/start.sh ── (re)load leds-mcu-68a88.ko ─ systemd-run ugreen-leds.service
   └─ start-watchdog.sh ── modprobe it87_wdt timeout=60 ─ systemd-run nas-watchdog.service
TrueNAS app "nas-panel" (python:3.12-alpine, uid 568, read-only, cap_drop ALL, port 8890):
   panel/app.py reads /sys live (2 s cache), imports ugreen-fan read-only to explain fan speeds,
   writes only settings/settings.json (atomic). It never touches services; apply.py does.
```

- `panel/settings_model.py` is shared by the app and the applier: thresholds, modes
  (Quiet 40 / Auto 38 / Cool 35 C HDD start), colors, defaults, validation, rendering.
- `ugreen-leds/ugreen-leds.py`: 50 ms loop. Disk activity from `/sys/block/sdX/stat` (hold 150 ms),
  network color from total link speed, health thread (ZFS state, drive temps, SMART every 30 min,
  TrueNAS alerts via `midclt call alert.list`). Writes only differences. With patch v2+ one
  brightness write per change; with v3 it reads `state` back every 5 s per LED and re-sends an LED
  the MCU reports wrong (all-zero replies are failed reads and ignored).
- `ugreen-leds/build.sh` and upstream `ugreen-fan/build.sh` build modules in a throwaway
  `debian:bookworm` container (kernel built with gcc-12), output to `modules/<uname -r>/`.
  Rebuild needed after every TrueNAS update; `install.sh` does it when missing.

## Lessons learned (do not repeat)

- **LED driver work-queue coalescing**: two quick brightness writes ("1", then a level) collapse
  into the last one. Never rely on a sequence of writes to the stock driver; patch v2's
  `linux_brightness` makes each write self-contained. A startup "on/dim/off" burst made it worse.
- **The driver's state cache can disagree with the MCU** after load: explicit 0/1 must be forced
  (patch v2 does this).
- **`docker run -e` with a large value (~7.7 KB) got the docker client SIGKILLed** on TrueNAS (cause
  unknown; memory was fine). Pass files with read-only bind mounts instead.
- **All-zero `state` replies** are failed reads, not "off".
- **Bays are not `ataN`.** Linux numbers ATA ports across all controllers; an enclosure seen first
  shifts them. Map by PCI root port + port position: `[bay_map]` in config.template.toml (fan
  control and panel, via zones.patch), `BAY_MAP` in ugreen-leds.py and tools/fan-matrix-test.py;
  tests/test_bay_map.py keeps the three equal.
- **`pwm4_enable` reads 0 for a manual fan 4 at duty 255** (it87 quirk for channels ≥ 3): that is
  full speed under our control, not BIOS control (2). Check the duty before blaming the fan chip.
- Installing: `/mnt/SystemApps/tools/...` is the installed copy; what Vic copies lands in
  `/mnt/NAS/NAS/...`. Run installers from the share so they copy themselves into place.
- TrueNAS `/usr` is read-only and replaced on update: everything lives on the pool, units are
  transient (`systemd-run`), and boot wiring is the two Init/Shutdown Scripts.

## Testing (no NAS needed)

```
bash tests/setup-upstream.sh                     # ugreen-fan at the pin + zones.patch; 208 upstream tests
python3 -I tests/panel/smoke.py                  # panel app + simulated sensors (thermal_sim.py)
python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py stock 4
python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py patched 4
SIMSTATE=1 LED_VERIFY_S=2 python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py patched 6 0.10 2
bash tests/build-led-patch.sh                    # patch applies to UGREEN's pinned source and compiles
python3 -I tests/test_bay_map.py                 # bay mapping ignores enclosures; all copies agree
shellcheck -S warning install.sh ugreen-leds/*.sh nas-panel/*.sh tests/*.sh
```

`led-driver-model/sim_driver.py` models the driver from UGREEN's source (coalescing work queue,
state cache, read-back, lost commands). Restarting the old service against it reproduced the field
bug; keep it as the regression test for any LED change. It is a model: confirm on hardware.

## Changing things

- Fan curves and zones: `nas-panel/panel/config.template.toml` (placeholders `@DISK_CURVE@`,
  `@SSD_CURVE@`, `@RAM_CURVE@`, `@CPU_ASSIST_CURVE@`, `@MODE@`) and curve shapes in
  `settings_model.THRESHOLDS`. Never edit the NAS's `ugreen-fan/config.toml` by hand: the applier
  overwrites it.
- LED driver patch: edit UGREEN's pinned source, regenerate `ugreen-leds/rgb.patch` (`diff -ruN a b`
  with paths `a/leds-mcu-68a88.c`), and **bump `MODULE_INFO(ugreen_rgb, "N")`**: `install.sh` rebuilds
  when the built version differs, and `start.sh` reloads the module when the built one is newer.
- Upstream ugreen-fan: bump `ugreen-fan/UPSTREAM` only after `tests/setup-upstream.sh` passes with
  `zones.patch` (regenerate the patch if it no longer applies).
- Hand Vic a single command to run from the share; make installers print OK/FAIL checks so his
  pasted output answers whether it worked.
