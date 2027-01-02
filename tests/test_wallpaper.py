"""Wallpaper page integration with Theme Manager's on-disk formats, without desktop IPC."""
import json
import os
import sys
import threading
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import theme_core as themes
from test_theme_core import make_png
from wallpaper import theme_auto as auto, theme_ai as ai, theme_core as core
from wallpaper import theme_custom, wallpaper_search, library as lib, web_images


class WallpaperTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, HOME=tmp.name, XDG_DATA_HOME=str(home / "data"),
                                          XDG_CACHE_HOME=str(home / "cache"), OMARCHY_PATH=str(home / "omarchy")))
        roots = core.default_roots()
        self.enterContext(mock.patch.multiple(themes, USER_THEMES=roots.user_themes,
                          SYSTEM_THEMES=roots.system_themes, USER_BACKGROUNDS=roots.user_backgrounds,
                          THEME_MANAGER_DIR=auto.config_dir(), STATE_CURRENT=roots.state_current))
        self.enterContext(mock.patch.object(lib.plugins_core, "shell_config", return_value={}))
        self.enterContext(mock.patch.object(auto, "active_workspace", return_value=None))
        self.desktop = self.enterContext(mock.patch.object(core, "set_desktop_background", return_value=True))
        self.folder = roots.system_themes / "nord" / "backgrounds"
        self.folder.mkdir(parents=True)
        for name in ("blue.png", "red.png"):
            (self.folder / name).write_bytes(make_png())
        roots.state_current.mkdir(parents=True)
        (roots.state_current / "theme.name").write_text("nord")
        self.theme = lib.load("")["theme"]
        self.item = core.list_backgrounds(None, self.theme)[0]

    def test_hidden_stock_file_is_skipped_by_theme_and_wallpaper(self):
        lib.change(self.theme, self.item)
        self.assertTrue(self.item.path.exists())
        self.assertEqual(json.loads(core.hidden_wallpapers_file().read_text()), {"nord": ["blue.png"]})
        self.assertEqual(themes.list_wallpapers("nord", [self.folder.parent]), [str(self.folder / "red.png")])
        hidden, last = lib.load("nord")["files"]
        with self.assertRaises(ValueError):
            lib.change(self.theme, last)
        with self.assertRaises(PermissionError):
            lib.change(self.theme, last, delete=True)
        lib.change(self.theme, hidden)
        self.assertEqual(len(auto.visible_wallpapers(self.theme)), 2)

    def test_import_hide_unhide_delete_and_undo(self):
        self.assertEqual(lib.add_files("nord", [self.item.path]), "blue.png")
        added = lib.load("nord")["files"][0]
        self.assertTrue(added.deletable)
        lib.change(self.theme, added)
        hidden = lib.load("nord")["files"][0]
        self.assertTrue(hidden.hidden)
        self.assertEqual(hidden.path.parent.name, ".hidden")
        lib.change(self.theme, hidden)
        receipt, = lib.change(self.theme, added, delete=True)
        self.assertFalse(added.path.exists())
        self.assertEqual(core.restore_from_trash(receipt), added.path)
        self.assertEqual(added.path.read_bytes(), make_png())

    def test_import_refuses_symlink_destination_and_oversized_canvas(self):
        with self.assertRaises(ValueError):
            core.add_background_data(None, "nord", make_png(20_000, 1))
        folder = core.default_roots().user_backgrounds / "nord"
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.symlink_to(self.folder)
        with self.assertRaises(PermissionError):
            core.add_background_data(None, "nord", make_png())
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_clipboard_and_file_list(self):
        with mock.patch.object(core, "clipboard_image", return_value=("image/png", make_png())):
            self.assertEqual(lib.paste("nord"), "pasted-image.png")
        data = "copy\nhttps://example.org/a.png\n" + self.item.path.as_uri()
        self.assertEqual(core.parse_file_list(data), [self.item.path])

    def test_workspace_assignments_preserve_other_workspaces_and_settings(self):
        auto.update_settings(slideshow_minutes=15, language="de")
        auto.set_workspace_wallpaper("nord", 5, "red.png")
        lib.assign(self.theme, self.item, {2, 10}, set())
        self.assertEqual(auto.load_workspace_map()["nord"], {2: "blue.png", 5: "red.png", 10: "blue.png"})
        self.assertTrue(auto.workspace_wallpapers_enabled())
        lib.assign(self.theme, self.item, set(), {2, 10})
        self.assertEqual(auto.load_workspace_map()["nord"], {5: "red.png"})
        lib.assign(self.theme, None, {1}, set())
        self.assertEqual(auto.load_workspace_themes(), {1: "nord"})
        self.assertEqual(auto.slideshow_minutes(), 15)
        self.assertEqual(auto.settings()["language"], "de")

    def test_apply_and_step(self):
        lib.apply(self.theme, self.item)
        self.desktop.assert_called_once_with(self.item.path)
        with mock.patch.object(auto, "current_background", return_value=self.item.path):
            self.assertEqual(auto.step_background(1).name, "red.png")
        with mock.patch.object(core, "current_theme", return_value="other"), \
                mock.patch.object(themes, "apply_theme", return_value={"ok": True}) as switch:
            lib.apply(self.theme, self.item)
            switch.assert_called_once_with("nord", str(self.item.path))

    def test_preview_completion_after_key_release_is_ignored(self):
        preview = lib.Preview()
        with mock.patch.object(core, "show_background", return_value=True) as show, \
                mock.patch.object(core, "restore_background") as restore:
            preview.token = object()
            self.assertFalse(preview.show(object(), self.item))
            show.assert_not_called()
            self.assertTrue(preview.show(preview.token, self.item))
            preview.token = None
            preview.restore()
            preview.restore()
            restore.assert_called_once()

    def test_helper_outputs_reject_links_pipes_and_oversized_files(self):
        for command in ("os.symlink('blue.png', 'answer.txt')", "os.mkfifo('answer.txt')",
                        f"open('answer.txt','wb').write(b'x'*{ai.MAX_ANSWER + 1})"):
            helper = dict(argv=[sys.executable, "-c", "import os; " + command], env=[], stdin=True)
            with self.subTest(command=command), self.assertRaises(RuntimeError):
                ai._run_helper(helper, [], "test", 4)
        helper = dict(argv=[sys.executable, "-c", "import os; os.mkfifo('out.txt'); print('answer')"],
                      env=[], stdin=True)
        self.assertEqual(ai._run_helper(helper, [], "test", 4).strip(), "answer")

    def test_cancel_before_start_and_during_helper_reaps_and_removes_work(self):
        helper = dict(argv=[sys.executable, "-c", "import time; time.sleep(20)"], env=[], stdin=True)
        token = ai.new_run()
        ai.cancel()
        with mock.patch.object(ai.subprocess, "Popen") as start, self.assertRaises(RuntimeError):
            ai._run_helper(helper, [], "test", 4, run_id=token)
        start.assert_not_called()
        ready = threading.Event()
        child, folder, errors = [], [], []
        popen = ai.subprocess.Popen

        def start(*args, **kwargs):
            child.append(popen(*args, **kwargs))
            folder.append(kwargs["cwd"])
            ready.set()
            return child[0]

        def worker():
            try:
                ai._run_helper(helper, [], "test", 5)
            except RuntimeError as error:
                errors.append(str(error))

        with mock.patch.object(ai.subprocess, "Popen", side_effect=start):
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(ready.wait(3))
            ai.cancel()
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, ["cancelled"])
        self.assertIsNotNone(child[0].poll())
        self.assertFalse(folder[0].exists())

    def test_custom_theme_does_not_decode_in_parent(self):
        with mock.patch.object(core, "scaled_pixbuf", side_effect=AssertionError("parent decode")), \
                mock.patch.object(themes, "decode_thumbnail", wraps=themes.decode_thumbnail) as decode:
            palette = theme_custom.palette_from_image(self.item.path)
            self.assertTrue(theme_custom.make_preview(self.folder.parent, palette, self.item.path))
            self.assertEqual(decode.call_count, 2)
            self.assertTrue(all(call.kwargs["gallery"] for call in decode.call_args_list))

    def test_theme_from_image(self):
        palette = theme_custom.palette_from_image(self.item.path)
        path = theme_custom.create_theme(self.theme, "Test Blue", palette, None, False,
                                         extra_wallpapers=[self.item.path])
        self.assertEqual(path.name, "test-blue")
        self.assertEqual([p.name for p in (path / "backgrounds").iterdir()], ["blue.png"])
        self.assertTrue((path / "colors.toml").is_file())
        self.assertTrue((path / "preview.png").is_file())

    def test_search_batches_keep_surplus_and_avoid_duplicates(self):
        def result(n):
            return wallpaper_search.WebWallpaper(str(n), "", "", "", "", 1)
        search = lib.Search("sky")
        with mock.patch.object(wallpaper_search, "search", side_effect=[
                ([result(i) for i in range(7)], 2), ([result(i) for i in range(6, 9)], 2)]):
            self.assertEqual(search.take(5), [result(i) for i in range(5)])
            self.assertEqual(search.take(10), [result(i) for i in range(5, 9)])
        self.assertFalse(search.more)

    def test_opt_in_and_checked_results(self):
        with mock.patch.object(ai, "run") as run:
            with self.assertRaises(ValueError):
                lib.ask(self.theme, "claude", "sky", 5, [], [])
            run.assert_not_called()
            auto.update_settings(ask_ai=True, ask_ai_web=False)
            run.return_value = json.dumps({"queries": ["blue sky"], "images": [{"url": "https://example.org/x.jpg"}]})
            _, queries, images = lib.ask(self.theme, "claude", "sky", 5, [], [])
            self.assertEqual((queries, images), (["blue sky"], []))
            self.assertFalse(run.call_args.kwargs["web"])
        self.assertIsNone(web_images.public_image_url("http://localhost/x.jpg"))
        self.assertEqual(wallpaper_search.parse_results(b'{"data":[{"id":"bad"}]}')[0], [])
