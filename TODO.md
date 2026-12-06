# TODO

Open work, roughly in order of value. Measure on the NAS before changing anything; Vic prefers
simple fixes backed by evidence over clever ones.

## Boot time (1 min 55.7 s; UGOS felt much faster)

Not caused by our tools: nothing is rebuilt at boot, and our two POSTINIT scripts take about 3 s
inside `ix-postinit`. Candidates, biggest first (see docs/hardware.md, "Boot"):

- [ ] **`ix-netif` 32.2 s.** Find out what it waits for:
      `sudo journalctl -b -u ix-netif --no-pager -o short-monotonic` plus
      `ip -br link` / `cat /sys/class/net/enp*/carrier`. Suspect: the unconnected second 10G port
      (carrier 0) or DHCP/IPv6 autoconfiguration waiting for a timeout. Likely fix is a TrueNAS
      network setting (static address, or removing/disabling the unused port's configuration),
      not code. Check the current TrueNAS 25.10 docs for the exact UI before suggesting steps.
- [ ] **Apps failed at a cold boot (2026-12-03, after moving the NAS):** "Failed to configure docker
      for Applications: Unable to determine default interface", so the panel app was down (fans,
      LEDs and watchdog do not use Docker and kept working). The default route came up later
      (`default via 192.168.1.1 dev enp87s0`); Apps > Configuration > Unset Pool / Choose Pool fixed
      it. Likely the same root cause as the slow `ix-netif`: DHCP. Planned fix: static 192.168.1.10/24
      with gateway 192.168.1.1 set in TrueNAS (System > Network, Test Changes / Save Changes), and no
      DHCP on the unplugged enp88s0. Reboot test afterwards.
- [ ] **Loader 11.7 s.** Probably the GRUB menu timeout plus loading from the boot SSD. Check
      whether TrueNAS exposes the GRUB timeout (it regenerates its GRUB config; do not hand-edit).
- [ ] `ix-reporting` 13.5 s and `middlewared` 15.2 s are TrueNAS internals; only worth a look if
      something above does not explain the gap.

## Fans and cooling

- [ ] Clogged-filter warning. Design and sources: docs/research/cooling-psu-and-clog-detection.md.
      Decide on the intake-air sensor first (USB probe at the SYS1 grille; check current prices).
      Then: a one-line nightly record of (drive temp − intake temp) per zone with the fan PWMs, a
      14-day baseline taken right after cleaning, a TrueNAS alert when the gap grows >2 C at the
      same PWM. History is only wanted for this.
- [ ] After the PSU baffle/duct is in place, rerun `tools/fan-matrix-test.py`
      (`sudo systemd-run --unit=fan-matrix --collect python3 -I <path>/fan-matrix-test.py`) and
      retune the zones/curves in `nas-panel/panel/config.template.toml`.
- [ ] Hourly `ugreen-fan check` Cron Job: `install.sh` now registers it (same entry as upstream's
      `ugreen-fan install`). It raises a TrueNAS alert, so the power LED changes color, when a fan
      reports 0 rpm, the regulator is stuck or in failsafe, or the it87 module is missing after a
      TrueNAS update. Run `install.sh` once on the NAS to add it, then confirm it under Cron Jobs.
- [ ] Decide what should happen if drives stay hot with all fans at full (failed fan, blocked
      intake, hot pantry): today it is fans at 100 %, red LEDs at 55 C and TrueNAS's own alerts. An
      automatic clean shutdown (for example any drive ≥ 58 C for 10 min) is not implemented.
- [ ] Consider sending `zones.patch` (per-bay `bays = [...]` sources) upstream to tarasverq/ugreen-fan.

## Power on after a power outage

UGOS has "Power On Automatically When Power Is Restored"; TrueNAS has no such setting. Two ways:

- [ ] **First try the BIOS option** (simplest, nothing to build). On a DXP6800 Pro (BIOS 5.27) it is
      Advanced > Power Settings > Power Loss: Power Off / Power On / Last State; ugreen-nas-control
      confirmed by cutting mains that with "Power On" the NAS starts by itself. Check the same menu on
      the DXP8800 Plus, set it, then test once: shut down from TrueNAS, pull the plug, plug it back.
- [ ] **Only if the BIOS option is missing or does not stick**, add it to our tools: the IT8613E holds
      the choice in Super-I/O logical device 4, registers 0xF2/0xF4 (mode = F2 bit 5 << 2 | F4 bits 6:5;
      1 = on, 3 = off, 7 = last). The BIOS resets these to "stay off" at every boot, so it must be
      rewritten at every boot (a panel setting, written by start-panel-applier.sh **before**
      it87_wdt is loaded, because both use the Super-I/O config ports). Register map and caveats:
      ugreen-nas-control docs/power-on-ac.md (MIT), from UGREEN's GPL `ug_it86x-sio.c`. Not yet
      confirmed on a DXP8800 Plus by anyone.
- [ ] With a UPS (planned): TrueNAS shuts down on battery, but the NAS only powers back up if the
      UPS actually cuts and restores power afterwards (NUT `shutdown.return`), so set that up together.

## After TrueNAS updates

- [ ] Automate the module rebuild: at boot, if `modules/<running kernel>/` lacks `it87.ko` or
      `leds-mcu-68a88.ko`, build it (Docker is up by POSTINIT, but a build takes minutes and needs
      internet). Today it is manual; the hourly check above at least alerts for the fan module.
      The LED service has no such alert yet.

## LEDs

- [ ] `state` read-back for `power` and `network_stat` has only ever returned all zeros (treated as
      failed reads, so those two are never verified). Check with `LED_DEBUG=1` whether the MCU
      answers at other timings, or drop the check for them explicitly.

