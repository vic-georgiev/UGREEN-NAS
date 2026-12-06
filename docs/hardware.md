# DXP8800 Plus hardware notes (measured on Vic's unit, TrueNAS 25.10.8, kernel 6.12.113)

## Fans and sensors: ITE IT8613E Super-I/O (frankcrawford/it87, `ignore_resource_conflict=1`)

| Channel | What | Notes |
|---|---|---|
| `pwm2` / `fan2` | CPU fan | full speed only moves the CPU by about -1.3 C |
| `pwm3` / `fan3` | SYS1, rear left (seen from the front) | intake; cools bays 1-5 |
| `pwm4` / `fan4` | SYS2, rear right | intake; cools bays 4-8 and the CPU, RAM and SSDs under them |
| `temp1` | CPU | |
| `temp2` | board | |

- PWM to rpm (system fans): 100 ≈ 870, 120 ≈ 1050, 233 ≈ 1840, full ≈ 1900-1930. `min_pwm` 51.
- Drive temperatures: the `drivetemp` kernel module (TrueNAS 25.10 uses it too).
- **Bays = position on the two internal 4-port SATA controllers**, by PCI root port:
  `0000:00:1d.0` (controller `0000:59:00.0`) holds bays 1-4, `0000:00:1d.2` (`0000:5a:00.0`) bays 5-8,
  each in the order of the controller's own `ataN` ports. **Never use the global `ataN` number:** on
  6 Dec 2026 a Thunderbolt enclosure (OWC, 5× BarraCuda, under root port `0000:00:07.0`) was probed
  first and took ata1-5, the internal ports became ata7-14, and "bay = ataN" made the left fan watch
  the enclosure (36 C) while real bays 1-2 sat at 47 C. Drive letters (sdX) change between boots too.
  Drives report in coarse 1-2 C steps, refreshed every few minutes.
- RAM: two `spd5118` sensors (i2c 0-0050, 0-0052). NVMe: `nvme` hwmon per drive.

## Airflow (fan matrix test, 2 Dec 2026, `tools/fan-matrix-test.py`)

Both rear fans are **intakes**; air leaves through the drive bays at the front. The power supply
sits under bays 1-2 and its exhaust is pulled back in by SYS1 (a design flaw: plan is a baffle or a
duct to outside air). CPU, RAM and SSDs sit under bays 6-8.

Full speed for 15 min (other fan ~870 rpm):

- SYS1: bays 1-5 -5..-7 C, bays 6-8 -2 C, CPU -3, RAM -2.5, SSDs -2..-6
- SYS2: bays 6-8 -4..-7 C, bays 4-5 -3, bays 1-3 0..-1, CPU -6, RAM -7, SSDs -4..-8
- System fans off: everything climbs 3-8 C per 10 min, no safe plateau.

Hence the zones in `nas-panel/panel/config.template.toml`: bays 4-5 belong to both fans.

## Front-panel LEDs: MCU at I2C 0x3a, UGREEN driver `leds-mcu-68a88`

`/sys/class/leds/{power,network_stat,disk1..disk8}`. Stock driver semantics (from the source):

- `brightness` 1 = on, 0 = off, 2..255 = intensity only (does not turn the LED on).
- Writes are deferred to a work item that reads the **latest** value once, so "1" immediately
  followed by "102" collapses to "102": intensity set, LED never turned on. This was the
  "LEDs randomly disappear" bug.
- The driver caches run state, brightness and color and skips "repeats"; at load the cache starts
  as power ON / others OFF and is only corrected from the MCU for LEDs the MCU reports as not off,
  so it can disagree with reality.
- `color` takes 5 presets only.

`ugreen-leds/rgb.patch` (MODULE_INFO `ugreen_rgb` = patch version, currently 3):

1. `rgb` attribute: any color as "R G B".
2. `linux_brightness` parameter (default on): 2..255 = intensity **and** on; explicit 0/1 always
   reach the MCU. Every write is complete on its own, so coalescing can no longer lose an "on".
3. `state` attribute: reads the MCU back ("mode brightness R G B"; mode 0 off, 1 on, 2 blink,
   3 breath). The MCU sometimes answers all zeros: that is a failed read (UGREEN's own read-back
   rejects it too). Power and network LEDs have so far only read back as all zeros.
4. Per-change `pr_info` lines lowered to `pr_debug`.

## Hardware watchdog

`it87_wdt` supports the IT8613 on this kernel; it logs "Left running by firmware" at every boot
(the BIOS watchdog option was turned off). It shows up as `/dev/watchdog1` (identity `IT87 WDT`);
`watchdog0` is Intel's `iTCO_wdt` and stays unused. While no program holds the device, the kernel
pings a firmware-started watchdog itself. `nas-watchdog.service` holds it with a 60 s timeout and
writes every 10 s; on a clean stop it sends the magic close `V`, which disarms it.

## Boot (2026-12-03)

`systemd-analyze`: firmware 7.7 s + loader 11.7 s + kernel 21.4 s + userspace 1 min 14.8 s =
1 min 55.7 s. Slowest units: `ix-netif` 32.2 s, `middlewared` 15.2 s, `ix-reporting` 13.5 s,
`ix-wait-on-disks` 10.2 s. Our boot scripts run inside `ix-postinit` (+3.2 s in total). Harmless
boot errors: `pcspkr` registered twice, `ipa-epn.timer` (TrueNAS ships the FreeIPA timer unused).
