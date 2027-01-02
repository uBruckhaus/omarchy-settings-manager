"""Unit tests for shortcuts_core (stdlib-only, no display or live Hyprland required)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import plugins_core as core  # noqa: E402
import settings_manager as sm  # noqa: E402
import shortcuts_core as sc  # noqa: E402
import hypr_core  # noqa: E402

_LOCK_TMP = tempfile.TemporaryDirectory()
_LOCK_PATCH = mock.patch.object(hypr_core, "STATE_FILE", Path(_LOCK_TMP.name) / "sm" / "hypr-state.json")


def setUpModule():
    # save_and_apply holds hypr_core's lock (hypr-state.lock beside its STATE_FILE): keep it in a temp folder
    _LOCK_PATCH.start()


def tearDownModule():
    _LOCK_PATCH.stop()
    _LOCK_TMP.cleanup()


class ComboTests(unittest.TestCase):
    def test_parse_and_format_single_and_two_step(self):
        c1 = sc.parse_combo("super + shift + b")
        self.assertEqual(c1, {"mods": ["SUPER", "SHIFT"], "key": "B"})
        self.assertEqual(sc.combo_string(c1), "SUPER + SHIFT + B")
        self.assertEqual(sc.combo_label(c1), "Super + Shift + B")
        self.assertEqual(sc.modmask(c1), 65)

        c2 = sc.parse_combo("SUPER + ALT + space, n")
        self.assertEqual(c2, {"mods": ["SUPER", "ALT"], "key": "space", "then": "N"})
        self.assertEqual(sc.combo_label(c2), "Super + Alt + Space, N")
        self.assertEqual(sc.combo_parts(c2), ["Super", "Alt", "Space", None, "N"])

    def test_keycode_and_mouse_labels(self):
        c_code = sc.parse_combo("SUPER + code:10")
        self.assertEqual(c_code, {"mods": ["SUPER"], "key": "code:10"})
        self.assertEqual(sc.combo_label(c_code), "Super + 1")
        self.assertEqual(sc.combo_label(sc.parse_combo("SUPER + code:20"), {"20": "ß"}), "Super + ß")

        c_mouse = sc.parse_combo("SUPER + mouse:272", allow_mouse=True)
        self.assertTrue(sc.is_mouse_combo(c_mouse))
        self.assertEqual(sc.combo_label(c_mouse), "Super + Left Mouse")
        self.assertIsNone(sc.parse_combo("SUPER + mouse:272", allow_mouse=False))

    def test_collisions_between_single_and_two_step(self):
        single = sc.make_combo(["SUPER", "ALT"], "space")
        seq_a = sc.make_combo(["SUPER", "ALT"], "space", "N")
        seq_b = sc.make_combo(["SUPER", "ALT"], "space", "M")
        self.assertTrue(sc.collides(single, seq_a))
        self.assertTrue(sc.collides(seq_a, single))
        self.assertFalse(sc.collides(seq_a, seq_b))
        self.assertTrue(sc.collides(seq_a, seq_a))

    def test_rejects_bad_keys(self):
        self.assertIsNone(sc.make_combo(["SUPER"], "bad key"))
        self.assertIsNone(sc.make_combo(["SUPER"], "A\nB"))
        self.assertIsNone(sc.parse_combo(""))


class SafeExprTests(unittest.TestCase):
    def test_allows_known_omarchy_and_hyprland_expressions(self):
        good = [
            "hl.dsp.window.close()",
            'hl.dsp.window.fullscreen({ mode = "fullscreen" })',
            'hl.dsp.window.move({ into_group = "l" })',
            'hl.dsp.window.move({ out_of_group = true })',
            'hl.dsp.window.resize({ x = -40, y = 0 })',
            'hl.dsp.layout("togglesplit")',
            "o.workspaces.focus(3)",
            "o.workspaces.move_window(5, false)",
            "o.launch_terminal()",
            "o.universal_paste",
            '{ omarchy = "browser" }',
            '{ omarchy = "browser --private" }',
            '{ menu = "root" }',
            '{ panel = "omarchy.clipboard" }',
            '{ launch = "obsidian", focus = "^obsidian$" }',
            '{ panel_at = "right:1" }',
        ]
        for expr in good:
            self.assertTrue(sc.is_safe_omarchy_expr(expr), f"Expected safe: {expr}")

    def test_rejects_unsafe_lua_expressions(self):
        bad = [
            'os.execute("rm -rf /")',
            'io.popen("id")',
            'hl.dsp.window.close(); os.execute("id")',
            'hl.dsp.window.close() -- comment',
            'hl.dsp.window.close()\nos.execute("id")',
            'hl.dsp.window.close() or _G["o".."s"].execute("id")',
            'hl.dsp.window.close(os.execute("id"))',
            'hl.dsp.window.close(debug.getinfo(1))',
            'hl.dsp.window.close(loadstring("return 1")())',
            'hl.dsp.window.close(pcall(print))',
            'hl.dsp.window.close(xpcall(print, print))',
            'hl.dsp.window.close(rawget(_G, "os"))',
            'hl.dsp.window.close(rawset(_G, "x", 1))',
            'hl.dsp.window.close(getfenv(0))',
            'hl.dsp.window.close(setfenv(1, {}))',
            'hl.dsp.window.close("a" .. "b")',
            'hl.dsp.window.close({ a = { nested = 1 } })',
            'hl.dsp.window.close((1))',
            'hl.dsp.window.close({ a = foo() })',
            'hl.dsp.window.close({ [1] = "x" })',
            'o.workspaces.focus(1) or _G.os.execute("id")',
            'hl.dsp.window.close("bad\x07ctrl")',
            'function() return 1 end',
            'dofile("/tmp/x.lua")',
            'require("evil")',
        ]
        for expr in bad:
            self.assertFalse(sc.is_safe_omarchy_expr(expr), f"Expected unsafe: {expr}")


class ParsingAndCategorizationTests(unittest.TestCase):
    def test_parse_live_binds(self):
        sample = """