## Expansion enclosure (idea, Vic 2026-12-06)

Goal: turn the ThunderBay 6 (6 bays, Noctua fans already fitted) into a true NAS expansion shelf,
driven and monitored by the DXP8800 Plus like its own bays, instead of buying another computer.

- **Data path, unchanged for now:** the ThunderBay's own Thunderbolt board shows up as three SATA
  controllers behind a Thunderbolt bridge (root port `0000:00:07.0`) and works under TrueNAS. If
  OWC's electronics fail again: a SATA card in the NAS's PCIe slot with cables into the gutted case,
  or an off-the-shelf USB4-to-PCIe board (ASMedia ASM2464PD, e.g. ADT-Link UT3G) plus a SATA card
  inside the case. A custom Thunderbolt board is not realistic (Intel docs, firmware and
  certification are NDA-only; 40-80 Gbps board design). Six HDDs need ~12 Gbps, so TB4 is plenty.
- **Enclosure controller (the new part):** a small microcontroller board (e.g. Raspberry Pi Pico /
  RP2040) inside the case on its own USB cable to the NAS: PWM out + tach in for the 4-pin Noctuas,
  one LED per bay (plus a status LED), simple serial protocol. Parts are a few dollars plus wiring.
- **Software (mostly exists):**
  - Bays: add the enclosure's controllers to the bay map as bays E1-E6 (by PCI path, like the
    internal ones) so LEDs, health and panel address them by position, never by sdX or ataN.
  - Fans: a fourth fan in ugreen-fan's terms is not an it87 channel; either a small driver for
    the serial board in the fan service or a separate tiny loop using the same curve logic and the
    external drive temperatures (already read via drivetemp).
  - LEDs: reuse ugreen-leds.py's activity/health logic with a second output backend.
  - Panel: an "Expansion" section with its bays, fan and LEDs (the External Drives card grows into it).
- **PCIe slot (HBA path):** UGREEN specifies one PCIe x4 slot; reviews describe it as PCIe 4.0 x4,
  half-height (physically x8, so x8 cards fit and run at x4). Gen4 x4 is ~7.9 GB/s, several times
  what 6-8 HDDs need. Confirm the link with `lspci -vv` (LnkSta) once a card is in.
- **The enclosure keeps its own power supply** (it is a shelf without a computer, not without
  power). **Check before building:** that PSU's capacity for 6 spinning drives at spin-up; that the Thunderbolt device is authorized
  automatically at boot so a pool on it imports without a click; RAM is fine (24 GB for 14-16 drives
  of ZFS at home loads).

## Panel

- [x] External drives (Thunderbolt enclosure) shown in their own card, never used for fan control.
- [ ] The ThunderBay 6's fan is driven by its own board; nothing about it is visible over Thunderbolt
      (only its SATA controllers appear). Controlling it would mean rewiring that fan to a fan
      controller the NAS can drive (e.g. a USB one with a Linux hwmon driver). Not planned.

- [ ] **Rework the LED tab** (Vic, 2026-12-03). Today only the 10G network color is a setting; the
      lower speeds and the problem colors are fixed and only explained in "What The Colors Mean", so a
      chosen color can collide with a fixed meaning (e.g. green for 10G). Three sections, each with
      its own colors, brightness and legend built from the actual settings (no separate static list):
  - **Global:** Lights On / Night / Off, night hours, power LED color and brightness, power LED
    alerts (yellow warning / red critical).
  - **Disks:** normal color, idle brightness, busy brightness (activity brightening as today),
    warning and error colors, warning/error temperatures.
  - **Network:** a color per link-speed tier (10G, 5G, 2.5G, 1G, below 1G), idle brightness, and
    **activity brightening like the disks** (brighter while traffic flows, from
    `/sys/class/net/<if>/statistics/{rx,tx}_bytes`; steady, never blinking).
  - Show a warning when a chosen color equals one with another meaning (problem colors, other tiers).
  - **Show the live LAN status** on the panel: each port's link state and negotiated speed, the
    total the LED uses and the color it shows now. TrueNAS's dashboard shows link state but not the
    negotiated speed.
  - Keep `settings_model.py` the single source: defaults, validation, `leds.env` rendering and the
    legend text all come from it; `ugreen-leds.py` reads the new keys (per-tier colors already exist
    as `LED_NET_COLORS`; add `LED_NET_IDLE`/`LED_NET_BUSY`/`LED_NET_HOLD_MS`).
  - UGOS is the reference for polish; match the TrueNAS look.

- [ ] The app was installed as `nas-panei` (typo). Cosmetic: reinstall as `nas-panel` some day.
- [ ] Memory ~22 MB, flat (measured over 900 requests): 11 MB Python, ~5 MB `http.server`, rest
      ugreen-fan imports. A hand-written HTTP server could save ~4 MB; probably not worth it.

## Direct access for Claude

- [ ] Let Claude Code on Vic's Mac reach the NAS over SSH (key-only login; sudo limited to the
      commands it needs, enabled only while working). Then Claude can run the tests, read logs and
      check results itself instead of Vic pasting output. Not set up yet.

## Known unknowns

- [ ] Something on the NAS SIGKILLs the `docker` client when it is given a ~7.7 KB environment
      variable (the old way `ugreen-leds/build.sh` passed the patch). Fixed by mounting the patch
      as a file; cause never identified. Keep large data out of `docker run -e`.
- [ ] The watchdog has not been tested with a real hang (deliberately: a forced hang risks a dirty
      reboot during writes).
- [x] License: MIT for our code; rgb.patch follows the driver's GPL (see LICENSE).
