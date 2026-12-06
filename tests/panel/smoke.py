"""Panel smoke test: run the panel app against a simulated NAS (no root, no hardware).

Needs tests/setup-upstream.sh first. From the repo root:
    python3 -I tests/panel/smoke.py

Starts thermal_sim.py (fake hwmon: it8613 fans/PWMs, 8 drivetemp bays, RAM, NVMe), renders the
fan config and leds.env from the default settings exactly as the host applier would, serves the
panel on 127.0.0.1:18890 and checks /, /api/live, /api/options and /api/settings.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FAN = ROOT / "tests" / ".cache" / "ugreen-fan"
PANEL = ROOT / "nas-panel" / "panel"
if not (FAN / "ugreen_fan").is_dir():
    sys.exit("run tests/setup-upstream.sh first")

tmp = Path(tempfile.mkdtemp(prefix="nas-panel-test-"))
fan_dir, leds_dir, settings_dir, sim_dir = (tmp / n for n in ("ugreen-fan", "ugreen-leds", "settings", "sim"))
for d in (leds_dir, settings_dir):
    d.mkdir()
fan_dir.symlink_to(FAN)  # read-only use of the upstream checkout, plus a config.toml next to it
sim = subprocess.Popen([sys.executable, "-I", str(ROOT / "tests/panel/thermal_sim.py"), str(sim_dir), "60"])
for _ in range(100):
    if (sim_dir / "ready").exists():
        break
    time.sleep(0.05)

os.environ.update(FAN_DIR=str(fan_dir), LEDS_DIR=str(leds_dir), SETTINGS_DIR=str(settings_dir),
                  HWMON_ROOT=str(sim_dir / "hwmon"), PORT="18890")
sys.path.insert(0, str(PANEL))
import settings_model as sm  # noqa: E402

cfg = FAN / "config.toml"
had_cfg = cfg.exists()
cfg.write_text(sm.render_config((PANEL / "config.template.toml").read_text(), sm.DEFAULTS))
(leds_dir / "leds.env").write_text(sm.render_leds_env(sm.DEFAULTS))
(sim_dir / "drivetemp").mkdir()

import app  # noqa: E402
import ugreen_fan.readings as readings  # noqa: E402

readings.DRIVETEMP_MODULE = sim_dir / "drivetemp"
srv = app.ThreadingHTTPServer(("127.0.0.1", 18890), app.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = "http://127.0.0.1:18890"
failures = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures.append(what)


def get(path):
    return json.loads(urllib.request.urlopen(base + path).read())


def post(body):
    req = urllib.request.Request(base + "/api/settings", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


try:
    time.sleep(0.5)
    html = urllib.request.urlopen(base + "/").read()
    check(len(html) > 10000 and b"<html" in html.lower(), "index.html served")
    live = get("/api/live")
    check(not live.get("errors"), f"live data without errors {live.get('errors')}")
    check(sorted(live["bays"]) == [str(b) for b in range(1, 9)], f"8 bays read {sorted(live['bays'])}")
    check(max(live["bays"].values()) < 60, "enclosure drives (60 C) ignored")
    ext = live.get("external", [])
    check([(d["name"], d["model"], d["temp"]) for d in ext] == [("sdi", "ST4000DM004-2CV1", 60.0),
                                                              ("sdj", "ST4000DM004-2CV1", 60.0)],
          f"enclosure drives listed separately {ext}")
    check(len(live["fans"]) == 3, f"3 fans listed {[f['name'] for f in live['fans']]}")
    check(all(f["wants"] for f in live["fans"]), "every fan explains its speed")
    opts = get("/api/options")
    check({"modes", "colors", "thresholds"} <= set(opts), "options endpoint")
    check(post({"mode": "turbo"}) == 400, "bad mode rejected")
    check(post({"ssd_start_c": 99}) == 400, "out-of-range SSD threshold rejected")
    check(post({"mode": "quiet", "ssd_start_c": 60, "led_disk_idle_pct": 30, "led_mode": "night"}) == 200,
          "valid settings accepted")
    saved = json.loads((settings_dir / "settings.json").read_text())
    check(saved["hdd_start_c"] == sm.MODES["quiet"] and saved["led_mode"] == "night", "settings.json written")
    rendered = sm.render_config((PANEL / "config.template.toml").read_text(), sm.validate(saved))
    from ugreen_fan.config import parse_config
    import tomllib
    parse_config(tomllib.loads(rendered))
    check(True, "fan config rendered from saved settings parses")
finally:
    srv.shutdown()
    (sim_dir / "stop").write_text("1")
    sim.wait(timeout=5)
    if not had_cfg:
        cfg.unlink(missing_ok=True)

print("== all good" if not failures else f"== {len(failures)} failed")
sys.exit(1 if failures else 0)