bind
\tflags: locked
\tmodmask: 64
\tsubmap: 
\tkey: SUPER + RETURN
\tkeycode: 0
\tcatchall: false
\tdescription: Terminal
\tdispatcher: HL.Dispatcher(exec_cmd)
\targ: 12

bind
\tflags: 
\tmodmask: 64
\tsubmap: resize
\tkey: left
\tkeycode: 0
\tcatchall: false
\tdescription: Resize left
\tdispatcher: HL.Dispatcher(window.resize)
\targ: 1

bind
\tflags: 
\tmodmask: 64
\tsubmap: 
\tkey: 
\tkeycode: 10
\tcatchall: false
\tdescription: Switch to workspace 1
\tdispatcher: __lua
\targ: 3

bind
\tflags: 
\tmodmask: 64
\tsubmap: 
\tkey: Q
\tkeycode: 0
\tcatchall: false
\tdescription: 
\tdispatcher: __lua
\targ: 99
"""
        parsed = sc.parse_live_binds(sample)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["combo"], {"mods": ["SUPER"], "key": "RETURN"})
        self.assertEqual(parsed[0]["description"], "Terminal")
        self.assertEqual(parsed[1]["combo"], {"mods": ["SUPER"], "key": "code:10"})
        self.assertEqual(parsed[1]["description"], "Switch to workspace 1")

    def test_parse_lua_and_categorize(self):
        lua_src = """
o.bind("SUPER + RETURN", "Terminal", o.launch_terminal())
o.bind("SUPER + SHIFT + ALT + B", "Browser (private)", { omarchy = "browser --private" })
o.bind("SUPER + F", "Full screen", hl.dsp.window.fullscreen({ mode = "fullscreen" }))
o.bind_toggle("SUPER + SHIFT + SPACE", "Toggle top bar", "bar")
o.bind("PRINT", "Screenshot", "omarchy-capture-screenshot")
hl.unbind("SUPER + F")
"""
        binds, unbinds = sc._parse_lua_text(lua_src, "utilities.lua")
        self.assertIn((64, "f", ""), unbinds)
        descs = {b["description"]: b for b in binds}
        self.assertNotIn("Full screen", descs)
        self.assertEqual(descs["Toggle top bar"]["action_kind"], "command")
        self.assertEqual(descs["Toggle top bar"]["action_value"], "omarchy-toggle-bar")
        self.assertEqual(descs["Browser (private)"]["action_kind"], "omarchy_expr")

        self.assertEqual(sc.categorize_binding({"origin": "omarchy", "file": "applications.lua", "description": "Terminal"}), "apps")
        self.assertEqual(sc.categorize_binding({"origin": "omarchy", "file": "tiling.lua", "description": "Switch to workspace 2"}), "navigation")
        self.assertEqual(sc.categorize_binding({"origin": "omarchy", "file": "tiling.lua", "description": "Full screen"}), "windows")
        self.assertEqual(sc.categorize_binding({"origin": "omarchy", "file": "utilities.lua", "description": "Omarchy menu"}), "system")
        self.assertEqual(sc.categorize_binding({"origin": "omarchy", "file": "media.lua", "description": "Volume up"}), "media")
        self.assertEqual(sc.categorize_binding({"origin": "omarchy", "file": "clipboard.lua", "description": "Universal copy"}), "clipboard")
        self.assertEqual(sc.categorize_binding({"origin": "app_manager", "file": "simple-launcher-shortcuts.lua", "description": "Antigravity"}), "apps")
        self.assertEqual(sc.categorize_binding({"origin": "user", "file": "bindings.lua", "description": "Toggle HDR", "action_value": "omarchy-toggle-hdr"}), "custom")

    def test_plain_hl_bind_release_dedupe_and_fallback_labels(self):
        lua_src = """
hl.bind("SUPER + W", hl.dsp.window.close(), { description = "Close active window" })
hl.bind("SUPER + J", hl.dsp.window.float({ action = "toggle" }))
hl.bind("XF86AudioRaiseVolume", hl.dsp.exec_cmd("wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%+"))
o.bind("SUPER + ALT + D", "Dictation", "omarchy-dictation")
hl.bind("SUPER + ALT + D", hl.dsp.exec_cmd("omarchy-dictation --release"), { release = true })
"""
        binds, _unbinds = sc._parse_lua_text(lua_src, "bindings.lua")
        by_key = {(b["combo"]["key"], tuple(b["combo"]["mods"])): b for b in binds}
        self.assertEqual(by_key[("W", ("SUPER",))]["description"], "Close active window")
        self.assertEqual(by_key[("W", ("SUPER",))]["action_kind"], "omarchy_expr")
        self.assertEqual(by_key[("J", ("SUPER",))]["description"], "Toggle window floating/tiling")
        self.assertEqual(by_key[("XF86AudioRaiseVolume", ())]["description"], "Volume up")
        self.assertEqual(by_key[("XF86AudioRaiseVolume", ())]["action_kind"], "command")
        # Hold bind release half deduplicated (only 1 bind for SUPER + ALT + D, without --release)
        d_binds = [b for b in binds if b["combo"]["key"] == "D"]
        self.assertEqual(len(d_binds), 1)
        self.assertEqual(d_binds[0]["description"], "Dictation")
        self.assertEqual(d_binds[0]["action_value"], "omarchy-dictation")

        # Live binds: release half deduplicated, unnamed HL.Dispatcher & XF86 get clean labels
        live_sample = """
bind
\tflags: 
\tmodmask: 72
\tsubmap: 
\tkey: D
\tkeycode: 0
\tdescription: Dictation
\tdispatcher: exec
\targ: omarchy-dictation

bind
\tflags: release
\tmodmask: 72
\tsubmap: 
\tkey: D
\tkeycode: 0
\tdescription: Dictation --release
\tdispatcher: exec
\targ: omarchy-dictation --release

