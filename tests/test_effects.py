import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import effects
import hypr_core as hypr
import plugins_core as core


class EffectsTests(unittest.TestCase):
    def test_only_safe_fields_render(self):
        lua = hypr.render_lua({"effects": {
            "general:layout": 'master"); evil()',
            "general:snap:enabled": True,
            "decoration:rounding": True,
            "decoration:active_opacity": float("nan"),
            "unknown": "evil",
        }})
        self.assertIn("general = { snap = { enabled = true }", lua)
        for text in ("evil", "rounding", "opacity", "layout ="):
            self.assertNotIn(text, lua)

    def test_all_options_round_trip(self):
        values = {k: {"layout": "master", "toggle": False}.get(s.kind, s.high)
                  for k, s in effects.OPTIONS.items()}
        self.assertEqual(effects.clean(values), values)
        self.assertEqual(len(list(effects.render(values))), len(values))

    def test_reset_one(self):
        state = {"input": {"repeat_rate": 31}}
        with patch.object(hypr, "update_managed_state", side_effect=lambda fn: fn(state)), \
             patch.object(hypr, "_hyprctl_json", return_value=(True, {"css": "5 5 5 5", "set": True}, "")):
            hypr.save_effect("general:gaps_in", 10)
            hypr.save_effect("general:gaps_out", 12)
            hypr.save_effect("general:gaps_in", None)
            self.assertFalse(hypr.save_effect("general:gaps_in", 999)[0])
        self.assertEqual(state, {"input": {"repeat_rate": 31}, "effects": {"general:gaps_out": 12}})

    def test_css_and_custom_gaps_uniform_vs_asymmetric(self):
        with patch.object(hypr, "_hyprctl_json", return_value=(True, {"css": "5 5 5 5", "set": True}, "")) as mock_json:
            self.assertEqual(hypr._live_effect("general:gaps_in"), 5)
            mock_json.assert_called_once_with(["getoption", "general:gaps_in"], timeout=5.0)
        with patch.object(hypr, "_hyprctl_json", return_value=(True, {"custom": "8 8 8 8", "set": True}, "")):
            self.assertEqual(hypr._live_effect("general:gaps_out"), 8)
        with patch.object(hypr, "_hyprctl_json", return_value=(True, {"css": "5 10 5 10", "set": True}, "")):
            self.assertEqual(hypr._live_effect("general:gaps_in"), "5 10 5 10")
            self.assertFalse(effects.OPTIONS["general:gaps_in"].accepts(hypr._live_effect("general:gaps_in")))
            self.assertFalse(hypr.save_effect("general:gaps_in", 6)[0])

    def test_only_active_layout_options_and_other_saved_resets(self):
        state = {"effects": {"general:layout": "master", "dwindle:smart_split": False}}
        with patch.object(hypr, "read_managed_state", return_value=state), \
             patch.object(hypr, "_hyprctl_option", return_value=0.5):
            self.assertEqual(hypr.read_effects("Tiling layout"), [
                ("general:layout", "master", True),
                ("dwindle:smart_split", False, True),
                ("master:mfact", 0.5, False),
            ])

    def test_read_effects_honours_cancellation(self):
        calls = 0

        def fake_option(_name):
            nonlocal calls
            calls += 1
            return 4

        with patch.object(hypr, "read_managed_state", return_value={}), \
             patch.object(hypr, "_hyprctl_option", side_effect=fake_option):
            self.assertEqual(hypr.read_effects("Window spacing", cancelled=lambda: True), [])
        self.assertEqual(calls, 0)

    def test_failed_recovery_reload_warns_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hypr_dir = root / "hypr"
            hypr_dir.mkdir(mode=0o700)
            (hypr_dir / "hyprland.lua").write_text("-- base\n")
            state_file = root / "hypr-state.json"
            with patch.object(hypr, "HYPR_DIR", hypr_dir), \
                 patch.object(hypr, "STATE_FILE", state_file), \
                 patch.object(hypr, "_reload_and_check", return_value=(False, "Hyprland config errors: bad")), \
                 patch.object(core, "run", side_effect=[
                     core.Result(0, "", ""),
                     core.Result(1, "", "reload socket refused"),
                 ]):
                ok, msg = hypr._write_managed_state_locked({"effects": {"decoration:rounding": 8}}, reload=True)
        self.assertFalse(ok)
        self.assertIn("rollback warning", msg)
        self.assertIn("reload socket refused", msg)

    def test_failed_unlink_during_rollback_warns_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hypr_dir = root / "hypr"
            hypr_dir.mkdir(mode=0o700)
            (hypr_dir / "hyprland.lua").write_text("-- base\n")
            state_file = root / "hypr-state.json"
            with patch.object(hypr, "HYPR_DIR", hypr_dir), \
                 patch.object(hypr, "STATE_FILE", state_file), \
                 patch.object(hypr, "_reload_and_check", return_value=(False, "Hyprland config errors: bad")), \
                 patch.object(hypr, "_safe_unlink_regular", return_value=False), \
                 patch.object(core, "run", return_value=core.Result(0, "", "")):
                ok, msg = hypr._write_managed_state_locked({"effects": {"decoration:rounding": 8}}, reload=True)
        self.assertFalse(ok)
        self.assertIn("rollback warning", msg)
        self.assertIn("failed to restore settings-manager.lua", msg)
