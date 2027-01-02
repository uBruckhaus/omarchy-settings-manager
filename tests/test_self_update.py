"""Exercise the actual Git transaction with a private origin and two local revisions."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import self_update as u


class Preferences(unittest.TestCase):
    def test_strict_opt_in(self):
        for data in ({}, {"self_auto_update": 1}, {"self_auto_update": "true"},
                     {"self_update_schedule": "off", "self_auto_update": True}):
            self.assertFalse(u.preferences(data)["self_auto_update"])
        self.assertTrue(u.preferences({"self_auto_update": True, "self_update_schedule": "startup"})["self_auto_update"])
        self.assertEqual(u.preferences({"check_updates": False})["self_update_schedule"], "off")
        self.assertEqual(u.preferences({"self_last_checked": "never"})["self_last_checked"], 0)

    def test_default_schedule_survives_opt_in_and_plugin_preference_change(self):
        import settings_manager as sm
        with tempfile.TemporaryDirectory() as root, patch.object(sm, "SETTINGS_FILE", Path(root) / "settings.json"):
            sm.save_setting("self_auto_update", True)
            self.assertTrue(sm.load_settings()["self_auto_update"])
            sm.save_setting("check_updates", False)
            saved = sm.load_settings()
            self.assertEqual(saved["self_update_schedule"], "startup")
            self.assertTrue(saved["self_auto_update"])
            self.assertNotIn("self_auto_update", sm.export_profile_dict(saved))
            profile = {"app": "omarchy-settings-manager", "self_auto_update": True}
            self.assertNotIn("self_auto_update", sm.import_profile_dict(profile) or {})

    def test_startup_preferences_are_independent(self):
        import settings_manager as sm
        with tempfile.TemporaryDirectory() as root, patch.object(sm, "SETTINGS_FILE", Path(root) / "settings.json"):
            sm.SETTINGS_FILE.write_text('{"check_updates":false}')
            self.assertFalse(sm.load_settings()["check_app_updates"])
            sm.save_setting("check_updates", True)
            self.assertFalse(sm.load_settings()["check_app_updates"])
            sm.save_setting("check_app_updates", True)
            sm.save_setting("check_updates", False)
            self.assertTrue(sm.load_settings()["check_app_updates"])

    def test_schedule(self):
        self.assertFalse(u.due("off", 0, 100000, True))
        self.assertFalse(u.due("startup", 0, 100000, False))
        self.assertTrue(u.due("startup", 99999, 100000, True))
        self.assertFalse(u.due("daily", 50000, 100000, True))
        self.assertTrue(u.due("daily", 100, 86500, False))
        self.assertFalse(u.due("weekly", 100, 604899, True))
        self.assertTrue(u.due("weekly", 100, 604900, False))


@unittest.skipUnless(shutil.which("git"), "git is required")
class Transaction(unittest.TestCase):
    def git(self, *args, folder=None):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Test",
                                        "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                                        "-C", str(folder or self.folder), *args], text=True).strip()

    def commit(self, version, plugin_id=u.core.OWN_ID):
        (self.remote / "manifest.json").write_text(json.dumps({"id": plugin_id, "version": version}))
        self.git("add", "manifest.json", folder=self.remote)
        self.git("commit", "-qm", version, folder=self.remote)

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = root / u.core.OWN_ID
        self.remote = root / "origin"
        self.remote.mkdir()
        self.git("init", "-q", "-b", "main", folder=self.remote)
        self.commit("1.0.9")
        self.git("clone", "-q", str(self.remote), str(self.folder), folder=root)
        self.head = self.git("rev-parse", "HEAD")
        self.enterContext(patch.object(u, "HERE", self.folder))
        self.enterContext(patch.object(u, "ORIGIN", str(self.remote)))
        self.enterContext(patch.object(u.core, "PLUGINS_DIR", root))
        self.enterContext(patch.object(u.core, "GIT", [*u.core.GIT, "-c", "protocol.file.allow=always"]))
        self.rescan = self.enterContext(patch.object(u.core, "shell_call"))
        self.validation = u.core.Result(0)
        real_run = u.core.run

        def run(argv, **kwargs):
            if argv[0] == "omarchy-plugin-validate":
                self.assertEqual(argv[1], str(self.folder))
                return self.validation
            return real_run(argv, **kwargs)
        self.enterContext(patch.object(u.core, "run", side_effect=run))

    def test_untracked_file_blocks_automatic_update(self):
        (self.folder / "local-settings").write_text("local")
        self.assertFalse(u._clean())

    def test_fast_forward(self):
        self.assertEqual(u.check().status, "current")
        self.commit("1.0.10")
        update = u.check()
        self.assertEqual(update.version, "1.0.10")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.assertTrue(u.install(update).ok)
        self.rescan.assert_called_once_with("rescanPlugins")
        self.assertEqual(self.git("rev-parse", "HEAD"), update.target)
        self.assertEqual(u.check().status, "current")

    def test_validation_failure_restores_old_commit(self):
        self.commit("1.1.0")
        self.validation = u.core.Result(1, err="rejected")
        self.assertEqual(u.install(u.check()).err, "rejected")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.rescan.assert_not_called()

    def test_changed_candidate_or_local_edits(self):
        self.commit("1.1.0")
        old = u.check()
        self.commit("1.2.0")
        new = u.check()
        self.assertFalse(u.install(old).ok)
        (self.folder / "notes").write_text("keep")
        self.assertEqual(u.check().status, "local")
        self.assertFalse(u.install(new).ok)
        self.assertEqual((self.folder / "notes").read_text(), "keep")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_version_identity_and_origin(self):
        self.commit("1.0.8")
        self.assertEqual(u.check().status, "current")
        self.commit("2.0.0", "another.plugin")
        self.assertEqual(u.check().status, "failed")
        self.git("remote", "set-url", "origin", "https://example.invalid/repo")
        self.assertEqual(u.check().status, "local")

    def test_ahead_and_diverged(self):
        self.git("commit", "--allow-empty", "-qm", "test")
        self.assertEqual(u.check().status, "local")
        self.commit("2.0.0")
        self.assertEqual(u.check().status, "local")
