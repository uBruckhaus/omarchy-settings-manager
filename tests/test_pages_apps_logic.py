"""Unit tests for AppsPages update-source accounting and app shortcut menu logic."""

from __future__ import annotations

import types
import unittest

import pages_apps
import shortcuts_core as sc


class _FakeShortcutsPages:
    def __init__(self, items):
        self.snapshot = types.SimpleNamespace(items=items, keycode_map={})


class _FakeApp:
    def __init__(self, items=()):
        self.shortcuts_pages = _FakeShortcutsPages(list(items))


def _make_pages(items=(), updates=None):
    pages = pages_apps.AppsPages.__new__(pages_apps.AppsPages)
    pages.app = _FakeApp(items)
    pages.updates = updates
    return pages


class AppsPagesLogicTests(unittest.TestCase):
    def test_source_package_updates_keeps_pacman_and_aur_separate(self):
        pages = _make_pages(updates={"pacman": {"linux": ("1", "2")}, "aur": {"yay": ("1", "2"), "foo": ("1", "2")}, "flatpak": {}, "errors": []})
        self.assertEqual(pages._source_package_updates("pacman"), 1)
        self.assertEqual(pages._source_package_updates("aur"), 2)
        self.assertEqual(pages._source_package_updates("flatpak"), 0)
        self.assertEqual(pages._package_updates(), 3)

        aur_only = _make_pages(updates={"pacman": {}, "aur": {"yay": ("1", "2")}, "flatpak": {}, "errors": []})
        self.assertEqual(aur_only._source_package_updates("pacman"), 0)
        self.assertEqual(aur_only._source_package_updates("aur"), 1)

        unchecked = _make_pages(updates=None)
        self.assertEqual(unchecked._source_package_updates("pacman"), 0)
        self.assertEqual(unchecked._source_package_updates("aur"), 0)

    def test_updates_check_failed_distinguishes_total_failure_from_up_to_date(self):
        failed = _make_pages(updates={"pacman": None, "aur": None, "flatpak": None, "errors": ["network down"]})
        self.assertTrue(failed._updates_check_failed())

        partial = _make_pages(updates={"pacman": {}, "aur": None, "flatpak": {}, "errors": ["yay failed"]})
        self.assertFalse(partial._updates_check_failed())

        clean = _make_pages(updates={"pacman": {}, "aur": {}, "flatpak": {}, "errors": []})
        self.assertFalse(clean._updates_check_failed())

    def test_shortcut_menu_items_custom_override_external_and_none(self):
        app = {"id": "firefox.desktop", "path": "/usr/share/applications/firefox.desktop", "name": "Firefox"}
        actions = [{"id": "new-private-window", "name": "New Private Window"}]

        # No shortcuts -> Add shortcut submenu
        p_none = _make_pages(items=[])
        menu = p_none._shortcut_menu_items(app, actions)
        self.assertEqual(len(menu), 1)
        self.assertEqual(menu[0][0], "Add shortcut")
        self.assertEqual(menu[0][2], ("submenu",))

        # Custom shortcut -> Edit, Remove, Add another
        custom_item = {
            "id": "c1",
            "entry_type": "custom",
            "action_kind": "launch",
            "action_value": "firefox.desktop",
            "combo": {"mods": ["SUPER"], "key": "B"},
        }
        p_custom = _make_pages(items=[custom_item])
        labels = [m[0] for m in p_custom._shortcut_menu_items(app, [])]
        self.assertEqual(labels, ["Edit shortcut…", "Remove shortcut", "Add another shortcut…"])

        # Override shortcut -> Edit, Reset, Add another (with submenu when actions exist)
        override_item = dict(custom_item, entry_type="override")
        p_override = _make_pages(items=[override_item])
        items_ov = p_override._shortcut_menu_items(app, actions)
        self.assertEqual([m[0] for m in items_ov], ["Edit shortcut…", "Reset shortcut", "Add another shortcut"])
        self.assertEqual(items_ov[2][2], ("submenu",))

        # External/original shortcut -> Edit, Disable, Add another
        ext_item = dict(custom_item, entry_type="external")
        p_ext = _make_pages(items=[ext_item])
        labels_ext = [m[0] for m in p_ext._shortcut_menu_items(app, [])]
        self.assertEqual(labels_ext, ["Edit shortcut…", "Disable shortcut", "Add another shortcut…"])


if __name__ == "__main__":
    unittest.main()
