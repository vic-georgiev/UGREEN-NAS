"""Restart the LED service many times (as a settings save does) against the driver model and
check that the controller ends up showing what the service believes it shows.

usage: run_sim.py <ugreen-leds.py> <stock|patched> <restarts> [fail_p] [refresh_s]

Env: SIMSTATE=1 (driver v3 read-back), SIMACT=1 (disk activity), SIMMODE=on|night|off, SIMDBG=1.
Examples (from the repo root):
  python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py stock 4      # older driver
  python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py patched 4
  SIMSTATE=1 LED_VERIFY_S=2 python3 -I tests/led-driver-model/run_sim.py ugreen-leds/ugreen-leds.py patched 6 0.10 2
Each prints "TOTAL mismatched LED states ...: 0" when every LED ends up as the service intends.
"""
import importlib.util
import os
import signal
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))
from sim_driver import Driver, Mcu  # noqa: E402

script, kind, restarts = sys.argv[1], sys.argv[2], int(sys.argv[3])
fail_p = float(sys.argv[4]) if len(sys.argv) > 4 else 0.0
refresh = sys.argv[5] if len(sys.argv) > 5 else "300"
F = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake-sysfs")
os.environ.update(LED_ROOT=f"{F}/leds", BLOCK_ROOT=f"{F}/block", NET_ROOT=f"{F}/net",
                  HWMON_ROOT=f"{F}/hwmon", ZPOOL=f"{F}/zpool", SMARTCTL=f"{F}/smartctl",
                  MIDCLT=f"{F}/midclt", LED_REFRESH_S=refresh,
                  LED_MODULE_ROOT="/nonexistent")

mcu = Mcu()
lost_total = 0
modes = ["on", "night", "on", "off", "on"]
for r in range(restarts):
    drv = Driver(mcu, linux_brightness=(kind == "patched"), fail_p=fail_p, seed=r)  # module load
    os.environ["LED_MODE"] = "on"
    os.environ["LED_COLOR_DISK"] = ["green", "blue", "green", "cyan"][r % 4]
    spec = importlib.util.spec_from_file_location(f"leds{r}", script)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    if hasattr(m, "ONE_WRITE"):
        m.ONE_WRITE = kind == "patched"
    m.Led._w = lambda self, attr, value: (setattr(self, "changed", time.monotonic()), drv.write(self.path.name, attr, value))[1]
    m.Led._r = lambda self, attr: drv.read(self.path.name, attr)
    _oi = m.Led.__init__
    def _init(self, name, _oi=_oi):
        _oi(self, name)
        self.state_ok = kind == "patched" and os.environ.get("SIMSTATE") == "1"
    m.Led.__init__ = _init
    m.Health.check = lambda self: setattr(self, "bays", {b: f"sd{'abcdefgh'[b - 1]}" for b in range(1, 9)})
    m.Health.start = lambda self: None
    m.Health.alert = None
    m.Health.disk_state = lambda self, b, d: "ok"
    if os.environ.get("SIMACT"):
        import random as _r
        t_end = time.monotonic() + 1.2
        m.sectors = lambda d, _e=t_end: _r.randrange(1 << 30) if time.monotonic() < _e and _r.random() < 0.5 else 7
    if os.environ.get("SIMMODE"):
        m.MODE = os.environ["SIMMODE"]
    leds = {}
    orig_init = m.Led.__init__

    def init(self, name, _o=orig_init, _l=leds):
        _o(self, name)
        _l[name] = self
    m.Led.__init__ = init
    def mismatched():
        return [n for n, led in leds.items()
                if bool(led.on) != mcu.on[n] or (led.on and (mcu.level[n] != led.level or mcu.rgb[n] != led.rgb))]
    running = {}

    def check_then_stop(drv=drv):
        drv.idle()
        running["lost"] = mismatched()
        os.kill(os.getpid(), signal.SIGINT)
    # losses happen for the first 1.5 s; then the bus is clean for one full refresh cycle + margin
    threading.Timer(1.5, lambda drv=drv: setattr(drv, "fail_p", 0.0)).start()
    threading.Timer(1.5 if refresh == "300" else 1.5 + float(refresh) * 1.2 + 0.3, check_then_stop).start()
    m.main()
    drv.idle()
    lost = running["lost"]
    lost_total += len(lost)
    print(f"restart {r + 1}: commands={drv.commands} mismatched={lost}")
    if os.environ.get("SIMDBG"):
        for n in lost: print("   ", n, leds[n].on, leds[n].level, leds[n].rgb, "| mcu", mcu.on[n], mcu.level[n], mcu.rgb[n])
print(f"TOTAL mismatched LED states after {restarts} restarts: {lost_total}")
