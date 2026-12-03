# Research: power supply, recirculation, fan-control prior art and clogged-filter detection

Condensed from a sourced research report made for this NAS on 2 Dec 2026 (before the zone fan control
was built), plus the follow-up on intake sensors. Measurements on Vic's own unit are in
[../hardware.md](../hardware.md). What we actually built is deliberately simpler than the prior art
below (see "What we took, what we skipped").

## Power supply

- The internal supply is a **250 W CWT (Channel Well) unit with its own small fan**, exhausting at the
  rear, bottom right seen from the back, next to the power inlet. Reviews of the DXP8800 Plus and the
  closely related DXP8800 Ultra/DXP6800 Pro agree on the maker and wattage; none publish its model
  number, form factor, fan size or motherboard connector. Read the label before buying anything.
- **Sizing:** drives draw roughly 2-2.5 A extra on 12 V while spinning up (about 25 W each), so eight
  drives starting together need roughly 190-240 W for a few seconds on top of the CPU and board. The
  stock 250 W unit is already close to that worst case.
- **Replacing it is not worth it for heat.** At 30-90 W load the PSU itself sheds only a few watts.
  The one documented replacement (an external supply into an HDPLEX DC-ATX board) was done for audio
  reasons. A fanless unit placed in the same bay would heat bays 1-2 more, not less.
- Measured fact from the reviews: the rear fans are 120 mm (Vic's part number COOLCOX CC12025H12S
  confirms it; some reviews wrongly say 92 mm) and they are **intakes** blowing over the drives.

## Recirculation of PSU exhaust into SYS1 (bays 1-5 run 2-5 C warmer)

Ranked fixes:

1. **A/B test first:** a temporary cardboard deflector steering the PSU exhaust away from the SYS1
   grille; compare bays 1-2 with bays 6-8 at fixed fan speed over 2-3 hours. Part of the gap may be
   heat conducted from the PSU body under bays 1-2, which no baffle removes.
2. **Permanent deflector:** a small L-shaped aluminum or flame-retardant plastic shroud on the rear
   panel between the PSU grille and the fan filter, leaving the PSU vent fully open.
3. **Do not reverse the PSU fan:** it would blow PSU heat straight into the bay 1-2 air path.
4. **Pantry duct:** a rear plenum covering only the two fan areas, fed by a short, wide (≥100-125 mm),
   preferably rigid duct; keep the PSU exhaust outside it; keep the rear dust filter; make sure the
   front exhaust has a way out of the pantry. Case fans have little static pressure, so a long or
   narrow duct can cost more airflow than the cooler air gains.

After any change, rerun `tools/fan-matrix-test.py` and compare with the 2 Dec baseline.

## How others control multi-sensor, multi-fan NAS cooling

- **Supermicro PID scripts** (spinpid2.sh, PID_fan_control.pl): one CPU zone and one drive zone; a
  slow loop on the mean drive temperature with an override when any single drive is too hot. Lesson:
  the mean is fine for control, the maximum is what protects.
- **fan2go:** sensors → curves → fans, curves combined by max/min/average; per-fan behavior on sensor
  failure (default full speed) and stale-sensor timeouts.
- **FanControl / CoolerControl:** separate up/down hysteresis, rate limits, fan calibration.
- **UGREEN-specific:** tarasverq/ugreen-fan (what we use) and ugreen-nas-control (Unraid). Two notes
  from the latter: on a DXP8800 Plus, fan header 4 stayed under BIOS control with mainline it87's
  manual bit (UGREEN uses register 0x1e). **Checked on Vic's unit:** the matrix test drove pwm4
  (SYS2) to full and its rpm followed, so header 4 is under our control. And sub-second CPU
  temperature spikes caused false emergency modes there, so CPU readings should be smoothed.
- The full report also proposed a measured gain matrix with a "quietest fan pair that satisfies every
  sensor" optimizer. **Vic rejected that as over-engineering:** noise is secondary in the pantry.

### What we took, what we skipped

Took: every sensor is a hard limit (each fan runs at the highest speed any of its sources asks for),
zones taken from measurements, hysteresis (2 C), a full-speed failsafe, drive temps read at the
drives' own slow cadence. Skipped: PID, gain-matrix optimization, predictive ramping, noise cost.

## Drive temperature targets