bind
\tflags: 
\tmodmask: 64
\tsubmap: 
\tkey: W
\tkeycode: 0
\tdescription: 
\tdispatcher: HL.Dispatcher(window.close)
\targ: 0

bind
\tflags: 
\tmodmask: 0
\tsubmap: 
\tkey: XF86AudioMute
\tkeycode: 0
\tdescription: 
\tdispatcher: exec
\targ: wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle
"""
        live = sc.parse_live_binds(live_sample)
        snap = sc.ShortcutSnapshot(sc._empty_state(), live_ok=True, live_binds=live)
        by_desc = {it["description"]: it for it in snap.items}
        self.assertIn("Dictation", by_desc)
        self.assertNotIn("Dictation --release", by_desc)
        self.assertIn("Close window", by_desc)
        self.assertIn("Mute audio", by_desc)

    def test_conflicts_detection_and_markdown_cheatsheet(self):
        live = [
            {"combo": sc.make_combo(["SUPER"], "F"), "mask": 64, "key": "f", "keycode": 0,
             "description": "Full screen A", "dispatcher": "exec", "arg": "cmd-a", "flags": ""},
            {"combo": sc.make_combo(["SUPER"], "F"), "mask": 64, "key": "f", "keycode": 0,
             "description": "Full screen B", "dispatcher": "exec", "arg": "cmd-b", "flags": ""},
            {"combo": sc.make_combo(["SUPER"], "RETURN"), "mask": 64, "key": "return", "keycode": 0,
             "description": "Terminal | Shell", "dispatcher": "exec", "arg": "foot", "flags": ""},
        ]
        snap = sc.ShortcutSnapshot(sc._empty_state(), live_ok=True, live_binds=live)
        cids = snap.conflict_ids()
        self.assertEqual(len(cids), 2)
        conflict_descs = {it["description"] for it in snap.items if it["id"] in cids}
        self.assertEqual(conflict_descs, {"Full screen A", "Full screen B"})

        md = sc.format_markdown_cheatsheet(snap, {"apps": "Apps", "windows": "Windows & Tiling"})
        self.assertIn("# Hyprland & Omarchy Shortcuts", md)
        self.assertIn("| `Super + Enter` | Terminal \\| Shell | Hyprland |", md)
        self.assertIn("| `Super + F` | Full screen A | Hyprland |", md)


class SnapshotAndMutationTests(unittest.TestCase):
    def _sample_snapshot(self, state=None):
        defaults = [
            {
                "combo": sc.make_combo(["SUPER"], "F"),
                "description": "Full screen",
                "action_kind": "omarchy_expr",
                "action_value": 'hl.dsp.window.fullscreen({ mode = "fullscreen" })',
                "summary": 'window.fullscreen({ mode = "fullscreen" })',
                "file": "tiling.lua",
                "origin": "omarchy",
                "source_label": "Omarchy",
            },
            {
                "combo": sc.make_combo(["SUPER"], "RETURN"),
                "description": "Terminal",
                "action_kind": "omarchy_expr",
                "action_value": "o.launch_terminal()",
                "summary": "omarchy-launch-terminal",
                "file": "applications.lua",
                "origin": "omarchy",
                "source_label": "Omarchy",
            },
        ]
        user = [
            {
                "combo": sc.make_combo(["SUPER"], "H"),
                "description": "Toggle HDR",
                "action_kind": "command",
                "action_value": "omarchy-toggle-hdr",
                "summary": "omarchy-toggle-hdr",
                "file": "bindings.lua",
                "origin": "user",
                "source_label": "bindings.lua",
            },
        ]
        return sc.ShortcutSnapshot(
            state or sc._empty_state(),
            live_ok=False,
            defaults=defaults,
            user_binds=user,
        )

    def test_classify_conflicts(self):
        snap = self._sample_snapshot()
        self.assertEqual(snap.classify(sc.make_combo(["SUPER", "ALT"], "Z")), (sc.FREE, ""))
        self.assertEqual(snap.classify(sc.make_combo(["SUPER"], "F")), (sc.OMARCHY, "Full screen"))
        self.assertEqual(snap.classify(sc.make_combo(["SUPER"], "H")), (sc.CUSTOM, "Toggle HDR"))
        self.assertEqual(
            snap.classify(sc.make_combo(["SUPER"], "F"), editing_combo=sc.make_combo(["SUPER"], "F")),
            (sc.SAME, ""),
        )

    def test_add_update_remove_rebind_disable_restore(self):
        state = sc._empty_state()
        state, err = sc.add_custom(state, sc.make_combo(["SUPER", "ALT"], "H"), "My Script", "command", "echo hi", "custom")
        self.assertEqual(err, "")
        self.assertEqual(len(state["custom"]), 1)
        cid = state["custom"][0]["id"]

        state, err = sc.update_custom(state, cid, sc.make_combo(["SUPER", "ALT"], "J"), "My Script 2", "command", "echo bye", "system")
        self.assertEqual(err, "")
        self.assertEqual(state["custom"][0]["key"], "J")
        self.assertEqual(state["custom"][0]["category"], "system")

        # Rebind Omarchy Full screen from Super+F to Super+Alt+F
        state, err = sc.rebind_shortcut(
            state,
            orig_combo=sc.make_combo(["SUPER"], "F"),
            new_combo=sc.make_combo(["SUPER", "ALT"], "F"),
            description="Full screen",
            action_kind="omarchy_expr",
            action_value='hl.dsp.window.fullscreen({ mode = "fullscreen" })',
            category="windows",
        )
        self.assertEqual(err, "")
        self.assertEqual(len(state["overrides"]), 1)

        # Rebinding back to original combo drops the override cleanly
        ov_id = state["overrides"][0]["id"]
        state, err = sc.rebind_shortcut(
            state,
            orig_combo=sc.make_combo(["SUPER"], "F"),
            new_combo=sc.make_combo(["SUPER"], "F"),
            description="Full screen",
            action_kind="omarchy_expr",
            action_value='hl.dsp.window.fullscreen({ mode = "fullscreen" })',
            category="windows",
            override_id=ov_id,
        )
        self.assertEqual(err, "")
        self.assertEqual(state["overrides"], [])

        # Disable & restore
        state, err = sc.disable_shortcut(state, sc.make_combo(["SUPER"], "RETURN"), "Terminal", "Omarchy", "apps")
        self.assertEqual(err, "")
        self.assertEqual(len(state["disabled"]), 1)
        state = sc.restore_disabled(state, sc.make_combo(["SUPER"], "RETURN"))
        self.assertEqual(state["disabled"], [])

        # Remove custom
        state = sc.remove_custom(state, cid)
        self.assertEqual(state["custom"], [])

    def test_render_lua_handles_two_step_and_sanitizes_control_chars(self):
        state = sc._empty_state()
        state, _ = sc.add_custom(
            state,
            sc.make_combo(["SUPER", "ALT"], "space", "N"),
            "Notes\nInjected",
            "command",
            "alacritty -e nvim\nrm -rf /",
            "custom",
        )
        state, _ = sc.disable_shortcut(state, sc.make_combo(["SUPER"], "W"), "Close\r\nwindow")
        lua = sc.render_lua(state)
        self.assertIn('hl.unbind("SUPER + W")', lua)
        self.assertIn('hl.define_submap("sm-seq-super-alt-space", function()', lua)
        self.assertIn('hl.define_submap("settings-manager-capture"', lua)
        self.assertNotIn("Notes\nInjected", lua)
        self.assertNotIn("Close\r", lua)
        self.assertIn("-- N: Notes Injected", lua)
        # No raw newline inside quotes
        for line in lua.splitlines():
            self.assertNotIn("\r", line)


class PersistenceAndRollbackTests(unittest.TestCase):
    def test_save_and_apply_writes_hook_and_rolls_back_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hypr_dir = tmp_path / "hypr"
            hypr_dir.mkdir(mode=0o700)
            hypr_main = hypr_dir / "hyprland.lua"
            hypr_main.write_text('require("default.hypr.omarchy")\n', encoding="utf-8")
            state_file = tmp_path / "sm" / "shortcuts.json"

            with mock.patch.object(sc, "HYPR_DIR", hypr_dir), \
                    mock.patch.object(sc, "STATE_FILE", state_file), \
                    mock.patch.object(core, "run") as run_mock:
                # 1. Clean save succeeds
                run_mock.side_effect = [
                    core.Result(0, "", ""),  # pre configerrors
                    core.Result(0, "ok", ""),  # reload
                    core.Result(0, "", ""),  # post configerrors
                ]
                s1, _ = sc.add_custom(sc._empty_state(), sc.make_combo(["SUPER", "ALT"], "T"), "Test", "command", "true")
                ok, msg = sc.save_and_apply(s1)
                self.assertTrue(ok, msg)
                self.assertIn(sc.HOOK_MARKER, hypr_main.read_text(encoding="utf-8"))
                self.assertTrue((hypr_dir / sc.SHORTCUTS_LUA_NAME).is_file())
                self.assertTrue(state_file.is_file())

                # 2. Config error triggers automatic rollback to previous state
                run_mock.side_effect = [
                    core.Result(0, "", ""),  # pre configerrors
                    core.Result(0, "ok", ""),  # reload
                    core.Result(0, "lua error at line 1", ""),  # post configerrors
                    core.Result(0, "ok", ""),  # rollback reload
                ]
                s2, _ = sc.add_custom(s1, sc.make_combo(["SUPER", "ALT"], "X"), "Bad", "command", "false")
                ok2, msg2 = sc.save_and_apply(s2)
                self.assertFalse(ok2)
                self.assertIn("lua error", msg2)
                reloaded_state = sc.load_state()
                self.assertEqual(len(reloaded_state["custom"]), 1)
                self.assertEqual(reloaded_state["custom"][0]["key"], "T")

    def test_partial_write_failure_rolls_back_and_symlink_safe_unlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hypr_dir = tmp_path / "hypr"
            hypr_dir.mkdir(mode=0o700)
            hypr_main = hypr_dir / "hyprland.lua"
            hypr_main.write_text('require("default.hypr.omarchy")\n', encoding="utf-8")
            lua_file = hypr_dir / sc.SHORTCUTS_LUA_NAME
            lua_file.write_text("-- original lua\n", encoding="utf-8")
            state_file = tmp_path / "sm" / "shortcuts.json"

            # 1. Partial write failure when write_private_json raises OSError rolls back lua_file
            with mock.patch.object(sc, "HYPR_DIR", hypr_dir), \
                    mock.patch.object(sc, "STATE_FILE", state_file), \
                    mock.patch.object(core, "write_private_json", side_effect=OSError("disk full")):
                s1, _ = sc.add_custom(sc._empty_state(), sc.make_combo(["SUPER", "ALT"], "T"), "Test", "command", "true")
                ok, msg = sc.save_and_apply(s1, reload_hypr=False)
                self.assertFalse(ok)
                self.assertIn("disk full", msg)
                self.assertEqual(lua_file.read_text(encoding="utf-8"), "-- original lua\n")

            # 2. _rollback refuses to unlink a symlinked STATE_FILE
            sm_dir = tmp_path / "sm"
            sm_dir.mkdir(mode=0o700, exist_ok=True)
            victim = tmp_path / "victim.json"
            victim.write_text("keep me", encoding="utf-8")
            state_file.symlink_to(victim)
            with mock.patch.object(sc, "STATE_FILE", state_file):
                sc._rollback(lua_file, "-- original lua\n", None)
            self.assertTrue(state_file.is_symlink())
            self.assertTrue(victim.is_file())
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")

    def test_refuses_symlink_hyprland_lua(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hypr_dir = tmp_path / "hypr"
            hypr_dir.mkdir(mode=0o700)
            real = tmp_path / "real.lua"
            real.write_text("-- real\n", encoding="utf-8")
            (hypr_dir / "hyprland.lua").symlink_to(real)
            with mock.patch.object(sc, "HYPR_DIR", hypr_dir):
                ok, _added, msg = sc.ensure_hook()
                self.assertFalse(ok)
                self.assertIn("symlink", msg.lower())

    def test_desktop_app_discovery_and_undo_buffer(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "apps"
            app_dir.mkdir()
            (app_dir / "demo.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Demo App\nExec=demo %u\nActions=settings;\n\n"
                "[Desktop Action settings]\nName=App Settings\nExec=demo --settings\n",
                encoding="utf-8",
            )
            (app_dir / "hidden.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Hidden\nExec=h\nNoDisplay=true\n",
                encoding="utf-8",
            )
            apps = sc.list_desktop_apps([app_dir])
            self.assertEqual(len(apps), 1)
            self.assertEqual(apps[0]["name"], "Demo App")
            self.assertEqual(len(apps[0]["actions"]), 1)
            self.assertEqual(apps[0]["actions"][0]["name"], "App Settings")
            self.assertTrue(apps[0]["actions"][0]["action_value"].endswith("demo.desktop:settings"))

        # Hostile folders: more files than the cap, an app with 200 actions, and relative XDG values.
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            first.mkdir()
            second.mkdir()
            for n in range(12):
                (first / f"app{n:02}.desktop").write_text(
                    f"[Desktop Entry]\nType=Application\nName=App {n:02}\nExec=app{n}\n", encoding="utf-8")
            (first / ".dot.desktop").write_text("[Desktop Entry]\nType=Application\nName=Dot\nExec=d\n",
                                                encoding="utf-8")
            many = "".join(f"[Desktop Action a{n}]\nName=Action {n}\nExec=x\n" for n in range(200))
            (second / "many.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Many\nExec=many\nActions="
                + ";".join(f"a{n}" for n in range(200)) + ";\n" + many, encoding="utf-8")
            with mock.patch.object(sc, "MAX_DESKTOP_FILES", 10):
                capped = sc.list_desktop_apps([first, second])
            self.assertEqual([a["name"] for a in capped], [f"App {n:02}" for n in range(10)])
            many_app = sc.list_desktop_apps([second])[0]
            self.assertEqual(len(many_app["actions"]), sc.MAX_DESKTOP_ACTIONS)
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "rel/share", "XDG_DATA_DIRS": "rel:" + tmp}), \
                    mock.patch.object(sc, "_desktop_files_in", return_value=[]) as scanned:
                sc.list_desktop_apps()
            looked = [call.args[0] for call in scanned.call_args_list]
            self.assertTrue(all(p.is_absolute() for p in looked), looked)
            self.assertIn(Path(tmp) / "applications", looked)

        plugins = sc.list_plugin_targets(Path("/nonexistent-plugins-dir"))
        self.assertTrue(any(p["desktop_id"] == "ubruckhaus.settings-manager" for p in plugins))
        sm_entry = next(p for p in plugins if p["desktop_id"] == "ubruckhaus.settings-manager")
        self.assertTrue(any(a["id"] == "page:shortcuts" for a in sm_entry["actions"]))
        wallpaper = next(a for a in sm_entry["actions"] if a["id"] == "page:wallpaper")
        self.assertTrue(wallpaper["action_value"].endswith(" --page wallpaper"))

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            p1 = pdir / "ubruckhaus.ai-agents-map"
            p1.mkdir()
            (p1 / "manifest.json").write_text('{"id":"ubruckhaus.ai-agents-map","name":"AI Agents Map","kinds":["bar-widget"]}')
            tog = p1 / "ai-agents-map-toggle"
            tog.write_text("#!/bin/sh\n")
            tog.chmod(0o755)

            p2 = pdir / "ubruckhaus.ai-playground"
            p2.mkdir()
            (p2 / "manifest.json").write_text('{"id":"ubruckhaus.ai-playground","name":"AI Playground","kinds":["bar-widget"]}')
            play = p2 / "ai-playground"
            play.write_text("#!/bin/sh\n")
            play.chmod(0o755)

            found = {p["desktop_id"]: p for p in sc.list_plugin_targets(pdir)}
            self.assertEqual(found["ubruckhaus.ai-agents-map"]["action_value"], str(tog))
            self.assertEqual(found["ubruckhaus.ai-playground"]["action_value"], f"{play} --toggle")

    def test_maprisma_targets_included_and_deduplicated(self):
        import apps_core

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "maprisma-hue-lights"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_desktop = tmp_path / "com.maprisma.Settings.desktop"
            fake_desktop.write_text("[Desktop Entry]\nType=Application\nName=Maprisma Settings\nExec=maprisma-settings\n", encoding="utf-8")

            fake_installed = [
                {"key": "settings", "name": "Maprisma Settings", "id": "com.maprisma.Settings.desktop",
                 "desktop": str(fake_desktop), "how": "pacman", "file": "", "program": ""},
                {"key": "lights", "name": "Maprisma Lights", "id": "",
                 "desktop": "", "how": "binary", "file": "", "program": str(fake_bin)},
            ]
            with mock.patch.object(apps_core, "read_maprisma_apps", return_value={"installed": fake_installed, "available": []}), \
                    mock.patch.object(sc, "list_plugin_targets", return_value=[]), \
                    mock.patch.object(sc, "list_desktop_apps", return_value=[
                        {"name": "Maprisma Settings", "desktop_id": "com.maprisma.Settings.desktop",
                         "desktop_path": str(fake_desktop), "action_kind": "launch",
                         "action_value": str(fake_desktop), "subtitle": "com.maprisma.Settings.desktop", "actions": []}
                    ]):
                targets = sc.list_app_targets()
                names = [t["name"] for t in targets]
                self.assertEqual(names.count("Maprisma Settings"), 1)
                self.assertIn("Maprisma Lights", names)
                lights = next(t for t in targets if t["name"] == "Maprisma Lights")
                self.assertEqual(lights["action_value"], str(fake_bin))

    def test_test_action_dispatches_safely(self):
        with mock.patch.object(core, "run", return_value=core.Result(0, "ok", "")) as run_mock:
            ok, _msg = sc.test_action("command", "omarchy-toggle-hdr")
            self.assertTrue(ok)
            run_mock.assert_called_with(
                ["hyprctl", "dispatch", 'hl.dsp.exec_cmd("omarchy-toggle-hdr")'], timeout=4.0
            )

            ok2, _msg2 = sc.test_action("omarchy_expr", '{ menu = "theme" }')
            self.assertTrue(ok2)
            run_mock.assert_called_with(
                ["hyprctl", "dispatch", 'hl.dsp.exec_cmd("omarchy-menu toggle theme")'], timeout=4.0
            )

            ok3, _msg3 = sc.test_action("omarchy_expr", 'os.execute("bad")')
            self.assertFalse(ok3)

        buf = sc.UndoBuffer(limit=2)
        self.assertFalse(buf.can_undo())
        buf.record({"a": 1}, "first")
        buf.record({"a": 2}, "second")
        buf.record({"a": 3}, "third")
        self.assertEqual(buf.peek_label(), "third")
        self.assertEqual(buf.pop(), ({"a": 3}, "third"))
        self.assertEqual(buf.pop(), ({"a": 2}, "second"))
        self.assertIsNone(buf.pop())

    def test_settings_manager_shortcuts_page_and_aliases(self):
        self.assertIn("shortcuts", sm.PAGE_KEYS)
        for alias in ("shortcuts", "keybindings", "hotkeys", "keys"):
            self.assertEqual(sm.parse_args(["--page", alias])["page"], "shortcuts")

    def test_dialog_size_normalization_and_persistence(self):
        self.assertIsNone(sc.normalize_dialog_size(None))
        self.assertIsNone(sc.normalize_dialog_size([500]))
        self.assertIsNone(sc.normalize_dialog_size([True, 500]))
        self.assertIsNone(sc.normalize_dialog_size(["600", "500"]))
        self.assertEqual(sc.normalize_dialog_size([720, 680]), (720, 680))
        self.assertEqual(sc.normalize_dialog_size([100, 100]), sc.DIALOG_MIN_SIZE)
        self.assertEqual(sc.normalize_dialog_size([9999, 9999]), sc.DIALOG_MAX_SIZE)

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            with mock.patch.object(sm, "SETTINGS_FILE", settings_path):
                self.assertIsNone(sm.load_settings()["shortcut_dialog_size"])
                sm.save_setting("shortcut_dialog_size", [740, 690])
                self.assertEqual(sm.load_settings()["shortcut_dialog_size"], (740, 690))

    def test_hostile_inputs_in_omarchy_expr_lua_and_plugin_dirs(self):
        # Shell metacharacters in omarchy/launch expressions are quoted or refused
        cmd = sc._omarchy_expr_to_command('{ omarchy = "browser $(touch /tmp/pwn)" }')
        self.assertEqual(cmd, "omarchy-launch-browser '$(touch' '/tmp/pwn)'")
        self.assertIsNone(sc._omarchy_expr_to_command('{ omarchy = "$(id)" }'))
        self.assertIsNone(sc._omarchy_expr_to_command('{ brightness = "raise; id" }'))
        lcmd = sc._omarchy_expr_to_command('{ launch = "app $(id)" }')
        self.assertEqual(lcmd, "uwsm-app -- app '$(id)'")

        # Control characters (CR/LF) in descriptions cannot inject Lua comments/code
        rendered = sc.render_lua({
            "version": 1,
            "custom": [{
                "id": "sc1",
                "mods": ["SUPER"],
                "key": "K",
                "description": "Name\ros.execute('id')\n--bad",
                "action_kind": "command",
                "action_value": "echo ok",
                "category": "custom",
            }],
            "overrides": [],
            "disabled": [],
        })
        for line in rendered.splitlines():
            self.assertFalse(line.strip().startswith("os.execute"))
            self.assertNotIn("\r", line)

        # Symlinked plugin folder is ignored by list_plugin_targets
        with tempfile.TemporaryDirectory() as tmp:
            real_plugin = Path(tmp) / "real"
            real_plugin.mkdir()
            (real_plugin / "manifest.json").write_text('{"id":"ubruckhaus.linked","name":"Linked","kinds":["panel"]}')
            pdir = Path(tmp) / "plugins"
            pdir.mkdir()
            (pdir / "ubruckhaus.linked").symlink_to(real_plugin)
            found = {p["desktop_id"] for p in sc.list_plugin_targets(pdir)}
            self.assertNotIn("ubruckhaus.linked", found)


if __name__ == "__main__":
    unittest.main()


class ReviewR1HardeningTests(unittest.TestCase):
    """agy review round 1 (1.5.2): hostile file names, hook markers, rollback, desktop-id aliases."""

    HOSTILE = "/tmp/x y/App$(touch /tmp/pwned);`id`'\".AppImage"

    def test_launch_target_is_shell_quoted_for_o_bind(self):
        import shlex
        lua = sc._dispatcher_lua("launch", self.HOSTILE)
        self.assertTrue(lua.startswith("{ launch = "))
        # the Lua string holds exactly one shell word: the quoted path
        inner = lua[len("{ launch = "):-2]
        import hypr_core
        self.assertEqual(inner, hypr_core.escape_lua_string(shlex.quote(self.HOSTILE)))
        self.assertEqual(shlex.split(shlex.quote(self.HOSTILE)), [self.HOSTILE])

    def test_hook_markers_do_not_collide(self):
        import hypr_core
        shortcuts_line = sc.HOOK_LINE
        self.assertFalse(hypr_core.has_hook_marker(shortcuts_line))
        self.assertTrue(hypr_core.has_hook_marker(shortcuts_line, sc.HOOK_MARKER))
        self.assertTrue(hypr_core.has_hook_marker(hypr_core.HOOK_LINE))
        self.assertFalse(hypr_core.has_hook_marker(hypr_core.HOOK_LINE, sc.HOOK_MARKER))

    def _hypr(self, tmp_path):
        hypr_dir = tmp_path / "hypr"
        hypr_dir.mkdir(mode=0o700)
        main = hypr_dir / "hyprland.lua"
        main.write_text('require("default.hypr.omarchy")\n', encoding="utf-8")
        return hypr_dir, main

    def test_failed_reload_removes_new_hook_and_new_lua(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hypr_dir, main = self._hypr(tmp_path)
            before = main.read_text(encoding="utf-8")
            state_file = tmp_path / "sm" / "shortcuts.json"
            with mock.patch.object(sc, "HYPR_DIR", hypr_dir), \
                    mock.patch.object(sc, "STATE_FILE", state_file), \
                    mock.patch.object(core, "run") as run_mock:
                run_mock.side_effect = [
                    core.Result(0, "", ""),          # configerrors before
                    core.Result(1, "", "boom"),      # reload fails
                    core.Result(0, "ok", ""),        # reload after rollback
                ]
                s1, _ = sc.add_custom(sc._empty_state(), sc.make_combo(["SUPER", "ALT"], "T"), "T", "command", "true")
                ok, _msg = sc.save_and_apply(s1)
            self.assertFalse(ok)
            self.assertEqual(main.read_text(encoding="utf-8"), before)
            self.assertFalse((hypr_dir / sc.SHORTCUTS_LUA_NAME).exists())
            self.assertFalse(state_file.exists())

    def test_failed_configerrors_call_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hypr_dir, main = self._hypr(tmp_path)
            before = main.read_text(encoding="utf-8")
            with mock.patch.object(sc, "HYPR_DIR", hypr_dir), \
                    mock.patch.object(sc, "STATE_FILE", tmp_path / "sm" / "shortcuts.json"), \
                    mock.patch.object(core, "run") as run_mock:
                run_mock.side_effect = [
                    core.Result(0, "", ""),          # configerrors before
                    core.Result(0, "ok", ""),        # reload
                    core.Result(1, "", "dead"),      # configerrors after fails
                    core.Result(0, "ok", ""),        # reload after rollback
                ]
                s1, _ = sc.add_custom(sc._empty_state(), sc.make_combo(["SUPER", "ALT"], "T"), "T", "command", "true")
                ok, _msg = sc.save_and_apply(s1)
            self.assertFalse(ok)
            self.assertEqual(main.read_text(encoding="utf-8"), before)

    def test_unreadable_old_lua_stops_the_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hypr_dir, _main = self._hypr(tmp_path)
            big = hypr_dir / sc.SHORTCUTS_LUA_NAME
            big.write_text("-- an old shortcuts file larger than the (patched) read cap\n", encoding="utf-8")
            content = big.read_text(encoding="utf-8")
            with mock.patch.object(sc, "HYPR_DIR", hypr_dir), \
                    mock.patch.object(sc, "STATE_FILE", tmp_path / "sm" / "shortcuts.json"), \
                    mock.patch.object(sc.hypr_core._read_regular_text, "__defaults__", (16,)), \
                    mock.patch.object(core, "run") as run_mock:
                ok, _msg = sc.save_and_apply(sc._empty_state())
                run_mock.assert_not_called()
            self.assertFalse(ok)
            self.assertEqual(big.read_text(encoding="utf-8"), content)

    def test_desktop_alias_hash_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            alias_dir = tmp_path / "state" / "desktop-ids"
            a = tmp_path / "a" / "My App!.desktop"
            b = tmp_path / "b" / "My App!.desktop"
            for p in (a, b):
                p.parent.mkdir()
                p.write_text("[Desktop Entry]\n", encoding="utf-8")
            with mock.patch.object(sc, "DESKTOP_ALIAS_DIR", alias_dir):
                ra, rb = sc.uwsm_desktop_arg(str(a)), sc.uwsm_desktop_arg(str(b))
                self.assertNotEqual(ra, rb)
                self.assertEqual(os.readlink(ra), str(a))
                self.assertEqual(os.readlink(rb), str(b))
                self.assertEqual(sc.uwsm_desktop_arg(str(a)), ra)  # stable
                # a regular file planted at the alias name is never replaced
                Path(ra).unlink()
                Path(ra).write_text("planted", encoding="utf-8")
                self.assertEqual(sc.uwsm_desktop_arg(str(a)), str(a))
                self.assertEqual(Path(ra).read_text(encoding="utf-8"), "planted")
                self.assertEqual(oct(alias_dir.stat().st_mode & 0o777), "0o700")

    def test_plugin_ids_starting_with_dash_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "evil"
            bad.mkdir()
            (bad / "manifest.json").write_text('{"id": "--flag", "kinds": ["panel"]}', encoding="utf-8")
            targets = sc.list_plugin_targets(root)
            self.assertFalse(any("--flag" in str(t.get("action_value")) for t in targets))


class ReviewR2HardeningTests(unittest.TestCase):
    """agy review round 2 (1.5.3): Unicode digits, unlowered expressions."""

    def test_natural_key_with_unicode_digits(self):
        for text in ("²", "2²", "٣", "App 10", "app 9", "", None):
            sc._natural_key(text)  # must not raise
        self.assertLess(sc._natural_key("app 9"), sc._natural_key("App 10"))
        self.assertEqual(sorted(["b2²", "b10", "b2"], key=sc._natural_key), ["b2", "b2²", "b10"])

    def test_unlowered_expression_never_becomes_a_shell_command(self):
        expr = '{ omarchy = "bad;cmd" }'
        lua = sc._two_step_exec_lua("omarchy_expr", expr)
        self.assertNotIn("exec_cmd", lua)
        self.assertTrue(lua.strip().startswith("--"))
        unsafe = 'os.execute("id")'
        self.assertFalse(sc.is_safe_omarchy_expr(unsafe))
        self.assertNotIn("os.execute", sc._dispatcher_lua("omarchy_expr", unsafe))
        two = sc._two_step_exec_lua("omarchy_expr", unsafe)
        self.assertNotIn("exec_cmd", two)
        self.assertTrue(two.strip().startswith("--"))


class ShortcutsForAppTests(unittest.TestCase):
    def test_matches_launch_desktop_id_path_and_actions(self):
        items = [
            {
                "id": "c1",
                "entry_type": "custom",
                "action_kind": "launch",
                "action_value": "/usr/share/applications/firefox.desktop",
                "combo": {"mods": ["SUPER"], "key": "B"},
            },
            {
                "id": "c2",
                "entry_type": "custom",
                "action_kind": "launch",
                "action_value": "firefox.desktop:new-private-window",
                "combo": {"mods": ["SUPER", "SHIFT"], "key": "B"},
            },
            {
                "id": "d1",
                "entry_type": "disabled",
                "action_kind": "launch",
                "action_value": "firefox.desktop",
                "combo": {"mods": ["SUPER"], "key": "F"},
            },
            {
                "id": "other",
                "entry_type": "custom",
                "action_kind": "launch",
                "action_value": "chromium.desktop",
                "combo": {"mods": ["SUPER"], "key": "C"},
            },
        ]
        app = {"id": "firefox.desktop", "path": "/usr/share/applications/firefox.desktop", "name": "Firefox"}
        hits = sc.shortcuts_for_app(items, app)
        self.assertEqual([h["id"] for h in hits], ["c1", "c2"])
        hits_all = sc.shortcuts_for_app(items, app, include_disabled=True)
        self.assertEqual([h["id"] for h in hits_all], ["c1", "c2", "d1"])

    def test_matches_command_appimage_and_maprisma_settings_excludes_page(self):
        items = [
            {
                "id": "m1",
                "entry_type": "custom",
                "action_kind": "command",
                "action_value": "/home/uwe/.local/bin/maprisma-settings",
                "combo": {"mods": ["SUPER"], "key": "Comma"},
            },
            {
                "id": "m2",
                "entry_type": "custom",
                "action_kind": "command",
                "action_value": "/home/uwe/.local/bin/maprisma-settings --page displays",
                "combo": {"mods": ["SUPER", "SHIFT"], "key": "D"},
            },
            {
                "id": "m3",
                "entry_type": "custom",
                "action_kind": "launch",
                "action_value": "com.maprisma.manager.desktop",
                "combo": {"mods": ["SUPER"], "key": "S"},
            },
            {
                "id": "a1",
                "entry_type": "custom",
                "action_kind": "command",
                "action_value": "/home/uwe/Applications/Foo-1.0.AppImage",
                "combo": {"mods": ["SUPER"], "key": "X"},
            },
        ]
        settings_app = {
            "key": "settings",
            "name": "Maprisma Settings",
            "icon": "com.maprisma.Settings",
            "program": "/home/uwe/.local/bin/maprisma-settings",
        }
        hits = sc.shortcuts_for_app(items, settings_app, is_maprisma=True)
        self.assertEqual([h["id"] for h in hits], ["m1", "m3"])

        appimage_app = {"name": "Foo", "file": "/home/uwe/Applications/Foo-1.0.AppImage"}
        self.assertEqual([h["id"] for h in sc.shortcuts_for_app(items, appimage_app)], ["a1"])

    def test_matches_launch_shortcuts_targeting_binary_or_appimage(self):
        items = [
            {
                "id": "l1",
                "entry_type": "custom",
                "action_kind": "launch",
                "action_value": "/home/uwe/Applications/Maprisma-Radio-1.0.AppImage",
                "combo": {"mods": ["SUPER"], "key": "R"},
            },
            {
                "id": "l2",
                "entry_type": "custom",
                "action_kind": "launch",
                "action_value": "/home/uwe/.local/bin/maprisma-hue-lights",
                "combo": {"mods": ["SUPER"], "key": "L"},
            },
        ]
        radio = {"key": "radio", "name": "Maprisma Radio", "file": "/home/uwe/Applications/Maprisma-Radio-1.0.AppImage"}
        lights = {"key": "lights", "name": "Maprisma Lights", "program": "/home/uwe/.local/bin/maprisma-hue-lights"}
        self.assertEqual([h["id"] for h in sc.shortcuts_for_app(items, radio, is_maprisma=True)], ["l1"])
        self.assertEqual([h["id"] for h in sc.shortcuts_for_app(items, lights, is_maprisma=True)], ["l2"])

    def test_command_does_not_match_executable_name_in_arguments(self):
        items = [
            {
                "id": "echo1",
                "entry_type": "custom",
                "category": "apps",
                "description": "Maprisma Settings",
                "action_kind": "command",
                "action_value": "echo maprisma-settings",
                "combo": {"mods": ["SUPER"], "key": "E"},
            },
            {
                "id": "env_unset",
                "entry_type": "custom",
                "action_kind": "command",
                "action_value": "env -u maprisma-settings echo hi",
                "combo": {"mods": ["SUPER"], "key": "U"},
            },
            {
                "id": "env_split",
                "entry_type": "custom",
                "action_kind": "command",
                "action_value": "env -S 'printf %s' maprisma-settings",
                "combo": {"mods": ["SUPER"], "key": "P"},
            },
            {
                "id": "uwsm1",
                "entry_type": "custom",
                "action_kind": "command",
                "action_value": "uwsm-app -t service -- /home/uwe/.local/bin/maprisma-settings",
                "combo": {"mods": ["SUPER"], "key": "S"},
            },
        ]
        settings_app = {"key": "settings", "name": "Maprisma Settings"}
        self.assertEqual([h["id"] for h in sc.shortcuts_for_app(items, settings_app, is_maprisma=True)], ["uwsm1"])
