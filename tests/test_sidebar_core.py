"""The sidebar's groups (sidebar_core): no display needed."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import settings_manager as sm  # noqa: E402
import sidebar_core as sc  # noqa: E402

KEYS = sm.PAGE_KEYS


def pages(groups):
    return [list(g.pages) for g in groups]


class DefaultGroupsTests(unittest.TestCase):
    def test_every_page_once_by_topic_settings_last_alone(self):
        groups = sc.default_groups(KEYS)
        flat = sc.flat_pages(groups)
        self.assertEqual(sorted(flat), sorted(KEYS))
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual([g.topic for g in groups], ["apps", "network", "look", "devices", "ai", "system", ""])
        self.assertEqual(groups[-1].pages, ["settings"])
        self.assertEqual(groups[-1].shown, "")
        for g in groups[:-1]:
            self.assertTrue(g.shown)
            self.assertEqual(g.name, "")       # built-in names come from the topic (translated)

    def test_a_page_no_topic_lists_goes_to_system(self):
        groups = sc.default_groups([*KEYS, "brand_new"])
        system = next(g for g in groups if g.topic == "system")
        self.assertEqual(system.pages[-1], "brand_new")

    def test_symbols_never_twice_in_the_sidebar(self):
        page_icons = [icon for _k, _t, icon in sm.PAGES]
        self.assertEqual(len(page_icons), len(set(page_icons)), "two pages share a symbol")
        group_icons = list(sc.GROUP_ICONS.values()) + [sc.NEW_GROUP_ICON]
        self.assertEqual(len(group_icons), len(set(group_icons)), "two groups share a symbol")
        self.assertEqual(set(page_icons) & set(group_icons), set(), "a group's symbol is a page's too")
        for topic, _p in sc.TOPICS:
            self.assertIn(topic, sc.GROUP_ICONS)
        self.assertEqual(sc.group_icon(sc.Group(name="Mine")), "folder-symbolic")


class SavedGroupsTests(unittest.TestCase):
    def test_old_order_separators_become_groups(self):
        order = sm.normalize_sidebar_order(["network", "sound", "---", "theme", "---", "settings"])
        groups = sc.groups_from_order(order)
        self.assertEqual(len(groups), 3)
        self.assertTrue(all(g.name == "" and g.topic == "" for g in groups))
        self.assertLess(groups[0].pages.index("network"), groups[0].pages.index("sound"))
        self.assertIn("theme", groups[1].pages)
        self.assertEqual(sorted(sc.flat_pages(groups)), sorted(KEYS))

    def test_merge_drops_unknown_and_doubled_adds_new_after_predecessor(self):
        saved = [
            {"name": "Mine", "pages": ["network", "bogus", "network", 5]},
            {"topic": "system", "collapsed": True, "pages": ["system_apps", "settings"]},
            "junk",
        ]
        groups = sc.merge_groups(saved, KEYS)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0].name, "Mine")
        self.assertEqual(groups[0].pages.count("network"), 1)
        self.assertNotIn("bogus", sc.flat_pages(groups))
        self.assertTrue(groups[1].collapsed)
        self.assertEqual(groups[1].shown, sc.topic_name("system"))
        flat = sc.flat_pages(groups)
        self.assertEqual(sorted(flat), sorted(KEYS))
        # "apps" follows "system_apps" in PAGE_KEYS, so it comes in right after it
        self.assertEqual(groups[1].pages[:2], ["system_apps", "apps"])
        # "home" has no predecessor so it goes at the start of the first group; "bluetooth" follows "network"
        self.assertEqual(groups[0].pages[:3], ["home", "network", "bluetooth"])

    def test_merge_of_nothing_is_the_default(self):
        for raw in (None, [], "x", [1, 2]):
            groups = sc.merge_groups(raw, KEYS)
            self.assertEqual(sorted(sc.flat_pages(groups)), sorted(KEYS))
        self.assertEqual(pages(sc.merge_groups(None, KEYS)), pages(sc.default_groups(KEYS)))

    def test_json_round_trip_keeps_names_topics_and_folds(self):
        groups = sc.default_groups(KEYS)
        groups = sc.renamed(groups, 1, "Netz")
        groups = sc.toggled(groups, 2)
        back = sc.merge_groups(sc.to_json(groups), KEYS)
        self.assertEqual(pages(back), pages(groups))
        self.assertEqual(back[1].name, "Netz")
        self.assertEqual(back[1].topic, "network")
        self.assertTrue(back[2].collapsed)
        self.assertNotIn("topic", sc.to_json(groups)[-1])


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.groups = [sc.Group(name="A", pages=["a1", "a2", "a3"]), sc.Group(pages=["b1"]), sc.Group(name="C")]

    def test_changes_never_touch_the_old_list(self):
        before = pages(self.groups)
        sc.moved_page(self.groups, "a1", 1, 0)
        sc.moved_group(self.groups, 0, 2)
        sc.split(self.groups, 0, 0)
        sc.deleted(self.groups, 0)
        sc.with_new_group(self.groups, "N", "a2")
        self.assertEqual(pages(self.groups), before)

    def test_move_page_within_and_between_groups(self):
        self.assertEqual(pages(sc.moved_page(self.groups, "a1", 0, 3)), [["a2", "a3", "a1"], ["b1"], []])
        self.assertEqual(pages(sc.moved_page(self.groups, "a3", 0, 0)), [["a3", "a1", "a2"], ["b1"], []])
        self.assertEqual(pages(sc.moved_page(self.groups, "a1", 0, 2)), [["a2", "a1", "a3"], ["b1"], []])
        self.assertEqual(pages(sc.moved_page(self.groups, "a2", 1, 0)), [["a1", "a3"], ["a2", "b1"], []])
        self.assertEqual(pages(sc.moved_page(self.groups, "b1", 2, 0)), [["a1", "a2", "a3"], [], ["b1"]])

    def test_settings_keeps_its_group_visible_after_move_merge_and_reload(self):
        groups = [sc.Group(pages=["settings"]), sc.Group(pages=["sound"], hidden=True)]
        self.assertFalse(sc.moved_page(groups, "settings", 1, 0)[1].hidden)
        self.assertFalse(sc.deleted(groups, 0)[0].hidden)
        saved = [{"pages": ["sound", "settings"], "hidden": True}]
        self.assertFalse(sc.merge_groups(saved, ["sound", "settings"])[0].hidden)
        self.assertTrue(groups[1].hidden)

    def test_move_group(self):
        moved = sc.moved_group(self.groups, 0, 2)
        self.assertEqual([g.name for g in moved], ["", "C", "A"])
        self.assertEqual([g.id for g in moved], [self.groups[1].id, self.groups[2].id, self.groups[0].id])
        self.assertEqual([g.name for g in sc.moved_group(self.groups, 2, 0)], ["C", "A", ""])

    def test_split_starts_an_unnamed_group_below(self):
        out = sc.split(self.groups, 0, 0)
        self.assertEqual(pages(out), [["a1"], ["a2", "a3"], ["b1"], []])
        self.assertEqual(out[1].name, "")

    def test_delete_moves_pages_up_or_for_the_first_down(self):
        self.assertEqual(pages(sc.deleted(self.groups, 1)), [["a1", "a2", "a3", "b1"], []])
        self.assertEqual(pages(sc.deleted(self.groups, 0)), [["a1", "a2", "a3", "b1"], []])
        last = sc.deleted([sc.Group(name="Only", topic="apps", pages=["x"])], 0)
        self.assertEqual(pages(last), [["x"]])
        self.assertEqual(last[0].shown, "")

    def test_new_group_at_the_end_with_a_page(self):
        out = sc.with_new_group(self.groups, "  New  ", "a2")
        self.assertEqual(pages(out), [["a1", "a3"], ["b1"], [], ["a2"]])
        self.assertEqual(out[-1].name, "New")
        self.assertEqual(pages(sc.with_new_group(self.groups, ""))[-1], [])
        self.assertEqual(len(sc.with_new_group(self.groups, "x" * 99)[-1].name), sc.NAME_LIMIT)

    def test_rename_and_topic_name_back(self):
        groups = sc.default_groups(KEYS)
        self.assertEqual(sc.renamed(groups, 0, "Mine")[0].shown, "Mine")
        self.assertEqual(sc.renamed(groups, 0, sc.topic_name("apps"))[0].name, "")
        self.assertEqual(sc.renamed(groups, 0, "")[0].shown, sc.topic_name("apps"))
        self.assertEqual(sc.label(self.groups, 1), "Group 2")

    def test_hidden_pages_stay_in_their_group(self):
        groups = [sc.Group(name="A", pages=["a1", "hidden", "a2"]), sc.Group(name="B", pages=["b1"])]
        hidden = lambda p: p == "hidden"  # noqa: E731
        shown = sc.visible(groups, hidden)
        self.assertEqual(pages(shown), [["a1", "a2"], ["b1"]])
        changed = sc.moved_page(shown, "a1", 1, 1)
        back = sc.with_hidden(changed, groups, hidden)
        self.assertEqual(pages(back), [["a2", "hidden"], ["b1", "a1"]])
        # its group deleted: into the first group
        back = sc.with_hidden(sc.deleted(shown, 0), groups, hidden)
        self.assertIn("hidden", back[0].pages)
        self.assertEqual(sorted(sc.flat_pages(back)), ["a1", "a2", "b1", "hidden"])


class WidthTests(unittest.TestCase):
    def test_clamp_and_room_for_the_page(self):
        self.assertEqual(sc.clamp_width(None), sc.DEFAULT_WIDTH)
        self.assertEqual(sc.clamp_width(True), sc.DEFAULT_WIDTH)
        self.assertEqual(sc.clamp_width(10), sc.MIN_WIDTH)
        self.assertEqual(sc.clamp_width(9999), sc.MAX_WIDTH)
        self.assertIsNone(sc.saved_width(None))
        self.assertIsNone(sc.saved_width("300"))
        self.assertEqual(sc.saved_width(300), 300)
        self.assertEqual(sc.fitting_width(200), sc.DEFAULT_WIDTH)
        self.assertEqual(sc.fitting_width(317), 317)
        self.assertEqual(sc.fitting_width(2000), sc.MAX_WIDTH)
        self.assertEqual(sc.effective_width(480, 2000), 480)
        self.assertEqual(sc.effective_width(480, 800), 800 - sc.PAGE_ROOM)
        self.assertEqual(sc.effective_width(480, 300), sc.MIN_WIDTH)
        self.assertEqual(sc.effective_width(300, 0), 300)
        # just above the breakpoint the sidebar gives way so the page keeps its room
        self.assertGreaterEqual(sm.COLLAPSE_BELOW_SP - sc.effective_width(sc.DEFAULT_WIDTH, sm.COLLAPSE_BELOW_SP), sc.PAGE_ROOM)


class HostileInputTests(unittest.TestCase):
    def test_saved_groups_are_capped(self):
        keys = ["a", "b", "c"]
        saved = [{} for _ in range(5000)] + [{"name": "late", "pages": ["a"]}]
        groups = sc.merge_groups(saved, keys)
        self.assertEqual(len(groups), sc.MAX_GROUPS)
        self.assertEqual(sorted(sc.flat_pages(groups)), keys)     # pages past the cap come back

    def test_no_group_added_past_the_cap(self):
        groups = [sc.Group(pages=["a", "b"])] + [sc.Group() for _ in range(sc.MAX_GROUPS - 1)]
        self.assertFalse(sc.can_add(groups))
        self.assertEqual(len(sc.with_new_group(groups, "x", "a")), sc.MAX_GROUPS)
        self.assertEqual(sc.split(groups, 0, 0)[0].pages, ["a", "b"])

    def test_names_keep_text_only(self):
        self.assertEqual(sc.clean_name(" a\nb\tc\x00\x1b[31m "), "abc[31m")
        self.assertEqual(sc.clean_name(None), "")
        self.assertEqual(len(sc.clean_name("x" * 500)), sc.NAME_LIMIT)
        groups = sc.merge_groups([{"name": "one\ntwo", "pages": ["a"]}], ["a"])
        self.assertEqual(groups[0].name, "onetwo")
        self.assertEqual(sc.renamed(groups, 0, "\r\nnew")[0].name, "new")
        self.assertEqual(sc.with_new_group(groups, "x\x00y")[-1].name, "xy")

    def test_stale_indices_change_nothing(self):
        groups = [sc.Group(pages=["a", "b"]), sc.Group(pages=["c"])]
        for result in (sc.split(groups, 5, 0), sc.split(groups, 0, 7), sc.split(groups, -1, 0),
                       sc.deleted(groups, 9), sc.renamed(groups, 9, "x"), sc.toggled(groups, -3)):
            self.assertEqual(pages(result), [["a", "b"], ["c"]])

    def test_groups_found_by_id(self):
        groups = [sc.Group(pages=["a"]), sc.Group(pages=["b"])]
        second = groups[1].id
        self.assertEqual(sc.index_of(groups, second), 1)
        moved = sc.moved_group(groups, 1, 0)
        self.assertEqual(sc.index_of(moved, second), 0)              # ids survive a change
        self.assertIsNone(sc.index_of(sc.deleted(groups, 1), second))

    def test_widths_not_finite(self):
        for raw in (float("nan"), float("inf"), float("-inf")):
            self.assertIsNone(sc.saved_width(raw))
            self.assertEqual(sc.clamp_width(raw), sc.DEFAULT_WIDTH)

    def test_hidden_groups_and_pages_roundtrip(self):
        groups = [
            sc.Group(name="First", pages=["a", "b"]),
            sc.Group(name="Secret", hidden=True, pages=["c", "d"]),
            sc.Group(name="Last", pages=["e"]),
        ]
        shown = sc.visible(groups, lambda p: p == "b")
        self.assertEqual([g.name for g in shown], ["First", "Last"])
        self.assertEqual(pages(shown), [["a"], ["e"]])
        reordered = sc.moved_group(shown, 1, 0)
        restored = sc.with_hidden(reordered, groups, lambda p: p == "b")
        self.assertEqual([g.name for g in restored], ["Last", "Secret", "First"])
        self.assertEqual(pages(restored), [["e"], ["c", "d"], ["a", "b"]])
        self.assertTrue(restored[1].hidden)
        self.assertFalse(any(g.hidden for g in sc.unhide_all_groups(restored)))

    def test_clean_hidden_pinned_and_presets(self):
        self.assertEqual(
            sc.clean_hidden_pages(["optimize", "settings", "unknown", "optimize"], KEYS),
            ["optimize"],
        )
        pinned = sc.toggled_pinned([], "displays", KEYS)
        self.assertEqual(pinned, ["displays"])
        pinned = sc.toggled_pinned(pinned, "theme", KEYS)
        self.assertEqual(pinned, ["displays", "theme"])
        self.assertEqual(sc.toggled_pinned(pinned, "displays", KEYS), ["theme"])
        everyday_hidden = sc.preset_hidden_pages("everyday", KEYS)
        self.assertIn("optimize", everyday_hidden)
        self.assertNotIn("displays", everyday_hidden)
        self.assertNotIn("settings", everyday_hidden)
        self.assertEqual(sc.preset_hidden_pages("power", KEYS), [])


if __name__ == "__main__":
    unittest.main()
