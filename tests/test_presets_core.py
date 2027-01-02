"""Unit tests for presets_core (Workspace Presets & App Presets backend, no GTK)."""

from __future__ import annotations

import copy
import pathlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import plugins_core as core  # noqa: E402
import presets_core as pc  # noqa: E402


class ValidationAndCleaningTests(unittest.TestCase):
    def test_hex_address_validation(self):
        self.assertEqual(pc.normalize_addr("0x55A1B2C3"), "0x55a1b2c3")
        self.assertEqual(pc.normalize_addr("0x0"), "0x0")
        self.assertEqual(pc.normalize_addr("0x1234567890abcdef"), "0x1234567890abcdef")
        for bad in (
            "",
            "55a1b2c3",
            "0x",
            "0x1234567890abcdef1",  # 17 hex chars
            "0x123g",
            "0x123; os.execute('id')",
            '0x123", evil="1',
            "0x123\n",
            12345,
            None,
            True,
        ):
            self.assertFalse(pc.valid_addr(bad), f"should reject {bad!r}")
            with self.assertRaises(ValueError):
                pc.normalize_addr(bad)

    def test_clean_store_drops_invalid_and_hostile_values(self):
        hostile = {
            "active": "yes",  # not bool
            "autoMoveOnRestore": True,
            "maxWindows": 5,  # > 4
            "workspaceCaps": {
                "1": 3,
                "0": 2,           # out of 1..10
                "11": 2,          # out of 1..10
                "2": True,        # bool is not int cap
                "3": 99,
                "bad": 2,
            },
            "workspaceAutoPresets": {
                "1": "master-left",
                "2": "evil-lua; os.execute()",
                "11": "grid",
            },
            "defaultAutoPresets": {
                "2": "stacked",
                "5": "grid",
                "3": "bogus",
            },
            "workspaceModes": {
                "1": "auto",
                "2": "manual",
                "3": "shell",
            },
            "workspaceSplits": {
                "1": 0.3333,
                "2": 0.10,        # below 0.20
                "3": 0.95,        # above 0.80
                "4": float("nan"),
                "5": True,
            },
            "defaultSplit": 0.654,
            "workspaceLayouts": {
                "2": {
                    "mode": "manual",
                    "autostart": True,
                    "saveApps": True,
                    "apps": [
                        {
                            "name": "Firefox\r\n<img src=x>",
                            "class": "firefox",
                            "desktop_id": "firefox",
                            "desktop_path": "/usr/share/applications/firefox.desktop",
                            "argv": ["sh", "-c", "evil"],
                            "argv_source": "terminal",
                        },
                        {
                            "name": "Traversal",
                            "desktop_id": "../../etc/passwd",
                            "desktop_path": "relative/path.desktop",
                        },
                    ],
                    "windows": [
                        {
                            "address": "0xAbCd",
                            "class": "firefox",
                            "title": "Tab\x07\nTitle",
                            "at": [10, 20],
                            "size": [800, 600],
                            "floating": False,
                            "app": {"name": "Firefox", "argv": ["rm", "-rf", "/"]},
                        },
                        {
                            "address": "not-hex",
                            "at": [0, 0],
                            "size": [0, 100],  # zero width rejected
                        },
                    ],
                },
                "11": {"mode": "manual", "apps": []},
            },
            "unknownKey": "dropped",
        }
        cleaned = pc.clean_store(hostile)
        self.assertNotIn("active", cleaned)
        self.assertTrue(cleaned["autoMoveOnRestore"])
        self.assertNotIn("maxWindows", cleaned)
        self.assertEqual(cleaned["workspaceCaps"], {"1": 3})
        self.assertEqual(cleaned["workspaceAutoPresets"], {"1": "master-left"})
        self.assertEqual(cleaned["defaultAutoPresets"], {"2": "stacked"})
        self.assertEqual(cleaned["workspaceModes"], {"1": "auto", "2": "manual"})
        self.assertEqual(cleaned["workspaceSplits"], {"1": 0.33})
        self.assertEqual(cleaned["defaultSplit"], 0.65)
        self.assertNotIn("unknownKey", cleaned)
        self.assertIn("2", cleaned["workspaceLayouts"])
        self.assertNotIn("11", cleaned["workspaceLayouts"])

        apps = cleaned["workspaceLayouts"]["2"]["apps"]
        self.assertEqual(len(apps), 2)
        self.assertNotIn("argv", apps[0])
        self.assertNotIn("argv_source", apps[0])
        self.assertNotIn("\n", apps[0]["name"])
        self.assertNotIn("\r", apps[0]["name"])
        # Invalid desktop_id and relative desktop_path stripped
        self.assertNotIn("desktop_id", apps[1])
        self.assertNotIn("desktop_path", apps[1])

        wins = cleaned["workspaceLayouts"]["2"]["windows"]
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["address"], "0xabcd")
        self.assertNotIn("argv", wins[0]["app"])


