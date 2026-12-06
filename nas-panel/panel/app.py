#!/usr/bin/env python3
"""NAS panel: live cooling view and settings for the UGREEN DXP8800 Plus under TrueNAS.

Runs as a TrueNAS app (unprivileged container). Live values are read straight from the
kernel's sensors (/sys/class/hwmon) on each request, the same source the fan control and
TrueNAS itself use; nothing is cached on disk. The fan logic is ugreen-fan's own code,
imported read-only, so "why is this fan at this speed" is computed exactly as the daemon does.

Settings (thresholds, LED colors) are written as a request to /settings; the
applier on the NAS host validates and applies them. This container cannot touch the fans.
"""

import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP = Path(__file__).resolve().parent
FAN = Path(os.environ.get("FAN_DIR", "/ugreen-fan"))
LEDS = Path(os.environ.get("LEDS_DIR", "/ugreen-leds"))
SETTINGS_DIR = Path(os.environ.get("SETTINGS_DIR", "/settings"))
HWMON = Path(os.environ.get("HWMON_ROOT", "/sys/class/hwmon"))
PORT = int(os.environ.get("PORT", "8890"))
CACHE_S = 2.0  # several open browsers share one sensor read per 2 s

sys.path.insert(0, str(APP))
sys.path.insert(0, str(FAN))
import settings_model as sm  # noqa: E402
from ugreen_fan.config import load_config  # noqa: E402
from ugreen_fan.curve import interpolate  # noqa: E402
from ugreen_fan.hwmon import SensorError, drivetemp_bays, find_chip, find_hwmon, read_int, read_temp  # noqa: E402
from ugreen_fan.readings import read_source  # noqa: E402

FAN_NAMES = {2: "CPU fan", 3: "Left fan (SYS1)", 4: "Right fan (SYS2)"}
SOURCE_NAMES = {"disks_left": "drives 1-5", "disks_right": "drives 4-8", "cpu": "CPU",
                "cpu_assist": "CPU", "ram": "RAM", "nvme": "SSDs", "board": "board"}


def nvme_model(ctrl: str) -> str:
    try:
        return (Path("/sys/class/nvme") / ctrl / "model").read_text().strip()
    except OSError:
        return ctrl


def label(raw: str) -> str:
    if raw.startswith("bay"):
        return f"Bay {raw[3:]}"
    m = re.match(r"nvme@(nvme\d+)/", raw)
    if m:
        return nvme_model(m.group(1))
    m = re.match(r"spd5118@\d+-00([0-9a-f]+)/", raw)
    if m:
        return f"RAM 0x{m.group(1)}"
    return {"it8613/temp1": "CPU", "it8613/temp2": "Board", "spd5118/temp1": "RAM"}.get(raw, raw)


def live() -> dict:
    t0 = time.time()
    config = load_config(FAN / "config.toml")
    out: dict = {"time": t0, "bays": {}, "sensors": [], "fans": [], "errors": [], "min_pwm": config.min_pwm}

    temps: dict[str, float] = {}
    asks: dict[str, dict] = {}
    per_source: dict[str, dict] = {}
    for source in config.sources:
        try:
            readings = read_source(source, HWMON)
        except SensorError as e:
            out["errors"].append(f"{source.name}: {e}")
            continue
        temps.update(readings)
        per_source[source.name] = {"key": source.name, "name": SOURCE_NAMES.get(source.name, source.name),
                                   "curve": [list(p) for p in source.curve],
                                   "readings": [{"label": label(k), "temp": v} for k, v in readings.items()]}
        if readings:
            hot = max(readings, key=readings.get)
            asks[source.name] = {"source": SOURCE_NAMES.get(source.name, source.name),
                                 "hottest": label(hot), "temp": readings[hot],
                                 "pwm": interpolate(source.curve, readings[hot])}

    for raw, value in temps.items():
        if raw.startswith("bay"):
            out["bays"][raw[3:]] = value
    seen = set()
    for raw, value in sorted(temps.items()):
        if raw.startswith("bay") or raw in seen:
            continue
        seen.add(raw)
        kind = ("cpu" if raw == "it8613/temp1" else "board" if raw == "it8613/temp2"
                else "ram" if raw.startswith("spd5118") else "ssd" if raw.startswith("nvme") else "other")
        out["sensors"].append({"kind": kind, "name": label(raw), "temp": value})

    out["external"] = external_drives(config)

    try:
        chip = find_chip(config.chip, HWMON)
        for spec in config.fans:
            pwm = read_int(chip / f"pwm{spec.pwm}")
            try:
                rpm = read_int(chip / f"fan{spec.fan}_input")
            except SensorError:
                rpm = None
            # 1 = manual. The it87 driver reports a manual fan 4 or 5 at duty 255 as 0 ("full
            # speed"), so 0 counts as ours too, as in ugreen-fan's own health check. 2 = BIOS curve.
            manual = read_int(chip / f"pwm{spec.pwm}_enable") in (0, 1)
            wants = sorted((asks[n] for n in spec.sources if n in asks), key=lambda a: -a["pwm"])
            out["fans"].append({"name": FAN_NAMES.get(spec.pwm, f"pwm{spec.pwm}"), "pwm": pwm,
                                "pct": round(pwm * 100 / 255), "rpm": rpm, "controlled": manual,
                                "wants": wants,
                                "sources": [per_source[n] for n in spec.sources if n in per_source]})
    except SensorError as e:
        out["errors"].append(f"fan chip: {e}")

    applied = sm.applied_thresholds(config.sources)
    applied["mode"] = sm.mode_for(applied.get("hdd_start_c"))
    try:
        applied.update(sm.parse_leds_env((LEDS / "leds.env").read_text()))
    except OSError:
        pass
    out["applied"] = applied
    req = sm.read_settings(SETTINGS_DIR / "settings.json")
    out["requested"] = {**req, "mode": sm.mode_for(req["hdd_start_c"])} if req else {}
    out["watchdog"] = watchdog_state()
    out["read_ms"] = round((time.time() - t0) * 1000)
    return out


