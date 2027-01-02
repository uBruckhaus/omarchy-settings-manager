"""Translation & UI logic verification tests (no display required)."""

from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import i18n  # noqa: E402
import settings_manager as sm  # noqa: E402
import theme  # noqa: E402

PLACEHOLDER_RE = re.compile(r"\{[0-9]+\}")


def _extract_keys() -> tuple[set[str], set[str]]:
    plain: set[str] = set()
    plural: set[str] = set()
    for py in sorted(ROOT.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if (node.func.id in ("_", "N_") and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)):
                    plain.add(node.args[0].value)
                elif node.func.id == "ngettext" and len(node.args) >= 2:
                    a = node.args[0]
                    if isinstance(a, ast.Constant) and isinstance(a.value, str):
                        plural.add(i18n.PLURAL_PREFIX + a.value)
    return plain, plural


class TranslationCatalogTests(unittest.TestCase):
    def test_all_keys_present_with_matching_placeholders(self):
        plain, plural = _extract_keys()
        self.assertGreater(len(plain), 200)
        for code, _name in i18n.LANGUAGES:
            if code == "en":
                continue
            path = ROOT / "translations" / f"{code}.json"
            self.assertTrue(path.is_file(), f"missing {path}")
            table = i18n._load_tables().get(code, {})   # <code>.json + translations/<code>/*.json
            missing_plain = sorted(k for k in plain if k not in table)
            self.assertEqual(missing_plain, [], f"{code}: missing {len(missing_plain)} keys: {missing_plain[:10]}")
            missing_plural = sorted(k for k in plural if k not in table)
            self.assertEqual(missing_plural, [], f"{code}: missing plural keys: {missing_plural}")
            for k in plain:
                val = table[k]
                self.assertIsInstance(val, str, f"{code}: {k!r} must map to str")
                self.assertEqual(
                    sorted(PLACEHOLDER_RE.findall(k)),
                    sorted(PLACEHOLDER_RE.findall(val)),
                    f"{code}: placeholder mismatch for {k!r} -> {val!r}",
                )


