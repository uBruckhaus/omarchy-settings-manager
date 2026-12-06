import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import plugins_core as core  # noqa: E402

CONFIG = {"bar": {"layout": {
    "left": [{"id": "omarchy.menu"}, {"id": "a.one", "size": 3}, "a.two"],
    "centerBegin": [],
    "center": [{"id": "omarchy.clock"}],
    "centerEnd": [{"id": "a.three"}],
    "right": [{"id": "a.one"}, {"id": "omarchy.tray"}],
    "tray": [{"no": "id"}],
}}}


class LayoutTest(unittest.TestCase):
    def test_bar_layout_keeps_order_settings_and_array_index(self):
        layout = core.bar_layout(CONFIG)
        self.assertEqual([e["id"] for e in layout["left"]], ["omarchy.menu", "a.one", "a.two"])
        self.assertEqual(layout["left"][1]["settings"], {"size": 3})
        self.assertEqual(layout["left"][2]["settings"], {})
        self.assertEqual(layout["tray"], [])                      # an entry without id is skipped

    def test_places_of_finds_every_place(self):
        layout = core.bar_layout(CONFIG)
        self.assertEqual(core.places_of(layout, "a.one"), [("left", 1), ("right", 0)])
        self.assertEqual(core.places_of(layout, "nope"), [])

    def test_bad_config_shapes(self):
        for config in ({}, {"bar": []}, {"bar": {"layout": []}}, {"bar": {"layout": {"left": "x"}}}):
            layout = core.bar_layout(config)
            self.assertEqual(set(layout), set(core.SECTIONS))
            self.assertTrue(all(v == [] for v in layout.values()))

    def test_move_step_within_and_across_sections(self):
        layout = core.bar_layout(CONFIG)
        self.assertEqual(core.move_step(layout, "a.one", "left", 1, -1), ("left", 0))
        self.assertEqual(core.move_step(layout, "a.one", "left", 1, 1), ("left", 2))
        # the end of left → the start of centerBegin; the clock box is skipped
        self.assertEqual(core.move_step(layout, "a.two", "left", 2, 1), ("centerBegin", 0))
        self.assertEqual(core.move_step(layout, "a.three", "centerEnd", 0, -1), ("centerBegin", 0))
        self.assertIsNone(core.move_step(layout, "omarchy.menu", "left", 0, -1))
        self.assertIsNone(core.move_step(layout, "omarchy.tray", "right", 1, 1))


class DropTest(unittest.TestCase):
    def test_drop_index(self):
        self.assertIsNone(core.drop_index("left", 2, "left", 2))           # on itself
        self.assertIsNone(core.drop_index("left", 2, "left", 3))           # before its neighbour: same place
        self.assertEqual(core.drop_index("left", 2, "left", 0), 0)
        self.assertEqual(core.drop_index("left", 0, "left", 3), 2)         # one less: it was taken out first
        self.assertEqual(core.drop_index("left", 0, "left", 5), 4)         # at the end of a 5-entry section
        self.assertEqual(core.drop_index("left", 0, "right", 3), 3)


class ValuesTest(unittest.TestCase):
    def test_parse_setting_keeps_the_type(self):
        self.assertIs(core.parse_setting("yes", False), True)
        self.assertEqual(core.parse_setting(" 12 ", 3), 12)
        self.assertEqual(core.parse_setting("1.5", 2.0), 1.5)
        self.assertEqual(core.parse_setting("text", "old"), "text")
        self.assertEqual(core.parse_setting('[1, 2]', []), [1, 2])
        for text, old in (("maybe", True), ("x", 1), ("{}", []), ("[", [])):
            with self.assertRaises(ValueError):
                core.parse_setting(text, old)

    def test_ids_and_repo_urls(self):
        self.assertTrue(core.valid_id("ubruckhaus.wlan-monitor"))
        for bad in ("", "../x", "a/b", "-x", "a..b", None, "x" * 200):
            self.assertFalse(core.valid_id(bad))
        self.assertFalse(core.valid_id("ubruckhaus.test\n"))
        self.assertFalse(core.valid_marketplace_url(core.MARKETPLACE_PLUGIN_URL.format("ubruckhaus.test\n")))
        self.assertEqual(core.repo_web_url("git@github.com:me/repo.git"), "https://github.com/me/repo")
        self.assertEqual(core.repo_web_url("https://github.com/me/repo.git"), "https://github.com/me/repo")
        self.assertEqual(core.repo_web_url("/mnt/Data/Projects/x"), "")

    def test_text_cleans_untrusted_strings(self):
        self.assertEqual(core._text("a\n\x1b[31mb\tc", 50), "a [31mb c")
        self.assertEqual(core._text(5, 10), "")
        self.assertEqual(len(core._text("x" * 99, 10)), 10)


