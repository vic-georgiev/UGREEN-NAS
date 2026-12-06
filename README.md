# UGREEN NAS on TrueNAS: fans, LEDs, watchdog and panel

Hardware control for a **UGREEN DXP8800 Plus** running **TrueNAS 25.10** (Community Edition),
managed entirely inside the NAS:

| Part | What it does |
|---|---|
| **Fans** (`ugreen-fan/`) | [tarasverq/ugreen-fan](https://github.com/tarasverq/ugreen-fan) at a pinned commit, plus `zones.patch` (per-bay sources). Each of the 3 fans follows the hottest part in *its* zone: CPU fan = CPU; left fan (SYS1) = bays 1-5 + board; right fan (SYS2) = bays 4-8, RAM, NVMe, CPU assist. |
| **LEDs** (`ugreen-leds/`) | UGREEN's own GPL LED driver (`leds-mcu-68a88`) with a local patch, plus a small service. Disks green, 40 % idle / 100 % on I/O (~50-100 ms), network LED colored by link speed (white = 10G), power LED yellow/red on TrueNAS alerts, never blinks, Night and Off modes. |
| **Panel** (`nas-panel/`) | A TrueNAS custom app (port 8890) styled like the TrueNAS dashboard: live temperatures, fan speeds and why, cooling mode (Quiet/Auto/Cool), HDD/SSD thresholds, per-fan curves, LED settings. Reads `/sys` live, nothing polled from disk. A root-side applier validates and applies saved settings. |
| **Watchdog** (`nas-panel/start-watchdog.sh`) | Arms the IT8613E hardware watchdog (60 s) and feeds it every 10 s; a hung system reboots itself. |

![Cooling tab](docs/img/panel-cooling.png)

> [!WARNING]
> This loads two self-built, out-of-tree kernel modules (`it87` for the fan chip, `leds-mcu-68a88`
> for the LEDs). They taint the kernel and are not supported by iXsystems. **Both must be rebuilt
> after every TrueNAS update** (run `install.sh` again; it does that).

## Layout on the NAS

Everything lives on the `SystemApps` pool so it survives TrueNAS updates (the root filesystem is
read-only and replaced on update):

```
/mnt/SystemApps/tools/
  ugreen-fan/    git checkout of upstream + zones.patch, modules/<kernel>/it87.ko, config.toml (rendered by the panel)
  ugreen-leds/   ugreen-leds.py, start.sh, build.sh, rgb.patch, install.sh, modules/<kernel>/leds-mcu-68a88.ko, leds.env (rendered)
  nas-panel/     panel/ (the app), settings/settings.json (written by the app), start-panel-applier.sh,
                 start-watchdog.sh, watchdog-feeder.py, nas-panel.yaml
```

Two TrueNAS **Init/Shutdown Scripts** (POSTINIT) start everything at boot:

| Command | Timeout | Starts |
|---|---|---|
| `/mnt/SystemApps/tools/ugreen-fan/bin/ugreen-fan load` | 60 s | it87 module + fan regulator (`ugreen-fan.service`) |
| `/mnt/SystemApps/tools/nas-panel/start-panel-applier.sh` | 90 s | settings applier (`nas-panel-apply.path`), LEDs (`ugreen-leds.service`), watchdog (`nas-watchdog.service`) |

Nothing is rebuilt at boot: the modules are built once per kernel and only loaded at boot.

An hourly TrueNAS **Cron Job** (`ugreen-fan check`, description `ugreen-fan`) raises a TrueNAS alert,
which turns the power LED yellow/red, when a fan stops (0 rpm), the regulator is stuck or in
failsafe, or the fan module is missing after a TrueNAS update.

## Install or update

Requirements: TrueNAS 25.10 with the Apps service set up (Docker is used to build the two kernel
modules in a throwaway Debian container), internet access from the NAS, and a pool called
`SystemApps` (or pass another tools folder to `install.sh`).

1. Put this repo on a NAS share. Either clone it from a Mac into the mounted share
   (`git clone https://github.com/vic-georgiev/UGREEN-NAS` inside `/Volumes/nas`), or use
   GitHub's **Code > Download ZIP** and unzip it there.
2. In the TrueNAS web **Shell**, run the installer from the share. Always use `sudo` and the full
   path (the admin user cannot `cd` into the share):

   ```
   sudo bash /mnt/NAS/NAS/UGREEN-NAS/install.sh
   ```

   It fetches and patches ugreen-fan, builds whatever module the running kernel is missing, copies
   the LED service and panel into `/mnt/SystemApps/tools`, registers the two boot scripts if they are
   missing, starts everything and checks the LEDs. Saved settings are never touched.
3. First time only: **Apps > Discover Apps > ⋮ > Install via YAML**, paste
   `nas-panel/nas-panel.yaml`. Open it from the app's **Web UI** button (port 8890).
   After later updates, restart the app so it loads the new panel code.

**After every TrueNAS update:** run step 2 again, then reboot once to check that everything comes
back. Until then the fans run on the BIOS curve and the LEDs on UGREEN's defaults.

## Checking that it all works

```
systemctl list-units --type=service --all --no-pager | grep -E "ugreen|nas-"
for w in /sys/class/watchdog/watchdog*; do echo "$w $(cat $w/identity) $(cat $w/state) $(cat $w/timeout)s"; done
for l in power network_stat disk{1..8}; do echo "$l $(cat /sys/class/leds/$l/state)"; done
sudo /mnt/SystemApps/tools/ugreen-fan/bin/ugreen-fan status
sudo journalctl -u ugreen-leds -b --no-pager -o cat | grep -E "repair|differently"
```

Expected: `ugreen-fan`, `ugreen-leds` and `nas-watchdog` active; the IT87 watchdog `active 60s`;
LED states `1 …` (mode 1 = on; an all-zero line is a failed read and is ignored); no or very few
repair lines.

Turning things off: the watchdog with `sudo chmod -x /mnt/SystemApps/tools/nas-panel/start-watchdog.sh`
(takes effect at the next boot) and `sudo systemctl stop nas-watchdog` (stops feeding with a magic
close, which disarms it); LEDs with the panel's Lights: Off.

## Development

See [CLAUDE.md](CLAUDE.md) for the design and the lessons learned, [docs/hardware.md](docs/hardware.md)
for the measured hardware facts, [docs/research/](docs/research/) for the cooling, power-supply and
clogged-filter research, and [TODO.md](TODO.md) for open work. Tests run anywhere (no NAS, no root):

```
bash tests/setup-upstream.sh            # ugreen-fan at the pin + zones.patch, runs its 208 unit tests
python3 -I tests/panel/smoke.py         # panel app against a simulated NAS
python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py patched 4
python3 -I tests/test_bay_map.py        # bays by controller position; enclosures ignored
bash tests/build-led-patch.sh           # LED patch applies to UGREEN's source and compiles (needs kernel headers)
```

## Credits and licenses

This repo's own code is under the [MIT License](LICENSE), with one exception:

- `ugreen-leds/rgb.patch` modifies UGREEN's [`leds-mcu-68a88.c`](https://github.com/ugreen-opensource/kernel-6.12)
  (`MODULE_LICENSE("GPL")`), so the patch and the module built from it are under the same GPL terms.
  `build.sh` downloads that file at a pinned commit and checks it against a SHA-256.
- Fan regulator: [tarasverq/ugreen-fan](https://github.com/tarasverq/ugreen-fan) (MIT), fetched at
  a pinned commit and used unmodified except for `ugreen-fan/zones.patch`. It builds
  [frankcrawford/it87](https://github.com/frankcrawford/it87) (GPL-2.0).
