"""Bay mapping: the LED service, the fan test tool and the fan config must agree, and an external
SATA controller (Thunderbolt enclosure) must not shift the bays.

Run from the repo root (needs tests/setup-upstream.sh for the fan config check):
    python3 -I tests/test_bay_map.py
"""
import importlib.util
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


leds = load(ROOT / "ugreen-leds" / "ugreen-leds.py", "ugreen_leds")
matrix = load(ROOT / "tools" / "fan-matrix-test.py", "fan_matrix")
sys.path.insert(0, str(ROOT / "nas-panel" / "panel"))
import settings_model as sm  # noqa: E402

TB = "pci0000:00/0000:00:07.0/0000:02:00.0/0000:03:00.0/0000:04:00.0"
LEFT = "pci0000:00/0000:00:1d.0/0000:59:00.0"
RIGHT = "pci0000:00/0000:00:1d.2/0000:5a:00.0"


class BayMapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def port(self, controller: str, ata: int) -> Path:
        dev = self.root / controller / f"ata{ata}" / f"host{ata}" / "target" / f"{ata}:0:0:0"
        dev.mkdir(parents=True)
        return dev

    def test_enclosure_first_does_not_shift_bays(self):
        # 6 Dec 2026: the enclosure took ata1-5, the internal ports became ata7-14
        external = [self.port(TB, n) for n in range(1, 6)]
        internal = {n: self.port(LEFT if n <= 10 else RIGHT, n) for n in range(7, 15)}
        for module in (leds, matrix):
            with self.subTest(module=module.__name__):
                self.assertEqual([module.bay_of(d) for d in external], [None] * 5)
                self.assertEqual({n: module.bay_of(d) for n, d in internal.items()},
                                 {7: 1, 8: 2, 9: 3, 10: 4, 11: 5, 12: 6, 13: 7, 14: 8})

    def test_usb_disk_has_no_bay(self):
        usb = self.root / "pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host9/target9:0:0/9:0:0:0"
        usb.mkdir(parents=True)
        self.assertIsNone(leds.bay_of(usb))

    def test_all_copies_of_the_map_agree(self):
        rendered = sm.render_config((ROOT / "nas-panel/panel/config.template.toml").read_text(), sm.DEFAULTS)
        config_map = {k: tuple(v) for k, v in tomllib.loads(rendered)["bay_map"].items()}
        self.assertEqual(config_map, leds.BAY_MAP)
        self.assertEqual(matrix.BAY_MAP, leds.BAY_MAP)

    def test_rendered_config_is_valid_for_ugreen_fan(self):
        fan = ROOT / "tests" / ".cache" / "ugreen-fan"
        if not (fan / "ugreen_fan").is_dir():
            self.skipTest("run tests/setup-upstream.sh first")
        sys.path.insert(0, str(fan))
        from ugreen_fan.config import parse_config
        rendered = sm.render_config((ROOT / "nas-panel/panel/config.template.toml").read_text(), sm.DEFAULTS)
        config = parse_config(tomllib.loads(rendered))
        disks = [s for s in config.sources if s.driver == "drivetemp"]
        self.assertTrue(disks and all(dict(s.bay_map) == leds.BAY_MAP for s in disks))


if __name__ == "__main__":
    unittest.main()
