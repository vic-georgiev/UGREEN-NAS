"""Settings shared by the panel (in its container) and the applier (on the NAS host).

The panel never touches the fan or LED services itself. It writes a settings request; the
applier on the host validates it with these same rules, renders config.toml / leds.env and
reloads the services. Anything outside the rules below is rejected.

Every threshold is the temperature at which that part starts pushing its fan(s) above the
minimum. Each curve has a fixed shape above its start, so one number per part is enough.
"""

import json
import re
from pathlib import Path

# name: (default start C, allowed range, curve shape as (offset C, pwm) pairs)
THRESHOLDS = {
    "hdd": (38, (34, 46), ((0, 70), (3, 120), (6, 190), (9, 255))),
    "ssd": (55, (45, 70), ((0, 51), (7, 120), (13, 200), (17, 255))),
    "ram": (50, (40, 70), ((0, 51), (5, 120), (10, 200), (15, 255))),
    "cpu": (60, (50, 80), ((0, 51), (10, 130), (20, 200), (30, 255))),
}
# Modes are presets for the drive threshold, which is what decides the noise.
MODES = {"quiet": 40, "auto": 38, "cool": 35}

COLORS = ("white", "green", "blue", "cyan", "yellow", "orange", "purple", "red", "pink")
IDLE_RANGE = (10, 100)            # disk LED idle brightness, percent

DEFAULTS = {
    **{f"{k}_start_c": v[0] for k, v in THRESHOLDS.items()},
    "led_power": "white",
    "led_network_10g": "white",
    "led_disk": "green",
    "led_disk_idle_pct": 40,
    "led_mode": "on",              # on | night | off
    "led_night_start": 22,
    "led_night_end": 7,
    "led_power_alerts": True,
}
LED_MODES = ("on", "night", "off")


def curve(part: str, start: int) -> list[list[int]]:
    return [[start + dt, pwm] for dt, pwm in THRESHOLDS[part][2]]


def mode_for(hdd_start: int | None) -> str:
    return next((m for m, t in MODES.items() if t == hdd_start), "custom")


def validate(raw: object) -> dict:
    """Return clean settings or raise ValueError. Unknown keys are ignored.

    {"mode": "quiet"} is accepted as a shortcut for the matching drive threshold.
    """
    if not isinstance(raw, dict):
        raise ValueError("settings must be a JSON object")
    s = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in raw:
            s[key] = raw[key]
    if "mode" in raw and "hdd_start_c" not in raw:
        if raw["mode"] not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        s["hdd_start_c"] = MODES[raw["mode"]]
    ranges = {f"{k}_start_c": v[1] for k, v in THRESHOLDS.items()}
    ranges["led_disk_idle_pct"] = IDLE_RANGE
    for key, (lo, hi) in ranges.items():
        v = s[key]
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f"{key} must be a whole number from {lo} to {hi}")
    for key in ("led_power", "led_network_10g", "led_disk"):
        if s[key] not in COLORS:
            raise ValueError(f"{key} must be one of {', '.join(COLORS)}")
    if s["led_mode"] not in LED_MODES:
        raise ValueError(f"led_mode must be one of {', '.join(LED_MODES)}")
    for key in ("led_night_start", "led_night_end"):
        v = s[key]
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 23:
            raise ValueError(f"{key} must be an hour from 0 to 23")
    if not isinstance(s["led_power_alerts"], bool):
        raise ValueError("led_power_alerts must be true or false")
    return s


def read_settings(path: Path) -> dict | None:
    """The last saved request, or None if none was ever saved (or it is unreadable)."""
    try:
        return validate(json.loads(path.read_text()))
    except (OSError, ValueError):
        return None


# --- rendering (host side) ------------------------------------------------------------------
def render_config(template: str, s: dict) -> str:
    return (template
            .replace("@DISK_CURVE@", json.dumps(curve("hdd", s["hdd_start_c"])))
            .replace("@SSD_CURVE@", json.dumps(curve("ssd", s["ssd_start_c"])))
            .replace("@RAM_CURVE@", json.dumps(curve("ram", s["ram_start_c"])))
            .replace("@CPU_ASSIST_CURVE@", json.dumps(curve("cpu", s["cpu_start_c"])))
            .replace("@MODE@", mode_for(s["hdd_start_c"])))


def render_leds_env(s: dict) -> str:
    idle = max(2, round(s["led_disk_idle_pct"] * 255 / 100))
    return "\n".join([
        "# Written by the NAS panel. Change these from the panel's LEDs page.",
        f"LED_COLOR_POWER={s['led_power']}",
        f"LED_COLOR_DISK={s['led_disk']}",
        "LED_COLOR_WARN=yellow",
        "LED_COLOR_ERROR=red",
        f"LED_NET_COLORS=10000:{s['led_network_10g']},5000:blue,2500:cyan,1000:yellow,0:red",
        "LED_WARN_C=50",
        "LED_CRIT_C=55",
        f"LED_DISK_IDLE={idle}",
        "LED_DISK_BUSY=255",
        "LED_DISK_HOLD_MS=150",
        f"LED_MODE={s['led_mode']}",
        f"LED_NIGHT_START={s['led_night_start']}",
        f"LED_NIGHT_END={s['led_night_end']}",
        f"LED_POWER_ALERTS={1 if s['led_power_alerts'] else 0}",
        "",
    ])


# --- reading back what is actually applied (panel side) ------------------------------------
SOURCE_PART = {"disks_left": "hdd", "nvme": "ssd", "ram": "ram", "cpu_assist": "cpu"}


def applied_thresholds(sources) -> dict:
    """Start temperatures as the loaded fan config has them (None if a curve was hand-edited)."""
    out = {}
    for source in sources:
        part = SOURCE_PART.get(source.name)
        if part:
            start = int(source.curve[0][0])
            same = [[float(t), int(p)] for t, p in source.curve] == \
                   [[float(t), p] for t, p in curve(part, start)]
            out[f"{part}_start_c"] = start if same else None
    return out


def parse_leds_env(text: str) -> dict:
    env = {}
    for line in text.splitlines():
        m = re.match(r"\s*([A-Z_]+)=(.*)$", line)
        if m:
            env[m.group(1)] = m.group(2).strip()
    out = {}
    if env.get("LED_COLOR_POWER") in COLORS:
        out["led_power"] = env["LED_COLOR_POWER"]
    if env.get("LED_COLOR_DISK") in COLORS:
        out["led_disk"] = env["LED_COLOR_DISK"]
    m = re.match(r"10000:([a-z]+)", env.get("LED_NET_COLORS", ""))
    if m and m.group(1) in COLORS:
        out["led_network_10g"] = m.group(1)
    if env.get("LED_DISK_IDLE", "").isdigit():
        out["led_disk_idle_pct"] = round(int(env["LED_DISK_IDLE"]) * 100 / 255)
    if env.get("LED_MODE") in LED_MODES:
        out["led_mode"] = env["LED_MODE"]
    for key, name in (("led_night_start", "LED_NIGHT_START"), ("led_night_end", "LED_NIGHT_END")):
        if env.get(name, "").isdigit():
            out[key] = int(env[name])
    if env.get("LED_POWER_ALERTS") in ("0", "1"):
        out["led_power_alerts"] = env["LED_POWER_ALERTS"] == "1"
    return out
