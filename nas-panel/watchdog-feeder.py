#!/usr/bin/env python3
"""Keep the UGREEN DXP8800 Plus hardware watchdog (ITE IT8613E, it87_wdt) fed.

The firmware leaves this watchdog running at every boot. Once this service holds the device it
resets the 60-second timer every 10 seconds. If the whole system freezes, nothing resets it and
the NAS reboots itself about a minute later.

On a normal stop (shutdown, reboot, `systemctl stop`) or any Python error it writes the magic
"V" before closing, which turns the timer off, so updates and restarts never trigger it. Only a
frozen system, or this process being killed with SIGKILL, lets the timer run out.
"""

import os
import signal
import sys
import time
from pathlib import Path

CLASS = Path(os.environ.get("WATCHDOG_CLASS", "/sys/class/watchdog"))
DEV = Path(os.environ.get("WATCHDOG_DEV", "/dev"))
PING_S = float(os.environ.get("WATCHDOG_PING_S", "10"))


def log(msg: str) -> None:
    print(msg, flush=True)


def find_device() -> Path | None:
    for wd in sorted(CLASS.glob("watchdog*")):
        try:
            if (wd / "identity").read_text().strip().upper().startswith("IT87"):
                return DEV / wd.name
        except OSError:
            continue
    return None


def main() -> int:
    dev = find_device()
    if dev is None:
        log("no IT87 watchdog found (is it87_wdt loaded?)")
        return 1
    stop = False

    def on_signal(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    fd = os.open(dev, os.O_WRONLY)
    log(f"holding {dev}; resetting it every {PING_S:g} s")
    try:
        while not stop:
            os.write(fd, b"\0")
            deadline = time.monotonic() + PING_S
            while not stop and time.monotonic() < deadline:
                time.sleep(0.5)
    finally:
        try:
            os.write(fd, b"V")  # magic close: stop the timer before letting go
        finally:
            os.close(fd)
        log("released the watchdog (timer stopped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
