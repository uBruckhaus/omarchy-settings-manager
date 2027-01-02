"""Regression cases for the Omarchy redesign. All disk and compositor data is synthetic."""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hypr_core
import settings_manager as sm
import shortcuts_core
import storage_usage
import system_core as sc


def disk(name, children, seq=1):
    return {"name": name, "type": "disk", "size": 1000 << 30, "disk-seq": seq, "children": children}


def volume(name, mp, used, free, **fields):
    return (
        dict(name=name, type="part", fstype="ext4", size=100 << 30, mountpoints=[mp], fsused=used, fsavail=free)
        | fields
    )


def parse(*disks):
    with patch.object(sc, "_mount_st_dev", return_value=None):
        return sc._parse_lsblk_drives(json.dumps({"blockdevices": disks}), {}, set())


class StorageTests(unittest.TestCase):
    def test_partial_disk_counts_each_filesystem_once(self):
        main = volume("root", "/", 320, 480, fstype="btrfs", mountpoints=["/home", "/"], size=800 << 30)
        locked = volume("vault", "", None, None, fstype="crypto_LUKS")
        other, system = disk("usb", []), disk("nvme", [main, locked])
        drive = parse(other, system)[0]
        self.assertTrue(drive["system"])
        self.assertTrue(drive["partial"])
        self.assertEqual(drive["usage"], dict(percent=40, used=320, available=480, low=[]))
        self.assertEqual(drive["segments"][-1]["size_bytes"], 100 << 30)
        self.assertEqual(len(drive["partitions"]), 3)

    def test_weighted_percent_can_hide_full_volume(self):
        data = volume("data", "/data", 0, 900)
        logs = volume("logs", "/logs", 98, 2)
        usage = parse(disk("sda", [data, logs]))[0]["usage"]
        self.assertEqual(usage["percent"], 10)
        self.assertEqual(usage["low"], ["/logs"])

    def test_zero_and_unknown_are_distinct(self):
        for used, free, path, expected in [
            (0, 20, "/", 0),
            (1, 0, "/", 100),
            (0, 0, "/", None),
            (None, 42, "/", None),
            (33, None, "/", None),
            (33, 99, "[SWAP]", None),
            (10, 90, "", None),
        ]:
            v = volume("disk1", path, used, free)
            self.assertEqual(parse(disk("sda", [v]))[0]["usage"]["percent"], expected)

    def test_cloned_uuid_does_not_join_disks(self):
        a = volume("a1", "/a", 3, 7, uuid="same")
        b = volume("b1", "/b", 9, 1, uuid="same")
        drives = parse(disk("a", [a]), disk("b", [b]))
        self.assertEqual([d["usage"]["percent"] for d in drives], [30, 90])

    def test_verified_btrfs_pool_and_shared_logical_device(self):
        for multi in (False, True):
            with patch.object(storage_usage, "btrfs_members", return_value={"8:1", "8:2"}):
                fs = "btrfs" if multi else "ext4"
                a = volume("a1", "/data", 6, 4, fstype=fs, uuid="same", **{"maj:min": "8:1"})
                b = a | {"name": "b1", "maj:min": "8:2" if multi else "8:1"}
                drives = parse(disk("a", [a, volume("a2", "/", 2, 8)]), disk("b", [b]))
                self.assertEqual(drives[0]["usage"]["percent"], 20)
                self.assertIsNone(drives[1]["usage"]["percent"])
                self.assertIs(drives[0]["pools"][0], drives[1]["pools"][0])
                self.assertEqual(drives[1]["pools"][0]["used"], 6)
                self.assertEqual(drives[1]["pools"][0]["percent"], 60)

    def test_unreliable_layout_and_device_reuse(self):
        a = volume("a1", "/data", 6, 4, start=1)
        b = volume("a2", "/", 5, 5, start=4)
        one = parse(disk("a", [a, b]))[0]
        self.assertTrue(one["partial"])
        self.assertNotIn("unallocated", [s["kind"] for s in one["segments"]])
        self.assertNotEqual(one["identity"], parse(disk("a", [a, b], 2))[0]["identity"])
        self.assertIsNone(parse(disk("a", [a], None))[0]["identity"])
        with patch.object(sc, "_mount_ids", return_value={"/data": (2, "8:1")}):
            self.assertFalse(sc.verify_mount_path("/data", 42, (1, "8:1")))

    def test_subvolume_and_mount_id_are_checked_independently(self):
        record = (60, "0:32")
        dev = os.makedev(0, 54)
        with patch.object(sc, "_mount_ids", return_value={"/home": record}), \
                patch("os.path.isdir", return_value=True), patch("os.stat") as stat:
            stat.return_value.st_dev = dev
            self.assertEqual(sc._mount_st_dev("/home", record, "btrfs"), dev)
            self.assertIsNone(sc._mount_st_dev("/home", record, "ext4"))
            self.assertTrue(sc.verify_mount_path("/home", dev, record))
            self.assertFalse(sc.verify_mount_path("/home", dev, (61, "0:32")))
            stat.return_value.st_dev = os.makedev(0, 55)
            self.assertFalse(sc.verify_mount_path("/home", dev, record))

    def test_mount_paths_and_reserved_blocks(self):
        with patch.object(
            sc, "_read_text_file", return_value=r"27 1 8:2 / /mnt/My\040Disk rw - ext4 /dev/sda2 rw"
        ):
            self.assertEqual(sc._mount_ids(), {"/mnt/My Disk": (27, "8:2")})
        with patch.object(sc.os, "statvfs") as read:
            read.return_value.configure_mock(f_blocks=110, f_bfree=70, f_bavail=60, f_frsize=1)
            self.assertEqual(sc.system_space(), (100, 60, 40))
            read.assert_called_once_with("/")

    def test_conflicting_readings_and_thin_volumes(self):
        a = volume("data", "/", 6, 4)
        b = volume("data", "/home", 7, 3)
        self.assertIsNone(parse(disk("a", [a, b]))[0]["usage"]["percent"])
        with patch.object(storage_usage, "thin_volume", return_value=True):
            self.assertIsNone(parse(disk("a", [a | {"type": "lvm"}]))[0]["usage"]["percent"])


