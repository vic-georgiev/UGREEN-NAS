#!/usr/bin/env python3
"""Front-panel LED service for UGREEN DXP6800/DXP8800 on TrueNAS.

Drives UGREEN's own GPL LED driver (leds-mcu-68a88) at /sys/class/leds/{power,network_stat,disk1..8}.
With the local rgb.patch the driver also takes any color as "R G B" in the `rgb` attribute;
without it, colors fall back to the driver's five presets.

Driver semantics (from UGREEN's source): brightness 1 = on, 0 = off, 2..255 = intensity only, and
each write is queued with only the newest pending value kept, so "1" followed at once by "102" ends
up as "102": intensity set, LED never turned on. The local rgb.patch (v2) adds linux_brightness:
2..255 = on at that intensity, 0/1 always reach the controller. Then every write is complete on its
own and this service writes exactly one brightness value per change. With an older driver it falls
back to spacing the writes out. Patch v3 also adds `state`, read back from the controller: every few
seconds one LED is checked, and one that is dark when it should be lit (or the reverse) is re-sent
and logged.

  power        solid, LED_COLOR_POWER; yellow / red while TrueNAS has an active warning / critical
               alert (LED_POWER_ALERTS)
  network_stat off = no link; solid color = total speed of the connected ports (LED_NET_COLORS)
  diskN        off = empty bay
               green (LED_COLOR_DISK), 40 % idle, 100 % while the drive reads or writes (~50-100 ms)
               yellow = warning: drive at/above LED_WARN_C (50), or SMART reallocated/pending/
                        uncorrectable sectors above zero
               red    = error: ZFS reports the drive not ONLINE or with read/write/checksum
                        errors, SMART overall health failed, or drive at/above LED_CRIT_C

LED_MODE: on, night (dark between LED_NIGHT_START and LED_NIGHT_END, power LED dimmed) or off (all
dark). Yellow and red problem colors show in every mode.

Bays are matched to drives by ATA port (ata1 = bay 1), the same numbering as ugreen-fan.
Only changes are written to the LED controller, so the I2C bus stays quiet at idle.
Settings come from environment variables (leds.env next to this script).
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path


def env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


NAMED = {"white": (255, 255, 255), "red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255),
         "yellow": (255, 150, 0), "orange": (220, 40, 0), "purple": (150, 0, 255),
         "cyan": (0, 180, 255), "pink": (255, 40, 120)}
PRESET = {(255, 255, 255): 1, (220, 40, 0): 2, (255, 0, 0): 3, (0, 255, 0): 4, (0, 0, 255): 5}


def color(spec: str) -> tuple[int, int, int]:
    spec = spec.strip().lower()
    if spec in NAMED:
        return NAMED[spec]
    parts = [int(x) for x in re.split(r"[,\s]+", spec) if x]
    if len(parts) != 3 or not all(0 <= x <= 255 for x in parts):
        raise ValueError(f"bad color '{spec}' (use a name or R,G,B)")
    return tuple(parts)


def nearest_preset(rgb: tuple[int, int, int]) -> int:
    best = min(PRESET, key=lambda p: sum((a - b) ** 2 for a, b in zip(p, rgb)))
    return PRESET[best]


COLOR_POWER = color(env("LED_COLOR_POWER", "white"))
COLOR_DISK = color(env("LED_COLOR_DISK", "green"))
COLOR_WARN = color(env("LED_COLOR_WARN", "yellow"))
COLOR_ERROR = color(env("LED_COLOR_ERROR", "red"))
NET_COLORS = sorted(((int(k), color(v)) for k, v in
                     (item.split(":") for item in env(
                         "LED_NET_COLORS", "10000:white,5000:blue,2500:cyan,1000:yellow,0:red"
                     ).split(","))), reverse=True)
WARN_C = float(env("LED_WARN_C", "50"))
CRIT_C = float(env("LED_CRIT_C", "55"))
IDLE_LEVEL = int(env("LED_DISK_IDLE", "102"))   # brightness byte when idle (about 40 %)
BUSY_LEVEL = int(env("LED_DISK_BUSY", "255"))   # brightness byte at full throughput
HOLD_S = int(env("LED_DISK_HOLD_MS", "150")) / 1000  # stay bright this long after the last I/O
MODE = env("LED_MODE", "on")                      # on | night | off
NIGHT_START = int(env("LED_NIGHT_START", "22"))    # hour, local time
NIGHT_END = int(env("LED_NIGHT_END", "7"))
NIGHT_POWER = int(env("LED_NIGHT_POWER", "25"))    # power LED brightness byte at night (about 10 %)
POWER_ALERTS = env("LED_POWER_ALERTS", "1") == "1" # power LED yellow/red for TrueNAS alerts
MIDCLT = env("MIDCLT", "/usr/bin/midclt")
DEBUG = env("LED_DEBUG", "0") == "1"
TICK = 0.05            # 50 ms sampling: activity shows within ~50-100 ms
REFRESH_S = float(env("LED_REFRESH_S", "300"))  # no read-back: re-send each LED this often (0 = never)
VERIFY_S = float(env("LED_VERIFY_S", "5"))       # read-back: check every LED this often (0 = never)
SETTLE_S = 1.0         # only check an LED this long after its last write
GAP = 0.15             # older drivers: pause so queued writes are not merged
HEALTH_EVERY = 30
SMART_EVERY = 1800

LEDS = Path(env("LED_ROOT", "/sys/class/leds"))
MODULE = Path(env("LED_MODULE_ROOT", "/sys/module/leds_mcu_68a88"))
SYS_BLOCK = Path(env("BLOCK_ROOT", "/sys/block"))
SYS_NET = Path(env("NET_ROOT", "/sys/class/net"))
HWMON = Path(env("HWMON_ROOT", "/sys/class/hwmon"))
ZPOOL = env("ZPOOL", "/usr/sbin/zpool")
SMARTCTL = env("SMARTCTL", "/usr/sbin/smartctl")
BAYS = range(1, 9)
# Bay = position among the ATA ports of the internal SATA controller under each PCI root port.
# Not Linux's ataN numbers: those count every controller, so an enclosure seen first shifts them.
# Same map as [bay_map] in nas-panel/panel/config.template.toml.
BAY_MAP = {"0000:00:1d.0": (1, 2, 3, 4), "0000:00:1d.2": (5, 6, 7, 8)}


def log(msg: str) -> None:
    print(msg, flush=True)


# --- LED output ---------------------------------------------------------------------
class Led:
    """One LED. Remembers what the controller shows and writes only differences."""

    def __init__(self, name: str):
        self.path = LEDS / name
        self.rgb_ok = (self.path / "rgb").exists()
        self.state_ok = (self.path / "state").exists()
        self.changed = 0.0
        self.repairs = 0
        self.check_look = True
        self.look_misses = 0
        self.on = None
        self.rgb = None
        self.level = None

    def _w(self, attr: str, value) -> None:
        if DEBUG:
            log(f"  {self.path.name}/{attr} = {value}")
        self.changed = time.monotonic()
        (self.path / attr).write_text(f"{value}\n")

    def _r(self, attr: str) -> str:
        return (self.path / attr).read_text()

    def show(self, rgb, level: int | None = None) -> None:
        """rgb None = off; otherwise on in that color at level 2..255 (None = 255)."""
        try:
            if rgb is None:
                if self.on is not False:
                    self._w("brightness", 0)
                    self.on = False
                    self.level = None
                return
            level = max(2, min(255, 255 if level is None else level))
            if rgb != self.rgb:
                if self.rgb_ok:
                    self._w("rgb", " ".join(map(str, rgb)))
                else:
                    self._w("color", nearest_preset(rgb))
                self.rgb = rgb
            if ONE_WRITE:
                if self.on is not True or level != self.level:
                    self._w("brightness", level)      # intensity and "on" in one write
            else:
                if level != self.level:
                    self._w("brightness", level)
                if self.on is not True:
                    time.sleep(GAP)                   # let the intensity go out before the "on"
                    self._w("brightness", 1)
            self.on = True
            self.level = level
        except OSError as e:  # controller busy (-EBUSY): forget the cached state and retry next tick
            self.forget()
            log(f"{self.path.name}: write failed ({e}), will retry")

    def forget(self) -> None:
        """Make the next show() write everything again."""
        self.on = self.rgb = self.level = None

    def verify(self) -> None:
        """Compare with what the controller reports; if it differs, re-send everything."""
        if not self.state_ok or self.on is None or time.monotonic() - self.changed < SETTLE_S:
            return
        try:
            mode, bright, r, g, b = map(int, self._r("state").split())
        except (OSError, ValueError):
            return  # bus busy or bad checksum: try again next round
        if mode == bright == r == g == b == 0:
            return  # an all-zero reply is a failed read (UGREEN's driver rejects it too), not "off"
        lit = mode != 0
        if lit != self.on:
            problem = f"shows {'on' if lit else 'off'}, should be {'on' if self.on else 'off'}"
        elif lit and self.check_look and (bright != self.level or (self.rgb_ok and (r, g, b) != self.rgb)):
            # Brightness/color are checked only while they read back as written; if a repair
            # does not change what reads back, the controller reports them differently: stop.
            self.look_misses += 1
            if self.look_misses > 3:
                self.check_look = False
                log(f"{self.path.name}: brightness/color read back differently than written"
                    f" ({bright} {r} {g} {b}); checking on/off only")
                return
            want = ' '.join(map(str, self.rgb))
            problem = f"shows level {bright} color {r} {g} {b}, should be level {self.level} color {want}"
        else:
            self.look_misses = 0
            if DEBUG:
                log(f"  {self.path.name}: ok ({mode} {bright} {r} {g} {b})")
            return
        self.repairs += 1
        if self.repairs <= 5 or self.repairs % 100 == 0:   # keep the journal readable
            log(f"{self.path.name}: controller {problem}; re-sending (repair #{self.repairs})")
        self.forget()


def one_write_driver() -> bool:
    try:
        return (MODULE / "parameters" / "linux_brightness").read_text().strip() in ("Y", "1")
    except OSError:
        return False


ONE_WRITE = one_write_driver()


# --- inputs -----------------------------------------------------------------------------
def bay_of(device: Path) -> int | None:
    """Bay of a disk from its resolved sysfs device path, or None when it is not in the drive cage."""
    parts = device.parts
    at = next((i for i, p in enumerate(parts) if re.fullmatch(r"ata\d+", p)), None)
    if at is None:
        return None
    pci = [p for p in parts[:at] if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", p)]
    if not pci or pci[0] not in BAY_MAP:
        return None
    try:
        ports = sorted((e.name for e in Path(*parts[:at]).iterdir() if re.fullmatch(r"ata\d+", e.name)),
                       key=lambda n: int(n[3:]))
    except OSError:
        return None
    index, bays = ports.index(parts[at]), BAY_MAP[pci[0]]
    return bays[index] if index < len(bays) else None


def bay_disks() -> dict[int, str]:
    found = {}
    for dev in sorted(SYS_BLOCK.glob("sd*")):
        try:
            bay = bay_of((dev / "device").resolve(strict=True))
        except OSError:
            continue
        if bay in BAYS:
            found[bay] = dev.name
    return found


def sectors(disk: str) -> int:
    try:
        f = (SYS_BLOCK / disk / "stat").read_text().split()
        return int(f[2]) + int(f[6])
    except (OSError, IndexError, ValueError):
        return -1


def net_speed() -> int:
    """Sum of link speeds (Mb/s) of connected wired ports; -1 when none is connected."""
    total, linked = 0, False
    for i in SYS_NET.glob("en*"):
        try:
            if (i / "carrier").read_text().strip() != "1":
                continue
            linked = True
            total += max(0, int((i / "speed").read_text()))
        except (OSError, ValueError):
            continue
    return total if linked else -1


def bay_temps() -> dict[int, float]:
    temps = {}
    for name in HWMON.glob("hwmon*/name"):
        try:
            if name.read_text().strip() != "drivetemp":
                continue
            hw = name.parent
            m = re.search(r"/ata(\d+)/", (hw / "device").resolve(strict=True).as_posix())
            if m:
                temps[int(m.group(1))] = int((hw / "temp1_input").read_text()) / 1000
        except (OSError, ValueError):
            continue
    return temps


def zfs_problems() -> set[str]:
    """Drives (sda...) that ZFS reports as not ONLINE or with read/write/checksum errors."""
    try:
        out = subprocess.run([ZPOOL, "status", "-LP"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    bad = set()
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0].startswith("/dev/sd"):
            dev = re.sub(r"\d+$", "", Path(f[0]).name)
            if f[1] != "ONLINE" or any(e != "0" for e in f[2:5]):
                bad.add(dev)
    return bad


def smart_state(disk: str) -> str | None:
    """'error' if SMART health failed, 'warn' if reallocated/pending/uncorrectable sectors > 0."""
    try:
        r = subprocess.run([SMARTCTL, "-n", "standby", "-H", "-A", "-j", f"/dev/{disk}"],
                           capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if data.get("smart_status", {}).get("passed") is False:
        return "error"
    for attr in data.get("ata_smart_attributes", {}).get("table", []):
        if attr.get("id") in (5, 197, 198) and attr.get("raw", {}).get("value", 0) > 0:
            return "warn"
    return None


ALERT_LEVELS = {"WARNING": "warn", "ERROR": "error", "CRITICAL": "error", "ALERT": "error", "EMERGENCY": "error"}


def truenas_alert_level() -> str | None:
    """Worst level among active (not dismissed) TrueNAS alerts; INFO and NOTICE are ignored."""
    try:
        r = subprocess.run([MIDCLT, "call", "alert.list"], capture_output=True, text=True, timeout=20)
        alerts = json.loads(r.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    levels = {ALERT_LEVELS.get(str(a.get("level", "")).upper()) for a in alerts
              if isinstance(a, dict) and not a.get("dismissed")}
    return "error" if "error" in levels else "warn" if "warn" in levels else None


def quiet_now() -> bool:
    """True while the panel should stay dark (Off mode, or Night mode inside its hours)."""
    if MODE == "off":
        return True
    if MODE == "night":
        h = time.localtime().tm_hour
        if NIGHT_START == NIGHT_END:
            return False
        return NIGHT_START <= h < NIGHT_END if NIGHT_START < NIGHT_END else (h >= NIGHT_START or h < NIGHT_END)
    return False


class Health(threading.Thread):
    """Slow checks (ZFS, temperatures, SMART) in the background so the LEDs never stall."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.zfs, self.temps, self.smart = set(), {}, {}
        self.bays = {}
        self.alert = None          # None | "warn" | "error": worst active TrueNAS alert
        self.next_smart = 0.0
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.wait(HEALTH_EVERY):
            self.check()

    def check(self) -> None:
        bays = bay_disks()
        zfs, temps = zfs_problems(), bay_temps()
        smart = self.smart
        if time.monotonic() >= self.next_smart:
            smart = {d: smart_state(d) for d in bays.values()}
            self.next_smart = time.monotonic() + SMART_EVERY
        alert = truenas_alert_level() if POWER_ALERTS else None
        with self.lock:
            self.bays, self.zfs, self.temps, self.smart, self.alert = bays, zfs, temps, smart, alert

    def disk_state(self, bay: int, disk: str) -> str | None:
        with self.lock:
            t = self.temps.get(bay, 0)
            if disk in self.zfs or self.smart.get(disk) == "error" or t >= CRIT_C:
                return "error"
            if self.smart.get(disk) == "warn" or t >= WARN_C:
                return "warn"
        return None


