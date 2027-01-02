"""Offline gallery fixtures for the official marketplace's append and detail responses."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import theme_market as market

REPO = "https://github.com/example/omarchy-test-theme"
REV = "a" * 40


class GalleryTests(unittest.TestCase):
    def test_gallery_and_next_page(self):
        html = f'''<div data-theme-slug="featured" data-theme-name="Other"></div><div data-cards>
        <div data-theme-name="Test" data-theme-slug="test">
        <img srcset="{market.CDN}test/{REV}/480.webp 480w, other">
        <a href="/artists/user">user</a></div>
        <div data-theme-slug="../bad" data-theme-name="bad"></div></div>
        <a data-gallery-target="more" data-last="false" href="https://invalid.invalid/"></a>'''
        with patch.object(market.shared, "read_bounded_output", return_value=(html.encode(), True)) as request:
            items, more = market.search("a & #ffcc00", 2)
            self.assertTrue(more)
            self.assertEqual(items, [market.Entry("Test", "test", REV, "user")])
            self.assertEqual(request.call_args.args[0][-1], market.SITE + "/?q=a+%26+%23ffcc00&page=2")

    def test_empty_and_offline(self):
        with patch.object(market.shared, "read_bounded_output", return_value=(b"<div data-cards></div>", True)):
            self.assertEqual(market.search("none"), ([], False))
        for result in ((b"", False), (b"<html>moved</html>", True)):
            with patch.object(market.shared, "read_bounded_output", return_value=result), self.assertRaises(OSError):
                market.search("")

    def test_only_fixed_preview_host(self):
        with patch.object(market.shared, "fetch_https") as request:
            for slug, revision in [("../test", REV), ("test", "../a"), ("test", "")]:
                self.assertIsNone(market.preview(market.Entry("Test", slug, revision)))
            request.assert_not_called()

    def test_repository(self):
        with patch.object(market.shared, "fetch_https", return_value=(
                f'<button data-copy-text-value="omarchy theme install {REPO}">').encode()):
            self.assertEqual(market.repository(market.Entry("Test", "test-user")), REPO)
        self.assertEqual(market.slug_for(REPO + ".git"), "test")
        with patch.object(market.shared, "read_bounded_output") as run:
            for repo in [REPO + ";test", REPO + "/extra", REPO + "?opt", "http://github.com/user/repo",
                         "https://github.com/a/omarchy-..-theme", "https://example.com/a/b", "-c"]:
                with self.assertRaises(ValueError):
                    market.install(repo)
            run.assert_not_called()


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dest = self.root / "test"
        for key, path in (("USER_THEMES", self.root), ("SYSTEM_THEMES", self.root / "stock")):
            obj = patch.object(market.theme_core, key, path)
            obj.start()
            self.addCleanup(obj.stop)

    def test_existing_user_or_stock_theme_is_never_replaced(self):
        for dest in [self.root / "stock" / "test", self.dest]:
            dest.parent.mkdir(exist_ok=True)
            dest.symlink_to("missing")
            with self.assertRaises(FileExistsError):
                market.install(REPO)
            self.assertTrue(dest.is_symlink())
            dest.unlink()

    def test_clone_failure_and_collision_preserve_other_files(self):
        run = market.shared.read_bounded_output

        def simulate(args, **kw):
            if args[0] == "mv":
                return run(args, **kw)
            if args[0] == "git":
                stage = Path(args[-1])
                (stage / ".git").mkdir(parents=True)
                (stage / "colors.toml").touch()
                if collision:
                    self.dest.mkdir()
                return b"", success
            return b"", True

        for success, collision in [(False, False), (True, True), (True, False)]:
            with patch.object(market.shared, "read_bounded_output", side_effect=simulate):
                if not success or collision:
                    with self.assertRaises(OSError):
                        market.install(REPO)
                    if collision:
                        self.dest.rmdir()
                    self.assertEqual(list(self.root.iterdir()), [])
                else:
                    self.assertEqual(market.install(REPO), "test")
                    self.assertTrue((self.dest / ".git").is_dir())
