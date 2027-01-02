import fcntl
import json
import os
import sys
import subprocess
import time
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hypr_core  # noqa: E402
import plugins_core as core  # noqa: E402


def _hyprctl_ok(argv, **_kwargs):
    """Default mock for plugins_core.run returning clean reload/configerrors."""
    if argv[:2] == ["hyprctl", "reload"]:
        return core.Result(0, "ok\n")
    if argv[:2] == ["hyprctl", "configerrors"]:
        return core.Result(0, "\n")
    return core.Result(1, "", f"unexpected command: {argv}")


class _HyprTempMixin:
    """Redirect HYPR_DIR and STATE_FILE into an isolated temporary directory per test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.hypr_dir = self.root / "hypr"
        self.hypr_dir.mkdir(mode=0o755)
        self.state_dir = self.root / "state"
        self.state_file = self.state_dir / "hypr-state.json"
        self._p1 = mock.patch.object(hypr_core, "HYPR_DIR", self.hypr_dir)
        self._p2 = mock.patch.object(hypr_core, "STATE_FILE", self.state_file)
        self._p1.start()
        self._p2.start()

    def tearDown(self):
        self._p2.stop()
        self._p1.stop()
        self._tmp.cleanup()


class RenderLuaTest(unittest.TestCase):
    def test_escape_lua_string_strips_controls_and_escapes_quotes_backslashes(self):
        self.assertEqual(hypr_core.escape_lua_string('a"b\\c'), '"a\\"b\\\\c"')
        self.assertEqual(hypr_core.escape_lua_string("line1\r\nline2\x00\x1b\x7f"), '"line1line2"')

    def test_render_monitors_enabled_disabled_mirror_hdr_vrr(self):
        state = {
            "monitors": {
                "HDMI-A-1": {
                    "enabled": True,
                    "mode": "3840x2160@120.00Hz",
                    "position": "0x0",
                    "scale": 1.5,
                    "transform": 0,
                    "vrr": 2,
                    "hdr": True,
                },
                "DP-1": {
                    "enabled": False,
                    "mode": "1920x1080@60",
                },
                "eDP-1": {
                    "enabled": True,
                    "mode": "preferred",
                    "position": "auto-right",
                    "scale": "auto",
                    "vrr": -1,
                    "mirror": "HDMI-A-1",
                },
            },
            "input": {},
            "animations": {},
        }
        lua = hypr_core.render_lua(state)
        self.assertIn('output = "DP-1",\n    disabled = true,', lua)
        self.assertIn('output = "HDMI-A-1",', lua)
        self.assertIn('mode = "3840x2160@120.00",', lua)
        self.assertIn('position = "0x0",', lua)
        self.assertIn("scale = 1.5,", lua)
        self.assertIn("transform = 0,", lua)
        self.assertIn("vrr = 2,", lua)
        self.assertIn("bitdepth = 10,", lua)
        self.assertIn('cm = "hdr",', lua)
        self.assertIn('output = "eDP-1",', lua)
        self.assertIn('scale = "auto",', lua)
        self.assertIn('mirror = "HDMI-A-1",', lua)
        self.assertNotIn("vrr = -1", lua)

    def test_render_input_dual_layout_caps_compose_and_touchpad(self):
        state = {
            "monitors": {},
            "input": {
                "kb_layout": "us",
                "kb_layout2": "de",
                "caps_option": "caps:escape",
                "compose_option": "compose:ralt",
                "repeat_delay": 250,
                "repeat_rate": 40,
                "numlock_by_default": True,
                "left_handed": False,
                "sensitivity": -0.25,
                "accel_profile": "flat",
                "mouse_scroll_factor": 1.5,
                "mouse_natural_scroll": False,
                "tp_disable_while_typing": True,
                "tp_tap_to_click": True,
                "tp_tap_and_drag": True,
                "tp_drag_lock": True,
                "tp_clickfinger": False,
                "tp_scroll_factor": 0.4,
                "tp_natural_scroll": True,
            },
            "animations": {},
        }
        lua = hypr_core.render_lua(state)
        self.assertIn('kb_layout = "us,de",', lua)
        self.assertIn('kb_options = "grp:alt_shift_toggle,caps:escape,compose:ralt",', lua)
        self.assertIn("repeat_delay = 250,", lua)
        self.assertIn("repeat_rate = 40,", lua)
        self.assertIn("numlock_by_default = true,", lua)
        self.assertIn("left_handed = false,", lua)
        self.assertIn("sensitivity = -0.25,", lua)
        self.assertIn('accel_profile = "flat",', lua)
        self.assertIn("scroll_factor = 1.5,", lua)
        self.assertIn("natural_scroll = false,", lua)
        self.assertIn("touchpad = {", lua)
        self.assertIn("disable_while_typing = true,", lua)
        self.assertIn("tap_to_click = true,", lua)
        self.assertIn("tap_and_drag = true,", lua)
        self.assertIn("drag_lock = 1,", lua)
        self.assertIn("clickfinger_behavior = false,", lua)
        self.assertIn("scroll_factor = 0.4,", lua)
        self.assertIn("natural_scroll = true,", lua)

    def test_render_input_empty_accel_profile_omitted(self):
        state = {
            "monitors": {},
            "input": {
                "sensitivity": 0.0,
                "accel_profile": "",
            },
            "animations": {},
        }
        lua = hypr_core.render_lua(state)
        self.assertIn("sensitivity = 0,", lua)
        self.assertNotIn("accel_profile", lua)

    def test_render_input_single_layout_omits_grp_toggle(self):
        state = {
            "monitors": {},
            "input": {
                "kb_layout": "de",
                "kb_layout2": "",
                "caps_option": "caps:ctrl_modifier",
                "compose_option": "",
            },
            "animations": {},
        }
        lua = hypr_core.render_lua(state)
        self.assertIn('kb_layout = "de",', lua)
        self.assertIn('kb_options = "caps:ctrl_modifier",', lua)
        self.assertNotIn("grp:alt_shift_toggle", lua)

    def test_render_animations_popin_and_workspaces_and_layers(self):
        state = {
            "monitors": {},
            "input": {},
            "animations": {
                "enabled": True,
                "windows_enabled": True,
                "windows_style": "popin",
                "windows_popin": 85,
                "windows_speed": 4.5,
                "workspaces_enabled": True,
                "workspaces_style": "slidefadevert",
                "workspaces_speed": 6.0,
                "layers_enabled": False,
            },
        }
        lua = hypr_core.render_lua(state)
        self.assertIn("animations = {\n        enabled = true,\n    },", lua)
        self.assertIn('leaf = "windowsIn", enabled = true, speed = 4.5, bezier = "default", style = "popin 85%"', lua)
        self.assertIn('leaf = "windowsMove", enabled = true, speed = 4.5, bezier = "default" })', lua)
        self.assertIn('leaf = "workspaces", enabled = true, speed = 6, bezier = "default", style = "slidefadevert"', lua)
        self.assertIn('leaf = "layersIn", enabled = false, speed = 5, bezier = "default"', lua)
        self.assertIn('leaf = "fadeLayersOut", enabled = false, speed = 5, bezier = "default"', lua)

    def test_render_combined_multi_section_state(self):
        state = {
            "monitors": {"DP-2": {"enabled": True, "mode": "2560x1440@144.00", "position": "auto", "scale": 1.0}},
            "input": {"kb_layout": "us", "repeat_delay": 300},
            "animations": {"enabled": False, "layers_enabled": False},
        }
        lua = hypr_core.render_lua(state)
        self.assertIn('output = "DP-2",', lua)
        self.assertIn('kb_layout = "us",', lua)
        self.assertIn("animations = {\n        enabled = false,\n    },", lua)
        # Deterministic output across calls
        self.assertEqual(lua, hypr_core.render_lua(state))


class HookAndPersistenceTest(_HyprTempMixin, unittest.TestCase):
    def test_read_never_touches_hyprland_lua(self):
        hyprland = self.hypr_dir / "hyprland.lua"
        hyprland.write_text("-- original config\n")
        before = hyprland.read_text()

        def fake_run(argv, **_kw):
            if argv[:3] == ["hyprctl", "monitors", "all"]:
                return core.Result(0, "[]")
            if argv[:2] == ["hyprctl", "devices"]:
                return core.Result(0, '{"mice": [], "keyboards": []}')
            if argv[:2] == ["hyprctl", "getoption"]:
                return core.Result(1, "", "no hyprland")
            if argv[:2] == ["hyprctl", "animations"]:
                return core.Result(1, "", "no hyprland")
            return core.Result(1, "", "unexpected")

        with mock.patch.object(core, "run", side_effect=fake_run):
            hypr_core.read_managed_state()
            hypr_core.list_monitors()
            hypr_core.read_input()
            hypr_core.read_animations()

        self.assertEqual(hyprland.read_text(), before)
        self.assertFalse((self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).exists())

    def test_hook_idempotency_and_clean_removal_on_reset_all(self):
        hyprland = self.hypr_dir / "hyprland.lua"
        original = "-- user hyprland.lua\nrequire(\"hyprland.general\")\n"
        hyprland.write_text(original)

        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            ok1, _ = hypr_core.save_input({"kb_layout": "de"})
            ok2, _ = hypr_core.save_animations({"enabled": True, "windows_style": "slide"})
            ok3, _ = hypr_core.apply_monitor("HDMI-A-1", {"enabled": True, "mode": "3840x2160@60"})

        self.assertTrue(ok1 and ok2 and ok3)
        text = hyprland.read_text()
        self.assertEqual(text.count(hypr_core.HOOK_MARKER), 1)
        self.assertIn(hypr_core.HOOK_LINE, text)

        lua_file = self.hypr_dir / hypr_core.SETTINGS_LUA_NAME
        self.assertTrue(lua_file.exists())
        self.assertEqual(lua_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.state_file.stat().st_mode & 0o777, 0o600)

        # Full reset removes hook and settings-manager.lua cleanly
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            ok_reset, _ = hypr_core.reset_all()
        self.assertTrue(ok_reset)
        self.assertEqual(hyprland.read_text(), original)
        self.assertFalse(lua_file.exists())
        self.assertEqual(hypr_core.read_managed_state(), {"monitors": {}, "input": {}, "animations": {}})

    def test_write_without_hyprland_lua_does_not_create_bare_hyprland_lua(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            ok, _ = hypr_core.save_input({"kb_layout": "us"})
        self.assertTrue(ok)
        self.assertTrue((self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).exists())
        self.assertFalse((self.hypr_dir / "hyprland.lua").exists())

    def test_configerrors_reported_as_failure_and_rolled_back(self):
        hyprland = self.hypr_dir / "hyprland.lua"
        original = "-- user hyprland.lua\n"
        hyprland.write_text(original)
        lua_file = self.hypr_dir / hypr_core.SETTINGS_LUA_NAME
        calls = {"configerrors": 0}

        def fake_err(argv, **_kw):
            if argv[:2] == ["hyprctl", "reload"]:
                return core.Result(0, "ok\n")
            if argv[:2] == ["hyprctl", "configerrors"]:
                calls["configerrors"] += 1
                return core.Result(0, "\n" if calls["configerrors"] == 1 else "config error at line 3\n")
            return core.Result(1, "", "unexpected")

        with mock.patch.object(core, "run", side_effect=fake_err):
            ok, msg = hypr_core.save_input({"kb_layout": "us"})
        self.assertFalse(ok)
        self.assertIn("config error at line 3", msg)
        # Nothing of the failed save is left behind: no Lua file, no state, no hook.
        self.assertFalse(lua_file.exists())
        self.assertFalse(self.state_file.exists())
        self.assertEqual(hyprland.read_text(), original)

    def test_failed_save_restores_previous_files(self):
        hyprland = self.hypr_dir / "hyprland.lua"
        hyprland.write_text("-- user hyprland.lua\n")
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            self.assertTrue(hypr_core.save_input({"kb_layout": "de"})[0])
        lua_file = self.hypr_dir / hypr_core.SETTINGS_LUA_NAME
        lua_before = lua_file.read_text()
        state_before = self.state_file.read_text()
        hook_before = hyprland.read_text()

        def reload_fails(argv, **_kw):
            if argv[:2] == ["hyprctl", "reload"]:
                return core.Result(1, "", "reload broke")
            return _hyprctl_ok(argv)

        with mock.patch.object(core, "run", side_effect=reload_fails):
            ok, msg = hypr_core.save_input({"kb_layout": "fr"})
        self.assertFalse(ok)
        self.assertIn("reload broke", msg)
        self.assertEqual(lua_file.read_text(), lua_before)
        self.assertEqual(self.state_file.read_text(), state_before)
        self.assertEqual(hyprland.read_text(), hook_before)

    def test_pre_existing_config_error_does_not_fail_the_save(self):
        def same_error(argv, **_kw):
            if argv[:2] == ["hyprctl", "reload"]:
                return core.Result(0, "ok\n")
            if argv[:2] == ["hyprctl", "configerrors"]:
                return core.Result(0, "user error at line 9\n")
            return core.Result(1, "", "unexpected")

        with mock.patch.object(core, "run", side_effect=same_error):
            ok, _msg = hypr_core.save_input({"kb_layout": "us"})
        self.assertTrue(ok)
        self.assertTrue((self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).exists())

    def test_read_regular_text_closes_a_refused_fd_once(self):
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        real_close = os.close
        closed = []

        def counting_close(fd):
            closed.append(fd)
            real_close(fd)

        with mock.patch.object(hypr_core.os, "close", side_effect=counting_close):
            with self.assertRaises(OSError):
                hypr_core._read_regular_text(fifo)
        self.assertEqual(len(closed), 1)

    def test_sections_compose_without_losing_each_other(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            self.assertTrue(hypr_core.apply_monitor("DP-1", {"enabled": True, "scale": 1.25})[0])
            self.assertTrue(hypr_core.save_input({"kb_layout": "us", "kb_layout2": "de"})[0])
            self.assertTrue(hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"})[0])

        lua = (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text()
        self.assertIn('output = "DP-1",', lua)
        self.assertIn('kb_layout = "us,de",', lua)
        self.assertIn('style = "gnomed"', lua)

        # Resetting input keeps monitors and animations intact
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            self.assertTrue(hypr_core.reset_input()[0])
        lua_after = (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text()
        self.assertIn('output = "DP-1",', lua_after)
        self.assertIn('style = "gnomed"', lua_after)
        self.assertNotIn("kb_layout", lua_after)


class DisplaysRevertAndReadTest(_HyprTempMixin, unittest.TestCase):
    def test_detached_watchdog_restores_display_if_parent_exits_during_reload(self):
        # The only compositor executable on the private PATH is a harmless stand-in.
        tool = self.root / "hyprctl"
        tool.write_text("#!/bin/sh\necho \"$1\" >> \"$HOME/calls\"\n")
        tool.chmod(0o700)
        script = """