def net_color(speed: int):
    for threshold, rgb in NET_COLORS:
        if speed >= threshold:
            return rgb
    return NET_COLORS[-1][1]


# --- main loop ------------------------------------------------------------------------
def main() -> int:
    power = Led("power")
    net = Led("network_stat")
    disks = {b: Led(f"disk{b}") for b in BAYS}
    for led in (power, net, *disks.values()):
        if not led.path.exists():
            log(f"{led.path} missing: is leds-mcu-68a88 loaded?")
            return 1
    if not power.rgb_ok:
        log("driver has no 'rgb' attribute (unpatched build): using the 5 preset colors")

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    health = Health()
    health.check()  # first pass before any LED is set, so a faulty drive never flashes green
    health.start()
    log(f"bays: {health.bays}")
    leds = (power, net, *disks.values())
    for led in leds:
        try:
            led._w("trigger", "none")
        except OSError:
            pass
    if ONE_WRITE:
        log("driver: linux_brightness (one write per change)"
            + (", read-back on" if power.state_ok else ", no read-back"))
    else:
        # Older driver: it remembers what it last sent and skips "repeats", and right after it loads
        # that memory can disagree with the LEDs. One spaced on/off pass makes them agree.
        log("driver: no linux_brightness (older build), spacing writes; run build.sh to update")
        for value in (1, 0):
            for led in leds:
                try:
                    led._w("brightness", value)
                except OSError:
                    pass
            time.sleep(GAP)

    last_sec = {b: None for b in BAYS}
    bright_until = {b: 0.0 for b in BAYS}
    log(f"mode: {MODE}" + (f" ({NIGHT_START}:00-{NIGHT_END}:00)" if MODE == "night" else "")
        + f", power LED alerts: {'on' if POWER_ALERTS else 'off'}")
    # Self-heal: if a command was ever lost on the bus, re-send one LED's state now and then
    # (all of them every REFRESH_S). Only with the one-write driver, where a re-send cannot blink.
    refresh_every = REFRESH_S / len(leds) if REFRESH_S > 0 and ONE_WRITE and not power.state_ok else 0
    next_refresh, refresh_i = time.monotonic() + refresh_every, 0
    verify_every = VERIFY_S / len(leds) if VERIFY_S > 0 and power.state_ok else 0
    next_verify, verify_i = time.monotonic() + 2.0, 0

    while not stop.is_set():
        now = time.monotonic()
        if refresh_every and now >= next_refresh:
            led = leds[refresh_i % len(leds)]
            led.on = led.level = None   # next show() re-sends on/off and intensity (not the color)
            refresh_i += 1
            next_refresh = now + refresh_every
        if verify_every and now >= next_verify:
            leds[verify_i % len(leds)].verify()
            verify_i += 1
            next_verify = now + verify_every
        bays = health.bays
        quiet = quiet_now()   # problems (yellow/red) always show, even when quiet

        alert = health.alert
        if alert == "error":
            power.show(COLOR_ERROR, 255)
        elif alert == "warn":
            power.show(COLOR_WARN, 255)
        elif quiet:
            power.show(None) if MODE == "off" else power.show(COLOR_POWER, NIGHT_POWER)
        else:
            power.show(COLOR_POWER, 255)

        for b, led in disks.items():
            disk = bays.get(b)
            if disk is None:
                led.show(None)
                last_sec[b] = None
                continue
            s = sectors(disk)
            if last_sec[b] is not None and s != last_sec[b]:
                bright_until[b] = now + HOLD_S  # any read or write since the last look
            last_sec[b] = s
            state = health.disk_state(b, disk)
            if state == "error":
                led.show(COLOR_ERROR, 255)
            elif state == "warn":
                led.show(COLOR_WARN, 255)
            elif quiet:
                led.show(None)
            else:
                led.show(COLOR_DISK, BUSY_LEVEL if now < bright_until[b] else IDLE_LEVEL)

        speed = net_speed()
        net.show(None if speed < 0 or quiet else net_color(speed), 255)

        stop.wait(TICK)

    health.stop.set()
    for led in (net, *disks.values()):  # leave a calm, readable panel behind
        if led.on:
            led.show(NAMED["white"], 255)
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
