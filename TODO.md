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
- [ ] **Loader 11.7 s.** Probably the GRUB menu timeout plus loading from the boot SSD. Check
      whether TrueNAS exposes the GRUB timeout (it regenerates its GRUB config; do not hand-edit).
- [ ] `ix-reporting` 13.5 s and `middlewared` 15.2 s are TrueNAS internals; only worth a look if
      something above does not explain the gap.

## Fans and cooling

- [ ] Clogged-filter warning: keep a daily baseline of fan rpm/PWM against drive temperature and
      warn when the same PWM buys noticeably less cooling. Optional: a USB temperature probe
      (TEMPer2) at the SYS1 intake to separate "filter clogged" from "pantry got warmer". History
      is only wanted for this.
- [ ] After the PSU baffle/duct is in place, rerun `tools/fan-matrix-test.py`
      (`sudo systemd-run --unit=fan-matrix --collect python3 -I <path>/fan-matrix-test.py`) and
      retune the zones/curves in `nas-panel/panel/config.template.toml`.
- [ ] Upstream ugreen-fan recommends an hourly TrueNAS Cron Job running `ugreen-fan check` (alerts
      when something is wrong). Not set up yet; decide whether the panel/alerts make it redundant.
- [ ] Consider sending `zones.patch` (per-bay `bays = [...]` sources) upstream to tarasverq/ugreen-fan.

## After TrueNAS updates

- [ ] Automate the module rebuild: at boot, if `modules/<running kernel>/` lacks `it87.ko` or
      `leds-mcu-68a88.ko`, either build it (Docker is up by POSTINIT, but a build takes minutes and
      needs internet) or raise a TrueNAS alert telling Vic to run `install.sh`. Today it is manual.

## LEDs

- [ ] `state` read-back for `power` and `network_stat` has only ever returned all zeros (treated as
      failed reads, so those two are never verified). Check with `LED_DEBUG=1` whether the MCU
      answers at other timings, or drop the check for them explicitly.

## Panel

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
