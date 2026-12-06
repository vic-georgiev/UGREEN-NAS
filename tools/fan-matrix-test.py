#!/usr/bin/env python3
"""Fan matrix test (v2) for the UGREEN DXP8800 Plus on TrueNAS.

Measures what each fan does to every sensor (8 drive bays, CPU, board, both RAM sticks, both
NVMe SSDs). Every condition starts from the same REFERENCE steady state: CPU fan PWM 80 and both
system fans PWM 100 (--ref-pwm; a little above where ugreen-fan sat before the test), held until no sensor moves any more.

  settle  reference fans until steady (every sensor within 0.5 C over 5 min), 10-35 min
  left    SYS1 (left, bays 1-4) full, SYS2 stays at reference      --step-min minutes (15)
  settle
  right   SYS2 (right, bays 5-8) full, SYS1 stays at reference     --step-min minutes
  settle
  both    both system fans full                                    --step-min minutes
  settle
  cpufan  CPU fan full, system fans at reference                   --step-min minutes
  settle
  cpuonly CPU fan only: system fans OFF until --heat-min minutes or a drive reaches 50 C
          (measured as a heating rate: with system fans off there is no safe steady state)

v1 used "system fans off" as its starting point; the drives climbed about 1 C per minute with no
plateau below the safety limit, which is why v2 starts from a fan-on steady state instead.

Every sample goes to a CSV in the NAS share; a summary is printed at the end and saved next to it.

Safety: ugreen-fan is stopped for the test and restarted on ANY exit (end, error, Ctrl+C,
SIGTERM, SSH hang-up). If it cannot be restarted, all fans are set to full speed. The test aborts
when a drive reaches 52 C, the CPU 85 C, RAM 70 C or an SSD 75 C.

Run it detached so a dropped SSH session cannot stop it halfway:
  sudo systemd-run --unit=fan-matrix --collect python3 -I /mnt/NAS/NAS/fan-matrix-test.py
  sudo journalctl -fu fan-matrix            (watch; Ctrl+C only stops watching)
  sudo systemctl stop fan-matrix            (end early; fans go back to automatic)
"""

import argparse
import csv
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from statistics import mean

HWMON = Path(os.environ.get("HWMON_ROOT", "/sys/class/hwmon"))
SYSTEMCTL = os.environ.get("SYSTEMCTL", "systemctl")
SCALE = float(os.environ.get("TEST_TIME_SCALE", "1"))  # test hook: <1 shortens all waits
SERVICE = "ugreen-fan"
ABORT = {"drive": 52, "cpu": 85, "ram": 70, "ssd": 75}
CPU_PWM = 80
REF_PWM = 100
HEAT_STOP_C = 50
OFF, FULL = 0, 255


def log(msg: str = "") -> None:
    print(msg, flush=True)


def read_c(path: Path) -> float | None:
    try:
        return int(path.read_text()) / 1000
    except (OSError, ValueError):
        return None


# --- sensor discovery ------------------------------------------------------------------
# Same bay mapping as the fan service and LEDs: position on the internal controllers, not ataN.
BAY_MAP = {"0000:00:1d.0": (1, 2, 3, 4), "0000:00:1d.2": (5, 6, 7, 8)}