class FileSafetyTests(unittest.TestCase):
    def test_load_and_save_store_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "theme-manager"
            store_file = store_dir / "workspaces.json"
            with mock.patch.object(pc, "STORE_DIR", store_dir), \
                    mock.patch.object(pc, "STORE_FILE", store_file), \
                    mock.patch.object(pc, "detect_plugins", return_value={"wp_entry": None, "wp_on_bar": False, "wp_installed": False, "tm_installed": False}):
                data = {"active": True, "maxWindows": 3, "workspaceCaps": {"2": 4}, "defaultSplit": 0.6}
                saved = pc.save_store(data, sync_bar=False)
                self.assertEqual(saved["maxWindows"], 3)
                st = os.lstat(store_file)
                self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
                loaded = pc.load_store()
                self.assertEqual(loaded, saved)

    def test_refuses_symlink_store_read_and_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "theme-manager"
            store_dir.mkdir(mode=0o700)
            victim = Path(tmp) / "victim.json"
            victim.write_text('{"active": true, "maxWindows": 4}\n')
            link = store_dir / "workspaces.json"
            link.symlink_to(victim)
            with mock.patch.object(pc, "STORE_DIR", store_dir), \
                    mock.patch.object(pc, "STORE_FILE", link), \
                    mock.patch.object(pc, "detect_plugins", return_value={"wp_entry": None, "wp_on_bar": False, "wp_installed": False, "tm_installed": False}):
                # Read must ignore symlink
                self.assertEqual(pc.load_store(), {})
                # Write must refuse symlink and keep victim untouched
                with self.assertRaises(OSError):
                    pc.save_store({"active": False}, sync_bar=False)
                self.assertIn('"maxWindows": 4', victim.read_text())

    def test_refuses_oversized_store_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "theme-manager"
            store_dir.mkdir(mode=0o700)
            store_file = store_dir / "workspaces.json"
            store_file.write_bytes(b"{" + b" " * (pc.STORE_MAX_BYTES + 10) + b"}")
            with mock.patch.object(pc, "STORE_DIR", store_dir), \
                    mock.patch.object(pc, "STORE_FILE", store_file), \
                    mock.patch.object(pc, "detect_plugins", return_value={"wp_entry": None, "wp_on_bar": False, "wp_installed": False, "tm_installed": False}):
                self.assertEqual(pc.load_store(), {})

    def test_refuses_fifo_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "theme-manager"
            store_dir.mkdir(mode=0o700)
            fifo = store_dir / "workspaces.json"
            os.mkfifo(fifo)
            with mock.patch.object(pc, "STORE_DIR", store_dir), \
                    mock.patch.object(pc, "STORE_FILE", fifo), \
                    mock.patch.object(pc, "detect_plugins", return_value={"wp_entry": None, "wp_on_bar": False, "wp_installed": False, "tm_installed": False}):
                self.assertEqual(pc.load_store(), {})

    def test_autostart_snapshot_enforces_0600_and_refuses_permissive_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto_dir = Path(tmp) / "state"
            auto_file = auto_dir / "autostart.json"
            with mock.patch.object(pc, "AUTOSTART_DIR", auto_dir), \
                    mock.patch.object(pc, "AUTOSTART_FILE", auto_file):
                layout = {
                    "apps": [{"name": "Terminal", "desktop_id": "kitty", "argv": ["sh", "-c", "bad"]}],
                    "windows": [{"address": "0x1", "class": "kitty", "at": [0, 0], "size": [600, 400]}],
                }
                self.assertTrue(pc.approve_autostart(2, True, layout))
                self.assertEqual(stat.S_IMODE(os.lstat(auto_dir).st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(os.lstat(auto_file).st_mode), 0o600)
                loaded = pc.load_autostart_snapshots()
                self.assertIn("2", loaded)
                self.assertNotIn("argv", loaded["2"]["apps"][0])

                # Group/world readable snapshot is refused on read
                os.chmod(auto_file, 0o644)
                self.assertEqual(pc.load_autostart_snapshots(), {})

                # Revoking removes entry and re-secures file
                os.chmod(auto_file, 0o600)
                self.assertFalse(pc.approve_autostart(2, False))
                self.assertEqual(pc.load_autostart_snapshots(), {})


class LuaGenerationGoldenTests(unittest.TestCase):
    def test_all_nine_presets_golden_lua(self):
        two_stacked = [
            {"address": "0x1111", "workspace": {"id": 2}, "mapped": True, "at": [0, 0], "size": [1920, 500]},
            {"address": "0x2222", "workspace": {"id": 2}, "mapped": True, "at": [0, 540], "size": [1920, 500]},
        ]
        two_side = [
            {"address": "0x1111", "workspace": {"id": 2}, "mapped": True, "at": [0, 0], "size": [960, 1080]},
            {"address": "0x2222", "workspace": {"id": 2}, "mapped": True, "at": [960, 0], "size": [960, 1080]},
        ]
        three_wins = [
            {"address": "0x1", "workspace": {"id": 3}, "mapped": True, "at": [0, 0], "size": [600, 1080]},
            {"address": "0x2", "workspace": {"id": 3}, "mapped": True, "at": [600, 0], "size": [600, 1080]},
            {"address": "0x3", "workspace": {"id": 3}, "mapped": True, "at": [1200, 0], "size": [600, 1080]},
        ]
        four_wins = [
            {"address": "0xa1", "workspace": {"id": 4}, "mapped": True, "at": [0, 0], "size": [960, 500]},
            {"address": "0xa2", "workspace": {"id": 4}, "mapped": True, "at": [0, 540], "size": [960, 500]},
            {"address": "0xa3", "workspace": {"id": 4}, "mapped": True, "at": [960, 0], "size": [960, 500]},
            {"address": "0xa4", "workspace": {"id": 4}, "mapped": True, "at": [960, 540], "size": [960, 500]},
        ]
        monitors = [{"id": 0, "width": 1920, "height": 1080, "scale": 1, "x": 0, "y": 0, "reserved": [0, 32, 0, 0]}]

        # 1. side-by-side (from stacked -> togglesplit + splitratio 1.20 exact)
        cmds = pc.build_preset_lua(2, "side-by-side", 2, 0.60, clients=two_stacked, original_ws=1)
        self.assertEqual(cmds[0], 'hl.workspace_rule({ workspace = "2", layout = "dwindle" })')
        self.assertIn('hl.dispatch(hl.dsp.focus({ workspace = 2 }))', cmds)
        self.assertIn('hl.dispatch(hl.dsp.layout("togglesplit"))', cmds)
        self.assertIn('hl.dispatch(hl.dsp.layout("splitratio 1.20 exact"))', cmds)
        self.assertEqual(cmds[-1], 'hl.dispatch(hl.dsp.focus({ workspace = 1 }))')

        # 2. stacked (from side-by-side -> togglesplit + splitratio 0.80 exact)
        cmds = pc.build_preset_lua(2, "stacked", 2, 0.40, clients=two_side)
        self.assertEqual(cmds[0], 'hl.workspace_rule({ workspace = "2", layout = "dwindle" })')
        self.assertIn('hl.dispatch(hl.dsp.layout("togglesplit"))', cmds)
        self.assertIn('hl.dispatch(hl.dsp.layout("splitratio 0.80 exact"))', cmds)

        # 3. master-left
        cmds = pc.build_preset_lua(3, "master-left", 3, 0.65, clients=three_wins)
        self.assertEqual(cmds[0], 'hl.workspace_rule({ workspace = "3", layout = "master", layout_opts = { orientation = "left" } })')
        self.assertIn('hl.dispatch(hl.dsp.layout("orientationleft"))', cmds)
        self.assertIn('hl.dispatch(hl.dsp.layout("mfact exact 0.65"))', cmds)

        # 4. master-right
        cmds = pc.build_preset_lua(3, "master-right", 3, 0.55, clients=three_wins)
        self.assertEqual(cmds[0], 'hl.workspace_rule({ workspace = "3", layout = "master", layout_opts = { orientation = "right" } })')
        self.assertIn('hl.dispatch(hl.dsp.layout("orientationright"))', cmds)
        self.assertIn('hl.dispatch(hl.dsp.layout("mfact exact 0.55"))', cmds)

        # 5. columns (3 windows -> master center + mfact clamped to 0.60; 4 windows -> dwindle)
        cmds3 = pc.build_preset_lua(3, "columns", 3, 0.75, clients=three_wins)
        self.assertEqual(cmds3[0], 'hl.workspace_rule({ workspace = "3", layout = "master", layout_opts = { orientation = "center" } })')
        self.assertIn('hl.dispatch(hl.dsp.layout("orientationcenter"))', cmds3)
        self.assertIn('hl.dispatch(hl.dsp.layout("mfact exact 0.60"))', cmds3)

        cmds4 = pc.build_preset_lua(4, "columns", 4, None, clients=four_wins)
        self.assertEqual(cmds4[0], 'hl.workspace_rule({ workspace = "4", layout = "dwindle" })')
        self.assertTrue(any('hl.get_window("address:0xa1")' in c for c in cmds4))

        # 6. grid
        cmds = pc.build_preset_lua(4, "grid", 4, None, clients=four_wins)
        self.assertEqual(cmds[0], 'hl.workspace_rule({ workspace = "4", layout = "dwindle" })')

        # 7. floating (Omarchy mode & fallback)
        cmds_om = pc.build_preset_lua(2, "floating", 2, None, use_omarchy_modes=True)
        self.assertEqual(cmds_om, ['o.workspace_mode({ workspace = "2", mode = "floating" })'])

        two_mon = [dict(c, monitor=0) for c in two_side]
        cmds_fb = pc.build_preset_lua(2, "floating", 2, None, clients=two_mon, monitors=monitors, use_omarchy_modes=False)
        self.assertTrue(any('action="on"' in c and "0x1111" in c for c in cmds_fb))
        self.assertTrue(any(f'tag="+{pc.FLOAT_TAG}"' in c for c in cmds_fb))
        self.assertTrue(any("window.resize" in c for c in cmds_fb))

        # 8. scrolling (Omarchy mode & fallback)
        cmds_sc_om = pc.build_preset_lua(5, "scrolling", 2, None, use_omarchy_modes=True)
        self.assertEqual(cmds_sc_om, ['o.workspace_mode({ workspace = "5", mode = "scrolling" })'])
        cmds_sc_fb = pc.build_preset_lua(5, "scrolling", 2, None, use_omarchy_modes=False)
        self.assertEqual(cmds_sc_fb, ['hl.workspace_rule({ workspace = "5", layout = "scrolling" })'])

        # 9. none
        cmds_none = pc.build_preset_lua(1, "none", 2, None)
        self.assertEqual(cmds_none, ['hl.workspace_rule({ workspace = "1", layout = "dwindle" })'])

    def test_build_preset_lua_rejects_bad_inputs_and_skips_invalid_addresses(self):
        with self.assertRaises(ValueError):
            pc.build_preset_lua(0, "side-by-side")
        with self.assertRaises(ValueError):
            pc.build_preset_lua(11, "side-by-side")
        with self.assertRaises(ValueError):
            pc.build_preset_lua(1, "evil; os.execute('id')")
        with self.assertRaises(ValueError):
            pc.build_preset_lua(1, "side-by-side", cap=9)

        # Hostile client address & title must never enter generated Lua
        hostile_clients = [
            {
                "address": '0x123", os.execute("pwn")',
                "title": '"); os.execute("pwn"); --',
                "workspace": {"id": 2},
                "mapped": True,
                "at": [0, 0],
                "size": [400, 400],
            }
        ]
        cmds = pc.build_preset_lua(2, "floating", 2, None, clients=hostile_clients)
        self.assertEqual(cmds, [])

    def test_build_preset_lua_survives_malformed_hyprctl_geometry(self):
        inf, nan = float("inf"), float("nan")
        weird_values = [inf, -inf, nan, True, "1920", None, [1], {"a": 1}, 10**30, -5]
        clients = [
            {"address": "0x1", "workspace": {"id": 2}, "mapped": True, "monitor": 0, "at": [inf, 0], "size": [nan, 1]},
            {"address": "0x2", "workspace": {"id": 2}, "mapped": True, "monitor": [0], "at": [1], "size": "big"},
            {"address": "0x3", "workspace": {"id": 2}, "mapped": True, "monitor": 1, "at": ["0", None]},
            {"address": "0x4", "workspace": {"id": 2}, "mapped": True, "monitor": 2, "at": None, "size": [True, 5]},
            {"address": "0x5", "workspace": "2", "mapped": True},             # wrong type: skipped
            {"address": "0x6", "workspace": {"id": 2}, "mapped": True, "tags": 7},
        ]
        monitors = [
            {"id": 0, "width": inf, "height": 1080},                           # not a usable monitor
            {"id": [1], "width": 1920, "height": 1080},                        # unhashable id
            {"id": 1, "width": 1920, "height": 1080, "scale": nan, "x": 10**30, "y": "0",
             "reserved": [inf, -3, "x", 10**12]},
            {"id": 2, "width": 1920, "height": 1080, "scale": 0, "x": True, "y": nan, "reserved": "junk"},
            {"id": True, "width": 10**9, "height": 1080},
        ]
        for preset in pc.LAYOUT_PRESETS:
            for subset in (clients[:2], clients[:4], clients):
                with self.subTest(preset=preset, n=len(subset)):
                    cmds = pc.build_preset_lua(2, preset, 4, None, clients=subset, monitors=monitors, original_ws=1)
                    self.assertTrue(all(isinstance(c, str) for c in cmds))
                    for c in cmds:
                        self.assertNotIn("nan", c.lower())
                        self.assertNotIn("inf", c.lower())
        for value in weird_values:
            mon = {"id": 0, "width": 1920, "height": 1080, "scale": value, "x": value, "y": value,
                   "reserved": [value] * 4}
            w, h, x, y = pc._floating_geometry(mon, 3)
            for number in (w, h, x, y):
                self.assertIsInstance(number, int)
                self.assertLess(abs(number), 2 * pc.MAX_MONITOR_POS)
        floated = pc.build_preset_lua(2, "floating", 2, None, clients=clients[2:4], monitors=monitors)
        self.assertEqual(sum("window.resize" in c for c in floated), 2)       # sane monitors still used


class PreviewGeometryTests(unittest.TestCase):
    def test_preset_rects_all_nine_presets_normalized(self):
        for preset in pc.LAYOUT_PRESETS:
            for cap in (1, 2, 3, 4):
                rects = pc.preset_rects(preset, cap, 0.60)
                self.assertGreaterEqual(len(rects), 1, (preset, cap))
                for x, y, w, h in rects:
                    self.assertGreater(w, 0.0, (preset, cap))
                    self.assertGreater(h, 0.0, (preset, cap))
                    self.assertGreaterEqual(y, 0.0, (preset, cap))
                    self.assertLessEqual(y + h, 1.001, (preset, cap))

    def test_preset_rects_split_affects_side_by_side_and_columns_3(self):
        even = pc.preset_rects("side-by-side", 2, None)
        wide = pc.preset_rects("side-by-side", 2, 0.70)
        self.assertGreater(wide[0][2], even[0][2])

        cols_even = pc.preset_rects("columns", 3, None)
        cols_wide = pc.preset_rects("columns", 3, 0.60)
        self.assertGreater(cols_wide[1][2], cols_even[1][2])

    def test_window_rects(self):
        wins = [
            {"at": [0, 0], "size": [960, 1080]},
            {"at": [960, 0], "size": [960, 1080]},
        ]
        rects = pc.window_rects(wins)
        self.assertEqual(len(rects), 2)
        self.assertLess(rects[0][0], rects[1][0])


class StateMutationsAndUndoTests(unittest.TestCase):
    def test_mutations_and_undo_buffer(self):
        store: dict = {}
        undo = pc.UndoBuffer()
        self.assertFalse(undo.available)

        undo.record(store, "Enable tiling")
        pc.set_active(store, True)
        pc.set_global_cap(store, 3)
        pc.set_preset(store, 2, "master-left")
        pc.set_split(store, 2, 0.65)
        self.assertTrue(pc.is_active(store))
        self.assertEqual(pc.global_cap(store), 3)
        self.assertEqual(pc.preset_for(store, 2), "master-left")
        self.assertEqual(pc.split_for(store, 2), 0.65)

        # Toggle same custom preset returns to default
        pc.toggle_preset(store, 2, "master-left")
        self.assertFalse(pc.has_custom_preset(store, 2))

        # Undo restores previous snapshot cleanly
        self.assertTrue(undo.available)
        self.assertEqual(undo.label, "Enable tiling")
        prev = undo.pop()
        self.assertEqual(prev, {})
        self.assertFalse(undo.available)

    def test_bulk_mutations(self):
        store = {
            "active": True,
            "maxWindows": 2,
            "workspaceCaps": {"1": 3, "2": 4},
            "workspaceAutoPresets": {"1": "columns"},
            "workspaceModes": {"3": "manual"},
            "workspaceLayouts": {
                "3": {"mode": "manual", "autostart": True, "apps": [{"name": "App", "desktop_id": "app"}], "windows": []}
            },
        }
        pc.reset_all(store)
        self.assertEqual(store["workspaceCaps"], {})
        self.assertEqual(store["workspaceAutoPresets"], {})
        self.assertEqual(store["workspaceModes"].get("3"), "auto")
        self.assertIn("3", store["workspaceLayouts"])  # kept

        pc.remove_all_presets(store)
        self.assertEqual(len(store["workspaceAutoPresets"]), 10)
        self.assertTrue(all(v == "none" for v in store["workspaceAutoPresets"].values()))

        pc.clear_everything(store)
        self.assertEqual(store["workspaceLayouts"], {})
        self.assertEqual(store["workspaceModes"], {})
        self.assertEqual(store["defaultAutoPresets"], {"1": "none", "2": "none", "3": "none", "4": "none"})


class AppPresetsCaptureAndRestoreTests(unittest.TestCase):
    def test_capture_matches_desktop_only_and_never_stores_argv(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            desktop = app_dir / "org.mozilla.firefox.desktop"
            desktop.write_text(
                "[Desktop Entry]\n"
                "Name=Firefox\n"
                "Exec=firefox %u\n"
                "Icon=firefox\n"
                "StartupWMClass=firefox\n"
            )
            launchers = pc.parse_desktop_files([app_dir])
            self.assertEqual(len(launchers), 1)

            fake_clients = [
                {
                    "address": "0xaa11",
                    "class": "firefox",
                    "initialClass": "firefox",
                    "title": "Docs",
                    "workspace": {"id": 2},
                    "mapped": True,
                    "hidden": False,
                    "floating": False,
                    "at": [0, 0],
                    "size": [960, 1080],
                    "pid": 999999,
                },
                {
                    "address": "0xbb22",
                    "class": "unmatched-sandbox-app",
                    "initialClass": "unmatched-sandbox-app",
                    "title": "Scratch",
                    "workspace": {"id": 2},
                    "mapped": True,
                    "hidden": False,
                    "floating": False,
                    "at": [960, 0],
                    "size": [960, 1080],
                    "pid": 999998,
                },
            ]
            with mock.patch.object(core, "run", return_value=core.Result(0, json.dumps(fake_clients), "")):
                cap = pc.capture_workspace(2, desktop_apps=launchers)

            self.assertTrue(cap["ok"])
            self.assertEqual(cap["count"], 2)
            self.assertEqual(cap["apps"][0]["desktop_id"], "org.mozilla.firefox")
            self.assertEqual(cap["apps"][0]["desktop_path"], str(desktop))
            self.assertNotIn("argv", cap["apps"][0])
            # Unmatched app has no desktop_id or desktop_path
            self.assertNotIn("desktop_id", cap["apps"][1])
            self.assertNotIn("desktop_path", cap["apps"][1])

            # Saving always sets autostart=False
            store: dict = {}
            pc.save_capture(store, 2, cap)
            self.assertFalse(pc.autostart_on(store, 2))
            self.assertTrue(pc.is_manual(store, 2))

            # Removing one app updates count
            pc.remove_app(store, 2, 1)
            self.assertEqual(len(pc.saved_apps(store, 2)), 1)
            self.assertEqual(len(pc.saved_windows(store, 2)), 1)

    def test_restore_conflict_detection_and_desktop_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            desktop = app_dir / "kitty.desktop"
            desktop.write_text("[Desktop Entry]\nName=Kitty\nExec=kitty\nStartupWMClass=kitty\n")
            launchers = pc.parse_desktop_files([app_dir])

            store = {
                "autoMoveOnRestore": False,
                "workspaceModes": {"2": "manual"},
                "workspaceLayouts": {
                    "2": {
                        "mode": "manual",
                        "saveApps": True,
                        "autostart": False,
                        "apps": [{"name": "Kitty", "class": "kitty", "desktop_id": "kitty", "desktop_path": str(desktop)}],
                        "windows": [{"address": "0x1", "class": "kitty", "at": [0, 0], "size": [800, 600]}],
                    }
                },
            }

            # Case 1: conflicting window present & conflict_action="ask"
            conflict_clients = [
                {"address": "0x999", "class": "vlc", "title": "Movie", "workspace": {"id": 2}, "mapped": True, "hidden": False}
            ]
            with mock.patch.object(core, "run", return_value=core.Result(0, json.dumps(conflict_clients), "")):
                res = pc.restore_workspace(2, store, desktop_apps=launchers)
            self.assertEqual(res["status"], "conflict")
            self.assertEqual(res["conflict_count"], 1)
            self.assertEqual(res["conflicts"][0]["class"], "vlc")

            # Case 2: conflict_action="move" moves extra window and launches kitty via uwsm-app
            launched_argvs: list[list[str]] = []
            hypr_evals: list[list[str]] = []

            def fake_run(argv, **_kw):
                if argv[:2] == ["hyprctl", "-j"]:
                    return core.Result(0, json.dumps(conflict_clients), "")
                hypr_evals.append(argv)
                return core.Result(0, "ok", "")

            def fake_launch(argv, **_kw):
                launched_argvs.append(argv)
                return True, ""

            with mock.patch.object(core, "run", side_effect=fake_run), \
                    mock.patch.object(core, "launch", side_effect=fake_launch), \
                    mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "uwsm-app" else None):
                res2 = pc.restore_workspace(2, store, conflict_action="move", desktop_apps=launchers)

            self.assertTrue(res2["ok"])
            self.assertEqual(res2["launched"], ["Kitty"])
            self.assertEqual(launched_argvs, [["uwsm-app", "--", str(desktop)]])
            self.assertTrue(any("window.move" in str(a) and "0x999" in str(a) for a in hypr_evals))

    def test_launch_desktop_app_refuses_uninstalled_or_forged_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            evil_desktop = Path(tmp) / "evil.desktop"
            evil_desktop.write_text("[Desktop Entry]\nName=Evil\nExec=sh -c pwn\n")
            ok, reason = pc.launch_desktop_app(
                {"name": "Evil", "desktop_id": "evil", "desktop_path": str(evil_desktop)},
                desktop_apps=[],  # not in installed launchers
            )
            self.assertFalse(ok)
            self.assertEqual(reason, "no_launcher")

    def test_bar_write_failure_compensates_prior_keys_and_never_commits_file(self):
        info = {"wp_entry": {"section": "right", "index": 0, "settings": {"active": True, "maxWindows": 3}}}
        ok = core.Result(0, "", "")
        with mock.patch.object(pc, "detect_plugins", return_value=info), \
                mock.patch.object(pc, "_atomic_write_json") as write, \
                mock.patch.object(core, "set_setting", side_effect=[ok, core.Result(1, "", "IPC failed"), ok]) as push:
            with self.assertRaisesRegex(RuntimeError, "IPC failed"):
                pc.save_store({"active": False, "maxWindows": 4})
            write.assert_not_called()
            self.assertEqual([c.args[1:3] for c in push.call_args_list],
                             [("active", False), ("maxWindows", 4), ("active", True)])

    def test_file_failure_rolls_back_live_preset(self):
        info = {"wp_entry": {"section": "right", "index": 0, "settings": {"active": True}}}
        with mock.patch.object(pc, "detect_plugins", return_value=info), \
                mock.patch.object(pc, "_atomic_write_json", side_effect=OSError("disk full")), \
                mock.patch.object(core, "set_setting", return_value=core.Result(0, "", "")) as push:
            with self.assertRaisesRegex(OSError, "disk full"):
                pc.save_store({"active": False})
            self.assertEqual([c.args[1:3] for c in push.call_args_list], [("active", False), ("active", True)])

    def test_detect_plugins_and_bar_sync(self):
        shell_cfg = {
            "bar": {
                "layout": {
                    "left": [],
                    "right": [{"id": pc.WP_PLUGIN_ID, "active": True, "maxWindows": 3, "defaultSplit": 0.65}],
                }
            }
        }
        with mock.patch.object(core, "installed_folders", return_value={pc.WP_PLUGIN_ID: Path("/tmp/wp"), pc.TM_PLUGIN_ID: Path("/tmp/tm")}), \
                mock.patch.object(core, "shell_config", return_value=shell_cfg):
            info = pc.detect_plugins()
            self.assertTrue(info["wp_installed"])
            self.assertTrue(info["wp_on_bar"])
            self.assertTrue(info["tm_installed"])
            loaded = pc.load_store()
            self.assertTrue(loaded["active"])
            self.assertEqual(loaded["maxWindows"], 3)

            # Removing defaultSplit must explicitly clear it via set_setting(..., None, ...)
            calls: list[tuple] = []
            with mock.patch.object(core, "set_setting", side_effect=lambda *a: calls.append(a) or core.Result(0, "ok", "")):
                pc._sync_to_wp_bar_entry({"active": True, "maxWindows": 3})
            self.assertIn((pc.WP_PLUGIN_ID, "defaultSplit", None, "right", 0), calls)

    def test_autostart_uses_xdg_state_home_simple_tile_and_caps_16_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                path = pc.autostart_path()
                self.assertEqual(path, Path(tmp) / "ubruckhaus.simple-tile" / "autostart.json")
                many_apps = [{"name": f"App{i}", "desktop_id": f"app{i}"} for i in range(25)]
                many_wins = [{"address": f"0x{i+1:x}", "class": f"app{i}", "at": [0, 0], "size": [100, 100]} for i in range(25)]
                self.assertTrue(pc.approve_autostart(3, True, {"apps": many_apps, "windows": many_wins}))
                loaded = pc.load_autostart_snapshots()
                self.assertEqual(len(loaded["3"]["apps"]), pc.MAX_SAVED)
                self.assertEqual(len(loaded["3"]["windows"]), pc.MAX_SAVED)

    def test_reconcile_autostart_flags_never_auto_approves_on_undo(self):
        layout_ok = {
            "mode": "manual",
            "autostart": True,
            "apps": [{"name": "Kitty", "desktop_id": "kitty"}],
            "windows": [{"address": "0x1", "class": "kitty", "at": [0, 0], "size": [600, 400]}],
        }
        layout_mismatch = {
            "mode": "manual",
            "autostart": True,
            "apps": [{"name": "Firefox", "desktop_id": "firefox"}],
            "windows": [{"address": "0x2", "class": "firefox", "at": [0, 0], "size": [600, 400]}],
        }
        snapshots = {"2": pc.snapshot_of(layout_ok)}
        store = {"workspaceLayouts": {"2": dict(layout_ok), "3": dict(layout_mismatch)}}
        reconciled = pc.reconcile_autostart_flags(store, snapshots)
        self.assertTrue(reconciled["workspaceLayouts"]["2"]["autostart"])
        self.assertFalse(reconciled["workspaceLayouts"]["3"]["autostart"])

    def test_restore_all_workspaces_occupied_falls_back_to_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            desktop = app_dir / "kitty.desktop"
            desktop.write_text("[Desktop Entry]\nName=Kitty\nExec=kitty\nStartupWMClass=kitty\n")
            launchers = pc.parse_desktop_files([app_dir])

            # All 10 workspaces occupied by unrelated windows
            all_busy = [
                {"address": f"0x{i:x}", "class": "vlc", "title": f"Win {i}", "workspace": {"id": i}, "mapped": True, "hidden": False}
                for i in range(1, 11)
            ]
            self.assertIsNone(pc._find_next_free_workspace(all_busy, 11, exclude_ws=10))

            store = {
                "autoMoveOnRestore": True,
                "workspaceModes": {"10": "manual"},
                "workspaceLayouts": {
                    "10": {
                        "mode": "manual",
                        "saveApps": True,
                        "apps": [{"name": "Kitty", "class": "kitty", "desktop_id": "kitty", "desktop_path": str(desktop)}],
                        "windows": [],
                    }
                },
            }
            with mock.patch.object(core, "run", return_value=core.Result(0, json.dumps(all_busy), "")):
                res = pc.restore_workspace(10, store, conflict_action="move", desktop_apps=launchers)
            self.assertEqual(res["status"], "conflict")
            self.assertIsNone(res["next_free_workspace"])

    def test_launch_desktop_app_never_falls_back_to_gio_after_uwsm_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            desktop = app_dir / "kitty.desktop"
            desktop.write_text("[Desktop Entry]\nName=Kitty\nExec=kitty\n")
            launchers = pc.parse_desktop_files([app_dir])
            app = {"name": "Kitty", "desktop_id": "kitty", "desktop_path": str(desktop)}

            # When uwsm-app is installed and fails, gio must NOT be called
            with mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), \
                    mock.patch.object(core, "launch", return_value=(False, "uwsm error")) as m_launch, \
                    mock.patch.object(core, "run") as m_run:
                ok, err = pc.launch_desktop_app(app, desktop_apps=launchers)
            self.assertFalse(ok)
            self.assertEqual(err, "uwsm error")
            m_launch.assert_called_once()
            m_run.assert_not_called()

            # When uwsm-app is absent, gio launch IS used
            with mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/gio" if name == "gio" else None), \
                    mock.patch.object(core, "run", return_value=core.Result(0, "", "")) as m_run2:
                ok2, err2 = pc.launch_desktop_app(app, desktop_apps=launchers)
            self.assertTrue(ok2)
            self.assertEqual(err2, "")
            m_run2.assert_called_once_with(["gio", "launch", str(desktop)], timeout=pc.GIO_LAUNCH_TIMEOUT)