class CommandsTest(unittest.TestCase):
    def test_actions_refuse_bad_input_without_running_anything(self):
        with mock.patch.object(core, "run") as run:
            self.assertFalse(core.put_in_bar("../x").ok)
            self.assertFalse(core.put_in_bar("a.b", "middle").ok)
            self.assertFalse(core.move("a.b", "left", 0, "nowhere", 0).ok)
            self.assertFalse(core.set_setting("a.b", "id", 1, "left", 0).ok)
            self.assertFalse(core.set_setting("a.b", "bad key", 1, "left", 0).ok)
            self.assertFalse(core.remove(core.OWN_ID, core.OWN_ID, True).ok)
            run.assert_not_called()

    def test_ipc_error_text_is_a_failure(self):
        with mock.patch.object(core, "run", return_value=core.Result(0, "could not find widget a.b\n")):
            result = core.move("a.b", "left", 0, "right", 0)
        self.assertFalse(result.ok)
        self.assertIn("could not find", result.err)

    def test_move_sends_the_shell_placement(self):
        with mock.patch.object(core, "run", return_value=core.Result(0, "ok")) as run:
            self.assertTrue(core.move("a.b", "left", 2, "right", 1).ok)
        argv = run.call_args[0][0]
        self.assertEqual(argv[:4], ["omarchy-shell", "shell", "moveBarWidget", "a.b"])
        self.assertEqual(json.loads(argv[4]), {"fromSection": "left", "fromIndex": 2, "section": "right", "index": 1})

    def test_remove_takes_a_renamed_plugin_out_by_id_first(self):
        with mock.patch.object(core, "run", return_value=core.Result(0, "ok")) as run:
            core.remove("super.panel", "super-panel", True)
        commands = [c[0][0][:2] for c in run.call_args_list]
        self.assertEqual(commands, [["omarchy-plugin-disable", "super.panel"], ["omarchy-plugin-remove", "super-panel"]])

    def test_run_times_out_and_reports(self):
        result = core.run(["sleep", "5"], timeout=0.3)
        self.assertIsNone(result.code)
        self.assertIn("timed out", result.err)
        self.assertFalse(core.run(["no-such-program-here"]).ok)

    def test_installed_folders_use_the_manifest_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "super-panel").mkdir()
            (root / "super-panel/manifest.json").write_text('{"id": "super.panel"}')
            (root / "plain").mkdir()
            (root / ".hidden").mkdir()
            with mock.patch.object(core, "PLUGINS_DIR", root):
                folders = core.installed_folders()
        self.assertEqual(sorted(folders), ["plain", "super.panel"])
        self.assertEqual(folders["super.panel"].name, "super-panel")


