"""Private copies only. Substitute the network and extraction, exercise real file exchanges."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import app_updates as updates
import apps_core as apps
import release_pins


class DirectUpdateTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for key in ("APPLICATIONS", "LOCAL_LIB", "LOCAL_BIN", "LOCAL_OPT", "PROC"):
            directory = self.home / key
            directory.mkdir()
            self.enterContext(patch.object(apps, key, directory))
        self.cancel = threading.Event()
        self.entry = next(item for item in apps.CATALOG if item["key"] == "mail")
        self.target = apps.LOCAL_LIB / "maprisma-mail"
        payload = b"reviewed release"
        self.name = "Maprisma-Mail-0.11.15-x86_64.AppImage"
        pin = ("v0.11.15", {"x86_64": (self.name, hashlib.sha256(payload).hexdigest(), len(payload))})
        self.enterContext(patch("platform.machine", return_value="x86_64"))
        self.enterContext(patch.dict(release_pins.RELEASE_PINS, {"maprisma/mail": pin}))
        self.download = self.enterContext(patch.object(updates, "_download",
            side_effect=lambda image, path, *_: path.write_bytes(payload)))

        def extract(path, entry, version):
            return self.bundle(path.parent / entry["lib"], version)
        self.extract = self.enterContext(patch.object(updates, "_extract", side_effect=extract))

    def bundle(self, folder, version):
        for name in ("maprisma-mail", "lib/libapp.so", "lib/libflutter_linux_gtk.so",
                     "bin/maprisma-mail-mcp", "bin/omamail", "data/flutter_assets/version.json"):
            file = folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({"version": version}))
            file.chmod(0o755)
        return folder

    def detect(self):
        return apps.detect_maprisma(self.entry, {}, {}, apps.running_processes())

    def test_bundle_replaces_in_place_with_backup(self):
        self.bundle(self.target, "0.11.9")
        link = apps.LOCAL_BIN / "maprisma-mail"
        link.symlink_to(self.target / "maprisma-mail")
        old = updates.install(self.detect(), Mock(), self.cancel)
        self.assertEqual(apps._tarball_version(old), "0.11.9")
        self.assertEqual(self.detect()["version"], "0.11.15")
        self.assertTrue(link.is_file())
        self.assertEqual(apps.maprisma_update(self.detect(), {}), "")

    def test_appimage_preserves_launcher_and_previous_file(self):
        path = apps.APPLICATIONS / "Maprisma-Mail-0.11.9-x86_64.AppImage"
        path.write_bytes(b"old")
        link = apps.LOCAL_BIN / "maprisma-mail"
        link.symlink_to(path)
        old = updates.install(self.detect(), Mock(), self.cancel)
        self.assertEqual(old.read_bytes(), b"old")
        self.assertEqual(link.read_bytes(), b"reviewed release")
        self.assertEqual(self.detect()["version"], "0.11.15")
        self.extract.assert_not_called()

    def test_appimage_conflict_never_overwrites_another_download(self):
        old = apps.APPLICATIONS / "Maprisma-Mail-0.11.9-x86_64.AppImage"
        old.write_bytes(b"old")
        (apps.LOCAL_BIN / "maprisma-mail").symlink_to(old)
        other = apps.APPLICATIONS / self.name
        other.write_bytes(b"other")
        with self.assertRaises(ValueError):
            updates.install(self.detect(), Mock(), self.cancel)
        self.assertEqual(other.read_bytes(), b"other")
        self.assertEqual(old.read_bytes(), b"old")

    def test_tampering_rejected_before_extraction(self):
        self.bundle(self.target, "0.11.9")
        for payload in (b"incorrect", b"X" * len(b"reviewed release")):
            self.download.side_effect = lambda image, path, *_: path.write_bytes(payload)
            with self.assertRaises(ValueError):
                updates.install(self.detect(), Mock(), self.cancel)
        self.extract.assert_not_called()
        self.assertEqual(self.detect()["version"], "0.11.9")

    def test_rejects_unexpected_or_changed_target(self):
        self.bundle(self.target, "0.11.9")
        app = self.detect()
        for bad in (dict(app, folder=str(self.home)), dict(app, key="theme"), dict(app, how="pacman")):
            with self.assertRaises(ValueError):
                updates.install(bad, Mock(), self.cancel)
        self.bundle(self.target, "0.11.14")
        with self.assertRaises(ValueError):
            updates.install(app, Mock(), self.cancel)
        self.download.assert_not_called()

    def test_failed_validation_rolls_back(self):
        self.bundle(self.target, "0.11.9")
        self.extract.side_effect = lambda path, *_: self.bundle(path.parent / "wrong", "0.0.1")
        with self.assertRaises(ValueError):
            updates.install(self.detect(), Mock(), self.cancel)
        self.assertEqual(self.detect()["version"], "0.11.9")

    def test_wait_for_running_mail_can_be_cancelled(self):
        self.bundle(self.target, "0.11.9")
        app = self.detect()
        running = {"exes": {str(self.target / "bin/omamail")}, "args": set()}

        def progress(message, fraction):
            if "Maprisma Mail" in message:
                self.cancel.set()

        with patch.object(apps, "running_processes", return_value=running), self.assertRaises(updates.Cancelled):
            updates.install(app, progress, self.cancel)
        self.assertEqual(self.detect()["version"], "0.11.9")