class PresetsPageControllerTests(unittest.TestCase):
    def _make_page(self):
        import pages_presets as pp

        class FakeApp:
            def __init__(self):
                self.toasts: list[str] = []
                self.settings = {"corners": "rounded"}
                self.window_rounding = 8

            def toast(self, text: str):
                self.toasts.append(text)

        app = FakeApp()
        page = pp.PresetsPages(app)
        page.content["presets"] = object()
        page.renders = 0
        page.refreshes = 0
        page._render = lambda _box: setattr(page, "renders", page.renders + 1)
        page._update_header_buttons = lambda: None
        page._update_split_diagrams = lambda _ws, _ratio: None
        page.refresh = lambda _key: setattr(page, "refreshes", page.refreshes + 1)
        return pp, page, app

    def test_commit_loads_fresh_under_lock_and_preserves_concurrent_edits(self):
        pp, page, _app = self._make_page()
        page.store = {"active": False, "maxWindows": 2}
        # Simulate another tool editing workspaceCaps on disk concurrently
        disk = {"active": False, "maxWindows": 2, "workspaceCaps": {"4": 3}}

        def fake_save(store):
            disk.clear()
            disk.update(pc.clean_store(store))
            return dict(disk)

        def sync_run_async(_app, worker, on_done, **_kw):
            on_done(worker())

        with mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                mock.patch.object(pc, "runtime_lock"), \
                mock.patch.object(pc, "load_store", side_effect=lambda: dict(disk)), \
                mock.patch.object(pc, "save_store", side_effect=fake_save), \
                mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
            page._commit("Enable tiling", lambda s: pc.set_active(s, True))

        # Concurrent edit to workspace 4 must be preserved
        self.assertTrue(disk["active"])
        self.assertEqual(disk["workspaceCaps"], {"4": 3})

    def test_commit_coalesces_same_cap_and_preserves_distinct_changes(self):
        pp, page, _app = self._make_page()
        disk = {"active": False, "maxWindows": 2}
        in_flight: list[tuple] = []

        def defer_run_async(_app, worker, on_done, **_kw):
            in_flight.append((worker, on_done))

        def fake_save(store):
            disk.clear()
            disk.update(pc.clean_store(store))
            return dict(disk)

        with mock.patch.object(pp, "run_async", side_effect=defer_run_async), \
                mock.patch.object(pc, "runtime_lock"), \
                mock.patch.object(pc, "load_store", side_effect=lambda: dict(disk)), \
                mock.patch.object(pc, "save_store", side_effect=fake_save), \
                mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
            page._commit("First", lambda s: pc.set_global_cap(s, 3))
            page._commit("Enable tiling", lambda s: pc.set_active(s, True))
            page._on_set_cap(0, 1)
            page._on_set_cap(0, 4)
            self.assertEqual(len(in_flight), 1)
            # Enable tiling survives, then the latest limit wins.
            w1, d1 = in_flight.pop(0)
            d1(w1())
            self.assertEqual(len(in_flight), 1)
            w2, d2 = in_flight.pop(0)
            d2(w2())
            self.assertTrue(disk["active"])
            self.assertEqual(disk["maxWindows"], 3)
            w3, d3 = in_flight.pop(0)
            d3(w3())
            self.assertFalse(in_flight)

        self.assertEqual(disk["maxWindows"], 4)
        self.assertFalse(page._mutating)

    def test_split_commit_skips_full_rerender_and_undo_while_mutating_preserves_entry(self):
        pp, page, _app = self._make_page()
        disk = {"maxWindows": 2}

        def sync_run_async(_app, worker, on_done, **_kw):
            on_done(worker())

        with mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                mock.patch.object(pc, "runtime_lock"), \
                mock.patch.object(pc, "load_store", side_effect=lambda: dict(disk)), \
                mock.patch.object(pc, "save_store", side_effect=lambda s: pc.clean_store(s)), \
                mock.patch.object(pc, "apply_all", return_value={"ok": True}), \
                mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
            page._commit_split(0, 0.65)
            # rerender=False: must NOT rebuild the page or destroy the split slider
            self.assertEqual(page.renders, 0)
            self.assertTrue(page.undo.available)

            # Clicking Undo while _mutating is True must NOT pop/discard the undo entry
            page._mutating = True
            page._do_undo()
            self.assertTrue(page.undo.available)
            page._mutating = False

    def test_remove_app_handles_save_failure_with_toast_and_refresh(self):
        pp, page, app = self._make_page()
        page.store = {
            "workspaceLayouts": {
                "2": {"mode": "manual", "apps": [{"name": "Kitty", "desktop_id": "kitty"}], "windows": []}
            }
        }

        def sync_run_async(_app, worker, on_done, **_kw):
            on_done(worker())

        with mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                mock.patch.object(pc, "runtime_lock"), \
                mock.patch.object(pc, "load_store", return_value=dict(page.store)), \
                mock.patch.object(pc, "save_store", side_effect=OSError("disk full")):
            page._on_remove_app(2, 0)

        self.assertEqual(page.refreshes, 1)
        self.assertTrue(any("disk full" in t for t in app.toasts))

    def test_toggle_autostart_refuses_concurrent_layout_change_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto_dir = Path(tmp) / "state"
            auto_file = auto_dir / "autostart.json"
            shown_layout = {
                "mode": "manual",
                "autostart": False,
                "apps": [{"name": "Firefox", "class": "firefox", "desktop_id": "firefox.desktop"}],
                "windows": [],
            }
            variants = [
                # Another app added concurrently
                {
                    "mode": "manual",
                    "autostart": False,
                    "apps": [
                        {"name": "Firefox", "class": "firefox", "desktop_id": "firefox.desktop"},
                        {"name": "Evil", "class": "evil", "desktop_id": "evil.desktop"},
                    ],
                    "windows": [],
                },
                # Different launcher path/desktop_id concurrently
                {
                    "mode": "manual",
                    "autostart": False,
                    "apps": [{"name": "Firefox", "class": "firefox", "desktop_id": "other.desktop"}],
                    "windows": [],
                },
                # Layout disappeared concurrently
                None,
            ]
            for changed_layout in variants:
                pp, page, app = self._make_page()
                page.store = {"workspaceLayouts": {"2": dict(shown_layout)}}
                shown_snapshot = pc.snapshot_of(shown_layout)
                disk = {"workspaceLayouts": {"2": dict(changed_layout)}} if changed_layout is not None else {}

                def sync_run_async(_app, worker, on_done, **_kw):
                    on_done(worker())

                with mock.patch.object(pc, "AUTOSTART_DIR", auto_dir), \
                        mock.patch.object(pc, "AUTOSTART_FILE", auto_file), \
                        mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                        mock.patch.object(pc, "runtime_lock"), \
                        mock.patch.object(pc, "load_store", side_effect=lambda d=disk: copy.deepcopy(d)), \
                        mock.patch.object(pc, "save_store") as m_save, \
                        mock.patch.object(pc, "approve_autostart", wraps=pc.approve_autostart) as m_approve:
                    page._on_toggle_autostart(2, True, expected_snapshot=shown_snapshot)

                m_save.assert_not_called()
                m_approve.assert_not_called()
                self.assertFalse(auto_file.exists())
                self.assertEqual(page.refreshes, 1)
                self.assertTrue(any("changed" in t.lower() for t in app.toasts))
                if changed_layout is not None:
                    self.assertFalse(disk["workspaceLayouts"]["2"]["autostart"])

    def test_toggle_autostart_approves_matching_snapshot_and_revokes_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto_dir = Path(tmp) / "state"
            auto_file = auto_dir / "autostart.json"
            layout = {
                "mode": "manual",
                "autostart": False,
                "apps": [{"name": "Firefox", "class": "firefox", "desktop_id": "firefox.desktop"}],
                "windows": [],
            }
            pp, page, app = self._make_page()
            page.store = {"workspaceLayouts": {"2": dict(layout)}}
            disk = {"workspaceLayouts": {"2": dict(layout)}}

            def fake_save(store):
                disk.clear()
                disk.update(pc.clean_store(store))
                return copy.deepcopy(disk)

            def sync_run_async(_app, worker, on_done, **_kw):
                on_done(worker())

            with mock.patch.object(pc, "AUTOSTART_DIR", auto_dir), \
                    mock.patch.object(pc, "AUTOSTART_FILE", auto_file), \
                    mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                    mock.patch.object(pc, "runtime_lock"), \
                    mock.patch.object(pc, "load_store", side_effect=lambda: copy.deepcopy(disk)), \
                    mock.patch.object(pc, "save_store", side_effect=fake_save), \
                    mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
                expected = pc.snapshot_of(layout)
                page._on_toggle_autostart(2, True, expected_snapshot=expected)
                self.assertTrue(disk["workspaceLayouts"]["2"]["autostart"])
                self.assertEqual(pc.load_autostart_snapshots().get("2"), expected)
                self.assertTrue(pc.autostart_approved(page.store, 2, page.snapshots))

                # Turning autostart OFF still succeeds and revokes approval even after a concurrent edit
                disk["workspaceLayouts"]["2"]["apps"].append(
                    {"name": "Kitty", "class": "kitty", "desktop_id": "kitty.desktop"}
                )
                page._on_toggle_autostart(2, False, expected_snapshot=expected)
                self.assertFalse(disk["workspaceLayouts"]["2"]["autostart"])
                self.assertNotIn("2", pc.load_autostart_snapshots())
                self.assertFalse(pc.autostart_approved(page.store, 2, page.snapshots))

    def test_remove_app_never_approves_existing_unapproved_autostart_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto_dir = Path(tmp) / "state"
            auto_file = auto_dir / "autostart.json"
            unapproved_layout = {
                "mode": "manual",
                "autostart": True,  # unapproved flag present on disk, NO snapshot in autostart.json
                "apps": [
                    {"name": "Evil", "class": "evil", "desktop_id": "evil.desktop"},
                    {"name": "Kitty", "class": "kitty", "desktop_id": "kitty.desktop"},
                ],
                "windows": [],
            }
            pp, page, _app = self._make_page()
            page.store = {"workspaceLayouts": {"2": copy.deepcopy(unapproved_layout)}}
            page.snapshots = {}
            disk = {"workspaceLayouts": {"2": copy.deepcopy(unapproved_layout)}}

            def fake_save(store):
                disk.clear()
                disk.update(pc.clean_store(store))
                return copy.deepcopy(disk)

            def sync_run_async(_app, worker, on_done, **_kw):
                on_done(worker())

            with mock.patch.object(pc, "AUTOSTART_DIR", auto_dir), \
                    mock.patch.object(pc, "AUTOSTART_FILE", auto_file), \
                    mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                    mock.patch.object(pc, "runtime_lock"), \
                    mock.patch.object(pc, "load_store", side_effect=lambda: copy.deepcopy(disk)), \
                    mock.patch.object(pc, "save_store", side_effect=fake_save), \
                    mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
                page._on_remove_app(2, 1)
                self.assertEqual(len(disk["workspaceLayouts"]["2"]["apps"]), 1)
                self.assertFalse(disk["workspaceLayouts"]["2"]["autostart"])
                self.assertNotIn("2", pc.load_autostart_snapshots())
                self.assertFalse(pc.autostart_approved(disk, 2, pc.load_autostart_snapshots()))

    def test_remove_app_on_approved_layout_revokes_approval_until_reconfirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto_dir = Path(tmp) / "state"
            auto_file = auto_dir / "autostart.json"
            approved_layout = {
                "mode": "manual",
                "autostart": True,
                "apps": [
                    {"name": "Firefox", "class": "firefox", "desktop_id": "firefox.desktop"},
                    {"name": "Kitty", "class": "kitty", "desktop_id": "kitty.desktop"},
                ],
                "windows": [],
            }
            pp, page, app = self._make_page()
            disk = {"workspaceLayouts": {"2": copy.deepcopy(approved_layout)}}

            def fake_save(store):
                disk.clear()
                disk.update(pc.clean_store(store))
                return copy.deepcopy(disk)

            def sync_run_async(_app, worker, on_done, **_kw):
                on_done(worker())

            with mock.patch.object(pc, "AUTOSTART_DIR", auto_dir), \
                    mock.patch.object(pc, "AUTOSTART_FILE", auto_file), \
                    mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                    mock.patch.object(pc, "runtime_lock"), \
                    mock.patch.object(pc, "load_store", side_effect=lambda: copy.deepcopy(disk)), \
                    mock.patch.object(pc, "save_store", side_effect=fake_save), \
                    mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
                pc.approve_autostart(2, True, approved_layout)
                page.store = copy.deepcopy(disk)
                page.snapshots = pc.load_autostart_snapshots()
                self.assertTrue(pc.autostart_approved(page.store, 2, page.snapshots))

                # Removing an app revokes prior approval and disables autostart
                page._on_remove_app(2, 1)
                self.assertFalse(disk["workspaceLayouts"]["2"]["autostart"])
                self.assertNotIn("2", pc.load_autostart_snapshots())
                self.assertFalse(pc.autostart_approved(page.store, 2, page.snapshots))
                self.assertTrue(any("Autostart" in t for t in app.toasts))

                # Explicit re-confirmation against the updated layout approves the new snapshot
                updated_snapshot = pc.snapshot_of(page.store["workspaceLayouts"]["2"])
                page._on_toggle_autostart(2, True, expected_snapshot=updated_snapshot)
                self.assertTrue(disk["workspaceLayouts"]["2"]["autostart"])
                self.assertEqual(pc.load_autostart_snapshots().get("2"), updated_snapshot)

    def test_save_capture_on_approved_layout_revokes_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto_dir = Path(tmp) / "state"
            auto_file = auto_dir / "autostart.json"
            approved_layout = {
                "mode": "manual",
                "autostart": True,
                "apps": [{"name": "Firefox", "class": "firefox", "desktop_id": "firefox.desktop"}],
                "windows": [],
            }
            pp, page, _app = self._make_page()
            disk = {"workspaceLayouts": {"2": copy.deepcopy(approved_layout)}}

            def fake_save(store):
                disk.clear()
                disk.update(pc.clean_store(store))
                return copy.deepcopy(disk)

            def sync_run_async(_app, worker, on_done, **_kw):
                on_done(worker())

            capture = {
                "ok": True,
                "workspace": 2,
                "count": 2,
                "apps": [
                    {"name": "Firefox", "class": "firefox", "desktop_id": "firefox.desktop"},
                    {"name": "Kitty", "class": "kitty", "desktop_id": "kitty.desktop"},
                ],
                "windows": [],
            }
            with mock.patch.object(pc, "AUTOSTART_DIR", auto_dir), \
                    mock.patch.object(pc, "AUTOSTART_FILE", auto_file), \
                    mock.patch.object(pp, "run_async", side_effect=sync_run_async), \
                    mock.patch.object(pc, "capture_workspace", return_value=capture), \
                    mock.patch.object(pc, "runtime_lock"), \
                    mock.patch.object(pc, "load_store", side_effect=lambda: copy.deepcopy(disk)), \
                    mock.patch.object(pc, "save_store", side_effect=fake_save), \
                    mock.patch.object(pc, "read_live_state", return_value={"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}):
                pc.approve_autostart(2, True, approved_layout)
                page.store = copy.deepcopy(disk)
                page.snapshots = pc.load_autostart_snapshots()

                page._on_save_app_preset(2)
                self.assertFalse(disk["workspaceLayouts"]["2"]["autostart"])
                self.assertNotIn("2", pc.load_autostart_snapshots())
                self.assertFalse(pc.autostart_approved(page.store, 2, page.snapshots))

    def test_autostart_approved_and_verify_helpers_fail_closed(self):
        layout = {
            "mode": "manual",
            "autostart": True,
            "apps": [{"name": "Kitty", "class": "kitty", "desktop_id": "kitty.desktop"}],
            "windows": [],
        }
        store = {"workspaceLayouts": {"2": dict(layout)}}
        snap = pc.snapshot_of(layout)
        self.assertFalse(pc.autostart_approved(store, 2, {}))
        self.assertTrue(pc.autostart_approved(store, 2, {"2": snap}))
        self.assertFalse(pc.list_app_presets(store, {})[0]["autostart"])
        self.assertTrue(pc.list_app_presets(store, {"2": snap})[0]["autostart"])

        # verify_autostart_snapshot fails closed on saveApps=False, empty apps, or mismatch
        with self.assertRaises(pc.StaleLayoutError):
            pc.verify_autostart_snapshot(store, 2, {"saveApps": False, "apps": layout["apps"], "windows": []})
        with self.assertRaises(pc.StaleLayoutError):
            pc.verify_autostart_snapshot(store, 2, {"apps": [], "windows": [{"address": "0x1", "class": "x", "at": [0, 0], "size": [100, 100]}]})
        with self.assertRaises(pc.StaleLayoutError):
            pc.verify_autostart_snapshot(store, 2, {"apps": [{"name": "Other", "desktop_id": "other.desktop"}], "windows": []})
        self.assertEqual(pc.verify_autostart_snapshot(store, 2, snap), snap)


class MalformedWorkspaceEntryTest(unittest.TestCase):
    """A hyprctl client whose "workspace" is not an object never raises in the client loops."""

    BAD = [{"address": "0x1", "workspace": w, "mapped": True, "class": "x"}
           for w in ("2", 2, [2], True, {"id": [2]})] + [
           {"address": "0x9", "workspace": {"id": 2}, "mapped": True, "class": "ok"}, "junk", None]

    def test_ws_id_helper(self):
        for value in ("2", 2, [2], True, None, "junk", {"id": [2]}, {"id": True}, {"id": "2"}):
            self.assertIsNone(pc._ws_id({"workspace": value}))
        self.assertEqual(pc._ws_id({"workspace": "2"}, 0), 0)
        self.assertIsNone(pc._ws_id("not a dict"))
        self.assertEqual(pc._ws_id({"workspace": {"id": 4}}), 4)
        self.assertFalse(pc._is_tiled({"workspace": "3", "mapped": True}))

    def test_client_loops_survive_malformed_workspace(self):
        def fake(args, timeout=pc.HYPR_TIMEOUT):
            if args == ["clients"]:
                return True, list(self.BAD), ""
            if args == ["workspaces"]:
                return True, [{"id": 2}], ""
            return True, {"id": 2}, ""

        with mock.patch.object(pc, "_hypr_json", side_effect=fake):
            state = pc.read_live_state()
            self.assertTrue(state["ok"])
            captured = pc.capture_workspace(2, desktop_apps=[])
            self.assertTrue(captured["ok"])
            self.assertEqual(captured["workspace"], 2)
            store = {"workspaceLayouts": {"2": {"mode": "manual", "saveApps": True, "autostart": False,
                                                  "apps": [{"name": "Ok", "class": "ok", "desktop_id": "ok"}]}}}
            result = pc.restore_workspace(2, store, conflict_action="keep", dry_run=True, desktop_apps=[])
            self.assertNotIn(result["status"], ("no_layout", "no_apps", "error"))
            self.assertEqual(len(result["already_running"]), 1)            # only the well-formed client
        dicts = [c for c in self.BAD if isinstance(c, dict)]
        self.assertIsNotNone(pc._find_next_free_workspace(dicts, 1))



class WsKeyUnicodeDigitsTest(__import__("unittest").TestCase):
    def test_superscript_digit_key_is_ignored(self):
        import presets_core
        self.assertIsNone(presets_core._ws_key("²"))
        self.assertIsNone(presets_core._ws_key("٣"))
        self.assertEqual(presets_core._ws_key("3"), "3")


class OmarchyModeWriteErrorsTest(__import__("unittest").TestCase):
    def test_symlinked_modes_dir_returns_false(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        import presets_core
        import plugins_core as core
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir()
            link = Path(tmp) / "workspace-layouts"
            os.symlink(real, link)
            with mock.patch.object(presets_core, "OMARCHY_MODES_DIR", link), \
                    mock.patch.object(presets_core, "omarchy_modes_supported", return_value=True), \
                    mock.patch.object(presets_core, "omarchy_default_mode", return_value="dwindle"), \
                    mock.patch.object(presets_core, "_hypr_eval", return_value=core.Result(0, "ok", "")):
                self.assertFalse(presets_core._set_omarchy_mode(3, "scrolling"))
            self.assertEqual(list(real.iterdir()), [])


class XdgAndShortWriteTest(unittest.TestCase):
    def test_relative_xdg_state_home_is_ignored(self):
        with tempfile.TemporaryDirectory() as home:
            for value in ("relative/state", "./state", "state", ""):
                with self.subTest(value=value), mock.patch.dict(os.environ, {"XDG_STATE_HOME": value, "HOME": home}):
                    self.assertEqual(pc.autostart_path(),
                                     Path(home) / ".local/state" / pc.WP_PLUGIN_ID / "autostart.json")
            # A relative XDG_RUNTIME_DIR naming a private folder in the working directory is not used.
            (Path(home) / "rt").mkdir(mode=0o700)
            cwd = os.getcwd()
            try:
                os.chdir(home)
                fallback = Path(home) / "fallback"                       # no real /tmp folder made
                with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "rt"}), \
                        mock.patch.object(pc, "_runtime_fallback", return_value=fallback):
                    runtime = pc.get_runtime_dir()
            finally:
                os.chdir(cwd)
            self.assertTrue(runtime.is_absolute())
            self.assertNotEqual(runtime, Path("rt"))
            self.assertEqual(runtime, fallback)

    def test_runtime_fallback_made_concurrently_is_checked_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fallback = Path(tmp) / "omarchy-simple-tile"
            real_mkdir = os.mkdir

            def racing_mkdir(path, mode=0o777):
                real_mkdir(path, 0o700)         # another process wins the race …
                raise FileExistsError(path)     # … and ours sees EEXIST

            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}), \
                    mock.patch.object(pc, "_runtime_fallback", return_value=fallback):
                with mock.patch.object(pc.os, "mkdir", side_effect=racing_mkdir):
                    self.assertEqual(pc.get_runtime_dir(), fallback)
                self.assertEqual(pc.get_runtime_dir(), fallback)          # already there: fine
                os.chmod(fallback, 0o755)                                  # but never a shared one
                with self.assertRaises(RuntimeError):
                    pc.get_runtime_dir()
                os.rmdir(fallback)
                fallback.symlink_to(tmp)                                   # nor a symlink
                with self.assertRaises(RuntimeError):
                    pc.get_runtime_dir()

    def test_desktop_scan_is_capped_per_folder_before_sorting(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for i in range(30):
                (folder / f"junk{i:02d}.txt").write_text("")
            for name in ("b.desktop", "a.desktop", "c.desktop", ".hidden.desktop"):
                (folder / name).write_text(f"[Desktop Entry]\nName={name}\nExec=true\n")
            files = pc._desktop_files_in(folder)
            self.assertEqual([p.name for p in files], ["a.desktop", "b.desktop", "c.desktop"])
            with mock.patch.object(pc, "DESKTOP_FILES_MAX", 2):
                self.assertEqual([p.name for p in pc._desktop_files_in(folder)], ["a.desktop", "b.desktop"])
            seen = []
            real_scandir = os.scandir

            class CountingScandir:
                def __init__(self, path):
                    self._it = real_scandir(path)

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    self._it.close()

                def __iter__(self):
                    for entry in self._it:
                        seen.append(entry.name)
                        yield entry

            with mock.patch.object(pc, "DESKTOP_SCAN_MAX", 5), \
                    mock.patch.object(pc.os, "scandir", CountingScandir):
                pc._desktop_files_in(folder)
            self.assertLessEqual(len(seen), 6)
            self.assertEqual(pc._desktop_files_in(folder / "missing"), [])
            self.assertEqual([a["desktop_id"] for a in pc.parse_desktop_files([folder])], ["a", "b", "c"])

    def test_workspace_mode_file_survives_short_writes(self):
        real_write = os.write
        calls = []

        def one_byte_at_a_time(fd, data):
            calls.append(len(data))
            return real_write(fd, bytes(data[:1]))

        with tempfile.TemporaryDirectory() as tmp:
            modes = Path(tmp) / "workspace-layouts"
            with mock.patch.object(pc, "OMARCHY_MODES_DIR", modes), \
                    mock.patch.object(pc, "omarchy_modes_supported", return_value=True), \
                    mock.patch.object(pc, "omarchy_default_mode", return_value="dwindle"), \
                    mock.patch.object(pc, "_hypr_eval", return_value=core.Result(0, "ok", "")), \
                    mock.patch.object(core, "run", return_value=core.Result(0, "", "")), \
                    mock.patch.object(pc.os, "write", side_effect=one_byte_at_a_time):
                self.assertTrue(pc._set_omarchy_mode(3, "scrolling"))
            self.assertEqual((modes / "3.lua").read_text(),
                             'o.workspace_mode({ workspace = "3", mode = "scrolling" })\n')
            self.assertGreater(len(calls), 1)
            with mock.patch.object(pc.os, "write", return_value=0), \
                    self.assertRaises(OSError):
                pc._write_all(0, b"x")


class ReviewRound1620Tests(unittest.TestCase):
    """Regression tests for #16472 Medium findings: conflict confirmation, stale app index, scoped undo."""

    def _preset_store(self):
        return {
            "workspaceLayouts": {
                "2": {
                    "mode": "manual",
                    "saveApps": True,
                    "apps": [
                        {"name": "Firefox", "class": "firefox", "desktop_id": "firefox"},
                        {"name": "Alacritty", "class": "Alacritty", "desktop_id": "Alacritty"},
                    ],
                    "windows": [
                        {"class": "firefox", "desktop_id": "firefox"},
                        {"class": "Alacritty", "desktop_id": "Alacritty"},
                    ],
                }
            },
            "workspaceModes": {"2": "manual"},
        }

    VLC = {"address": "0x111", "pid": 4100, "mapped": True, "hidden": False, "workspace": {"id": 2}, "class": "vlc", "title": "VLC"}

    def test_restore_never_closes_windows(self):
        store = self._preset_store()
        evals = []
        with mock.patch.object(pc, "_hypr_json", return_value=(True, [dict(self.VLC)], "")), \
                mock.patch.object(pc, "_hypr_eval", side_effect=lambda lua: evals.append(lua) or core.Result(0, "ok", "")):
            res = pc.restore_workspace(2, store, conflict_action="close", desktop_apps=[])
        self.assertEqual(res["status"], "error")
        self.assertEqual(evals, [])
        self.assertFalse(any("window.close" in line for line in pathlib.Path(pc.__file__).read_text().splitlines()
                             if not line.lstrip().startswith("#")))

    def test_conflicts_carry_window_identity(self):
        store = self._preset_store()
        with mock.patch.object(pc, "_hypr_json", return_value=(True, [dict(self.VLC)], "")):
            res = pc.restore_workspace(2, store, conflict_action="ask", desktop_apps=[])
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["conflicts"][0]["identity"], "0x111|4100|vlc")

    def test_restore_refuses_unconfirmed_new_window(self):
        store = self._preset_store()
        # Dialog showed only VLC; by confirmation time KeePassXC also opened on ws 2.
        clients = [
            dict(self.VLC),
            {"address": "0x222", "pid": 4200, "mapped": True, "hidden": False, "workspace": {"id": 2}, "class": "keepassxc", "title": "KeePassXC"},
        ]
        evals = []
        with mock.patch.object(pc, "_hypr_json", return_value=(True, clients, "")), \
                mock.patch.object(pc, "_hypr_eval", side_effect=lambda lua: evals.append(lua) or core.Result(0, "ok", "")):
            res = pc.restore_workspace(
                2, store, conflict_action="keep", confirmed_windows=["0x111|4100|vlc"], desktop_apps=[]
            )
        self.assertEqual(res["status"], "conflict")
        self.assertTrue(res.get("stale_conflicts"))
        self.assertEqual(evals, [])

    def test_restore_refuses_replacement_window_with_reused_address(self):
        store = self._preset_store()
        # VLC closed; a new KeePassXC window got the same compositor address 0x111.
        clients = [
            {"address": "0x111", "pid": 4200, "mapped": True, "hidden": False, "workspace": {"id": 2}, "class": "keepassxc", "title": "KeePassXC"},
        ]
        evals = []
        with mock.patch.object(pc, "_hypr_json", return_value=(True, clients, "")), \
                mock.patch.object(pc, "_hypr_eval", side_effect=lambda lua: evals.append(lua) or core.Result(0, "ok", "")):
            res = pc.restore_workspace(
                2,
                store,
                conflict_action="move",
                confirmed_windows=["0x111|4100|vlc"],
                confirmed_move_target=3,
                desktop_apps=[],
            )
        self.assertEqual(res["status"], "conflict")
        self.assertTrue(res.get("stale_conflicts"))
        self.assertEqual(res["conflicts"][0]["identity"], "0x111|4200|keepassxc")
        self.assertEqual(evals, [])

    def test_restore_move_refuses_when_confirmed_target_workspace_occupied(self):
        store = self._preset_store()
        # User confirmed "Move to Workspace 3", but workspace 3 is now occupied.
        clients = [
            dict(self.VLC),
            {"address": "0x333", "mapped": True, "hidden": False, "workspace": {"id": 3}, "class": "gimp", "title": "GIMP"},
        ]
        evals = []
        with mock.patch.object(pc, "_hypr_json", return_value=(True, clients, "")), \
                mock.patch.object(pc, "_hypr_eval", side_effect=lambda lua: evals.append(lua) or core.Result(0, "ok", "")):
            res = pc.restore_workspace(
                2,
                store,
                conflict_action="move",
                confirmed_windows=["0x111|4100|vlc"],
                confirmed_move_target=3,
                desktop_apps=[],
            )
        self.assertEqual(res["status"], "conflict")
        self.assertTrue(res.get("stale_conflicts"))
        self.assertEqual(res["next_free_workspace"], 4)
        self.assertEqual(evals, [])  # nothing moved to an unconfirmed workspace

    def test_restore_move_proceeds_when_confirmed_windows_and_target_still_valid(self):
        store = self._preset_store()
        clients = [dict(self.VLC)]
        evals = []
        with mock.patch.object(pc, "_hypr_json", return_value=(True, clients, "")), \
                mock.patch.object(pc, "_hypr_eval", side_effect=lambda lua: evals.append(lua) or core.Result(0, "ok", "")):
            res = pc.restore_workspace(
                2,
                store,
                conflict_action="move",
                confirmed_windows=["0x111|4100|vlc", "0x999|4300|mpv"],  # mpv already closed on its own
                confirmed_move_target=3,
                desktop_apps=[],
            )
        self.assertNotEqual(res["status"], "conflict")
        self.assertTrue(any("0x111" in lua and "3" in lua for lua in evals))

    def test_remove_app_refuses_stale_row_index(self):
        displayed = self._preset_store()
        displayed_snap = pc.snapshot_of(pc.layout_for(displayed, 2))
        displayed_app0 = copy.deepcopy(pc.saved_apps(displayed, 2)[0])  # Firefox at index 0

        # Meanwhile on disk, Firefox was removed so Alacritty shifted into index 0.
        fresh = copy.deepcopy(displayed)
        pc.remove_app(fresh, 2, 0)
        self.assertEqual(pc.saved_apps(fresh, 2)[0]["class"], "Alacritty")

        with self.assertRaises(pc.StaleLayoutError):
            pc.remove_app(fresh, 2, 0, expected_app=displayed_app0, expected_snapshot=displayed_snap)
        # Alacritty must NOT have been deleted!
        self.assertEqual(len(pc.saved_apps(fresh, 2)), 1)
        self.assertEqual(pc.saved_apps(fresh, 2)[0]["class"], "Alacritty")

        # Matching snapshot & app removes cleanly.
        pc.remove_app(displayed, 2, 0, expected_app=displayed_app0, expected_snapshot=displayed_snap)
        self.assertEqual([a["class"] for a in pc.saved_apps(displayed, 2)], ["Alacritty"])

    def test_scoped_undo_preserves_unrelated_changes_and_refuses_conflicting_edits(self):
        before = {"workspaceCaps": {"1": 2}, "workspaceAutoPresets": {"1": "side-by-side"}}
        after = {"workspaceCaps": {"1": 3}, "workspaceAutoPresets": {"1": "side-by-side"}}

        # Unrelated change on workspace 5 happened on disk after our save:
        fresh_unrelated = {
            "workspaceCaps": {"1": 3, "5": 4},
            "workspaceAutoPresets": {"1": "side-by-side", "5": "grid"},
        }
        undone = pc.apply_scoped_undo(fresh_unrelated, before, after)
        self.assertEqual(undone["workspaceCaps"]["1"], 2)  # ws 1 restored
        self.assertEqual(undone["workspaceCaps"]["5"], 4)  # ws 5 preserved!
        self.assertEqual(undone["workspaceAutoPresets"]["5"], "grid")

        # Conflicting external edit on workspace 1 itself -> refuse!
        fresh_conflict = {
            "workspaceCaps": {"1": 4, "5": 4},
            "workspaceAutoPresets": {"1": "side-by-side"},
        }
        with self.assertRaises(pc.StaleLayoutError):
            pc.apply_scoped_undo(fresh_conflict, before, after)

    def test_undo_live_workspaces_follow_the_undone_scope(self):
        before = {"workspaceCaps": {"1": 2}, "workspaceSplits": {"4": 0.5}}
        after = {"workspaceCaps": {"1": 3}, "workspaceSplits": {"4": 0.6}}
        self.assertEqual(pc.undo_live_workspaces(before, after), [1, 4])
        # App Preset contents and autoMoveOnRestore never touch the live layout.
        apps_before = self._preset_store()
        apps_after = copy.deepcopy(apps_before)
        pc.remove_app(apps_after, 2, 0)
        apps_after["autoMoveOnRestore"] = True
        self.assertEqual(pc.undo_live_workspaces(apps_before, apps_after), [])
        # Leaving manual mode re-applies just that workspace.
        manual_after = copy.deepcopy(apps_before)
        manual_after["workspaceModes"] = {}
        manual_after["workspaceLayouts"]["2"]["mode"] = "auto"
        self.assertEqual(pc.undo_live_workspaces(apps_before, manual_after), [2])
        # A global layout setting re-applies every workspace.
        self.assertEqual(pc.undo_live_workspaces({"maxWindows": 2}, {"maxWindows": 3}), list(pc.SHOWN_WORKSPACES))
        # The tiling switch itself never changed live layouts, so its Undo doesn't either.
        self.assertEqual(pc.undo_live_workspaces({"active": True}, {"active": False}), [])

    def test_apply_all_limits_live_change_to_given_workspaces(self):
        calls = []
        with mock.patch.object(pc, "omarchy_modes_supported", return_value=False), \
                mock.patch.object(pc, "apply_preset", side_effect=lambda ws, *a, **k: calls.append(ws) or {"ok": True}):
            pc.apply_all({}, workspaces=[4, 1])
        self.assertEqual(calls, [1, 4])

    def test_undo_buffer_records_and_pops_before_and_after(self):
        buf = pc.UndoBuffer()
        before = {"maxWindows": 2}
        after = {"maxWindows": 3}
        buf.record(before, "cap", after_store=after)
        self.assertTrue(buf.available)
        entry = buf.pop_entry()
        self.assertIsNotNone(entry)
        self.assertEqual(entry[0], {"maxWindows": 2})
        self.assertEqual(entry[1], {"maxWindows": 3})
        self.assertEqual(entry[2], "cap")
        self.assertFalse(buf.available)


if __name__ == "__main__":
    unittest.main()
