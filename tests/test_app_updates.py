"""Private copies only. Substitute the network and extraction, exercise real file exchanges."""
import hashlib
import json
import shutil
import signal
import subprocess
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

    def test_file_manager_viewing_the_bundle_does_not_block_install(self):
        self.bundle(self.target, "0.11.9")
        running = {"exes": {"/usr/bin/file-manager"}, "args": {str(self.target)}}
        with patch.object(apps, "running_processes", return_value=running), \
                patch.object(self.cancel, "wait", side_effect=AssertionError("unexpected wait")):
            updates.install(self.detect(), Mock(), self.cancel)
        self.assertEqual(self.detect()["version"], "0.11.15")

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

    def process(self, path, **env):
        # Expose only this test's private copy to the fake proc tree.
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2("/usr/bin/sleep", path)
        child = subprocess.Popen([str(path), "30"], env=env)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        (apps.PROC / str(child.pid)).symlink_to(Path("/proc") / str(child.pid))
        return child

    def test_confirm_after_verification_stops_only_this_bundle_and_restarts_once(self):
        self.bundle(self.target, "0.11.9")
        main = self.process(self.target / "maprisma-mail")
        helper = self.process(self.target / "bin/omamail")
        unrelated = self.process(self.home / "other/maprisma-mail")

        def confirm():
            self.extract.assert_called_once()
            self.assertIsNone(main.poll())
            self.assertIsNone(helper.poll())
            return True

        def launch(argv):
            self.assertEqual(main.poll(), -signal.SIGTERM)
            self.assertEqual(helper.poll(), -signal.SIGTERM)
            self.assertIsNone(unrelated.poll())
            self.assertEqual(self.detect()["version"], "0.11.15")
            self.assertEqual(argv[-1], str(self.target / "maprisma-mail"))
            return True, ""

        with patch.object(apps, "launch", side_effect=launch) as start:
            updates.install(self.detect(), Mock(), self.cancel, confirm_stop=confirm)
            start.assert_called_once()

    def test_cancel_does_not_stop_or_replace(self):
        self.bundle(self.target, "0.11.9")
        main = self.process(self.target / "maprisma-mail")
        with patch.object(apps, "launch") as start, self.assertRaises(updates.Cancelled):
            updates.install(self.detect(), Mock(), self.cancel, confirm_stop=lambda: False)
        start.assert_not_called()
        self.assertIsNone(main.poll())
        self.assertEqual(self.detect()["version"], "0.11.9")

    def test_closed_while_prompt_open_does_not_reopen(self):
        self.bundle(self.target, "0.11.9")
        main = self.process(self.target / "maprisma-mail")

        def closed():
            main.terminate()
            main.wait()
            return True

        with patch.object(apps, "launch") as start:
            updates.install(self.detect(), Mock(), self.cancel, confirm_stop=closed)
        start.assert_not_called()

    def test_stopped_app_reopens_after_failed_activation(self):
        self.bundle(self.target, "0.11.9")
        main = self.process(self.target / "maprisma-mail")
        self.extract.side_effect = lambda path, *_: self.bundle(path.parent / "wrong", "0.0.1")
        with patch.object(apps, "launch", return_value=(True, "")) as start, self.assertRaises(ValueError):
            updates.install(self.detect(), Mock(), self.cancel, confirm_stop=lambda: True)
        self.assertEqual(main.poll(), -signal.SIGTERM)
        self.assertEqual(self.detect()["version"], "0.11.9")
        start.assert_called_once()

    def test_non_mail_appimage_targets_only_correct_mount_and_reports_restart_failure(self):
        entry = next(item for item in apps.CATALOG if item["key"] == "theme")
        image = apps.APPLICATIONS / "Maprisma-Theme-0.11.9-x86_64.AppImage"
        image.write_bytes(b"old")
        (apps.LOCAL_BIN / "maprisma-theme").symlink_to(image)
        mount = self.home / "mount"
        main = self.process(mount / "usr/bin/maprisma-theme", APPIMAGE=str(image), APPDIR=str(mount))
        other = self.process(self.home / "other/maprisma-theme", APPIMAGE=str(image), APPDIR=str(mount))
        app = apps.detect_maprisma(entry, {}, {}, apps.running_processes())
        name = self.name.replace("Mail", "Theme")
        pin = ("v0.11.15", {"x86_64": (name, hashlib.sha256(b"reviewed release").hexdigest(), 16)})
        with patch.dict(release_pins.RELEASE_PINS, {entry["repo"]: pin}), \
                patch.object(apps, "launch", return_value=(False, "error")) as launch, \
                self.assertRaises(updates.RestartFailed) as exc:
            updates.install(app, Mock(), self.cancel, confirm_stop=lambda: True)
        self.assertEqual(main.poll(), -signal.SIGTERM)
        self.assertIsNone(other.poll())
        self.assertEqual(exc.exception.backup.read_bytes(), b"old")
        self.assertEqual(launch.call_args.args[0][-1], str(apps.APPLICATIONS / name))


class RestartActions(unittest.TestCase):
    def test_flatpak_completion_and_restart_require_consent(self):
        import pages_apps as pages
        page = pages.AppsPages.__new__(pages.AppsPages)
        page.app = Mock(busy=False)
        page.checking_updates = False
        page.refresh_installed_views = Mock()
        page.confirm = Mock()
        before = {"org.test.App/x86_64/stable": "a" * 12}
        pending = {"17": next(iter(before))}
        command = apps.update_command("flatpak", "org.test.App")

        def sync(_app, work, done):
            done(work())

        with patch.object(apps, "flatpak_deployments", return_value=before), \
                patch.object(apps, "run_in_terminal", return_value=(True, "")) as terminal, \
                patch.object(pages.GLib, "timeout_add_seconds") as timer, patch.object(pages, "run_async", sync), \
                patch.object(apps, "flatpak_restarts", return_value=pending), \
                patch.object(apps, "restart_flatpaks", return_value=(True, "")) as restart:
            page._flatpak_update(command)
            finished = timer.call_args.args[1]
            self.assertTrue(finished())
            page.confirm.assert_not_called()
            args = terminal.call_args.args[0]
            self.assertEqual(args[-len(command):], command)
            # Exercise the actual terminal completion signal without a real Flatpak transaction.
            subprocess.run([*args[:-len(command)], "/usr/bin/true"], check=True)
            self.assertFalse(finished())
            page.confirm.assert_called_once()
            self.assertTrue(page.confirm.call_args.kwargs["destructive"])
            restart.assert_not_called()
            page.confirm.call_args.args[3]()
            restart.assert_called_once_with(before, pending)
            self.assertFalse(page.app.busy)

    def test_shell_restart_only_offered_for_live_widgets(self):
        import settings_manager as sm
        app = Mock()
        sm.SettingsManager.updated_plugins(app, [{"id": "test.id", "inBar": False}])
        app.offer_shell_restart.assert_not_called()
        sm.SettingsManager.updated_plugins(app, [{"id": "test.id", "inBar": True}])
        app.offer_shell_restart.assert_called_once()
        app.confirm_restart.assert_not_called()
