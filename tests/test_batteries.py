from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import system_core


class BatteryTests(unittest.TestCase):
    def test_partial_values_and_device_batteries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, fields in {
                "BAT0": "CAPACITY=61 ENERGY_FULL=80 ENERGY_FULL_DESIGN=100 CYCLE_COUNT=0",
                "BAT1": "CAPACITY=300 ENERGY_FULL=50 CHARGE_FULL_DESIGN=100 CYCLE_COUNT=7",
                "mouse": "SCOPE=Device CAPACITY=21",
                "absent": "PRESENT=0 CAPACITY=0",
            }.items():
                (root / name).mkdir()
                (root / name / "uevent").write_text("POWER_SUPPLY_TYPE=Battery\n" + "".join(
                    f"POWER_SUPPLY_{field}\n" for field in fields.split()))
            self.assertEqual(system_core.read_batteries(root), [
                {"charge": 61, "health": 80, "cycles": 0}, {"cycles": 7},
            ])

    def test_zero_and_above_design_health_and_empty_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(system_core.read_batteries(root), [])
            for name, fields in {
                "BAT0": "CAPACITY=0 ENERGY_FULL=0 ENERGY_FULL_DESIGN=100",
                "BAT1": "CAPACITY=100 ENERGY_FULL=105 ENERGY_FULL_DESIGN=100",
                "BAT2": "",
            }.items():
                (root / name).mkdir()
                if fields:
                    (root / name / "uevent").write_text("POWER_SUPPLY_TYPE=Battery\n" + "".join(
                        f"POWER_SUPPLY_{field}\n" for field in fields.split()))
            self.assertEqual(system_core.read_batteries(root), [
                {"charge": 0, "health": 0},
                {"charge": 100, "health": 100},
            ])

    def test_read_power_ok_with_batteries_only(self):
        with patch.object(system_core, "read_batteries", return_value=[{"charge": 82, "health": 94}]), \
             patch.object(system_core.core, "run", return_value=system_core.core.Result(1, "", "")), \
             patch.object(system_core.core, "read_json_file", return_value=None):
            data = system_core.read_power()
        self.assertTrue(data["ok"])
        self.assertEqual(data["batteries"], [{"charge": 82, "health": 94}])