class HostileTest(unittest.TestCase):
    def test_endless_output_is_capped_and_ended(self):
        result = core.run(["yes", "flood"], timeout=10, max_bytes=100_000)
        self.assertIsNone(result.code)
        self.assertLessEqual(len(result.out), 100_000)
        self.assertIn("too long", result.err)

    def test_endless_stderr_is_capped_too(self):
        result = core.run(["sh", "-c", "yes x >&2"], timeout=10, max_bytes=50_000)
        self.assertIsNone(result.code)
        self.assertLessEqual(len(result.err), 50_000 + 40)

    def test_slow_trickle_meets_one_deadline(self):
        import time as _t
        start = _t.monotonic()
        result = core.run(["sh", "-c", "while :; do echo .; sleep 0.1; done"], timeout=0.8)
        self.assertLess(_t.monotonic() - start, 5)
        self.assertIsNone(result.code)
        self.assertIn("timed out", result.err)

    def test_write_private_json_never_follows_a_planted_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("keep")
            target = root / "settings.json"
            # a guessable temp name pointing elsewhere must not be used
            (root / ".settings.json.1234.tmp").symlink_to(victim)
            core.write_private_json(target, {"a": 1})
            self.assertEqual(victim.read_text(), "keep")
            self.assertEqual(json.loads(target.read_text()), {"a": 1})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(p.name for p in root.iterdir()), [".settings.json.1234.tmp", "settings.json", "victim.txt"])

    def test_clipboard_read_is_capped(self):
        with mock.patch.object(core, "run", return_value=core.Result(None, "x" * 10, "\n(output too long; stopped)")) as run:
            self.assertIsNone(core.clipboard_text())
        self.assertEqual(run.call_args.kwargs["max_bytes"], core.MAX_PASTE)
        with mock.patch.object(core, "run", return_value=core.Result(1, "", "Nothing is copied")):
            self.assertEqual(core.clipboard_text(), "")
        with mock.patch.object(core, "run", return_value=core.Result(0, "a\x1b[31mb\tc\n")):
            self.assertEqual(core.clipboard_text(), "a[31mb\tc")

    def test_git_never_runs_repo_configured_programs(self):
        with mock.patch.object(core, "run", return_value=core.Result(0, "")) as run, tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            core.git_facts(Path(tmp))
            core.behind_count(Path(tmp))
        for call in run.call_args_list:
            argv = call[0][0]
            self.assertEqual(argv[:5], ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"])


class RoundOneTest(unittest.TestCase):
    def test_fifo_manifest_does_not_block(self):
        import os as _os, time as _t
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "manifest.json"
            _os.mkfifo(fifo)
            start = _t.monotonic()
            self.assertIsNone(core.read_json_file(fifo))
            self.assertLess(_t.monotonic() - start, 1)

    def test_child_ignoring_term_is_killed(self):
        import os as _os, time as _t
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "pid"
            script = f"sh -c 'trap \"\" TERM; echo $$ > {pidfile}; while :; do sleep 0.1; done' & sleep 30"
            core.run(["sh", "-c", script], timeout=0.8)
            pid = int(pidfile.read_text())
            _t.sleep(0.3)
            with self.assertRaises(ProcessLookupError):
                _os.kill(pid, 0)

    def test_fetch_only_from_https_origins(self):
        for remote in ("ext::sh -c touch% /tmp/x", "file:///etc", "git@github.com:a/b.git", "ssh://host/x", "https://h/x y"):
            with mock.patch.object(core, "run", return_value=core.Result(0, remote + "\n")) as run, tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / ".git").mkdir()
                self.assertIsNone(core.behind_count(Path(tmp)))
            self.assertFalse(any("fetch" in c[0][0] for c in run.call_args_list), remote)

    def test_git_restricts_transports_and_helpers(self):
        for option in ("protocol.allow=never", "protocol.https.allow=always", "credential.helper=", "core.askPass="):
            self.assertIn(option, core.GIT)

    def test_dirty_check_does_not_use_status(self):
        with mock.patch.object(core, "run", return_value=core.Result(0, "")) as run, tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            core.git_facts(Path(tmp))
        self.assertFalse(any("status" in c[0][0] for c in run.call_args_list))

class RoundTwoTest(unittest.TestCase):
    def test_deeply_nested_json_is_invalid_not_a_crash(self):
        deep = "[" * 200_000 + "]" * 200_000
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_text(deep)
            self.assertIsNone(core.read_json_file(path, 1024 * 1024))
        with mock.patch.object(core, "run", return_value=core.Result(0, deep)):
            self.assertIsNone(core.shell_plugins())
        with self.assertRaises(ValueError):
            core.parse_setting(deep, [])

    def test_changed_layout_is_not_acted_on(self):
        shown = {"left": [{"id": "a.b", "index": 0, "settings": {}}]}
        now = {"bar": {"layout": {"left": [{"id": "x.y"}, {"id": "a.b"}]}}}
        with mock.patch.object(core, "live_shell_config", return_value=now), \
                mock.patch.object(core, "shell_call") as call:
            self.assertFalse(core.move("a.b", "left", 0, "right", 0, shown).ok)
            self.assertFalse(core.set_setting("a.b", "k", 1, "left", 0, shown).ok)
            call.assert_not_called()
        same = {"bar": {"layout": {"left": [{"id": "a.b"}]}}}
        with mock.patch.object(core, "live_shell_config", return_value=same), \
                mock.patch.object(core, "shell_call", return_value=core.Result(0, "ok")) as call:
            self.assertTrue(core.move("a.b", "left", 0, "right", 0, shown).ok)
            call.assert_called_once()

    def test_theme_fifo_does_not_block(self):
        import os as _os, time as _t
        import theme
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "colors.toml"
            _os.mkfifo(fifo)
            start = _t.monotonic()
            self.assertEqual(theme.read_colors(fifo), theme.DEFAULTS)
            self.assertLess(_t.monotonic() - start, 1)


