"""Install only installs the Maprisma release pinned (tag, file, SHA-256) with this plugin version."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import apps_core as ac  # noqa: E402
import release_pins as rp  # noqa: E402


class ReleasePinsTest(unittest.TestCase):
    def test_every_pin_is_well_formed(self):
        catalog = {e["repo"] for e in ac.CATALOG if e["release"]}
        self.assertEqual(set(rp.RELEASE_PINS), catalog)        # every app with Install has a pin
        for repo, (tag, files) in rp.RELEASE_PINS.items():
            with self.subTest(repo=repo):
                self.assertRegex(repo, ac.SLUG_RE)
                self.assertRegex(tag, ac.TAG_RE)
                self.assertTrue(files)
                for machine, (name, sha, size) in files.items():
                    self.assertIn(machine, ("x86_64", "aarch64"))
                    self.assertRegex(name, ac.ASSET_RE)
                    self.assertRegex(sha, r"\A[0-9a-f]{64}\Z")
                    self.assertGreater(size, 0)
                    self.assertIn(tag.lstrip("v"), name)

    def test_settings_pin_is_the_reviewed_0166_build(self):
        # Maprisma Settings 0.16.6 (verified against the built and uploaded release asset)
        tag, files = rp.RELEASE_PINS["maprisma/settings"]
        self.assertEqual(tag, "v0.16.6")
        self.assertEqual(files["x86_64"], ("Maprisma-Settings-0.16.6-x86_64.AppImage",
                                           "9c170d3b5d1a8494e9fa3a65fde77fd23645f215a04e8f6ee0a3ab3f27a991a9",
                                           27548152))
        release = rp.pinned_release("maprisma/settings", arch="x86_64")
        self.assertEqual(release["appimage"]["url"], "https://github.com/maprisma/settings/releases/download/"
                                                     "v0.16.6/Maprisma-Settings-0.16.6-x86_64.AppImage")
        self.assertEqual(release["version"], "0.16.6")

    def test_every_pin_is_the_reviewed_build(self):
        # Exact values per app, so an accidental edit of one pin fails here and not only on install.
        reviewed = {
            "maprisma/maprisma": ("v2.2.13", "Maprisma-2.2.13-x86_64.AppImage",
                                  "ab07b21cf6cca44e33bebc3206e11321c195fc8eecfee67342b84778a3f33648", 59382264),
            "maprisma/settings": ("v0.16.6", "Maprisma-Settings-0.16.6-x86_64.AppImage",
                                  "9c170d3b5d1a8494e9fa3a65fde77fd23645f215a04e8f6ee0a3ab3f27a991a9", 27548152),
            "maprisma/launcher": ("v0.5.8", "Maprisma-Launcher-0.5.8-x86_64.AppImage",
                                  "9f8331744b164d4b65ca958721e2ed9091fd2eaf8aa329b04f783d3abfd0c361", 15759864),
            "maprisma/theme": ("v0.8.8", "Maprisma-Theme-0.8.8-x86_64.AppImage",
                               "f300d48545439d1ac248e44c6b6c7ab6795b745df807c4c8d270aa5017ea947e", 27421176),
            "maprisma/playground": ("v0.4.8", "Maprisma-Playground-0.4.8-x86_64.AppImage",
                                    "c83848d3c5939f0044a5b351bb5e6a03a166196745d0db3cd8f64bd81287a9a9", 26397176),
        }
        self.assertEqual(set(rp.RELEASE_PINS), set(reviewed))
        for repo, (tag, name, sha, size) in reviewed.items():
            with self.subTest(repo=repo):
                self.assertEqual(rp.RELEASE_PINS[repo], (tag, {"x86_64": (name, sha, size)}))
                release = rp.pinned_release(repo, arch="x86_64")
                self.assertEqual(release["appimage"]["url"],
                                 f"https://github.com/{repo}/releases/download/{tag}/{name}")

    def test_download_follows_few_redirects_over_https_only(self):
        self.assertIn("--max-redirs 5 ", ac.INSTALL_SCRIPT)
        self.assertIn("--proto '=https' --proto-redir '=https'", ac.INSTALL_SCRIPT)

    def test_install_uses_the_pin_only(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ac, "APPLICATIONS", Path(tmp) / "Applications"), \
                mock.patch("platform.machine", return_value="x86_64"):
            argv = ac.install_command("maprisma/theme")
            tag, files = rp.RELEASE_PINS["maprisma/theme"]
            name, sha, _size = files["x86_64"]
            self.assertEqual(argv[:3], ["sh", "-c", ac.INSTALL_SCRIPT])
            self.assertEqual(argv[5:7], [f"https://github.com/maprisma/theme/releases/download/{tag}/{name}", sha])
            self.assertEqual(argv[8], str(_size))                     # the pinned exact size goes to the script
            self.assertIsNone(ac.install_command("maprisma/not-pinned"))
            self.assertIsNone(ac.install_command("../x"))
            (Path(tmp) / "Applications").mkdir()
            (Path(tmp) / "Applications" / name).write_text("")      # never replaces a file
            self.assertIsNone(ac.install_command("maprisma/theme"))

    def test_script_refuses_a_file_of_another_size(self):
        import hashlib
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            payload = b"pinned bytes"
            sha = hashlib.sha256(payload).hexdigest()
            fake = Path(tmp) / "bin"
            fake.mkdir()
            # a curl that serves the right bytes plus extra (a bloated asset): SHA and size differ
            (fake / "curl").write_text('#!/bin/sh\nwhile [ "$1" != "--output" ]; do shift; done\n'
                                       'printf "pinned bytesEXTRA" > "$2"\n')
            (fake / "curl").chmod(0o755)
            apps = Path(tmp) / "Applications"
            dest = apps / "X-1.0-x86_64.AppImage"
            env = {"PATH": f"{fake}:/usr/bin:/bin"}
            res = subprocess.run(["sh", "-c", ac.INSTALL_SCRIPT, "t", str(apps), "https://x/y", sha, str(dest),
                                  str(len(payload))], env=env, capture_output=True, text=True, timeout=20)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("Size differs", res.stderr)
            self.assertFalse(dest.exists())

    def test_install_refuses_a_pin_without_a_size(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ac, "APPLICATIONS", Path(tmp) / "Applications"), \
                mock.patch("platform.machine", return_value="x86_64"), \
                mock.patch.dict(rp.RELEASE_PINS, {"maprisma/theme": ("v9.9.9", {"x86_64": (
                    "Maprisma-Theme-9.9.9-x86_64.AppImage", "0" * 64, True)})}):
            self.assertIsNone(ac.install_command("maprisma/theme"))

    def test_no_pin_for_another_machine(self):
        self.assertIsNone(rp.pinned_release("maprisma/theme", arch="riscv64"))
        self.assertIsNone(rp.pinned_release("maprisma/theme", arch="aarch64"))   # no arm build pinned yet

    def test_update_mark_and_details_name_the_pin_not_github_latest(self):
        tag = rp.RELEASE_PINS["maprisma/theme"][0]
        pinned = tag.lstrip("v")
        # GitHub (mutable) says a much newer release is "latest": it is never shown for a pinned app.
        github = {"maprisma/theme": {"tag": "v99.0.0", "version": "99.0.0", "page": "https://example.invalid/",
                                     "appimage": None},
                  "someone/unpinned": {"tag": "v2.0.0", "version": "2.0.0", "page": "https://example.invalid/",
                                       "appimage": None}}
        old = {"repo": "maprisma/theme", "release": True, "version": "0.0.1", "how": "appimage"}
        current = dict(old, version=pinned)
        for arch in ("x86_64", "riscv64"):                   # also where no file is pinned for the machine
            with self.subTest(arch=arch), mock.patch("platform.machine", return_value=arch):
                release = ac.offered_release(old, github)
                self.assertEqual(release["tag"], tag)
                self.assertTrue(release["pinned"])
                self.assertEqual(ac.maprisma_update(old, github), pinned)
                self.assertEqual(ac.maprisma_update(current, github), "")   # up to date with the pin
        unpinned = {"repo": "someone/unpinned", "release": True, "version": "1.0.0", "how": "tarball"}
        self.assertEqual(ac.maprisma_update(unpinned, github), "2.0.0")
        self.assertEqual(ac.maprisma_update(unpinned, {"someone/unpinned": "junk"}), "")
        self.assertIsNone(ac.offered_release(dict(old, release=False), github))
        self.assertEqual(ac.maprisma_update(dict(old, how="source"), github), "")
        self.assertIsNone(rp.pinned_tag("someone/unpinned"))


if __name__ == "__main__":
    unittest.main()