- Drives are typically rated to 60 C (some large models to 55 C).
- Google (FAST '07, 100,000+ drives) and Backblaze (2014, 34,000 drives) found little or no link
  between temperature and failure in the normal range; Google even saw slightly *more* failures at
  low temperatures, with increases only at the hot end.
- A 2026 study of 443,156 Backblaze drives estimated about +2 % failure hazard per +1 C of average
  temperature. That is a population trend, not a per-drive threshold.
- Practical target used here: hold the drives around 38-40 C, warn at 50 C (yellow LED), act at
  55 C (red LED); do not chase sub-30 C at a noise cost.

## Clogged-filter detection (designed, not built)

Prior art: Lenovo's server controllers run a scheduled "dust filter measurement" with the fans at
full speed for about 30 s, using a dedicated airflow sensor, and log "airflow pathway obstructed,
check the dust filter". We have no airflow sensor, so the equivalent must be thermal and slower.

The design, in order of usefulness:

1. **An intake-air sensor is what makes it reliable.** Without the temperature of the air going in,
   a warm day looks exactly like a dirty filter. The board sensor is not ambient. Candidate: a USB
   thermometer with a probe on a cable (PCsensor TEMPer2), probe taped at the SYS1 grille; it reads
   ±2 C absolute but is steady, which is what trends need. Use only the cable probe (the stick itself
   sits at the warm back panel). Check current prices before buying.
2. **Passive trend:** once a night, at a quiet moment, record (mean drive temperature − intake
   temperature) per zone together with the fan PWMs. Keep a 14-day baseline taken right after
   cleaning the filter. Warn when the gap is >2 C higher at the same PWM, or when the fans need
   10-15 points more PWM for the same gap. One side drifting alone points to a partial blockage there.
3. **Optional weekly self-test:** e.g. at 03:00 hold both system fans at a fixed speed for 30 min and
   compare how fast the RAM and NVMe temperatures fall (they react in minutes) and the 30-minute
   drive change, against the post-cleaning baseline.
4. **Without an intake sensor:** compare against a seasonal baseline only, and expect false alarms.

History is only worth keeping for this: a small daily record (one line per night), not a time series
of everything. Vic's rule: real-time display straight from `/sys`; logs only for posterity.

## Sources

- NASCompares, UGREEN DXP8800 Plus review: https://nascompares.com/2024/04/26/ugreen-dxp8800-plus-nas-review/
- ComputerBase, DXP8800 Ultra test: https://www.computerbase.de/artikel/storage/ugreen-dxp8800-ultra-nas-test.99539/
- Audiophile Style, replacing the DXP8800 Plus switching supply: https://audiophilestyle.com/forums/topic/71408-replacing-switching-power-supply-in-a-ugreen-dxp-8800plus-nas/
- The Gadgeteer, DXP8800 Plus review: https://the-gadgeteer.com/2025/08/22/ugreen-nasync-dxp8800-plus-nas-review-8-bays-of-file-storage-goodness/
- Neowin, DXP6800 Pro review: https://www.neowin.net/reviews/ugreen-nasync-dxp6800-pro-review-move-over-synology-theres-a-new-king-in-town/
- HDPLEX 250 W GaN passive ATX PSU: https://hdplex.com/hdplex-fanless-250w-gan-aio-atx-psu.html
- TrueNAS forum, PSU sizing and spin-up current: https://www.truenas.com/community/threads/proper-power-supply-sizing-guidance.38811/
- spinpid2.sh: https://github.com/glorious1/spin_scripts/blob/master/spinpid2.sh
- PID_fan_control.pl: https://github.com/khorton/nas_fan_control/blob/master/PID_fan_control.pl
- TrueNAS forum, PID fan scripts for Supermicro boards: https://www.truenas.com/community/threads/fan-scripts-for-supermicro-boards-using-pid-logic.51054/page-15
- fan2go: https://github.com/markusressel/fan2go (sensor-failure handling: https://github.com/markusressel/fan2go/pull/551)
- FanControl docs: https://getfancontrol.com/docs/
- tarasverq/ugreen-fan: https://github.com/tarasverq/ugreen-fan
- ugreen-nas-control (header 4 and CPU spike issues): https://github.com/ugreen-nas-control/ugreen-nas-control/issues/306
- Siemroth & Park, "Are There Manufacturer Differences in Hard-Drive Reliability?" (2026), arXiv:2606.29078
- Brian Beach, "Hard Drive Temperature—Does It Matter?", Backblaze blog, May 2014
- Backblaze drive stats Q3 2023 (drive temperature ratings): https://www.backblaze.com/blog/backblaze-drive-stats-for-q3-2023/
- Pinheiro, Weber, Barroso, "Failure Trends in a Large Disk Drive Population", FAST '07: https://www.usenix.org/legacy/event/fast07/tech/full_papers/pinheiro/pinheiro_html/index_bak.html
- Lenovo XClarity dust filter measurement: https://pubs.lenovo.com/se455-v3/dust_filter_measurement
