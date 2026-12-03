#!/usr/bin/env python3
"""Host side of the NAS panel: apply a settings request from the panel.

Runs as root on the NAS (started by a systemd path unit when the panel saves settings).
It is the only part that touches the services: it validates the request, renders
ugreen-fan's config.toml and ugreen-leds' leds.env, checks the fan config with ugreen-fan's
own parser, and reloads only what changed. A rejected request changes nothing.
"""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("PANEL_ROOT", HERE.parent))          # .../tools/nas-panel
TOOLS = Path(os.environ.get("TOOLS_ROOT", ROOT.parent))         # .../tools
FAN = TOOLS / "ugreen-fan"
LEDS = TOOLS / "ugreen-leds"
SETTINGS = ROOT / "settings" / "settings.json"

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FAN))
import settings_model as sm  # noqa: E402


def log(msg: str) -> None:
    print(msg, flush=True)


def write_if_changed(path: Path, text: str) -> bool:
    try:
        if path.read_text() == text:
            return False
    except OSError:
        pass
    if path.exists():
        path.with_suffix(path.suffix + ".prev").write_text(path.read_text())
    tmp = path.with_suffix(path.suffix + ".new")
    tmp.write_text(text)
    tmp.replace(path)
    return True


def run(cmd: list[str]) -> bool:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        log(f"FAILED: {' '.join(cmd)}\n{r.stdout}{r.stderr}")
    return r.returncode == 0


def main() -> int:
    if not SETTINGS.exists():
        log("no settings request yet")
        return 0
    try:
        import json
        s = sm.validate(json.loads(SETTINGS.read_text()))
    except ValueError as e:  # json.JSONDecodeError is a ValueError too
        log(f"REJECTED settings request: {e}")
        return 1

    # Fans: render, check with ugreen-fan's own parser, then reload.
    from ugreen_fan.config import ConfigError, parse_config
    config_text = sm.render_config((HERE / "config.template.toml").read_text(), s)
    try:
        parse_config(tomllib.loads(config_text))
    except (ConfigError, tomllib.TOMLDecodeError, KeyError, ValueError) as e:
        log(f"REJECTED: rendered fan config is invalid: {e}")
        return 1
    config = FAN / "config.toml"
    if write_if_changed(config, config_text):
        log(f"fan config: drives {s['hdd_start_c']} C ({sm.mode_for(s['hdd_start_c'])}), SSD {s['ssd_start_c']} C, "
            f"RAM {s['ram_start_c']} C, CPU {s['cpu_start_c']} C; reloading ugreen-fan")
        if not run([str(FAN / "bin" / "ugreen-fan"), "load"]):
            prev = config.with_suffix(".toml.prev")
            if prev.exists():
                prev.replace(config)
                run([str(FAN / "bin" / "ugreen-fan"), "load"])
                log("restored the previous fan config")
            return 1

    # LEDs: render and restart the LED service if anything changed.
    if write_if_changed(LEDS / "leds.env", sm.render_leds_env(s)):
        log(f"LED settings changed (disk {s['led_disk']} idle {s['led_disk_idle_pct']}%, "
            f"power {s['led_power']}, network 10G {s['led_network_10g']}, mode {s['led_mode']}); restarting ugreen-leds")
        if not run([str(LEDS / "start.sh")]):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