class DiscoveryTests(unittest.TestCase):
    def test_destinations_and_aliases(self):
        self.assertEqual(tuple(dict(shortcuts_core._SETTINGS_MANAGER_PAGES)), sm.PAGE_KEYS)
        self.assertEqual(set(sm.PAGE_SEARCH_META), set(sm.PAGE_KEYS))
        for query, target in [
            ("low space", "low"),
            ("disk usage", "space"),
            ("free space", "space"),
            ("Speicherplatz", "space"),
            ("Festplatte", "space"),
            ("Diashow", "slideshow"),
            ("slideshow", "slideshow"),
            ("HDR", "hdr"),
        ]:
            with self.subTest(query=query):
                self.assertEqual(sm.search_all(query, sm.PAGE_KEYS)[0]["target"], target)
        for word in ("walpaper", "Hintergrundbild"):
            self.assertEqual(sm.search_all(word, sm.PAGE_KEYS)[0]["key"], "wallpaper")
            self.assertFalse(sm.search_all(word, ["power", "storage"]))

    def test_custom_crumb_and_hidden_targets(self):
        groups = [sm.sidebar_core.Group(name="Hardware", pages=["storage"])]
        self.assertIn("Hardware", sm.search_all("disk usage", sm.PAGE_KEYS, groups=groups)[0]["subtitle"])
        self.assertFalse(sm.search_all("disk usage", ["wallpaper"]))

    def test_profile_preview_has_only_differences(self):
        groups = [sm.sidebar_core.Group(name="Daily", pages=["storage", "wallpaper"])]
        settings = {"sidebar_groups": groups, "sidebar_pinned": ["storage"]}
        self.assertEqual(sm.profile_changes(settings, settings), "")
        preview = sm.profile_changes(settings, {"sidebar_groups": groups, "sidebar_pinned": ["wallpaper"]})
        self.assertIn("→", preview)
        self.assertNotIn("Daily", preview)
        self.assertEqual(settings["sidebar_pinned"], ["storage"])

    def test_review_uses_unmerged_values_and_never_writes(self):
        saved = dict(
            input={"tp_natural_scroll": True, "repeat_delay": 250},
            monitors={"DP-1": {"scale": 1.5, "hdr": True}},
            effects={"general:gaps_in": 4},
        )
        live = {"input:touchpad:natural_scroll": False, "general:gaps_in": "4 4 4 4"}
        with (
            patch.object(hypr_core, "read_managed_state", return_value=saved),
            patch.object(hypr_core, "_hyprctl_option", side_effect=live.get),
            patch.object(hypr_core, "_hyprctl_json", return_value=(True, [{"name": "DP-1", "scale": 1.5}], "")),
            patch.object(hypr_core, "update_managed_state") as write,
        ):
            values = {row["key"]: row["matches"] for row in hypr_core.compare_overrides()}
            self.assertEqual(
                values,
                {
                    "scale": True,
                    "hdr": None,
                    "tp_natural_scroll": False,
                    "repeat_delay": None,
                    "general:gaps_in": True,
                },
            )
            write.assert_not_called()