import os
import hypr_core as h
schedule = h.schedule_revert_watchdog
h.schedule_revert_watchdog = lambda revert, seconds: schedule(revert, 1)
def crash(*args):
    assert h.read_managed_state()["monitors"]["DP-1"]["scale"] == 2
    assert "DP-1" in h.settings_lua_path().read_text()
    os._exit(73)
h._reload_and_check = crash
h.guarded_monitor_change(h.apply_monitor_revertible, "DP-1", {"scale": 2})
"""
        result = subprocess.run([sys.executable, "-s", "-c", script], cwd=Path(hypr_core.__file__).parent,
                                env={"HOME": str(self.root), "PATH": str(self.root)}, timeout=10)
        self.assertEqual(result.returncode, 73)
        state = self.root / ".config/omarchy/settings-manager/hypr-state.json"
        lua = self.root / ".config/hypr/settings-manager.lua"
        calls = self.root / "calls"
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and calls.read_text().count("configerrors") < 3:
            time.sleep(0.05)
        self.assertIn("reload", calls.read_text())
        self.assertNotIn("DP-1", json.loads(state.read_text())["monitors"])
        self.assertNotIn("DP-1", lua.read_text())

    def test_watchdog_is_armed_before_display_state_changes(self):
        for apply, value in ((hypr_core.apply_monitor_revertible, {"scale": 1.5}),
                             (hypr_core.apply_monitor_position_revertible, "1x0")):
            with mock.patch.object(hypr_core, "schedule_revert_watchdog", return_value=None), \
                    mock.patch.object(hypr_core, "_write_managed_state_locked") as write:
                failed = hypr_core.guarded_monitor_change(apply, "DP-1", value)
                self.assertFalse(failed["ok"])
                write.assert_not_called()
            with mock.patch.object(hypr_core, "schedule_revert_watchdog") as arm, \
                    mock.patch.object(core, "run", side_effect=_hyprctl_ok):
                def write(state, **kwargs):
                    arm.assert_called_once()
                    self.assertEqual(arm.call_args.args[0]["applied"], state["monitors"]["DP-1"])
                    return True, ""

                with mock.patch.object(hypr_core, "_write_managed_state_locked", side_effect=write):
                    result = hypr_core.guarded_monitor_change(apply, "DP-1", value)
                self.assertIs(result["watchdog"], arm.return_value)
                self.assertEqual(result["revert"], arm.call_args.args[0])

    def test_apply_revert_flow_restores_only_that_output(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok) as run_mock:
            # Start with an initial saved monitor and an input setting
            self.assertTrue(hypr_core.save_input({"kb_layout": "de"})[0])
            self.assertTrue(
                hypr_core.apply_monitor(
                    "HDMI-A-1",
                    {"enabled": True, "mode": "3840x2160@60.00", "scale": 1.0, "position": "0x0"},
                )[0]
            )

            # Apply a risky change (e.g. new mode & scale)
            ok_apply, _, revert = hypr_core.apply_monitor_revertible(
                "HDMI-A-1",
                {"enabled": True, "mode": "3840x2160@120.00", "scale": 2.0, "transform": 1, "vrr": 1},
            )
            self.assertTrue(ok_apply)
            changed_lua = (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text()
            self.assertIn('mode = "3840x2160@120.00",', changed_lua)
            self.assertIn("scale = 2,", changed_lua)
            self.assertIn("transform = 1,", changed_lua)

            # Another page saves while the "Keep these display settings?" countdown runs
            self.assertTrue(hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"})[0])

            # 15-second timer expires or user clicks Revert
            ok_restore, _ = hypr_core.revert_monitor(revert)
            self.assertTrue(ok_restore)
            reverted_lua = (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text()
            self.assertIn('mode = "3840x2160@60.00",', reverted_lua)
            self.assertIn("scale = 1,", reverted_lua)
            self.assertNotIn("transform = 1,", reverted_lua)
            self.assertIn('kb_layout = "de",', reverted_lua)
            # The animation save made in between survives the revert
            self.assertIn('style = "gnomed"', reverted_lua)
            self.assertEqual(hypr_core.read_managed_state()["animations"]["windows_style"], "gnomed")

        # Verify hyprctl reload + configerrors ran on each write
        cmds = [c.args[0][:2] for c in run_mock.call_args_list]
        self.assertGreaterEqual(cmds.count(["hyprctl", "reload"]), 5)
        self.assertGreaterEqual(cmds.count(["hyprctl", "configerrors"]), 5)

    def test_revert_of_a_new_output_removes_only_it_and_skips_a_later_change(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            ok, _, revert = hypr_core.apply_monitor_revertible("DP-2", {"enabled": True, "scale": 1.5})
            self.assertTrue(ok)
            self.assertIsNone(revert["before"])
            self.assertTrue(hypr_core.revert_monitor(revert)[0])
            self.assertNotIn("DP-2", hypr_core.read_managed_state()["monitors"])

            # A later save of the same display is kept: the stale revert changes nothing
            ok, _, revert = hypr_core.apply_monitor_revertible("DP-2", {"enabled": True, "scale": 1.5})
            self.assertTrue(ok)
            self.assertTrue(hypr_core.apply_monitor("DP-2", {"enabled": True, "scale": 2.0})[0])
            ok, msg = hypr_core.revert_monitor(revert)
            self.assertFalse(ok)
            self.assertIn("changed again", msg)
            self.assertEqual(hypr_core.read_managed_state()["monitors"]["DP-2"]["scale"], 2.0)
            self.assertFalse(hypr_core.revert_monitor({"output": "bad name;", "before": None})[0])

    def test_list_monitors_parses_dedupes_sorts_and_merges_saved(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            hypr_core.apply_monitor("HDMI-A-1", {"enabled": True, "vrr": 2, "hdr": True, "position": "auto-right"})

        sample = [
            {
                "name": "HDMI-A-1",
                "description": "LG TV\x1b[31m\nTest",
                "width": 3840,
                "height": 2160,
                "refreshRate": 120.0,
                "availableModes": [
                    "1920x1080@60.00Hz",
                    "3840x2160@60.00Hz",
                    "3840x2160@120.00Hz",
                    "3840x2160@60.00Hz",  # duplicate
                    "bad;mode",
                ],
                "x": 0,
                "y": 0,
                "scale": 1.5,
                "transform": 0,
                "vrr": False,
                "disabled": False,
                "mirrorOf": "none",
            }
        ]
        with mock.patch.object(core, "run", return_value=core.Result(0, json.dumps(sample))):
            res = hypr_core.list_monitors()

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["monitors"]), 1)
        mon = res["monitors"][0]
        self.assertEqual(mon["name"], "HDMI-A-1")
        self.assertNotIn("\n", mon["description"])
        self.assertNotIn("\x1b", mon["description"])
        self.assertEqual(mon["available_modes"], ["3840x2160@120.00", "3840x2160@60.00", "1920x1080@60.00"])
        self.assertEqual(mon["vrr"], 2)
        self.assertTrue(mon["hdr"])
        self.assertEqual(mon["position"], "auto-right")
        self.assertEqual(mon["mirror"], "")


class InputAndAnimationsReadTest(_HyprTempMixin, unittest.TestCase):
    def test_read_input_detects_touchpad_and_reads_live_options(self):
        devices = {
            "mice": [
                {"name": "logitech-usb-receiver-mouse"},
                {"name": "elan0676:00-04f3:3195-touchpad"},
            ],
            "keyboards": [
                {"name": "at-translated-set-2-keyboard", "layout": "de,us", "options": "grp:alt_shift_toggle,caps:escape", "main": True},
            ],
        }
        options = {
            "input:kb_layout": {"str": "de,us"},
            "input:kb_options": {"str": "grp:alt_shift_toggle,caps:escape,compose:ralt"},
            "input:repeat_delay": {"int": 300},
            "input:repeat_rate": {"int": 50},
            "input:numlock_by_default": {"bool": True},
            "input:left_handed": {"bool": False},
            "input:sensitivity": {"float": 0.2},
            "input:accel_profile": {"str": "flat"},
            "input:scroll_factor": {"float": 1.25},
            "input:natural_scroll": {"bool": False},
            "input:touchpad:disable_while_typing": {"bool": True},
            "input:touchpad:tap_to_click": {"bool": True},
            "input:touchpad:tap_and_drag": {"bool": False},
            "input:touchpad:drag_lock": {"int": 1},
            "input:touchpad:clickfinger_behavior": {"bool": True},
            "input:touchpad:scroll_factor": {"float": 0.5},
            "input:touchpad:natural_scroll": {"bool": True},
        }

        def fake_run(argv, **_kw):
            if argv[:2] == ["hyprctl", "devices"]:
                return core.Result(0, json.dumps(devices))
            if argv[:2] == ["hyprctl", "getoption"]:
                opt = argv[2]
                return core.Result(0, json.dumps(options[opt])) if opt in options else core.Result(1, "")
            return core.Result(1, "")

        with mock.patch.object(core, "run", side_effect=fake_run):
            data = hypr_core.read_input()

        self.assertTrue(data["has_touchpad"])
        self.assertEqual(data["kb_layout"], "de")
        self.assertEqual(data["kb_layout2"], "us")
        self.assertEqual(data["caps_option"], "caps:escape")
        self.assertEqual(data["compose_option"], "compose:ralt")
        self.assertEqual(data["repeat_delay"], 300)
        self.assertEqual(data["repeat_rate"], 50)
        self.assertTrue(data["numlock_by_default"])
        self.assertEqual(data["sensitivity"], 0.2)
        self.assertEqual(data["accel_profile"], "flat")
        self.assertTrue(data["tp_drag_lock"])
        self.assertTrue(data["tp_clickfinger"])
        self.assertEqual(data["tp_scroll_factor"], 0.5)

    def test_read_animations_live_and_saved_customized_flag(self):
        live_anim = [[
            {"name": "windowsIn", "overridden": True, "enabled": True, "speed": 4.0, "style": "popin 75%"},
            {"name": "workspaces", "overridden": True, "enabled": True, "speed": 6.0, "style": "fade"},
            {"name": "layersIn", "overridden": True, "enabled": False, "speed": 5.0, "style": "slide"},
        ]]

        def fake_run(argv, **_kw):
            if argv[:3] == ["hyprctl", "getoption", "animations:enabled"]:
                return core.Result(0, json.dumps({"option": "animations:enabled", "bool": True}))
            if argv[:2] == ["hyprctl", "animations"]:
                return core.Result(0, json.dumps(live_anim))
            return _hyprctl_ok(argv)

        with mock.patch.object(core, "run", side_effect=fake_run):
            before = hypr_core.read_animations()
            self.assertFalse(before["customized"])
            self.assertEqual(before["windows_style"], "popin")
            self.assertEqual(before["windows_popin"], 75)
            self.assertEqual(before["windows_speed"], 4.0)
            self.assertEqual(before["workspaces_style"], "fade")
            self.assertFalse(before["layers_enabled"])

            ok, _ = hypr_core.save_animations({**before, "windows_style": "gnomed"})
            self.assertTrue(ok)
            after = hypr_core.read_animations()
            self.assertTrue(after["customized"])
            self.assertEqual(after["windows_style"], "gnomed")

            ok_r, _ = hypr_core.reset_animations()
            self.assertTrue(ok_r)
            reset = hypr_core.read_animations()
            self.assertFalse(reset["customized"])


class HostileInputTest(_HyprTempMixin, unittest.TestCase):
    def test_hostile_monitor_outputs_rejected_without_running_commands(self):
        bad_outputs = [
            "",
            "HDMI-A-1\n",
            "HDMI-A-1\r",
            'HDMI-1"\nos.execute("id")',
            "HDMI-1\r\nfoo",
            "$(id)",
            "DP-1;rm -rf /",
            "DP 1",
            "a\\b",
            "../etc/passwd",
            "X" * 65,
        ]
        with mock.patch.object(core, "run") as run_mock:
            for bad in bad_outputs:
                ok, msg = hypr_core.apply_monitor(bad, {"enabled": True})
                self.assertFalse(ok, f"should reject output: {bad!r}")
                self.assertTrue(msg)
            run_mock.assert_not_called()

    def test_hostile_monitor_fields_rejected(self):
        bad_cfgs = [
            {"enabled": "yes"},
            {"mode": "1920x1080@60\n"},
            {"mode": '1920x1080@60"\nos.execute("id")'},
            {"position": "0x0\n"},
            {"position": "0x0; os.execute('id')"},
            {"scale": float("nan")},
            {"scale": float("inf")},
            {"scale": True},
            {"scale": 0.01},
            {"transform": 9},
            {"transform": True},
            {"vrr": 99},
            {"vrr": False},
            {"mirror": "HDMI-A-1"},  # self-mirror
            {"mirror": "$(whoami)"},
            {"hdr": "true"},
            {"extra_injected": 1},
        ]
        with mock.patch.object(core, "run") as run_mock:
            for cfg in bad_cfgs:
                ok, _ = hypr_core.apply_monitor("HDMI-A-1", cfg)
                self.assertFalse(ok, f"should reject cfg: {cfg!r}")
            run_mock.assert_not_called()

    def test_hostile_keyboard_layouts_and_options_rejected(self):
        bad_layouts = [
            "us\n",
            "us\r",
            'us"\nos.execute("id")',
            "us\r\nde",
            "$(id)",
            "us;de",
            "us de",
            "us\\de",
            "a" * 129,
        ]
        with mock.patch.object(core, "run") as run_mock:
            for bad in bad_layouts:
                self.assertFalse(hypr_core.save_input({"kb_layout": bad})[0], repr(bad))
                self.assertFalse(hypr_core.save_input({"kb_layout": "us", "kb_layout2": bad})[0], repr(bad))
            self.assertFalse(hypr_core.save_input({"caps_option": "caps:escape\n--"})[0])
            self.assertFalse(hypr_core.save_input({"compose_option": "$(id)"})[0])
            self.assertFalse(hypr_core.save_input({"accel_profile": "fast"})[0])
            self.assertFalse(hypr_core.save_input({"repeat_delay": True})[0])
            self.assertFalse(hypr_core.save_input({"sensitivity": float("nan")})[0])
            run_mock.assert_not_called()

    def test_hostile_animation_styles_rejected(self):
        bad_styles = [
            "",
            'slide"\nos.execute("id")',
            "popin 50%\r\nfoo",
            "$(whoami)",
            "bounce",
            "slide;fade",
        ]
        with mock.patch.object(core, "run") as run_mock:
            for bad in bad_styles:
                self.assertFalse(hypr_core.save_animations({"windows_style": bad})[0], repr(bad))
                self.assertFalse(hypr_core.save_animations({"workspaces_style": bad})[0], repr(bad))
            self.assertFalse(hypr_core.save_animations({"windows_popin": 0})[0])
            self.assertFalse(hypr_core.save_animations({"windows_popin": 101})[0])
            self.assertFalse(hypr_core.save_animations({"windows_speed": float("inf")})[0])
            run_mock.assert_not_called()

    def test_render_lua_ignores_injected_raw_state(self):
        poisoned = {
            "monitors": {
                'DP-1"\nos.execute("id")': {"enabled": True},
                "DP-2": {"enabled": True, "mode": 'bad"\nfoo', "position": "$(id)", "mirror": 'x"\n'},
            },
            "input": {
                "kb_layout": 'us"\nos.execute("id")',
                "caps_option": 'caps:escape"\n',
                "accel_profile": 'flat"\n',
            },
            "animations": {
                "enabled": True,
                "windows_style": 'popin"\nos.execute("id")',
                "workspaces_style": "$(id)",
            },
        }
        lua = hypr_core.render_lua(poisoned)
        self.assertNotIn("os.execute", lua)
        self.assertNotIn("$(id)", lua)
        self.assertNotIn("DP-1", lua)

    def test_refuses_symlinked_settings_manager_lua(self):
        victim = self.root / "victim.txt"
        victim.write_text("do-not-touch")
        (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).symlink_to(victim)

        with mock.patch.object(core, "run") as run_mock:
            ok, msg = hypr_core.save_input({"kb_layout": "us"})
            self.assertFalse(ok)
            self.assertIn("symlink", msg.lower())
            run_mock.assert_not_called()
        self.assertEqual(victim.read_text(), "do-not-touch")

    def test_refuses_symlinked_hyprland_lua(self):
        victim = self.root / "victim_hyprland.lua"
        victim.write_text("original-victim\n")
        (self.hypr_dir / "hyprland.lua").symlink_to(victim)

        with mock.patch.object(core, "run") as run_mock:
            ok, msg = hypr_core.save_input({"kb_layout": "us"})
            self.assertFalse(ok)
            self.assertIn("symlink", msg.lower())
            ok_rm, msg_rm = hypr_core.remove_hook()
            self.assertFalse(ok_rm)
            self.assertIn("symlink", msg_rm.lower())
            run_mock.assert_not_called()
        self.assertEqual(victim.read_text(), "original-victim\n")
        self.assertFalse((self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).exists())

    def test_refuses_symlinked_hypr_dir_and_world_writable_dir(self):
        real_dir = self.root / "real_hypr"
        real_dir.mkdir(mode=0o755)
        link_dir = self.root / "link_hypr"
        link_dir.symlink_to(real_dir)

        with mock.patch.object(hypr_core, "HYPR_DIR", link_dir), mock.patch.object(core, "run") as run_mock:
            ok, msg = hypr_core.save_input({"kb_layout": "us"})
            self.assertFalse(ok)
            self.assertIn("symlink", msg.lower())
            run_mock.assert_not_called()
        self.assertEqual(list(real_dir.iterdir()), [])

        unsafe_dir = self.root / "unsafe_hypr"
        unsafe_dir.mkdir()
        os.chmod(unsafe_dir, 0o777)
        with mock.patch.object(hypr_core, "HYPR_DIR", unsafe_dir), mock.patch.object(core, "run") as run_mock:
            ok, _ = hypr_core.save_input({"kb_layout": "us"})
            self.assertFalse(ok)
            run_mock.assert_not_called()

    def test_fifo_hyprland_lua_is_refused_without_blocking(self):
        fifo = self.hypr_dir / "hyprland.lua"
        os.mkfifo(fifo)
        with mock.patch.object(core, "run") as run_mock:
            ok, _ = hypr_core.save_input({"kb_layout": "us"})
            self.assertFalse(ok)
            run_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class OverlappingSavesTest(_HyprTempMixin, unittest.TestCase):
    """Two saves at once: the second waits for the first (one lock), re-reads the state under it,
    and a rollback only puts back what its own save changed."""

    def _start(self, name, target):
        result = {}

        def run():
            result["res"] = target()

        thread = threading.Thread(target=run, name=name, daemon=True)
        thread.start()
        return thread, result

    def _gated_run(self, entered, release, first_reload_fails=False):
        """hyprctl mock: thread "A" stops in its reload until ``release``; its reload may fail."""
        def run(argv, **_kwargs):
            if argv[:2] == ["hyprctl", "reload"] and threading.current_thread().name == "A":
                if not entered.is_set():
                    entered.set()
                    release.wait(10)
                    if first_reload_fails:
                        return core.Result(1, "", "reload failed")
            return _hyprctl_ok(argv)
        return run

    def _overlap(self, first, second, first_reload_fails=False):
        entered, release = threading.Event(), threading.Event()
        with mock.patch.object(core, "run", side_effect=self._gated_run(entered, release, first_reload_fails)):
            a, res_a = self._start("A", first)
            self.assertTrue(entered.wait(5))
            # A has written its files and is reloading Hyprland; B starts now and must wait
            b, res_b = self._start("B", second)
            b.join(0.3)
            self.assertTrue(b.is_alive(), "second save did not wait for the first")
            release.set()
            a.join(10)
            b.join(10)
        self.assertFalse(a.is_alive() or b.is_alive())
        return res_a["res"], res_b["res"]

    def test_two_overlapping_saves_both_survive(self):
        ok_a, ok_b = self._overlap(
            lambda: hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"}),
            lambda: hypr_core.save_input({"kb_layout": "de"}),
        )
        self.assertTrue(ok_a[0], ok_a)
        self.assertTrue(ok_b[0], ok_b)
        state = hypr_core.read_managed_state()
        self.assertEqual(state["animations"]["windows_style"], "gnomed")
        self.assertEqual(state["input"]["kb_layout"], "de")
        lua = (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text()
        self.assertIn('style = "gnomed"', lua)
        self.assertIn('kb_layout = "de",', lua)

    def test_failed_first_save_rolls_back_only_itself(self):
        ok_a, ok_b = self._overlap(
            lambda: hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"}),
            lambda: hypr_core.save_input({"kb_layout": "de"}),
            first_reload_fails=True,
        )
        self.assertFalse(ok_a[0])
        self.assertTrue(ok_b[0], ok_b)
        state = hypr_core.read_managed_state()
        self.assertEqual(state["animations"], {})
        self.assertEqual(state["input"]["kb_layout"], "de")
        lua = (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text()
        self.assertNotIn("gnomed", lua)
        self.assertIn('kb_layout = "de",', lua)

    def test_failed_later_save_keeps_the_earlier_success(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            self.assertTrue(hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"})[0])

        def config_error(argv, **_kwargs):
            if argv[:2] == ["hyprctl", "configerrors"] and config_error.reloaded:
                return core.Result(0, "line 3: bad input\n")
            if argv[:2] == ["hyprctl", "reload"]:
                config_error.reloaded = True
            return _hyprctl_ok(argv)
        config_error.reloaded = False

        with mock.patch.object(core, "run", side_effect=config_error):
            ok, msg = hypr_core.save_input({"kb_layout": "de"})
        self.assertFalse(ok)
        self.assertIn("config errors", msg)
        state = hypr_core.read_managed_state()
        self.assertEqual(state["animations"]["windows_style"], "gnomed")
        self.assertEqual(state["input"], {})
        self.assertIn('style = "gnomed"', (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text())

    def test_lock_held_by_another_process_makes_the_save_wait_then_give_up(self):
        lock_path = hypr_core._lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+") as other:                 # another Settings Manager process
            fcntl.flock(other.fileno(), fcntl.LOCK_EX)
            with mock.patch.object(hypr_core, "LOCK_WAIT_SECONDS", 0.2), \
                    mock.patch.object(core, "run", side_effect=_hyprctl_ok) as run_mock:
                ok, msg = hypr_core.save_animations({"enabled": False})
            self.assertFalse(ok)
            self.assertEqual(msg, hypr_core.LOCK_BUSY_MESSAGE)
            run_mock.assert_not_called()
            self.assertFalse(self.state_file.exists())
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            self.assertTrue(hypr_core.save_animations({"enabled": False})[0])

    def test_lock_is_reentrant_and_refuses_a_symlinked_lock_file(self):
        with mock.patch.object(core, "run", side_effect=_hyprctl_ok):
            with hypr_core.managed_state_lock():
                self.assertTrue(hypr_core.save_input({"kb_layout": "de"})[0])
        self.assertEqual(os.stat(hypr_core._lock_path()).st_mode & 0o777, 0o600)
        hypr_core._lock_path().unlink()
        target = self.root / "elsewhere"
        target.write_text("")
        hypr_core._lock_path().symlink_to(target)
        ok, _msg = hypr_core.save_input({"kb_layout": "us"})
        self.assertFalse(ok)


class ShortcutsShareTheLockTest(_HyprTempMixin, unittest.TestCase):
    """Keyboard Shortcuts writes the same hyprland.lua (its hook) and reloads the same Hyprland:
    its save waits for a running Displays/Input/Animations/Cursor save."""

    def test_shortcuts_save_waits_for_a_running_hypr_save(self):
        import shortcuts_core as sc

        (self.hypr_dir / "hyprland.lua").write_text("-- user config\n")
        entered, release = threading.Event(), threading.Event()

        def run(argv, **_kwargs):
            if argv[:2] == ["hyprctl", "reload"] and threading.current_thread().name == "A" \
                    and not entered.is_set():
                entered.set()
                release.wait(10)
            return _hyprctl_ok(argv)

        results = {}
        state, _ = sc.add_custom(sc._empty_state(), sc.make_combo(["SUPER", "ALT"], "T"), "Test", "command", "true")
        with mock.patch.object(sc, "HYPR_DIR", self.hypr_dir), \
                mock.patch.object(sc, "STATE_FILE", self.state_dir / "shortcuts.json"), \
                mock.patch.object(core, "run", side_effect=run):
            a = threading.Thread(name="A", daemon=True, target=lambda: results.__setitem__(
                "A", hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"})))
            a.start()
            self.assertTrue(entered.wait(5))
            b = threading.Thread(name="B", daemon=True, target=lambda: results.__setitem__(
                "B", sc.save_and_apply(state)))
            b.start()
            b.join(0.3)
            self.assertTrue(b.is_alive(), "shortcuts save did not wait")
            self.assertFalse((self.hypr_dir / sc.SHORTCUTS_LUA_NAME).exists())
            release.set()
            a.join(10)
            b.join(10)
        self.assertTrue(results["A"][0], results["A"])
        self.assertTrue(results["B"][0], results["B"])
        main = (self.hypr_dir / "hyprland.lua").read_text()
        self.assertIn(hypr_core.HOOK_MARKER, main)
        self.assertIn(sc.HOOK_MARKER, main)
        self.assertIn('style = "gnomed"', (self.hypr_dir / hypr_core.SETTINGS_LUA_NAME).read_text())

    def test_revert_watchdog_schedule_cancel_and_cli(self):
        import io
        # Invalid revert dict returns None without spawning
        self.assertIsNone(hypr_core.schedule_revert_watchdog({"output": "bad name!"}, 5))

        revert = {"output": "DP-1", "before": None, "applied": {"enabled": True, "position": "auto-right"}}
        proc = hypr_core.schedule_revert_watchdog(revert, 60)
        self.assertIsNotNone(proc)
        self.assertIsNone(proc.poll())
        hypr_core.cancel_revert_watchdog(proc)
        self.assertIsNotNone(proc.poll())

        # CLI path executes revert_monitor when delay=0
        payload = io.BytesIO(json.dumps(revert).encode("utf-8"))
        fake_stdin = mock.Mock(buffer=payload)
        with mock.patch.object(hypr_core.sys, "stdin", fake_stdin), \
                mock.patch.object(hypr_core, "revert_monitor", return_value=(True, "")) as rev:
            rc = hypr_core._run_revert_watchdog_cli(["--revert-after", "0"])
        self.assertEqual(rc, 0)
        rev.assert_called_once_with(revert)