def external_drives(config) -> list[dict]:
    """SATA drives outside the NAS's own bays (e.g. a Thunderbolt enclosure): shown, never used for
    fan control. Needs [bay_map]; without it every drive counts as a bay."""
    bay_map = next((s.bay_map for s in config.sources if s.driver == "drivetemp" and s.bay_map), ())
    if not bay_map:
        return []
    try:
        in_bays = {str(p) for p in drivetemp_bays(HWMON, bay_map).values()}
        found = []
        for hw in find_hwmon("drivetemp", HWMON):
            if str(hw) in in_bays:
                continue
            try:
                temp = read_temp(hw, 1)
            except SensorError:
                continue
            dev = hw / "device"
            try:
                model = (dev / "model").read_text().strip()
            except OSError:
                model = ""
            blocks = sorted(p.name for p in (dev / "block").glob("*"))
            found.append({"name": blocks[0] if blocks else hw.name, "model": model, "temp": temp})
        return sorted(found, key=lambda d: (len(d["name"]), d["name"]))
    except OSError:
        return []


def watchdog_state() -> dict | None:
    """The IT87 hardware watchdog as the kernel reports it, or None when its driver is not loaded."""
    for wd in sorted(Path("/sys/class/watchdog").glob("watchdog*")):
        try:
            if (wd / "identity").read_text().strip().upper().startswith("IT87"):
                return {"state": (wd / "state").read_text().strip(),
                        "timeout": int((wd / "timeout").read_text())}
        except (OSError, ValueError):
            continue
    return None


_cache = {"at": 0.0, "data": None}
_lock = threading.Lock()


def live_cached() -> dict:
    with _lock:
        if _cache["data"] is None or time.time() - _cache["at"] > CACHE_S:
            try:
                _cache["data"] = live()
            except Exception as e:  # keep serving; show the problem in the UI
                _cache["data"] = {"time": time.time(), "errors": [f"{type(e).__name__}: {e}"],
                                  "bays": {}, "sensors": [], "fans": []}
            _cache["at"] = time.time()
        return _cache["data"]


def save_request(body: bytes) -> dict:
    current = sm.read_settings(SETTINGS_DIR / "settings.json")
    if current is None:  # first save: start from what is applied now, not from defaults
        current = dict(sm.DEFAULTS)
        applied = (live_cached().get("applied") or {})
        current.update({k: v for k, v in applied.items() if k in sm.DEFAULTS and v is not None})
    patch = json.loads(body)
    if not isinstance(patch, dict):
        raise ValueError("settings must be a JSON object")
    if "mode" in patch:  # a mode button is a preset for the drive threshold
        mode = patch.pop("mode")
        if mode not in sm.MODES:
            raise ValueError(f"mode must be one of {', '.join(sm.MODES)}")
        patch["hdd_start_c"] = sm.MODES[mode]
    current.update(patch)
    clean = sm.validate(current)
    tmp = SETTINGS_DIR / ".settings.json.tmp"
    tmp.write_text(json.dumps(clean, indent=2) + "\n")
    tmp.replace(SETTINGS_DIR / "settings.json")  # atomic; the host applier reacts to this
    with _lock:
        _cache["at"] = 0.0  # next poll shows the new request right away
    return clean


class Handler(BaseHTTPRequestHandler):
    server_version = "nas-panel"

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (APP / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/live":
            self._json(200, live_cached())
        elif self.path == "/api/options":
            self._json(200, {"modes": sm.MODES, "colors": sm.COLORS, "idle_range": sm.IDLE_RANGE,
                             "thresholds": {k: {"default": v[0], "range": v[1], "full_at": v[2][-1][0],
                                                "shape": v[2]} for k, v in sm.THRESHOLDS.items()},
                             "min_pwm": 51})
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path != "/api/settings":
            return self._send(404, b"not found", "text/plain")
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= 4096:
            return self._json(400, {"error": "bad request size"})
        try:
            self._json(200, {"saved": save_request(self.rfile.read(length))})
        except (ValueError, json.JSONDecodeError) as e:
            self._json(400, {"error": str(e)})
        except OSError as e:
            self._json(500, {"error": f"cannot save settings: {e}"})

    def log_message(self, fmt, *args):  # quiet: no access log per poll
        pass


if __name__ == "__main__":
    print(f"nas-panel on :{PORT}  fan={FAN}  leds={LEDS}  settings={SETTINGS_DIR}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
