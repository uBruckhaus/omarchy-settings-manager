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

    def test_settings_pin_is_the_reviewed_build(self):
        # Maprisma Settings 0.21.1 (verified against the built and uploaded release asset)
        tag, files = rp.RELEASE_PINS["maprisma/settings"]
        self.assertEqual(tag, "v0.21.1")
        self.assertEqual(files["x86_64"], ("Maprisma-Settings-0.21.1-x86_64.AppImage",
                                           "b6ce3a93c4c7536568932120f5b4d2ff636ada4043826f284b5be29b89312b31",
                                           27335160))
        release = rp.pinned_release("maprisma/settings", arch="x86_64")
        self.assertEqual(release["appimage"]["url"], "https://github.com/maprisma/settings/releases/download/"
                                                     "v0.21.1/Maprisma-Settings-0.21.1-x86_64.AppImage")
        self.assertEqual(release["version"], "0.21.1")

    def test_every_pin_is_the_reviewed_build(self):
        # Exact values per app, so an accidental edit of one pin fails here and not only on install.
        reviewed = {
            "maprisma/maprisma": ("v2.3.3", "Maprisma-2.3.3-x86_64.AppImage",
                                  "dfc081de76db73e9fcfbeae7301ba1f9c519c9ba8485b134cd1dab50c1da5133", 60303864),
            "maprisma/settings": ("v0.21.1", "Maprisma-Settings-0.21.1-x86_64.AppImage",
                                  "b6ce3a93c4c7536568932120f5b4d2ff636ada4043826f284b5be29b89312b31", 27335160),
            "maprisma/launcher": ("v0.5.15", "Maprisma-Launcher-0.5.15-x86_64.AppImage",
                                  "bbc570bee14ca4a022fc70eb2ef1763c3f59f1611cdddc616f26ed2b26420812", 16071160),
            "maprisma/theme": ("v0.8.14", "Maprisma-Theme-0.8.14-x86_64.AppImage",
                               "9e464ec566ec3e24cec47d265b5ff743490bbb5759dd5e085a26bd0037dfe0e2", 26667512),
            "maprisma/playground": ("v0.4.17", "Maprisma-Playground-0.4.17-x86_64.AppImage",
                                    "a7e2b810f7cf6159d58d181adc8fc59309652e77ceabb3291f8e376b1d987e12", 25786872),
            "maprisma/chords": ("v1.7.26", "Maprisma-Chords-1.7.26-x86_64.AppImage",
                                "d37a7f9100b1ef076d50b4c3f3ed331f724db783634d6a80a954632bb357b759", 53262840),
            "maprisma/ai-monitor": ("v0.3.8", "Maprisma-AI-Journal-0.3.8-x86_64.AppImage",
                                    "a2992f13c29229d57c016fc02bbb0f2dc2d6012d600ca5384fb4530b80c776a8", 24271352),
            "maprisma/control": ("v0.3.7", "Maprisma-Control-0.3.7-x86_64.AppImage",
                                 "caac552d5c84c3ff243ad33c7a35be6abf7193e49d5f163c3e8c4983cab383cb", 12397048),
            "maprisma/hue-lights": ("v0.5.7", "Maprisma-Lights-0.5.7-x86_64.AppImage",
                                    "9962e84c7282cdb6a87556b35a369ccf1f9961ddb1f7e914b520803236469ec9", 12818936),
            "maprisma/narrator": ("v1.4.17", "Maprisma-Narrator-1.4.17-x86_64.AppImage",
                                  "77ae0dc92a4363988b8ecd578c46c05df57d98e550f097bf0d6eca08a50eceae", 22686200),
            "maprisma/video-translator": ("v1.3.23", "Maprisma-Video-Translator-1.3.23-x86_64.AppImage",
                                          "92a99c9469e1ee1f8e7dac575380b7b5babbf85cc6836499161361df89fb4b38", 28264952),
            "maprisma/dictation": ("v0.3.8", "Maprisma-Dictation-0.3.8-x86_64.AppImage",
                                   "ac5b38805dba2e37e1d4134545b46d37b61ad0604a1e2069cb9d31a5d0ec91a4", 22657528),
            "maprisma/clipboard": ("v0.3.7", "Maprisma-Clipboard-0.3.7-x86_64.AppImage",
                                   "c26bef234a4b2e2d8b30c995155118ea7f8ff8a12da4d53c4530b75d679f03e2", 12552696),
            "maprisma/notifier": ("v0.2.7", "Maprisma-Notifier-0.2.7-x86_64.AppImage",
                                  "ff38ad39d393da47a854c9c1aca7bd0f447e0f0f15c3268510efb0f606fdd368", 12835320),
            "maprisma/wlan-monitor": ("v0.5.1", "Maprisma-WLAN-Monitor-0.5.1-x86_64.AppImage",
                                      "49048d1417c4201a0765efc16d366d2843d01e0546dc503004bc5495d45aeb9d", 11581944),
            "maprisma/llm-monitor": ("v0.4.3", "Maprisma-LLM-Monitor-0.4.3-x86_64.AppImage",
                                     "8e7d1a604afaae45ee9f32211b73e3506873aa33c54313bae71ae37f38e557a4", 11192824),
            "maprisma/mail": ("v0.11.15", "Maprisma-Mail-0.11.15-x86_64.AppImage",
                               "89118882bbc01c4b18ff32fd36410fc3b0f5d171f3da11f50d97261354892dc8", 19827192),
            "maprisma/bluetooth-monitor": ("v0.4.1", "Maprisma-Bluetooth-Monitor-0.4.1-x86_64.AppImage",
                                           "96b6f406bffeae08158119aa907d1b86ea1d46c268980e5d41fe6e880d9349ff", 11491832),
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
