"""Model of UGREEN's leds-mcu-68a88 write path, to reproduce the lost-LED bug and test the fix.

Modeled from the driver source:
  - sysfs brightness -> leds_brightness_set: led->value = v; schedule_work (no-op if already queued)
    -> the worker later reads led->value once: only the NEWEST pending value is applied.
  - do_brightness_set: 0/1 = off/on, skipped if the cached run_state agrees;
    2..255 = intensity only, skipped if the cached brightness agrees.
  - Cache starts as power ON / others OFF, brightness 255; read-back fills it only for LEDs the
    controller reports as not OFF.
  - linux_brightness (patch v2): 0/1 always sent; 2..255 = intensity then forced ON.
  - rgb writes are synchronous.
  - fail_p: chance that one controller command is lost (driver retries 3x, then gives up and
    leaves its cache unchanged).
"""
import random
import threading
import time

NAMES = ["power", "network_stat"] + [f"disk{i}" for i in range(1, 9)]


class Mcu:
    def __init__(self):
        self.on = {n: False for n in NAMES}
        self.level = {n: 255 for n in NAMES}
        self.rgb = {n: None for n in NAMES}


class Driver:
    def __init__(self, mcu: Mcu, linux_brightness: bool, fail_p=0.0, max_delay=0.03, seed=0):
        self.mcu, self.lb, self.fail_p, self.max_delay = mcu, linux_brightness, fail_p, max_delay
        self.rnd = random.Random(seed)
        self.lock = threading.Lock()
        self.i2c = threading.Lock()
        self.pending = {}
        self.run_state = {n: (n == "power") for n in NAMES}
        self.bright = {n: 255 for n in NAMES}
        for n in NAMES:                       # probe-time read-back
            if mcu.on[n]:
                self.run_state[n] = True
                self.bright[n] = mcu.level[n]
        self.commands = 0

    def _cmd(self) -> bool:
        self.commands += 1
        return self.rnd.random() >= self.fail_p

    def _on_off(self, n, on):
        if self.run_state[n] == on:
            return
        if self._cmd():
            self.mcu.on[n] = on
            self.run_state[n] = on

    def _set(self, n, v):
        with self.i2c:
            time.sleep(0.002)
            if v in (0, 1):
                if self.lb:
                    self.run_state[n] = not v
                self._on_off(n, v == 1)
                return
            if self.bright[n] != v and self._cmd():
                self.mcu.level[n] = v
                self.bright[n] = v
            if self.lb:
                self.run_state[n] = False
                self._on_off(n, True)

    def _work(self, n):
        time.sleep(self.rnd.choice((0.0, self.rnd.random() * self.max_delay)))
        with self.lock:
            v = self.pending.pop(n)
        self._set(n, v)

    def write(self, name, attr, value):
        value = str(value).strip()
        if attr == "brightness":
            v = int(value)
            with self.lock:
                queued = name in self.pending
                self.pending[name] = v
            if not queued:
                threading.Thread(target=self._work, args=(name,), daemon=True).start()
        elif attr == "rgb":
            with self.i2c:
                if self._cmd():
                    self.mcu.rgb[name] = tuple(map(int, value.split()))
                else:
                    raise OSError(16, "Device or resource busy")
        elif attr in ("trigger", "color"):
            pass

    def read(self, name, attr):
        if attr != "state":
            raise OSError(2, "no such attribute")
        with self.i2c:
            time.sleep(0.003)
            if self.rnd.random() < self.fail_p:
                raise OSError(5, "Input/output error")
            rgb = self.mcu.rgb[name] or (0, 0, 0)
            return f"{int(self.mcu.on[name])} {self.mcu.level[name]} {rgb[0]} {rgb[1]} {rgb[2]}\n"

    def idle(self):
        for _ in range(200):
            with self.lock:
                if not self.pending:
                    break
            time.sleep(0.01)
        with self.i2c:
            pass