class RoundThreeTest(unittest.TestCase):
    def test_no_shell_answer_means_no_change(self):
        shown = {"left": [{"id": "a.b", "index": 0, "settings": {}}]}
        with mock.patch.object(core, "shell_call", return_value=core.Result(1, "", "no shell")) as call, \
                mock.patch.object(core, "read_json_file", return_value={"bar": {"layout": {"left": [{"id": "a.b"}]}}}):
            result = core.move("a.b", "left", 0, "right", 0, shown)
        self.assertFalse(result.ok)
        self.assertIn("doesn't answer", result.err)
        self.assertEqual([c[0][0] for c in call.call_args_list], ["listShellConfig"])

    def test_extreme_commit_time_is_dropped(self):
        def fake(argv, **_kw):
            if "log" in argv:
                return core.Result(0, "99999999999999999999\n")
            return core.Result(0, "")
        with mock.patch.object(core, "run", side_effect=fake), tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            self.assertEqual(core.git_facts(Path(tmp))["committed"], 0)


class RoundFourTest(unittest.TestCase):
    def test_language_setting_survives_bad_files(self):
        import os as _os, time as _t
        import i18n
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            old = i18n.SETTINGS_FILE
            try:
                i18n.SETTINGS_FILE = path
                for bad in ('{"language": []}', '{"language": {}}', '[1]', "[" * 100000):
                    path.write_text(bad)
                    self.assertEqual(i18n.language_setting(), "auto")
                path.unlink()
                _os.mkfifo(path)
                start = _t.monotonic()
                self.assertEqual(i18n.language_setting(), "auto")
                self.assertLess(_t.monotonic() - start, 1)
                path.unlink()
                i18n.save_language("de")
                self.assertEqual(json.loads(path.read_text()), {"language": "de"})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            finally:
                i18n.SETTINGS_FILE = old
                i18n._lang = None

class RoundFiveTest(unittest.TestCase):
    def test_private_writes_refuse_unsafe_folders(self):
        import os as _os
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "shared"
            shared.mkdir()
            _os.chmod(shared, 0o777)
            with self.assertRaises(PermissionError):
                core.write_private_json(shared / "settings.json", {})
            real = Path(tmp) / "real"
            real.mkdir(mode=0o700)
            link = Path(tmp) / "link"
            link.symlink_to(real)
            with self.assertRaises(OSError):
                core.write_private_json(link / "settings.json", {})
            self.assertEqual(list(real.iterdir()), [])
            core.write_private_json(real / "settings.json", {"a": 1})
            self.assertEqual([p.name for p in real.iterdir()], ["settings.json"])


class RoundSixTest(unittest.TestCase):
    def test_incoming_log_has_a_display_budget(self):
        long = "\n".join(f"abc{i} " + "x" * 5000 for i in range(30))
        with mock.patch.object(core, "run", return_value=core.Result(0, long)) as run:
            text = core.incoming_log(Path("/nonexistent"))
        self.assertLessEqual(len(text), core.MAX_LOG + 2)
        self.assertTrue(all(len(line) <= core.MAX_LOG_LINE for line in text.splitlines()))
        self.assertEqual(run.call_args.kwargs["max_bytes"], 64 * 1024)


class XdgTest(unittest.TestCase):
    def test_relative_xdg_values_are_ignored(self):
        import os
        import icons_core as ic
        default = Path("/home/someone/.local/state")
        for value, want in (("/abs/state", Path("/abs/state")), ("rel/state", default), ("./x", default),
                            ("", default)):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"XDG_STATE_HOME": value}):
                self.assertEqual(core.xdg_home("XDG_STATE_HOME", default), want)
        with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": "rel:/usr/share::./x:/opt/share"}):
            self.assertEqual(core.xdg_dirs("XDG_DATA_DIRS", ["/d"]), [Path("/usr/share"), Path("/opt/share")])
        with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": "rel:./x"}):
            self.assertEqual(core.xdg_dirs("XDG_DATA_DIRS", ["/d"]), [Path("/d")])
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "rel/share", "XDG_DATA_DIRS": "rel"}):
            self.assertTrue(all(p.is_absolute() for p in ic.icon_base_dirs()))