class SidebarAndArgsTests(unittest.TestCase):
    def test_normalize_sidebar_order_validates_dedupes_and_inserts_missing(self):
        default = sm.normalize_sidebar_order(None)
        self.assertEqual(default, list(sm.DEFAULT_SIDEBAR_ORDER))
        # Default order matches Maprisma Settings with Plugins inline and a single separator above Settings.
        self.assertEqual(default[0], "home")
        self.assertEqual(default[1], "system_apps")
        self.assertEqual(default[2], "apps")
        self.assertEqual(default[3], "plugins")
        self.assertNotIn("updates", default)
        self.assertEqual(default[-2:], ["---", "settings"])
        self.assertEqual(default.count("---"), 1)

        messy = ["---", "sound", "sound", "---", "---", "bogus", "updates", "plugins", "---"]
        cleaned = sm.normalize_sidebar_order(messy)
        self.assertNotIn("bogus", cleaned)
        self.assertNotIn("updates", cleaned)
        self.assertNotEqual(cleaned[0], "---")
        self.assertNotEqual(cleaned[-1], "---")
        # No consecutive separators.
        self.assertFalse(any(a == "---" and b == "---" for a, b in zip(cleaned, cleaned[1:])))
        # Every known page appears exactly once, and missing pages are inserted after their predecessor.
        pages = [x for x in cleaned if x != "---"]
        self.assertEqual(len(pages), len(sm.PAGE_KEYS))
        self.assertEqual(set(pages), set(sm.PAGE_KEYS))
        self.assertEqual(cleaned.index("apps"), cleaned.index("system_apps") + 1)
        self.assertEqual(cleaned.index("network"), cleaned.index("plugins") + 1)

    def test_old_sidebar_order_turns_into_groups_on_load(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            with mock.patch.object(sm, "SETTINGS_FILE", settings):
                self.assertIsNone(sm.load_settings()["sidebar_width"])
                groups = sm.load_settings()["sidebar_groups"]
                self.assertEqual([g.topic for g in groups], [t for t, _p in sm.sidebar_core.TOPICS])
                settings.write_text(json.dumps({"sidebar_order": ["sound", "network", "---", "settings", "bogus"]}))
                groups = sm.load_settings()["sidebar_groups"]
                self.assertEqual(len(groups), 2)
                self.assertLess(groups[0].pages.index("sound"), groups[0].pages.index("network"))
                self.assertIn("settings", groups[1].pages)
                self.assertEqual(sorted(p for g in groups for p in g.pages), sorted(sm.PAGE_KEYS))
                # saved groups win over an old order
                settings.write_text(json.dumps({"sidebar_order": ["sound"], "sidebar_groups": [
                    {"name": "Mine", "pages": ["settings"]}], "sidebar_width": 9999}))
                loaded = sm.load_settings()
                self.assertEqual(loaded["sidebar_groups"][0].name, "Mine")
                self.assertIn("settings", loaded["sidebar_groups"][0].pages)
                self.assertEqual(loaded["sidebar_width"], sm.sidebar_core.MAX_WIDTH)
                sm.remove_saved_settings("sidebar_groups", "sidebar_order", "sidebar_width")
                self.assertEqual(json.loads(settings.read_text()), {})

    def test_parse_args_accepts_every_page_aliases_and_rejects_unknown(self):
        for key in sm.PAGE_KEYS:
            self.assertEqual(sm.parse_args(["--page", key])["page"], key)
            self.assertEqual(sm.parse_args([f"--page={key}"])["page"], key)
        upd = sm.parse_args(["--page", "updates"])
        self.assertEqual(upd["page"], "plugins")
        self.assertTrue(upd["check_updates_now"])
        for alias in ("system-apps", "installed-apps", "systemApps"):
            parsed = sm.parse_args(["--page", alias])
            self.assertEqual(parsed["page"], "system_apps")
            self.assertFalse(parsed["check_updates_now"])
        self.assertEqual(sm.parse_args(["--page", "not-a-page"])["page"], "")
        self.assertEqual(sm.parse_args(["--toggle"])["toggle"], True)


class TranslationPartConflictTests(unittest.TestCase):
    def test_no_key_has_different_translations_in_two_files(self):
        """The loader merges <lang>.json and translations/<lang>/*.json into one table, so a key
        translated differently in two files would silently depend on the file order."""
        for code, _name in i18n.LANGUAGES:
            if code == "en":
                continue
            files = [ROOT / "translations" / f"{code}.json", *sorted((ROOT / "translations" / code).glob("*.json"))]
            seen: dict = {}
            for path in files:
                for key, value in json.loads(path.read_text(encoding="utf-8")).items():
                    if key in seen:
                        self.assertEqual(seen[key][1], value, f"{code}: {key!r} differs in {seen[key][0]} and {path.name}")
                    else:
                        seen[key] = (path.name, value)


class MaprismaSectionTests(unittest.TestCase):
    def test_switch_on_by_default_and_detection(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            settings = home / "settings.json"
            with mock.patch.object(Path, "home", return_value=home), \
                    mock.patch.object(sm, "SETTINGS_FILE", settings):
                self.assertTrue(sm.load_settings()["show_maprisma"])
                settings.write_text('{"show_maprisma": false}')
                self.assertFalse(sm.load_settings()["show_maprisma"])
                apps = home / ".local/share/applications"
                apps.mkdir(parents=True)
                (apps / "com.maprisma.Settings.desktop").write_text("[Desktop Entry]\n")
                self.assertTrue(sm.maprisma_installed())
        self.assertEqual(set(sm.MAPRISMA_PAGES), {"apps", "ai"})

    def test_pages_show_only_when_switched_on_and_detected(self):
        class Fake:
            page_hidden = sm.SettingsManager.page_hidden
            sidebar_pages = sm.SettingsManager.sidebar_pages
        groups = sm.sidebar_core.default_groups(sm.PAGE_KEYS)
        for show, found, visible in ((True, True, True), (True, False, False), (False, True, False)):
            fake = Fake()
            fake.settings = {"show_maprisma": show, "show_plugins": False, "sidebar_groups": groups}
            fake._maprisma_found = found
            fake._plugins_found = False
            pages = fake.sidebar_pages()
            self.assertEqual("apps" in pages, visible, (show, found))
            self.assertEqual("ai" in pages, visible, (show, found))
            self.assertIn("system_apps", pages)


class PluginsSectionTests(unittest.TestCase):
    def test_other_plugins_installed_detection(self):
        from unittest import mock
        with mock.patch.object(sm.core, "installed_folders", return_value={}):
            self.assertFalse(sm.other_plugins_installed())
        with mock.patch.object(sm.core, "installed_folders", return_value={sm.core.OWN_ID: Path("/tmp/sm")}):
            self.assertFalse(sm.other_plugins_installed())
        with mock.patch.object(
            sm.core,
            "installed_folders",
            return_value={sm.core.OWN_ID: Path("/tmp/sm"), "ubruckhaus.hue-lights": Path("/tmp/hue")},
        ):
            self.assertTrue(sm.other_plugins_installed())

    def test_plugins_page_hidden_with_show_plugins_setting(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            with mock.patch.object(sm, "SETTINGS_FILE", settings):
                self.assertTrue(sm.load_settings()["show_plugins"])
                settings.write_text('{"show_plugins": false}')
                self.assertFalse(sm.load_settings()["show_plugins"])

        class Fake:
            page_hidden = sm.SettingsManager.page_hidden
            sidebar_pages = sm.SettingsManager.sidebar_pages

        groups = sm.sidebar_core.default_groups(sm.PAGE_KEYS)
        for show, found, visible in ((True, True, True), (True, False, False), (False, True, False), (False, False, False)):
            fake = Fake()
            fake.settings = {"show_maprisma": False, "show_plugins": show, "sidebar_groups": groups}
            fake._maprisma_found = False
            fake._plugins_found = found
            self.assertEqual(fake.page_hidden("plugins"), not visible, (show, found))
            self.assertEqual("plugins" in fake.sidebar_pages(), visible, (show, found))


class VersionWindowSearchAndThemeTests(unittest.TestCase):
    def test_version_matches_manifest(self):
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sm.VERSION, manifest["version"])

    def test_window_size_normalization_and_persistence(self):
        import tempfile
        from unittest import mock
        self.assertIsNone(sm.normalize_window_size(None))
        self.assertIsNone(sm.normalize_window_size([1000]))
        self.assertIsNone(sm.normalize_window_size([True, 800]))
        self.assertIsNone(sm.normalize_window_size(["1080", "780"]))
        self.assertEqual(sm.normalize_window_size([1200, 820]), (1200, 820))
        self.assertEqual(sm.normalize_window_size([200, 200]), sm.WINDOW_MIN_SIZE)
        self.assertEqual(sm.normalize_window_size([9999, 9999]), sm.WINDOW_MAX_SIZE)

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            with mock.patch.object(sm, "SETTINGS_FILE", settings_path):
                self.assertIsNone(sm.load_settings()["window_size"])
                sm.save_setting("window_size", [1240, 860])
                self.assertEqual(sm.load_settings()["window_size"], (1240, 860))

    def test_quick_search_indexes_all_pages_and_keywords(self):
        self.assertEqual(set(sm.PAGE_SEARCH_META), set(sm.PAGE_KEYS))
        all_keys = list(sm.PAGE_KEYS)
        self.assertEqual(len(sm.search_pages("", all_keys)), len(all_keys))
        self.assertEqual(sm.search_pages("DNS", all_keys)[0]["key"], "optimize")
        self.assertEqual(sm.search_pages("BBR", all_keys)[0]["key"], "optimize")
        self.assertEqual(sm.search_pages("HDR", all_keys)[0]["key"], "displays")
        self.assertEqual(sm.search_pages("wallpapers", all_keys)[0]["key"], "wallpaper")
        self.assertEqual(sm.search_pages("shortcuts", all_keys)[0]["key"], "shortcuts")
        self.assertEqual(sm.search_pages("voice", all_keys)[0]["key"], "voice")
        # Hidden pages are excluded when not in visible_keys
        visible_no_plugins = [k for k in all_keys if k != "plugins"]
        self.assertNotIn("plugins", [h["key"] for h in sm.search_pages("plugins", visible_no_plugins)])

    def test_theme_wcag_on_color_and_light_theme_contrast(self):
        self.assertEqual(theme._on_color("#ffffff"), "#111116")
        self.assertEqual(theme._on_color("#f9e2af"), "#111116")
        self.assertEqual(theme._on_color("#000000"), "#ffffff")
        self.assertEqual(theme._on_color("#1e66f5"), "#ffffff")

        light_palette = {
            "background": "#eff1f5",
            "foreground": "#4c4f69",
            "accent": "#1e66f5",
            "selection": "#ccd0da",
            "muted": "#888894",
            "red": "#f04452",
            "yellow": "#f9e2af",
            "green": "#a6e3a1",
        }
        eff = theme.effective_colors(light_palette)
        for key in ("green", "yellow", "red", "muted"):
            self.assertGreaterEqual(
                theme._contrast_ratio(eff[key], light_palette["background"]),
                4.5,
                f"Light theme {key}={eff[key]} failed 4.5:1 contrast",
            )
        rendered_css = theme.css(light_palette)
        self.assertIn("--accent-fg-color: #ffffff;", rendered_css)
        self.assertIn("--warning-fg-color: #ffffff;", rendered_css)

    def test_sidebar_legend_items_complete(self):
        self.assertGreaterEqual(len(sm.SIDEBAR_LEGEND_ITEMS), 5)
        titles = set()
        for icon, title, desc in sm.SIDEBAR_LEGEND_ITEMS:
            self.assertTrue(icon.endswith("-symbolic"), icon)
            self.assertTrue(title.strip())
            self.assertTrue(desc.strip())
            self.assertNotIn(title, titles)
            titles.add(title)

    def test_i18n_lazy_loading_and_phase1_guards(self):
        from unittest import mock

        # Lazy table cache loads only the requested language
        i18n._TABLES.clear()
        self.assertEqual(i18n._table("en"), {})
        self.assertEqual(i18n._TABLES, {})
        de = i18n._table("de")
        self.assertIn("de", i18n._TABLES)
        self.assertNotIn("fr", i18n._TABLES)
        self.assertGreater(len(de), 100)

        # open_folder must not raise NameError (missing os import regression)
        app = sm.SettingsManager.__new__(sm.SettingsManager)
        app.window = None
        app.open_folder("")
        app.open_folder("/nonexistent-omarchy-test-dir-12345")

        # reload() generation guard discards stale completions
        app._reload_gen = 5
        app.data = {"sentinel": True}
        self.assertIs(app.loaded({"sentinel": False}, first=False, gen=4), False)
        self.assertEqual(app.data, {"sentinel": True})

        # set_setting() restores previous in-memory value on OSError
        app.settings = {"corners": "theme"}
        toasts = []
        app.toast = toasts.append
        with mock.patch.object(sm, "save_setting", side_effect=OSError("disk full")):
            app.set_setting("corners", "square")
        self.assertEqual(app.settings["corners"], "theme")
        self.assertEqual(len(toasts), 1)

        # act_update_all() excludes dirty repos and updates behind/incoming on main thread
        app.behind = {"a": 2, "b": 1}
        app.incoming = {"a": ["c1"], "b": ["c2"]}
        app.listed = lambda: [
            {"id": "a", "name": "Dirty", "folderName": "dirty", "installed": True, "dirty": True},
            {"id": "b", "name": "Clean", "folderName": "clean", "installed": True, "dirty": False},
        ]
        jobs = []
        app.job = lambda title, work, done, after=None: jobs.append((title, work, done, after))
        app.offer_shell_restart = lambda _msg: None
        app.act_update_all()
        self.assertEqual(len(jobs), 1)
        with mock.patch.object(sm.core, "update", return_value=sm.core.Result(0)) as upd:
            res = jobs[0][1]()
            upd.assert_called_once_with("clean")
            # Worker thread must not mutate behind/incoming directly
            self.assertEqual(app.behind["b"], 1)
            jobs[0][3](res)
            self.assertEqual(app.behind["b"], 0)
            self.assertNotIn("b", app.incoming)
            self.assertEqual(app.behind["a"], 2)

    def test_search_all_settings_recent_and_home_overview(self):
        import pages_home
        import pages_shortcuts

        all_keys = list(sm.PAGE_KEYS)
        # Empty query puts recent pages first
        recent_hits = sm.search_all("", all_keys, recent_keys=["displays", "theme"])
        self.assertEqual(recent_hits[0]["key"], "displays")
        self.assertEqual(recent_hits[1]["key"], "theme")

        # Setting-level search finds concrete settings by newcomer synonyms
        nat = sm.search_all("trackpad", all_keys)
        self.assertTrue(any(h["kind"] == "setting" and h["key"] == "input" for h in nat))
        dnd = sm.search_all("Do Not Disturb", all_keys)
        self.assertTrue(any(h["kind"] == "setting" and h["key"] == "notifications" for h in dnd))
        ess = sm.search_all("cheat sheet", all_keys)
        self.assertTrue(any(h.get("essentials") and h["key"] == "shortcuts" for h in ess))

        # Everyday preset keeps Day-1 pages visible
        for key in ("home", "shortcuts", "applications", "system_apps"):
            self.assertIn(key, sm.sidebar_core.EVERYDAY_PAGES)

        # Essential shortcut matcher (matches production action_value field)
        self.assertTrue(pages_shortcuts._is_essential_shortcut(
            {"entry_type": "original", "description": "Menu", "action_value": "omarchy-launcher"}
        ))
        self.assertFalse(pages_shortcuts._is_essential_shortcut(
            {"entry_type": "disabled", "description": "App launcher", "action_value": "omarchy-launch"}
        ))

        # Overview snapshot reads production dict shapes from hypr_core and system_core
        from unittest import mock
        with mock.patch.object(pages_home.theme_core, "current_slug", return_value="catppuccin"), \
                mock.patch.object(pages_home.hypr_core, "list_monitors", return_value={
                    "monitors": [{"name": "DP-1", "width": 2560, "height": 1440, "refresh_rate": 144.0, "enabled": True}]
                }), \
                mock.patch.object(pages_home.system_core, "read_power", return_value={"active_profile": "balanced"}):
            snap = pages_home.collect_overview_snapshot()
        self.assertEqual(snap["theme"], "catppuccin")
        self.assertEqual(snap["displays_count"], 1)
        self.assertEqual(snap["primary_display"], "DP-1 · 2560×1440 @ 144 Hz")
        self.assertEqual(snap["power_profile"], "balanced")
        self.assertGreaterEqual(snap["disk_total"], 0)

    def test_phase3_css_transitions_profile_and_nav_history(self):
        # Motion-safe CSS micro-transitions toggle cleanly
        css_on = theme.css(theme.DEFAULTS, 8, animate=True)
        css_off = theme.css(theme.DEFAULTS, 8, animate=False)
        self.assertIn("transition: background-color 140ms", css_on)
        self.assertNotIn("transition:", css_off)

        # Profile export & import validation
        groups = sm.sidebar_core.default_groups(sm.PAGE_KEYS)
        exported = sm.export_profile_dict({
            "corners": "rounded",
            "check_updates": False,
            "screenshot_key": True,
            "show_builtin": True,
            "show_maprisma": True,
            "show_plugins": True,
            "hidden_pages": ["optimize", "bogus"],
            "sidebar_pinned": ["home"],
            "welcome_seen": True,
            "quickstart_dismissed": True,
            "quickstart_done": ["theme"],
            "sidebar_groups": groups,
        })
        self.assertEqual(exported["app"], "omarchy-settings-manager")
        self.assertEqual(exported["hidden_pages"], ["optimize"])
        self.assertTrue(exported["show_builtin"])
        self.assertEqual(exported["sidebar_pinned"], ["home"])
        imported = sm.import_profile_dict(exported)
        self.assertIsNotNone(imported)
        self.assertEqual(imported["corners"], "rounded")
        self.assertEqual(imported["sidebar_pinned"], ["home"])
        self.assertTrue(imported["show_builtin"])
        self.assertEqual(imported["quickstart_done"], ["theme"])
        self.assertIsNone(sm.import_profile_dict({"app": "other"}))
        self.assertIsNone(sm.import_profile_dict("not-a-dict"))

        # Navigation history back/forward
        app = sm.SettingsManager.__new__(sm.SettingsManager)
        app._nav_history = ["home", "theme", "displays"]
        app._nav_index = 2
        visited = []
        app.show_page = lambda key, _from_history=False: visited.append((key, _from_history))
        app.nav_back()
        self.assertEqual(app._nav_index, 1)
        self.assertEqual(visited[-1], ("theme", True))
        app.nav_forward()
        self.assertEqual(app._nav_index, 2)
        self.assertEqual(visited[-1], ("displays", True))

        # Return-path navigation (Overview -> target page -> Back)
        app._return_page = "home"
        app.current_page = lambda: "displays"
        returned = []
        app.show_page = lambda key, **_kw: returned.append(key)
        app.go_back()
        self.assertEqual(app._return_page, "")
        self.assertEqual(returned, ["home"])

        # Apps auto-refresh on focus return after terminal install
        import pages_apps
        refreshed = []
        apps_page = pages_apps.AppsPages.__new__(pages_apps.AppsPages)
        apps_page.app = app
        app.loaded_pages = {"apps", "system_apps"}
        apps_page.refresh = refreshed.append
        apps_page._refresh_on_focus = True
        apps_page.on_window_active()
        self.assertFalse(apps_page._refresh_on_focus)
        self.assertEqual(refreshed, ["apps", "system_apps"])
        apps_page.on_window_active()
        self.assertEqual(refreshed, ["apps", "system_apps"])

        # Every catalog app has a valid Maprisma showcase entry and category
        import apps_core
        cat_ids = {cid for cid, _t, _d in pages_apps.MAPRISMA_CATEGORIES}
        for entry in apps_core.CATALOG:
            self.assertIn(entry["key"], pages_apps.MAPRISMA_SHOWCASE, entry["key"])
            cat, preview_kind, tag, summary, highlights = pages_apps.MAPRISMA_SHOWCASE[entry["key"]]
            self.assertIn(cat, cat_ids)
            self.assertTrue(preview_kind and tag and summary and highlights)


if __name__ == "__main__":
    unittest.main()