def bay_of(device: Path) -> int | None:
    parts = device.parts
    at = next((i for i, p in enumerate(parts) if re.fullmatch(r"ata\d+", p)), None)
    if at is None:
        return None
    pci = [p for p in parts[:at] if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", p)]
    if not pci or pci[0] not in BAY_MAP:
        return None
    ports = sorted((e.name for e in Path(*parts[:at]).iterdir() if re.fullmatch(r"ata\d+", e.name)),
                   key=lambda n: int(n[3:]))
    index, bays = ports.index(parts[at]), BAY_MAP[pci[0]]
    return bays[index] if index < len(bays) else None


def discover():
    chip, bays, ram, ssd = None, {}, {}, {}
    for name_file in sorted(HWMON.glob("hwmon*/name"), key=lambda p: int(p.parent.name[5:])):
        hw = name_file.parent
        name = name_file.read_text().strip()
        try:
            dev = (hw / "device").resolve().as_posix()
        except OSError:
            dev = ""
        if name == "it8613":
            chip = hw
        elif name == "drivetemp":
            bay = bay_of(Path(dev)) if dev else None
            if bay:
                bays[bay] = hw
        elif name == "spd5118":
            m = re.search(r"-00([0-9a-f]{2})$", dev)
            ram[f"ram_0x{m.group(1)}" if m else f"ram{len(ram) + 1}"] = hw
        elif name == "nvme":
            try:
                model = (hw / "device" / "model").read_text().strip()
            except OSError:
                model = "nvme"
            short = re.sub(r"[^A-Za-z0-9]+", "_", model).strip("_")[:14]
            ssd[f"ssd_{Path(dev).name}_{short}"] = hw
    if chip is None or not (chip / "pwm4").exists():
        sys.exit("it8613 fan chip not found: is the it87 module loaded?")
    return chip, dict(sorted(bays.items())), ram, ssd


class Rig:
    def __init__(self):
        self.chip, self.bays, self.ram, self.ssd = discover()
        self.cols = (["cpu_rpm", "sys1_rpm", "sys2_rpm"] + [f"bay{b}" for b in self.bays]
                     + ["cpu_c", "board_c"] + list(self.ram) + list(self.ssd))

    def set_fans(self, cpu: int, sys1: int, sys2: int) -> None:
        for ch, val in ((2, cpu), (3, sys1), (4, sys2)):
            (self.chip / f"pwm{ch}_enable").write_text("1\n")
            (self.chip / f"pwm{ch}").write_text(f"{val}\n")

    def failsafe(self) -> None:
        for ch in (2, 3, 4):
            try:
                (self.chip / f"pwm{ch}_enable").write_text("1\n")
                (self.chip / f"pwm{ch}").write_text("255\n")
            except OSError:
                pass

    def sample(self) -> dict:
        s = {}
        for ch, col in ((2, "cpu_rpm"), (3, "sys1_rpm"), (4, "sys2_rpm")):
            try:
                s[col] = int((self.chip / f"fan{ch}_input").read_text())
            except (OSError, ValueError):
                s[col] = None
        for b, hw in self.bays.items():
            s[f"bay{b}"] = read_c(hw / "temp1_input")
        s["cpu_c"] = read_c(self.chip / "temp1_input")
        s["board_c"] = read_c(self.chip / "temp2_input")
        for col, hw in {**self.ram, **self.ssd}.items():
            s[col] = read_c(hw / "temp1_input")
        return s

    def limits_exceeded(self, s: dict) -> str | None:
        groups = {"drive": [s[f"bay{b}"] for b in self.bays], "cpu": [s["cpu_c"]],
                  "ram": [s[c] for c in self.ram], "ssd": [s[c] for c in self.ssd]}
        for g, vals in groups.items():
            hot = max((v for v in vals if v is not None), default=None)
            if hot is not None and hot >= ABORT[g]:
                return f"{g} at {hot:.1f} C (limit {ABORT[g]})"
        return None


# --- steady-state estimate: y = Tinf + (y0 - Tinf) * exp(-t / tau) --------------------
def fit_steady(ts: list[float], ys: list[float]):
    """Least-squares exponential fit; returns (Tinf, tau_min) or None when it isn't meaningful."""
    if len(ts) < 8 or max(ys) - min(ys) < 1.0:
        return None
    best = None
    for k in range(2, 241):
        tau = k * 0.5
        e = [math.exp(-t / tau) for t in ts]
        n, se, sy = len(ts), sum(e), sum(ys)
        see, sey = sum(v * v for v in e), sum(v * y for v, y in zip(e, ys))
        det = n * see - se * se
        if abs(det) < 1e-12:
            continue
        b = (n * sey - se * sy) / det
        a = (sy - b * se) / n
        sse = sum((a + b * v - y) ** 2 for v, y in zip(e, ys))
        if best is None or sse < best[0]:
            best = (sse, a, tau)
    if best is None or best[2] >= 60:  # still changing almost linearly: extrapolation unreliable
        return None
    return best[1], best[2]


# --- test plan ------------------------------------------------------------------------
def plan(a):
    settle = ("settle", f"reference (sys {a.ref_pwm})", CPU_PWM, a.ref_pwm, a.ref_pwm)
    return [settle,
            ("left", "left SYS1 full", CPU_PWM, FULL, a.ref_pwm), settle,
            ("right", "right SYS2 full", CPU_PWM, a.ref_pwm, FULL), settle,
            ("both", "both SYS full", CPU_PWM, FULL, FULL), settle,
            ("cpufan", "CPU fan full", FULL, a.ref_pwm, a.ref_pwm), settle,
            ("cpuonly", "CPU fan only", CPU_PWM, OFF, OFF)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interval", type=float, default=15, help="seconds between samples (15)")
    ap.add_argument("--ref-pwm", type=int, default=REF_PWM, help="system fan PWM of the reference state (100)")
    ap.add_argument("--settle-min", type=float, default=10, help="minimum minutes at reference (10)")
    ap.add_argument("--settle-max", type=float, default=35, help="maximum minutes at reference (35)")
    ap.add_argument("--step-min", type=float, default=15, help="minutes per fan condition (15)")
    ap.add_argument("--heat-min", type=float, default=10, help="minutes for the CPU-fan-only phase (10)")
    ap.add_argument("--out", default="/mnt/NAS/NAS", help="folder for the CSV and summary")
    a = ap.parse_args()
    if os.geteuid() != 0 and "HWMON_ROOT" not in os.environ:
        sys.exit("Run with sudo")

    rig = Rig()
    stamp = time.strftime("%Y%m%d-%H%M")
    csv_path = Path(a.out) / f"fan-matrix-{stamp}.csv"
    sum_path = Path(a.out) / f"fan-matrix-{stamp}-summary.txt"
    log(f"Bays: {list(rig.bays)}  RAM: {list(rig.ram)}  SSD: {list(rig.ssd)}")
    log(f"Log: {csv_path}")
    if len(rig.bays) < 8:
        log("WARNING: fewer than 8 drive sensors found (is drivetemp loaded?)")

    def on_signal(signum, _frame):
        raise SystemExit(f"stopped by signal {signum}")
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, on_signal)

    rows: list[dict] = []
    results = []  # (key, label, phase rows)
    t0 = time.monotonic()
    try:
        if subprocess.run([SYSTEMCTL, "stop", SERVICE]).returncode:
            sys.exit(f"could not stop {SERVICE}")
        with open(csv_path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["time", "elapsed_min", "phase", "condition"] + rig.cols)
            w.writeheader()
            for n, (key, label, cpu, s1, s2) in enumerate(plan(a), 1):
                log(f"\n=== {n}. {key}: {label}  (pwm cpu={cpu} sys1={s1} sys2={s2}) ===")
                rig.set_fans(cpu, s1, s2)
                start = time.monotonic()
                phase_rows = []
                while True:
                    s = rig.sample()
                    el = (time.monotonic() - start) / 60 / SCALE
                    row = {"time": time.strftime("%H:%M:%S"),
                           "elapsed_min": round((time.monotonic() - t0) / 60 / SCALE, 2),
                           "phase": f"{n}-{key}", "condition": label, **s}
                    row["_t"] = el
                    w.writerow({k: v for k, v in row.items() if k != "_t"})
                    f.flush()
                    phase_rows.append(row)
                    bays = " ".join(f"{s[f'bay{b}']:.0f}" if s[f"bay{b}"] is not None else "NA" for b in rig.bays)
                    extra = " ".join(f"{s[c]:.1f}" if s[c] is not None else "NA" for c in [*rig.ram, *rig.ssd])
                    log(f"{row['time']} {el:5.1f}m | rpm {s['cpu_rpm']} {s['sys1_rpm']} {s['sys2_rpm']} | "
                        f"bays {bays} | cpu {s['cpu_c']} board {s['board_c']} | ram/ssd {extra}")
                    problem = rig.limits_exceeded(s)
                    if problem:
                        raise SystemExit(f"SAFETY LIMIT: {problem}; aborting")
                    if done(key, phase_rows, rig, a, el):
                        break
                    time.sleep(a.interval * SCALE)
                rows.extend(phase_rows)
                results.append((f"settle{n}" if key == "settle" else key, label, phase_rows))
    finally:
        log("\nRestoring automatic fan control ...")
        if subprocess.run([SYSTEMCTL, "start", SERVICE]).returncode == 0:
            log(f"{SERVICE} running again.")
        else:
            rig.failsafe()
            log(f"WARNING: could not start {SERVICE}; all fans set to full speed")
        if results:
            text = summarize(results, rig)
            log(text)
            sum_path.write_text(text)
            log(f"Summary saved: {sum_path}")
    return 0


def steady(rows: list[dict], cols: list[str], el: float, window: float = 5) -> bool:
    """Mean of the last 4 samples within 0.5 C of the mean of 4 samples `window` minutes earlier."""
    back = [r for r in rows if r["_t"] <= el - window]
    if len(back) < 4 or len(rows) < 4:
        return False
    for c in cols:
        now = [r[c] for r in rows[-4:] if r[c] is not None]
        then = [r[c] for r in back[-4:] if r[c] is not None]
        if now and then and abs(mean(now) - mean(then)) > 0.5:
            return False
    return True


def done(key: str, rows: list[dict], rig: Rig, a, el: float) -> bool:
    if key == "settle":
        if el >= a.settle_max:
            log("  (reference not fully steady after --settle-max; continuing)")
            return True
        cols = [f"bay{b}" for b in rig.bays] + ["cpu_c", *rig.ram, *rig.ssd]
        return el >= a.settle_min and steady(rows, cols, el)
    if key == "cpuonly":
        hottest = max((rows[-1][f"bay{b}"] or 0) for b in rig.bays)
        if hottest >= HEAT_STOP_C:
            log(f"  (a drive reached {HEAT_STOP_C} C: ending the CPU-fan-only phase early)")
            return True
        return el >= a.heat_min
    return el >= a.step_min


# --- summary --------------------------------------------------------------------------
def summarize(results, rig: Rig) -> str:
    groups = {
        "bays 1-3 (left)": [f"bay{b}" for b in (1, 2, 3) if b in rig.bays],
        "bays 4-6 (center)": [f"bay{b}" for b in (4, 5, 6) if b in rig.bays],
        "bays 7-8 (right)": [f"bay{b}" for b in (7, 8) if b in rig.bays],
    }
    sensors = [f"bay{b}" for b in rig.bays] + list(groups) + ["cpu_c", "board_c", *rig.ram, *rig.ssd]

    def series(rows, col):
        cols = groups.get(col, [col])
        ts, ys = [], []
        for r in rows:
            vals = [r[c] for c in cols if r.get(c) is not None]
            if vals:
                ts.append(r["_t"])
                ys.append(mean(vals))
        return ts, ys

    conds = [(k, lbl, rows) for k, lbl, rows in results if not k.startswith("settle")]
    settles = [(k, rows) for k, _, rows in results if k.startswith("settle")]
    out = ["", "=== Fan matrix summary (v2) ===",
           "Each condition starts from the reference steady state (CPU fan 80, both system fans at --ref-pwm).",
           "delta = end (mean of last 3 samples) minus the condition's own start. Negative = cooled.",
           "steady = fitted final temperature if the condition had run indefinitely ('-' = not estimable).",
           "CPU fan only: compare the rate (C per 10 min) - it has no safe steady state.",
           ""]
    out.append("Reference end points (start of the condition that follows):")
    out.append(f"  {'sensor':28}" + "".join(f"{k:>10}" for k, _ in settles))
    for c in sensors:
        line = f"  {c:28}"
        for _, rows in settles:
            _, ys = series(rows, c)
            line += f"{mean(ys[-3:]):10.1f}" if ys else f"{'-':>10}"
        out.append(line)
    out.append("")
    out.append("Change per condition:   start -> end (delta) [steady]")
    out.append(f"  {'sensor':28}" + "".join(f"{lbl[:20]:>22}" for _, lbl, _ in conds))
    for c in sensors:
        line = f"  {c:28}"
        for key, _, rows in conds:
            ts, ys = series(rows, c)
            if not ys:
                line += f"{'-':>22}"
                continue
            start, end = ys[0], mean(ys[-3:])
            if key == "cpuonly":
                span = max(ts[-1] - ts[0], 1e-6)
                line += f"  {start:4.1f}->{end:4.1f} ({(ys[-1] - ys[0]) / span * 10:+4.1f}/10m)"
                continue
            fit = fit_steady(ts, ys)
            st = f"{fit[0]:5.1f}" if fit else "    -"
            line += f"  {start:4.1f}->{end:4.1f} ({end - start:+4.1f}) {st}"
        out.append(line)
    rpm = "  fan speeds (rpm, last sample): " + "; ".join(
        f"{lbl}: {rows[-1]['cpu_rpm']}/{rows[-1]['sys1_rpm']}/{rows[-1]['sys2_rpm']}" for _, lbl, rows in conds)
    out += ["", rpm + "  (cpu/sys1/sys2)", ""]
    return "\n".join(out)


if __name__ == "__main__":
    sys.exit(main())