def _gh_repo(name: str, **over) -> dict:
    item = {
        "name": name,
        "full_name": f"uBruckhaus/{name}",
        "owner": {"login": "uBruckhaus"},
        "private": False,
        "visibility": "public",
        "archived": False,
        "fork": False,
        "disabled": False,
        "is_template": False,
        "size": 1024,
        "description": f"Description for {name}",
    }
    item.update(over)
    return item


class PluginDiscoveryTest(unittest.TestCase):
    def setUp(self):
        core._discovery_cache = None

    def tearDown(self):
        core._discovery_cache = None

    def test_format_plugin_name_strips_prefixes_and_uppercases_acronyms(self):
        cases = (
            ("ubruckhaus.ai-monitor", "", "AI Monitor"),
            ("", "omarchy-ai-monitor", "AI Monitor"),
            ("ubruckhaus.wlan-monitor", "", "WLAN Monitor"),
            ("ubruckhaus.llm-usage", "", "LLM Usage"),
            ("ubruckhaus.hdr-ui-mcp", "", "HDR UI MCP"),
            ("ubruckhaus.cli-tts-pdf", "", "CLI TTS PDF"),
            ("ubruckhaus.earth-radio-map", "omarchy-earth-radio-map", "Earth Radio Map"),
        )
        for pid, repo, want in cases:
            with self.subTest(pid=pid, repo=repo):
                self.assertEqual(core.format_plugin_name(pid, repo), want)

    def test_parse_marketplace_registry_only_allows_ubruckhaus(self):
        registry = {
            "retiredPluginIds": ["ubruckhaus.hue-lights"],
            "sources": [
                {
                    "repo": "https://github.com/uBruckhaus/omarchy-wlan-monitor",
                    "listedAt": "2026-10-10T11:51:33.649Z",
                    "plugins": {
                        "ubruckhaus.wlan-monitor": {
                            "category": "Network",
                            "tags": ["wifi", "bar"],
                        }
                    },
                },
                {
                    "repo": "https://github.com/ubruckhaus/omarchy-llm-usage.git",
                    "addedAt": "2026-10-04",
                    "plugins": {
                        "ubruckhaus.llm-usage": {
                            "category": "System",
                            "tags": ["llm"],
                        }
                    },
                },
                {
                    "repo": "https://github.com/UBRUCKHAUS/omarchy-lights/",
                    "plugins": {
                        "ubruckhaus.lights": {"category": "Home", "tags": []},
                        "ubruckhaus.hue-lights": {"category": "Home", "tags": []},
                    },
                },
                # Other authors & hostile URLs: MUST be strictly ignored
                {
                    "repo": "https://github.com/someoneelse/omarchy-other",
                    "plugins": {"someoneelse.other": {"category": "Other"}},
                },
                {
                    "repo": "https://github.com/uBruckhaus-evil/omarchy-fake",
                    "plugins": {"evil.fake": {"category": "Other"}},
                },
                {
                    "repo": "https://github.com/maprisma/omarchy-maprisma",
                    "plugins": {"maprisma.launcher": {"category": "Other"}},
                },
                {
                    "repo": "http://github.com/uBruckhaus/omarchy-insecure",
                    "plugins": {"ubruckhaus.insecure": {"category": "Other"}},
                },
                {
                    "repo": "https://evil.example/uBruckhaus/omarchy-spoof",
                    "plugins": {"ubruckhaus.spoof": {"category": "Other"}},
                },
                {
                    "repo": "https://github.com/uBruckhaus/../escape",
                    "plugins": {"ubruckhaus.escape": {"category": "Other"}},
                },
                {
                    "repo": "https://github.com/uBruckhaus/omarchy-bad-id",
                    "plugins": {"../bad": {"category": "Other"}},
                },
                "not-a-dict",
            ],
        }
        parsed = core.parse_marketplace_registry(registry)
        self.assertEqual([p["id"] for p in parsed], [
            "ubruckhaus.lights",
            "ubruckhaus.llm-usage",
            "ubruckhaus.wlan-monitor",
        ])
        self.assertEqual([p["name"] for p in parsed], [
            "Lights",
            "LLM Usage",
            "WLAN Monitor",
        ])
        wlan = next(p for p in parsed if p["id"] == "ubruckhaus.wlan-monitor")
        self.assertEqual(wlan["repo"], "uBruckhaus/omarchy-wlan-monitor")
        self.assertEqual(wlan["marketplaceUrl"], "https://plugins.omarchy.org/plugin.html?id=ubruckhaus.wlan-monitor")
        self.assertEqual(wlan["githubUrl"], "https://github.com/uBruckhaus/omarchy-wlan-monitor")
        self.assertEqual(wlan["installCommand"], "omarchy plugin add https://github.com/uBruckhaus/omarchy-wlan-monitor.git")
        self.assertEqual(wlan["category"], "Network")
        self.assertEqual(wlan["tags"], ["wifi", "bar"])
        self.assertTrue(wlan["onMarketplace"])

        # Malformed top-level shapes -> None
        self.assertIsNone(core.parse_marketplace_registry([]))
        self.assertIsNone(core.parse_marketplace_registry({"sources": "bad"}))

    def test_parse_author_repos_filters_strictly_and_sanitizes(self):
        hostile_desc = "\x1b[31m<b>Evil</b> & <i>tag</i>\n\t\x00" + "A" * 300
        payload = [
            _gh_repo("omarchy-ai-monitor", description=hostile_desc),
            _gh_repo("omarchy-wlan-monitor", description="Wi-Fi widget"),
            # Non-plugins & non-omarchy repos
            _gh_repo("omarchy-plugin-i18n"),
            _gh_repo("omarchy-maprisma"),
            _gh_repo("omarchy-maprisma-launcher"),
            _gh_repo("omarchy-"),
            _gh_repo("Asterism"),
            _gh_repo("maprisma-notes"),
            # Not public / not ready / wrong owner / invalid names
            _gh_repo("omarchy-secret", private=True),
            _gh_repo("omarchy-internal", visibility="internal"),
            _gh_repo("omarchy-old", archived=True),
            _gh_repo("omarchy-fork", fork=True),
            _gh_repo("omarchy-disabled", disabled=True),
            _gh_repo("omarchy-tmpl", is_template=True),
            _gh_repo("omarchy-empty", size=0),
            _gh_repo("omarchy-boolsize", size=True),
            _gh_repo("omarchy-foreign", owner={"login": "evil"}, full_name="evil/omarchy-foreign"),
            _gh_repo("omarchy-spoof", full_name="evil/omarchy-spoof"),
            _gh_repo("omarchy-../bad"),
            "not-a-dict",
        ]
        parsed = core.parse_author_repos(payload)
        self.assertEqual([r["repoName"] for r in parsed], ["omarchy-ai-monitor", "omarchy-wlan-monitor"])
        ai_desc = parsed[0]["description"]
        self.assertNotIn("\x1b", ai_desc)
        self.assertNotIn("\n", ai_desc)
        self.assertNotIn("\x00", ai_desc)
        self.assertLessEqual(len(ai_desc), 240)
        import ui_helpers
        escaped = ui_helpers.escape(ai_desc)
        self.assertNotIn("<b>", escaped)
        self.assertIn("&lt;b&gt;Evil&lt;/b&gt; &amp; &lt;i&gt;tag&lt;/i&gt;", escaped)
        self.assertIsNone(core.parse_author_repos({"message": "API rate limit exceeded"}))

    def test_merge_and_filter_exclude_installed_by_id_and_repo_slug_and_reject_hostile(self):
        registry = core.parse_marketplace_registry({
            "sources": [
                {
                    "repo": "https://github.com/uBruckhaus/omarchy-wlan-monitor",
                    "plugins": {"ubruckhaus.wlan-monitor": {"category": "Network", "tags": ["wifi"]}},
                },
                {
                    "repo": "https://github.com/uBruckhaus/omarchy-lights",
                    "plugins": {"ubruckhaus.lights": {"category": "Home", "tags": ["hue"]}},
                },
                {
                    "repo": "https://github.com/uBruckhaus/omarchy-settings-manager",
                    "plugins": {"ubruckhaus.settings-manager": {"category": "System"}},
                },
                {
                    "repo": "https://github.com/uBruckhaus/omarchy-chords",
                    "plugins": {"ubruckhaus.chords": {"category": "Audio"}},
                },
            ]
        })
        gh = core.parse_author_repos([
            _gh_repo("omarchy-wlan-monitor", description="Wi-Fi monitor description"),
            _gh_repo("omarchy-ai-monitor", description="AI diary plugin"),
            _gh_repo("omarchy-chords", description="Chords helper"),
        ])
        merged = core.merge_discovered_plugins(registry, gh)
        by_id = {p["id"]: p for p in merged}
        # Registry entry enriched with GitHub description
        self.assertEqual(by_id["ubruckhaus.wlan-monitor"]["description"], "Wi-Fi monitor description")
        self.assertTrue(by_id["ubruckhaus.wlan-monitor"]["onMarketplace"])
        # GitHub-only repo listed without marketplaceUrl
        self.assertIn("ubruckhaus.ai-monitor", by_id)
        self.assertFalse(by_id["ubruckhaus.ai-monitor"]["onMarketplace"])
        self.assertEqual(by_id["ubruckhaus.ai-monitor"]["marketplaceUrl"], "")
        self.assertEqual(by_id["ubruckhaus.ai-monitor"]["name"], "AI Monitor")

        # Exclude installed by plugin_id (wlan-monitor), by git remote slug (lights via SSH remote under a different id),
        # and OWN_ID (settings-manager always excluded), plus reject forged/hostile rows!
        installed = [
            {"id": "ubruckhaus.wlan-monitor", "installed": True, "folderName": "wlan-monitor", "remote": ""},
            {"id": "custom.local-lights", "installed": True, "folderName": "my-lights",
             "remote": "git@github.com:uBruckhaus/omarchy-lights.git"},
        ]
        hostile = [
            {
                "id": "evil.plugin",
                "name": "Evil",
                "repo": "evil/omarchy-evil",
                "repoName": "omarchy-evil",
                "githubUrl": "https://github.com/evil/omarchy-evil",
                "marketplaceUrl": "",
                "installCommand": "omarchy plugin add https://github.com/evil/omarchy-evil.git",
                "onMarketplace": False,
            },
            {
                "id": "ubruckhaus.bad-cmd",
                "name": "Bad Cmd",
                "repo": "uBruckhaus/omarchy-bad-cmd",
                "repoName": "omarchy-bad-cmd",
                "githubUrl": "https://github.com/uBruckhaus/omarchy-bad-cmd",
                "marketplaceUrl": "",
                "installCommand": "rm -rf /",
                "onMarketplace": False,
            },
            {
                "id": "ubruckhaus.bad-mp",
                "name": "Bad MP",
                "repo": "uBruckhaus/omarchy-bad-mp",
                "repoName": "omarchy-bad-mp",
                "githubUrl": "https://github.com/uBruckhaus/omarchy-bad-mp",
                "marketplaceUrl": "https://evil.example/plugin",
                "installCommand": "omarchy plugin add https://github.com/uBruckhaus/omarchy-bad-mp.git",
                "onMarketplace": True,
            },
        ]
        kept = core.filter_discovered_plugins([*merged, *hostile], installed)
        self.assertEqual([p["id"] for p in kept], ["ubruckhaus.ai-monitor", "ubruckhaus.chords"])

        # Also test installed_plugins=None path using installed_folders(), shell_plugins(), and git_facts()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chords_dir = root / "custom-chords"
            chords_dir.mkdir()
            (chords_dir / "manifest.json").write_text('{"id": "custom.chords"}')
            with mock.patch.object(core, "PLUGINS_DIR", root), \
                    mock.patch.object(core, "git_facts", return_value={"remote": "https://github.com/uBruckhaus/omarchy-chords.git"}), \
                    mock.patch.object(core, "shell_plugins", return_value=[{"id": "ubruckhaus.ai-monitor", "firstParty": False}]):
                kept_local = core.filter_discovered_plugins(merged)
        self.assertEqual([p["id"] for p in kept_local], ["ubruckhaus.lights", "ubruckhaus.wlan-monitor"])

    def test_discover_author_plugins_https_args_caching_and_offline_handling(self):
        reg_json = json.dumps({
            "retiredPluginIds": ["ubruckhaus.hue-lights"],
            "sources": [{
                "repo": "https://github.com/uBruckhaus/omarchy-chords",
                "plugins": {"ubruckhaus.chords": {"category": "Audio", "tags": ["music"]}},
            }]
        })
        gh_json = json.dumps([
            _gh_repo("omarchy-chords", description="Chords"),
            _gh_repo("omarchy-hue-lights", description="Retired plugin must not reappear"),
        ])

        calls = []

        def fake_run(argv, **_kw):
            calls.append(argv)
            url = argv[-1]
            if url == core.MARKETPLACE_REGISTRY_URL:
                return core.Result(0, reg_json)
            if url == core.AUTHOR_REPOS_URL:
                return core.Result(0, gh_json)
            return core.Result(1, "", "unexpected url")

        with mock.patch.object(core.shutil, "which", return_value="/usr/bin/curl"), \
                mock.patch.object(core, "run", side_effect=fake_run):
            # Disallowed URL is rejected without invoking curl
            self.assertIsNone(core._https_get_json("https://evil.example/registry.json", 1024))
            self.assertEqual(calls, [])

            first = core.discover_author_plugins()
            second = core.discover_author_plugins()
            self.assertEqual(first, second)
            self.assertEqual([p["id"] for p in first], ["ubruckhaus.chords"])
            self.assertEqual(len(calls), 2)
            for argv in calls:
                self.assertEqual(argv[:2], ["curl", "-q"])
                self.assertIn("--proto", argv)
                self.assertEqual(argv[argv.index("--proto") + 1], "=https")
                self.assertIn("--proto-redir", argv)
                self.assertEqual(argv[argv.index("--proto-redir") + 1], "=https")
                self.assertIn("--max-redirs", argv)
                self.assertIn("--connect-timeout", argv)
                self.assertIn("--max-time", argv)
                self.assertIn("--max-filesize", argv)

            # Offline failure -> None and briefly negative-cached
            core._discovery_cache = None
            calls.clear()
            with mock.patch.object(core, "run", return_value=core.Result(6, "", "Could not resolve host")) as fail_run:
                self.assertIsNone(core.discover_author_plugins())
                after_fail = fail_run.call_count
                self.assertEqual(after_fail, 2)
                self.assertIsNone(core.discover_author_plugins())
                self.assertEqual(fail_run.call_count, after_fail)

            # Malformed & deeply nested JSON -> None safely
            core._discovery_cache = None
            with mock.patch.object(core, "run", return_value=core.Result(0, "{broken")):
                self.assertIsNone(core.discover_author_plugins())
            core._discovery_cache = None
            with mock.patch.object(core, "run", return_value=core.Result(0, "[" * 100000)):
                self.assertIsNone(core.discover_author_plugins())

        # Missing curl -> None without calling run
        core._discovery_cache = None
        with mock.patch.object(core.shutil, "which", return_value=None), \
                mock.patch.object(core, "run") as run_mock:
            self.assertIsNone(core.discover_author_plugins())
            run_mock.assert_not_called()

    def test_safe_action_validators_reject_injection(self):
        self.assertEqual(
            core.plugin_install_command("omarchy-ai-monitor"),
            "omarchy plugin add https://github.com/uBruckhaus/omarchy-ai-monitor.git",
        )
        for bad in ("", "../evil", "a;rm -rf /", "a b", "a..b", "-flag"):
            self.assertEqual(core.plugin_install_command(bad), "")
        self.assertTrue(core.valid_marketplace_url("https://plugins.omarchy.org/plugin.html?id=ubruckhaus.lights"))
        self.assertFalse(core.valid_marketplace_url("https://plugins.omarchy.org/plugin.html?id=../evil"))
        self.assertFalse(core.valid_marketplace_url("javascript:alert(1)"))
        self.assertTrue(core.valid_author_github_url("https://github.com/uBruckhaus/omarchy-lights"))
        self.assertFalse(core.valid_author_github_url("https://github.com/other/omarchy-lights"))
        self.assertFalse(core.valid_author_github_url("https://github.com/uBruckhaus/omarchy-lights?x=1"))


if __name__ == "__main__":
    unittest.main()
