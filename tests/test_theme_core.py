"""Unit and hostile-input tests for theme_core.py (temp theme folders, plugins_core.run mocked)."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import zlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import plugins_core as core  # noqa: E402
import theme_core as tc  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64

COLORS = """mode = "dark"
accent = "#7aa2f7"
background = "#1a1b26"
foreground = "#a9b1d6"
red = "#f7768e"
green = "#9ece6a"
yellow = "#e0af68"
blue = "#7aa2f7"
magenta = "#bb9af7"
cyan = "#7dcfff"
"""


class ThemeTestCase(unittest.TestCase):
    """A fake home: user themes, stock themes, per-theme backgrounds, Omarchy state, Theme Manager."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        self.user = base / "config/omarchy/themes"
        self.system = base / "share/omarchy/themes"
        self.backgrounds = base / "config/omarchy/backgrounds"
        self.state = base / "state/omarchy/current"
        self.tm = base / "config/omarchy/theme-manager"
        self.plugins = base / "config/omarchy/plugins"
        self.remembered = base / "state/omarchy/theme-backgrounds"
        self.snapshots = base / "state/omarchy/settings-manager/wallpapers"
        self.apply_bin = base / "state/omarchy/settings-manager/apply-bin"
        for d in (self.user, self.system, self.backgrounds, self.state, self.tm, self.plugins, self.remembered):
            d.mkdir(parents=True)
        self.patches = [
            mock.patch.object(tc, "USER_THEMES", self.user),
            mock.patch.object(tc, "SYSTEM_THEMES", self.system),
            mock.patch.object(tc, "USER_BACKGROUNDS", self.backgrounds),
            mock.patch.object(tc, "STATE_CURRENT", self.state),
            mock.patch.object(tc, "THEME_MANAGER_DIR", self.tm),
            mock.patch.object(tc, "THEME_BACKGROUND_STATE", self.remembered),
            mock.patch.object(tc, "WALLPAPER_SNAPSHOTS", self.snapshots),
            mock.patch.object(tc, "APPLY_BIN", self.apply_bin),
            mock.patch.object(core, "PLUGINS_DIR", self.plugins),
        ]
        for p in self.patches:
            p.start()
        self.run = mock.patch.object(core, "run", return_value=core.Result(0, "", "")).start()
        mock.patch.object(tc.shutil, "which", return_value="/usr/bin/omarchy").start()

    def tearDown(self):
        mock.patch.stopall()
        self.tmp.cleanup()

    def make_theme(self, root: Path, slug: str, colors: str = COLORS, preview: bool = True,
                   backgrounds: tuple = ()) -> Path:
        folder = root / slug
        folder.mkdir(parents=True)
        if colors is not None:
            (folder / "colors.toml").write_text(colors)
        if preview:
            (folder / "preview.png").write_bytes(PNG)
        if backgrounds:
            (folder / "backgrounds").mkdir()
            for name in backgrounds:
                (folder / "backgrounds" / name).write_bytes(make_png())     # a real, small image
        return folder

    def themes(self) -> dict:
        return {t["slug"]: t for t in tc.list_themes()["themes"]}


class NameTests(unittest.TestCase):
    def test_valid_slug_accepts_omarchy_names(self):
        for slug in ("tokyo-night", "retro-82", "catppuccin-latte", "a", "my_theme+2", "v1.2"):
            self.assertTrue(tc.valid_slug(slug), slug)

    def test_valid_slug_rejects_hostile_names(self):
        for slug in ("", ".", "..", ".hidden", "-rf", "--help", "a/b", "../etc", "a..b", "Tokyo",
                     "a b", "a;rm -rf ~", "$(id)", "a\nb", "a\0b", "x" * 81, None, 3, ["a"]):
            self.assertFalse(tc.valid_slug(slug), repr(slug))

    def test_display_name_and_slug_follow_omarchy(self):
        self.assertEqual(tc.display_name("tokyo-night"), "Tokyo Night")
        self.assertEqual(tc.display_name("retro-82"), "Retro 82")
        self.assertEqual(tc.slug_of("Tokyo Night"), "tokyo-night")
        self.assertEqual(tc.slug_of("<b>Nord</b>"), "nord")

    def test_luminance(self):
        self.assertGreater(tc.luminance("#ffffff"), 0.9)
        self.assertLess(tc.luminance("#000000"), 0.1)
        self.assertEqual(tc.luminance("nope"), 0.0)


class ListTests(ThemeTestCase):
    def test_user_copy_wins_and_stock_fills_in(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png", "2-b.jpg"))
        self.make_theme(self.user, "nord", colors=None, preview=False, backgrounds=("0-mine.png", "2-b.jpg"))
        (self.backgrounds / "nord").mkdir()
        (self.backgrounds / "nord" / "9-added.webp").write_bytes(PNG)
        t = self.themes()["nord"]
        self.assertEqual(t["scope"], "user")
        self.assertEqual(t["dir"], str(self.user / "nord"))
        self.assertEqual(t["preview"], str(self.system / "nord/preview.png"))   # stock preview
        self.assertEqual(t["colors"]["accent"], "#7aa2f7")                      # stock colours
        names = [os.path.basename(w) for w in t["wallpapers"]]
        self.assertEqual(names, ["0-mine.png", "1-a.png", "2-b.jpg", "9-added.webp"])
        self.assertTrue(t["wallpapers"][2].startswith(str(self.user)))         # user copy of 2-b

    def test_current_favorite_hidden_and_order(self):
        for slug in ("alpha", "beta", "gamma", "delta"):
            self.make_theme(self.system, slug)
        (self.state / "theme.name").write_text("gamma\n")
        (self.tm / "favorites.json").write_text(json.dumps(["delta", "../x", 5]))
        (self.tm / "hidden.json").write_text(json.dumps(["beta", "gamma"]))
        data = tc.list_themes()
        self.assertEqual(data["current"], "gamma")
        slugs = [t["slug"] for t in data["themes"]]
        self.assertEqual(slugs, ["delta", "alpha", "beta", "gamma"])            # favourites first
        by = {t["slug"]: t for t in data["themes"]}
        self.assertTrue(by["delta"]["favorite"])
        self.assertTrue(by["beta"]["hidden"])
        self.assertFalse(by["gamma"]["hidden"])                                  # the one in use shows
        self.assertTrue(by["gamma"]["current"])

    def test_modes(self):
        self.make_theme(self.system, "explicit", colors='mode = "light"\nbackground = "#000000"\n')
        self.make_theme(self.system, "marker", colors='background = "#000000"\n')
        (self.system / "marker" / "light.mode").write_text("")
        self.make_theme(self.system, "bright", colors='background = "#fafafa"\n')
        self.make_theme(self.system, "nocolors", colors=None)
        by = self.themes()
        self.assertEqual(by["explicit"]["mode"], "light")
        self.assertEqual(by["marker"]["mode"], "light")
        self.assertEqual(by["bright"]["mode"], "light")
        self.assertEqual(by["nocolors"]["mode"], "dark")
        self.assertEqual(by["nocolors"]["colors"], {})

    def test_colors_ansi_fallback_and_bad_values(self):
        self.make_theme(self.system, "old", colors='background = "#111111"\ncolor1 = "#ff0000"\n'
                        'color4 = "#0000ff"\nforeground = "red; drop"\ngreen = 5\n')
        colors = self.themes()["old"]["colors"]
        self.assertEqual(colors["red"], "#ff0000")
        self.assertEqual(colors["accent"], "#0000ff")
        self.assertNotIn("foreground", colors)
        self.assertNotIn("green", colors)

    def test_invalid_toml_and_huge_colors_file(self):
        self.make_theme(self.system, "broken", colors="this is = = not toml [[[")
        self.make_theme(self.system, "huge", colors='background = "#ffffff"\n' + "#" * (tc.MAX_COLORS_BYTES + 10))
        by = self.themes()
        self.assertEqual(by["broken"]["colors"], {})
        self.assertEqual(by["huge"]["colors"], {})

    def test_missing_preview_and_case_insensitive_preview(self):
        self.make_theme(self.system, "bare", preview=False)
        folder = self.make_theme(self.system, "shouty", preview=False)
        (folder / "Preview.JPG").write_bytes(b"\xff\xd8\xff")
        by = self.themes()
        self.assertIsNone(by["bare"]["preview"])
        self.assertEqual(by["shouty"]["preview"], str(folder / "Preview.JPG"))

    def test_hostile_folder_names_are_skipped(self):
        (self.user / "gifonly").mkdir()
        for name in ("Upper", ".hidden", "-rf", "has space", "semi;colon", "a\nb", "x" * 90):
            (self.user / name).mkdir()
        (self.user / "plainfile").write_text("not a theme")
        self.make_theme(self.user, "good")
        self.assertEqual(sorted(self.themes()), ["gifonly", "good"])

    def test_symlinked_theme_outside_is_listed_but_not_read(self):
        outside = self.base / "elsewhere/evil"
        outside.mkdir(parents=True)
        (outside / "colors.toml").write_text(COLORS)
        (outside / "preview.png").write_bytes(PNG)
        (outside / "backgrounds").mkdir()
        (outside / "backgrounds/a.png").write_bytes(PNG)
        (self.user / "evil").symlink_to(outside)
        t = self.themes()["evil"]
        self.assertTrue(t["linked"])
        self.assertIsNone(t["preview"])
        self.assertEqual(t["wallpapers"], [])
        self.assertEqual(t["colors"], {})

    def test_symlinked_theme_inside_roots_is_read(self):
        self.make_theme(self.system, "stock")
        (self.user / "alias").symlink_to(self.system / "stock")
        t = self.themes()["alias"]
        self.assertFalse(t["linked"])
        self.assertIsNotNone(t["preview"])

    def test_symlinked_images_inside_roots_are_refused_too(self):
        stock = self.make_theme(self.system, "stock", backgrounds=("a.png",))
        folder = self.make_theme(self.user, "linky", preview=False, backgrounds=("own.png",))
        (folder / "preview.png").symlink_to(stock / "preview.png")
        (folder / "backgrounds/b.png").symlink_to(stock / "backgrounds/a.png")
        t = self.themes()["linky"]
        self.assertIsNone(t["preview"])                       # never listed what can't be read
        self.assertEqual([os.path.basename(w) for w in t["wallpapers"]], ["own.png"])
        self.assertIsNone(tc.image_key(folder / "preview.png"))

    def test_symlinked_images_escaping_are_refused(self):
        secret = self.base / "secret.png"
        secret.write_bytes(PNG)
        folder = self.make_theme(self.user, "sneaky", preview=False, backgrounds=("ok.png",))
        (folder / "preview.png").symlink_to(secret)
        (folder / "backgrounds/leak.png").symlink_to(secret)
        (folder / "backgrounds/dangling.png").symlink_to(self.base / "missing.png")
        t = self.themes()["sneaky"]
        self.assertIsNone(t["preview"])
        self.assertEqual([os.path.basename(w) for w in t["wallpapers"]], ["ok.png"])
        self.assertIsNone(tc.read_image(folder / "preview.png"))
        self.assertIsNone(tc.read_image(secret))

    def test_wallpapers_skip_videos_and_dirs_and_are_capped(self):
        names = tuple(f"{i:03d}.png" for i in range(tc.MAX_WALLPAPERS + 15)) + ("intro.mp4", "notes.txt", "a.gif")
        folder = self.make_theme(self.system, "many", backgrounds=names)
        (folder / "backgrounds/intros").mkdir()
        (folder / "backgrounds/sub.png").mkdir()
        walls = self.themes()["many"]["wallpapers"]
        self.assertEqual(len(walls), tc.MAX_WALLPAPERS)
        self.assertTrue(all(w.endswith(".png") for w in walls))

    def test_hostile_theme_manager_files(self):
        self.make_theme(self.system, "one")
        (self.tm / "favorites.json").write_text("{not json")
        (self.tm / "hidden.json").write_text(json.dumps({"one": True}))
        (self.tm / "settings.json").write_text(json.dumps({"preview_flip_delay": 1e9,
                                                           "preview_big_auto_rotate": False}))
        data = tc.list_themes()
        self.assertFalse(data["themes"][0]["favorite"])
        self.assertFalse(data["themes"][0]["hidden"])
        self.assertEqual(data["delay"], 2.0)
        self.assertFalse(data["auto_rotate"])
        self.assertTrue(data["flip"])

    def test_theme_manager_json_symlink_and_fifo_refused(self):
        self.make_theme(self.system, "one")
        real = self.base / "fav.json"
        real.write_text(json.dumps(["one"]))
        (self.tm / "favorites.json").symlink_to(real)
        os.mkfifo(self.tm / "hidden.json")
        data = tc.list_themes()                   # must not block on the FIFO
        self.assertFalse(data["themes"][0]["favorite"])

    def test_no_themes_dirs_at_all(self):
        for d in (self.user, self.system):
            d.rmdir()
        data = tc.list_themes()
        self.assertEqual(data["themes"], [])

    def test_current_falls_back_to_omarchy_command(self):
        self.make_theme(self.system, "tokyo-night")
        self.run.return_value = core.Result(0, "Tokyo Night\n", "")
        self.assertEqual(tc.current_slug(), "tokyo-night")
        self.run.assert_called_with(["omarchy-theme-current"], timeout=10, max_bytes=4096)

    def test_current_unknown_or_missing_theme_is_none(self):
        self.make_theme(self.system, "unknown")              # even a theme called "unknown"
        self.run.return_value = core.Result(0, "Ghost Theme\n", "")
        self.assertEqual(tc.current_slug(), "")
        (self.system / "unknown").rename(self.system / "other")
        self.run.return_value = core.Result(0, "Unknown\n", "")
        self.assertEqual(tc.current_slug(), "")

    def test_current_bad_state_and_missing_omarchy(self):
        (self.state / "theme.name").write_text("../../etc\n")
        self.run.return_value = core.Result(None, "", "omarchy: not found")
        self.assertEqual(tc.current_slug(), "")
        self.run.return_value = core.Result(0, "Unknown; rm -rf ~\n", "")
        self.assertEqual(tc.current_slug(), "")


class ReadImageTests(ThemeTestCase):
    def test_reads_theme_image(self):
        folder = self.make_theme(self.system, "one")
        self.assertEqual(tc.read_image(folder / "preview.png"), PNG)

    def test_refuses_huge_wrong_extension_fifo_and_outside(self):
        folder = self.make_theme(self.system, "one", preview=False)
        big = folder / "preview.png"
        with open(big, "wb") as handle:
            handle.truncate(tc.MAX_IMAGE_BYTES + 1)
        self.assertIsNone(tc.read_image(big))
        self.assertIsNone(tc.read_image(big, max_bytes=10))
        (folder / "colors.png.toml").write_text("x")
        self.assertIsNone(tc.read_image(folder / "colors.png.toml"))
        os.mkfifo(folder / "fifo.png")
        self.assertIsNone(tc.read_image(folder / "fifo.png"))
        outside = self.base / "outside.png"
        outside.write_bytes(PNG)
        self.assertIsNone(tc.read_image(outside))
        self.assertIsNone(tc.read_image(self.system / "one/../../../outside.png"))

    def test_image_key(self):
        folder = self.make_theme(self.system, "one")
        key = tc.image_key(folder / "preview.png")
        self.assertEqual(key[0], str(folder / "preview.png"))
        self.assertEqual(key[2], len(PNG))
        self.assertIsNone(tc.image_key(folder / "missing.png"))
        self.assertIsNone(tc.image_key(folder))


def png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def make_png(width=4, height=3, extra=()) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\0" + b"\x10\x20\x30" * width for _ in range(height))
    return (tc.PNG_SIGNATURE + png_chunk(b"IHDR", ihdr) + b"".join(extra)
            + png_chunk(b"IDAT", zlib.compress(raw)) + png_chunk(b"IEND", b""))


def jpeg_segment(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def make_jpeg(width=640, height=480, app1=b"Exif\0\0garbage") -> bytes:
    sof = b"\x08" + struct.pack(">HH", height, width) + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return (b"\xff\xd8" + jpeg_segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0")
            + (jpeg_segment(0xE1, app1) if app1 is not None else b"") + jpeg_segment(0xC0, sof)
            + jpeg_segment(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00") + b"\x12\x34" + b"\xff\xd9")


def webp_chunk(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")


def make_webp(width=100, height=50, flags=0x08, chunks=None) -> bytes:
    vp8x = bytes([flags, 0, 0, 0]) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    vp8l = bytes([0x2F]) + ((width - 1) | ((height - 1) << 14)).to_bytes(4, "little") + b"\0" * 4
    body = b"WEBP" + b"".join(chunks if chunks is not None else
                               [webp_chunk(b"VP8X", vp8x), webp_chunk(b"VP8L", vp8l), webp_chunk(b"EXIF", b"II*\0bad")])
    return b"RIFF" + struct.pack("<I", len(body)) + body


class SafeImageTests(unittest.TestCase):
    def test_png_keeps_image_drops_metadata(self):
        data = make_png(extra=(png_chunk(b"eXIf", b"II*\0junk"), png_chunk(b"tEXt", b"k\0v"),
                               png_chunk(b"zTXt", b"k\0\0" + zlib.compress(b"x" * 1000)), png_chunk(b"tRNS", b"\0\0")))
        cleaned, width, height = tc.safe_image(data)
        self.assertEqual((width, height), (4, 3))
        self.assertNotIn(b"eXIf", cleaned)
        self.assertNotIn(b"tEXt", cleaned)
        self.assertNotIn(b"zTXt", cleaned)
        self.assertIn(b"tRNS", cleaned)
        self.assertIn(b"IDAT", cleaned)
        self.assertTrue(cleaned.endswith(png_chunk(b"IEND", b"")))

    def test_png_hostile(self):
        good = make_png()
        self.assertIsNone(tc.safe_image(good[:-6]))                                   # truncated
        self.assertIsNone(tc.safe_image(make_png(width=20000, height=10)))            # too wide
        self.assertIsNone(tc.safe_image(make_png(width=9000, height=9000)))           # too many pixels
        self.assertIsNone(tc.safe_image(make_png(width=0, height=10)))
        no_ihdr = tc.PNG_SIGNATURE + png_chunk(b"IDAT", b"") + png_chunk(b"IEND", b"")
        self.assertIsNone(tc.safe_image(no_ihdr))
        huge_len = good[:8] + struct.pack(">I", 2**31) + good[12:]
        self.assertIsNone(tc.safe_image(huge_len))
        # A small first IHDR followed by a second, huge one is refused, not passed on to the decoder.
        second_ihdr = png_chunk(b"IHDR", struct.pack(">IIBBBBB", 30000, 30000, 8, 2, 0, 0, 0))
        self.assertIsNone(tc.safe_image(make_png(extra=(second_ihdr,))))

    def test_jpeg_drops_app1_and_reads_sof(self):
        cleaned, width, height = tc.safe_image(make_jpeg())
        self.assertEqual((width, height), (640, 480))
        self.assertNotIn(b"Exif", cleaned)
        self.assertIn(b"JFIF", cleaned)
        self.assertTrue(cleaned.endswith(b"\x12\x34\xff\xd9"))

    def test_jpeg_metadata_after_scans_is_dropped(self):
        exif = jpeg_segment(0xE1, b"Exif\0\0MM\0*orientation")
        base = make_jpeg(app1=None)
        scan_data = b"\x12\xff\x00\x34\xff\xd3\x56"                 # a stuffed byte and a restart marker
        sos = jpeg_segment(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00")
        dht = jpeg_segment(0xC4, b"\x00" + b"\x00" * 16)
        head = base[:base.index(b"\xff\xda")]
        progressive = head + sos + scan_data + exif + dht + sos + b"\x78" + exif + jpeg_segment(0xFE, b"note") + b"\xff\xd9"
        cleaned, width, height = tc.safe_image(progressive)
        self.assertEqual((width, height), (640, 480))
        self.assertNotIn(b"Exif", cleaned)
        self.assertNotIn(b"note", cleaned)
        self.assertIn(scan_data, cleaned)
        self.assertIn(dht, cleaned)
        self.assertEqual(cleaned.count(b"\xff\xda"), 2)
        self.assertTrue(cleaned.endswith(b"\x78\xff\xd9"))

    def test_jpeg_without_eoi_or_second_sof_refused(self):
        data = make_jpeg()
        self.assertIsNone(tc.safe_image(data[:-2]))                                    # no EOI
        sof = data[data.index(b"\xff\xc0"):data.index(b"\xff\xda")]
        self.assertIsNone(tc.safe_image(data.replace(sof, sof + sof)))

    def test_jpeg_hostile(self):
        self.assertIsNone(tc.safe_image(make_jpeg(width=17000)))
        data = make_jpeg()
        self.assertIsNone(tc.safe_image(data[:30]))                                   # cut in a segment
        no_sof = b"\xff\xd8" + jpeg_segment(0xDA, b"\0") + b"\xff\xd9"
        self.assertIsNone(tc.safe_image(no_sof))
        bad_len = b"\xff\xd8\xff\xe1\x00\x01" + b"\0" * 20
        self.assertIsNone(tc.safe_image(bad_len))
        self.assertIsNone(tc.safe_image(b"\xff\xd8\xff\xd9"))

    def test_webp_drops_exif_and_flag(self):
        cleaned, width, height = tc.safe_image(make_webp())
        self.assertEqual((width, height), (100, 50))
        self.assertNotIn(b"EXIF", cleaned)
        self.assertEqual(cleaned[20] & 0x08, 0)                                        # VP8X flag cleared
        self.assertEqual(int.from_bytes(cleaned[4:8], "little"), len(cleaned) - 8)

    def test_webp_canvas_and_frame_must_agree(self):
        vp8x = bytes([0, 0, 0, 0]) + (9).to_bytes(3, "little") + (9).to_bytes(3, "little")   # 10 × 10
        big = bytes([0x2F]) + ((12000 - 1) | ((12000 - 1) << 14)).to_bytes(4, "little") + b"\0" * 4
        self.assertIsNone(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8X", vp8x), webp_chunk(b"VP8L", big)])))
        twice = make_webp(chunks=[webp_chunk(b"VP8X", vp8x), webp_chunk(b"VP8X", vp8x)])
        self.assertIsNone(tc.safe_image(twice))
        small = bytes([0x2F]) + (9 | (9 << 14)).to_bytes(4, "little") + b"\0" * 4
        self.assertIsNone(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8L", small), webp_chunk(b"VP8L", small)])))
        self.assertEqual(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8X", vp8x), webp_chunk(b"VP8L", small)]))[1:], (10, 10))

    def test_png_ihdr_must_be_13_bytes(self):
        good = make_png()
        ihdr = good[8:8 + 25]
        short = tc.PNG_SIGNATURE + png_chunk(b"IHDR", ihdr[8:16]) + good[8 + 25:]
        self.assertIsNone(tc.safe_image(short))

    def test_webp_hostile(self):
        self.assertIsNone(tc.safe_image(make_webp(flags=0x02)))                        # animated flag
        anim = make_webp(chunks=[webp_chunk(b"ANIM", b"\0" * 6)])
        self.assertIsNone(tc.safe_image(anim))
        self.assertIsNone(tc.safe_image(make_webp(width=16385)))
        self.assertIsNone(tc.safe_image(make_webp(chunks=[webp_chunk(b"EXIF", b"x")])))  # no frame
        data = make_webp()
        self.assertIsNone(tc.safe_image(data[:-4]))                                    # shorter than RIFF says

    def test_png_chunks_follow_the_spec_sizes(self):
        good = make_png()
        iend = png_chunk(b"IEND", b"")
        self.assertIsNotNone(tc.safe_image(make_png(extra=(png_chunk(b"PLTE", b"\0" * 768), png_chunk(b"tRNS", b"\0" * 4)))))
        refused = {
            "IEND with a body": good[:-len(iend)] + png_chunk(b"IEND", b"x" * 100),
            "big PLTE": make_png(extra=(png_chunk(b"PLTE", b"\0" * 771),)),
            "big tRNS": make_png(extra=(png_chunk(b"tRNS", b"\0" * 1000),)),
            "two PLTE": make_png(extra=(png_chunk(b"PLTE", b"\0" * 3),) * 2),
            "tRNS after IDAT": good[:-len(iend)] + png_chunk(b"tRNS", b"\0\0") + iend,
            "no IDAT": good[:33] + iend,
        }
        for label, data in refused.items():
            self.assertIsNone(tc.safe_image(data), label)

    def test_jpeg_with_a_second_soi_refused(self):
        data = make_jpeg(app1=None)
        nested = data.replace(b"\xff\xc0", b"\xff\xd8\xff\xc0", 1)
        self.assertIsNone(tc.safe_image(nested))

    def test_jpeg_markers_outside_the_allowlist_are_refused(self):
        # 0xFF00 <len> hides a huge SOF0 and EXIF from a walk that reads it as a segment, while a
        # decoder skips those bytes and reads the markers inside.
        big = jpeg_segment(0xC0, b"\x08" + struct.pack(">HH", 100, 16500) + b"\x01\x01\x11\x00")
        hidden = jpeg_segment(0xE1, b"Exif\0\0" + b"x" * 1000) + big
        sneaky = make_jpeg(width=10, height=10, app1=None).replace(
            b"\xff\xc0", b"\xff\x00" + struct.pack(">H", len(hidden) + 2) + hidden + b"\xff\xc0", 1)
        self.assertIsNone(tc.safe_image(sneaky))
        self.assertIsNone(tc.safe_image(sneaky, tc.MAX_WALLPAPER_EXTRA))
        base = make_jpeg(app1=None)
        for marker in (0x02, 0xBF, 0xC8, 0xDC, 0xDE, 0xDF, 0xF0, 0xFD):
            data = base.replace(b"\xff\xc0", jpeg_segment(marker, b"x" * 100) + b"\xff\xc0", 1)
            self.assertIsNone(tc.safe_image(data), hex(marker))
        # the usual tables still pass: DQT, DHT, DRI
        tables = jpeg_segment(0xDB, b"\0" + b"\1" * 64) + jpeg_segment(0xC4, b"\0" * 17) + jpeg_segment(0xDD, b"\0\0")
        self.assertIsNotNone(tc.safe_image(base.replace(b"\xff\xc0", tables + b"\xff\xc0", 1)))

    def test_webp_alpha_once_after_vp8x_before_the_frame(self):
        vp8x = bytes([0x10, 0, 0, 0]) + (9).to_bytes(3, "little") + (9).to_bytes(3, "little")
        key = b"\x10\x02\x00\x9d\x01\x2a" + (10).to_bytes(2, "little") + (10).to_bytes(2, "little")
        alph = webp_chunk(b"ALPH", b"\0" * 20)
        self.assertIsNotNone(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8X", vp8x), alph, webp_chunk(b"VP8 ", key)])))
        for label, chunks in {
            "twice": [webp_chunk(b"VP8X", vp8x), alph, alph, webp_chunk(b"VP8 ", key)],
            "after the frame": [webp_chunk(b"VP8X", vp8x), webp_chunk(b"VP8 ", key), alph],
            "without VP8X": [alph, webp_chunk(b"VP8 ", key)],
        }.items():
            self.assertIsNone(tc.safe_image(make_webp(chunks=chunks)), label)

    def test_webp_vp8x_is_10_bytes_first_and_vp8_a_key_frame(self):
        vp8x = bytes([0, 0, 0, 0]) + (9).to_bytes(3, "little") + (9).to_bytes(3, "little")
        small = bytes([0x2F]) + (9 | (9 << 14)).to_bytes(4, "little") + b"\0" * 4
        self.assertIsNotNone(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8X", vp8x), webp_chunk(b"VP8L", small)])))
        padded = make_webp(chunks=[webp_chunk(b"VP8X", vp8x + b"x" * 4000), webp_chunk(b"VP8L", small)])
        self.assertIsNone(tc.safe_image(padded))
        late = make_webp(chunks=[webp_chunk(b"VP8L", small), webp_chunk(b"VP8X", vp8x)])
        self.assertIsNone(tc.safe_image(late))
        key = b"\x10\x02\x00\x9d\x01\x2a" + (10).to_bytes(2, "little") + (10).to_bytes(2, "little")
        self.assertEqual(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8 ", key)]))[1:], (10, 10))
        inter = bytes([key[0] | 1]) + key[1:]
        self.assertIsNone(tc.safe_image(make_webp(chunks=[webp_chunk(b"VP8 ", inter)])))

    def test_other_formats_refused(self):
        for data in (b"", None, b"GIF89a\x10\x00\x10\x00", b"BM" + b"\0" * 60, b"<svg/>", b"\0" * 100):
            self.assertIsNone(tc.safe_image(data))

    def test_load_image_reads_and_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "themes/x/preview.png"
            path.parent.mkdir(parents=True)
            path.write_bytes(make_png(extra=(png_chunk(b"eXIf", b"bad"),)))
            with mock.patch.object(tc, "SYSTEM_THEMES", Path(tmp) / "themes"):
                result = tc.load_image(path)
            self.assertIsNotNone(result)
            self.assertNotIn(b"eXIf", result[0])


class DecodeThumbnailTests(unittest.TestCase):
    def setUp(self):
        self.run = mock.patch.object(core, "run").start()

    def tearDown(self):
        mock.patch.stopall()

    def answer(self, width, height, channels, pixels=None, code=0):
        import base64
        pixels = bytes(width * height * channels) if pixels is None else pixels
        out = json.dumps({"width": width, "height": height, "channels": channels}) + "\n" + base64.b64encode(pixels).decode()
        self.run.return_value = core.Result(code, out, "")

    def test_runs_a_limited_child_and_reads_its_pixels(self):
        self.answer(320, 180, 4)
        image = tc.decode_thumbnail("/t/preview.png", 320, 180)
        self.assertEqual((image["width"], image["height"], image["alpha"], len(image["pixels"])), (320, 180, True, 320 * 180 * 4))
        argv = self.run.call_args.args[0]
        self.assertEqual(argv[1:5], ["-E", "-s", str(Path(tc.__file__).resolve()), "--thumbnail"])
        self.assertEqual(argv[5:], ["--", "/t/preview.png", "320", "180"])
        self.assertLessEqual(self.run.call_args.kwargs["timeout"], 60)

    def test_refuses_bad_requests_without_running(self):
        for args in (("relative.png", 320, 180), ("/a\x00b.png", 320, 180), ("/t/p.png", 0, 180),
                     ("/t/p.png", 320, tc.THUMB_MAX_SIDE + 1), ("/t/p.png", "320", 180)):
            self.assertIsNone(tc.decode_thumbnail(*args))
        self.run.assert_not_called()

    def test_refuses_bad_answers(self):
        self.answer(320, 180, 4, code=None)                              # aborted, killed or timed out
        self.assertIsNone(tc.decode_thumbnail("/t/p.png", 320, 180))
        self.answer(320, 180, 4, pixels=b"\0" * 10)                       # short
        self.assertIsNone(tc.decode_thumbnail("/t/p.png", 320, 180))
        self.answer(5000, 180, 4)                                         # bigger than asked for
        self.assertIsNone(tc.decode_thumbnail("/t/p.png", 320, 180))
        self.answer(32, 18, 2)
        self.assertIsNone(tc.decode_thumbnail("/t/p.png", 320, 180))
        self.run.return_value = core.Result(0, "not json\n!!!", "")
        self.assertIsNone(tc.decode_thumbnail("/t/p.png", 320, 180))

    def test_gallery_allows_linked_cache_base_but_not_linked_file(self):
        import theme_market
        mock.patch.stopall()
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            actual = Path(tmp) / "real"
            actual.mkdir()
            cache.symlink_to(actual)
            with mock.patch.dict(os.environ, XDG_CACHE_HOME=str(cache)):
                preview = theme_market.cache_dir() / "nord.png"
                preview.parent.mkdir(parents=True)
                preview.write_bytes(make_png())
                self.assertIsNotNone(tc.decode_thumbnail(preview, 40, 30, gallery=True))
                alias = preview.with_name("alias.png")
                alias.symlink_to(preview)
                self.assertIsNone(tc.decode_thumbnail(alias, 40, 30, gallery=True))

    def test_real_child_decodes_a_stock_preview(self):
        import glob
        previews = sorted(glob.glob(str(tc.SYSTEM_THEMES / "*" / "preview.png")))
        if not previews:
            self.skipTest("no stock theme preview on this machine")
        mock.patch.stopall()                                            # the real plugins_core.run
        image = tc.decode_thumbnail(previews[0], 160, 90)
        self.assertIsNotNone(image)
        self.assertLessEqual(image["width"], 320)
        channels = 4 if image["alpha"] else 3
        self.assertEqual(len(image["pixels"]), image["width"] * image["height"] * channels)

    def test_scaled_size(self):
        self.assertEqual(tc._scaled(1920, 1080, 320, 180), (320, 180))
        self.assertEqual(tc._scaled(100, 50, 320, 180), (100, 50))          # never up
        width, height = tc._scaled(16384, 540, 320, 180)                    # a panorama stays small
        self.assertLessEqual(width, 640)
        self.assertLessEqual(height, 360)


class ApplyTests(ThemeTestCase):
    @property
    def SKIP(self):
        """omarchy-theme-set's env: no background step, and our stand-ins first on its PATH."""
        return {"OMARCHY_THEME_SKIP_BACKGROUND": "1",
                "PATH": str(self.apply_bin) + os.pathsep + (os.environ.get("PATH") or os.defpath)}

    def calls(self):
        return [c.args[0] for c in self.run.call_args_list]

    def snapshot_of(self, argv) -> Path:
        """The bg-set argument: a 0600 file in a fresh 0700 folder of our snapshot folder."""
        self.assertEqual(argv[0], "omarchy-theme-bg-set")
        path = Path(argv[1])
        self.assertEqual(path.parent.parent, self.snapshots)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.snapshots.stat().st_mode & 0o777, 0o700)
        return path

    def test_apply_runs_theme_set_without_background_step_then_bg_set_with_a_snapshot(self):
        folder = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        self.assertEqual(tc.apply_theme("nord"), {"ok": True, "error": ""})
        first = self.run.call_args_list[0]
        self.assertEqual(first.args[0], ["omarchy-theme-set", "nord"])
        self.assertEqual(first.kwargs, {"timeout": tc.APPLY_TIMEOUT, "max_bytes": 256 * 1024, "env": self.SKIP})
        snap = self.snapshot_of(self.calls()[1])
        self.assertEqual(snap.name, "1-a.png")
        self.assertEqual(snap.read_bytes(), (folder / "backgrounds/1-a.png").read_bytes())
        self.assertEqual(len(self.calls()), 2)

    def test_apply_skips_omarchys_background_thumbnail_pass(self):
        # omarchy-theme-set ends with omarchy-theme-bg-cache → omarchy-menu-images --cache-only,
        # which would decode every file of the theme's backgrounds; on its PATH both are no-ops.
        self.make_theme(self.system, "nord", backgrounds=("1-a.png", "2-b.png"))
        self.assertTrue(tc.apply_theme("nord")["ok"])
        env = self.run.call_args_list[0].kwargs["env"]
        self.assertEqual(env["PATH"].split(os.pathsep)[0], str(self.apply_bin))
        self.assertEqual(self.apply_bin.stat().st_mode & 0o777, 0o700)
        self.assertEqual(sorted(os.listdir(self.apply_bin)), sorted(tc.NO_THUMBNAIL_COMMANDS))
        for name in ("omarchy-theme-bg-cache", "omarchy-menu-images"):
            stand_in = self.apply_bin / name
            found = next(os.path.join(d, name) for d in env["PATH"].split(os.pathsep)
                         if os.access(os.path.join(d, name), os.X_OK))
            self.assertEqual(found, str(stand_in))                     # what a PATH lookup finds first
            self.assertFalse(stand_in.is_symlink())
            self.assertEqual(stand_in.stat().st_mode & 0o777, 0o700)
            self.assertEqual(stand_in.read_bytes(), tc.NO_THUMBNAIL_SCRIPT)
        # Run the way omarchy-theme-set runs it: the stand-in does nothing, the real one never starts.
        marker = self.base / "thumbnails-made"
        fake = self.base / "real-bin"
        fake.mkdir()
        for name in tc.NO_THUMBNAIL_COMMANDS:
            (fake / name).write_text(f"#!/bin/sh\necho {name} >> '{marker}'\n")
            (fake / name).chmod(0o755)
        path = str(self.apply_bin) + os.pathsep + str(fake) + os.pathsep + os.defpath
        script = ("omarchy-theme-bg-cache </dev/null >/dev/null 2>&1 &\nwait\n"
                  "omarchy-menu-images --cache-only \"$1\"\n")
        done = subprocess.run(["bash", "-c", script, "_", str(self.system / "nord/backgrounds")],
                              env={"PATH": path, "HOME": str(self.base)}, capture_output=True, timeout=10)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))
        self.assertFalse(marker.exists())

    def test_apply_rewrites_changed_stand_ins(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        self.assertTrue(tc.apply_theme("nord")["ok"])
        target = self.base / "elsewhere"
        target.write_text("#!/bin/sh\nvipsthumbnail \"$@\"\n")
        (self.apply_bin / "omarchy-menu-images").write_text("#!/bin/sh\nexec /usr/bin/omarchy-menu-images \"$@\"\n")
        (self.apply_bin / "omarchy-theme-bg-cache").unlink()
        (self.apply_bin / "omarchy-theme-bg-cache").symlink_to(target)
        self.assertTrue(tc.apply_theme("nord")["ok"])
        for name in tc.NO_THUMBNAIL_COMMANDS:
            self.assertFalse((self.apply_bin / name).is_symlink())
            self.assertEqual((self.apply_bin / name).read_bytes(), tc.NO_THUMBNAIL_SCRIPT)
        self.assertEqual(target.read_text(), "#!/bin/sh\nvipsthumbnail \"$@\"\n")      # not written through
        self.assertEqual(sorted(os.listdir(self.apply_bin)), sorted(tc.NO_THUMBNAIL_COMMANDS))   # no temp files

    def test_apply_refuses_when_the_stand_ins_cannot_be_prepared(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        shown = self.base / "shown.png"
        shown.write_bytes(make_png())
        (self.state / "background").symlink_to(shown)
        elsewhere = self.base / "not-ours"
        elsewhere.mkdir()
        self.apply_bin.parent.mkdir(parents=True)
        self.apply_bin.symlink_to(elsewhere)                       # a link: not our private folder
        error = {"ok": False, "error": "could not prepare the theme switch without thumbnails"}
        self.assertEqual(tc.apply_theme("nord"), error)
        self.apply_bin.unlink()
        self.apply_bin.mkdir(mode=0o700)
        self.apply_bin.chmod(0o777)                                # writable by others
        self.assertEqual(tc.apply_theme("nord"), error)
        self.run.assert_not_called()
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(os.readlink(self.state / "background"), str(shown))

    def test_apply_theme_named_like_a_set_hook(self):
        # `omarchy theme set gnome` would route to omarchy-theme-set-gnome; the direct call can't.
        self.make_theme(self.user, "gnome", backgrounds=("1-a.png",))
        self.assertTrue(tc.apply_theme("gnome")["ok"])
        self.assertEqual(self.calls()[0], ["omarchy-theme-set", "gnome"])

    def test_apply_refuses_bad_or_unknown_names_without_running(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        for slug in ("--help", "../nord", "Nord", "nord; reboot", "", "ghost"):
            self.assertFalse(tc.apply_theme(slug)["ok"], slug)
        self.run.assert_not_called()

    def test_apply_reports_failure_and_timeout(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        self.run.return_value = core.Result(1, "", "Theme 'nord' does not exist\n\x1b[31mmore")
        self.assertEqual(tc.apply_theme("nord"), {"ok": False, "error": "Theme 'nord' does not exist"})
        self.run.return_value = core.Result(None, "", "")
        self.assertEqual(tc.apply_theme("nord")["error"], "command failed")
        self.run.return_value = core.Result(None, "", "\n(timed out)")
        self.assertEqual(tc.apply_theme("nord")["error"], "(timed out)")

    def test_apply_without_omarchy(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        with mock.patch.object(tc.shutil, "which", return_value=None):
            self.assertFalse(tc.can_apply())
            self.assertFalse(tc.can_set_wallpaper())
            self.assertFalse(tc.list_themes()["can_apply"])
            self.assertEqual(tc.apply_theme("nord"), {"ok": False, "error": "omarchy-theme-set: not found"})
        # Apply always ends with omarchy-theme-bg-set, so it needs that too.
        with mock.patch.object(tc.shutil, "which", side_effect=lambda n: None if n == "omarchy-theme-bg-set" else "/usr/bin/x"):
            self.assertFalse(tc.can_apply())
            self.assertEqual(tc.apply_theme("nord"), {"ok": False, "error": "omarchy-theme-bg-set: not found"})
        self.run.assert_not_called()

    def test_explicit_wallpaper_beyond_preview_cap_and_saved_look(self):
        from types import SimpleNamespace
        from wallpaper import library, theme_looks
        names = tuple(f"{i:03d}.png" for i in range(tc.MAX_WALLPAPERS + 1))
        folder = self.make_theme(self.system, "many", backgrounds=names)
        theme = SimpleNamespace(slug="many")
        item = SimpleNamespace(name=names[-1], hidden=False, path=folder / "backgrounds" / names[-1])
        with mock.patch.object(library.core, "list_backgrounds", return_value=[item]), \
                mock.patch.object(library.core, "current_theme", side_effect=["other", "many"]), \
                mock.patch.object(theme_looks, "apply_look") as look, \
                mock.patch.object(theme_looks, "pending", return_value=[]):
            self.assertEqual(library.apply(theme, item), names[-1])
            look.assert_called_once_with("many")
        self.assertEqual(self.snapshot_of(self.calls()[1]).name, names[-1])
        item.path.write_bytes(b"not an image")
        self.assertFalse(tc.apply_theme("many", str(item.path))["ok"])

    def test_apply_with_wallpaper_runs_theme_set_then_bg_set(self):
        folder = self.make_theme(self.system, "nord", backgrounds=("1-a.png", "2-b.png"))
        (folder / "backgrounds/2-b.png").write_bytes(make_png(width=7, height=5))
        wall_b = str(folder / "backgrounds/2-b.png")
        self.assertEqual(tc.apply_theme("nord", wall_b), {"ok": True, "error": ""})
        self.assertEqual(self.calls()[0], ["omarchy-theme-set", "nord"])
        snap = self.snapshot_of(self.calls()[1])
        self.assertEqual((snap.name, snap.read_bytes()), ("2-b.png", make_png(width=7, height=5)))

    def test_apply_points_the_background_link_at_the_snapshot_before_theme_set(self):
        self.make_theme(self.system, "old", backgrounds=("1-x.png",))
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        (self.state / "theme.name").write_text("old\n")
        staged = self.state / "theme/backgrounds"
        staged.mkdir(parents=True)
        (staged / "1-x.png").write_bytes(make_png())
        (self.state / "background").symlink_to(staged / "1-x.png")
        (self.remembered / "old").write_text("/somewhere/else.png\n")
        seen = {}

        def theme_set(argv, **kwargs):
            if argv[0] == "omarchy-theme-set":
                # What the link names while the theme is swapped: the checked snapshot.
                seen["link"] = os.readlink(self.state / "background")
                seen["env"] = kwargs.get("env")
                # omarchy-theme-set remembers the old theme's wallpaper from the link...
                (self.remembered / "old").write_text(os.path.realpath(self.state / "background") + "\n")
                # ...and swaps the theme folder (a picture of the new theme under the old name).
                (staged / "1-x.png").write_bytes(b"not checked")
            return core.Result(0, "", "")

        self.run.side_effect = theme_set
        self.assertTrue(tc.apply_theme("nord")["ok"])
        snap = self.snapshot_of(self.calls()[1])
        self.assertEqual(seen, {"link": str(snap), "env": self.SKIP})
        self.assertEqual(os.readlink(self.state / "background"), str(snap))
        # The old theme keeps the picture it really showed, as Omarchy would have remembered it.
        self.assertEqual((self.remembered / "old").read_text(), os.path.realpath(staged / "1-x.png") + "\n")

    def test_failed_theme_set_puts_the_old_link_back_only_to_the_same_file(self):
        self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        shown = self.base / "shown.png"
        shown.write_bytes(make_png())
        (self.state / "background").symlink_to(shown)
        self.run.return_value = core.Result(1, "", "boom")
        self.assertEqual(tc.apply_theme("nord"), {"ok": False, "error": "boom"})
        self.assertEqual(os.readlink(self.state / "background"), str(shown))
        self.assertEqual(self.calls(), [["omarchy-theme-set", "nord"]])

        def replace_shown(argv, **_kwargs):
            shown.unlink()
            shown.write_bytes(b"another picture")        # same name, another file
            return core.Result(1, "", "boom")

        self.run.side_effect = replace_shown
        self.assertFalse(tc.apply_theme("nord")["ok"])
        self.assertEqual(Path(os.readlink(self.state / "background")).parent.parent, self.snapshots)

    def test_apply_without_a_pick_uses_the_remembered_then_the_first_checked_wallpaper(self):
        folder = self.make_theme(self.system, "nord", backgrounds=("1-a.png", "2-b.png", "3-c.png"))
        (self.remembered / "nord").write_text(str(self.snapshots / "0123456789abcdef/2-b.png") + "\n")
        self.assertTrue(tc.apply_theme("nord")["ok"])
        self.assertEqual(self.snapshot_of(self.calls()[1]).name, "2-b.png")
        # None remembered and the first one fails the checks: the next one that passes.
        self.run.reset_mock()
        (self.remembered / "nord").unlink()
        (folder / "backgrounds/1-a.png").write_bytes(make_png(width=17000, height=2))
        self.assertTrue(tc.apply_theme("nord")["ok"])
        self.assertEqual(self.snapshot_of(self.calls()[1]).name, "2-b.png")

    def test_apply_refuses_a_theme_without_a_checkable_wallpaper(self):
        folder = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        (folder / "backgrounds/1-a.png").write_bytes(PNG)                 # broken
        (folder / "backgrounds/2-b.gif").write_bytes(b"GIF89a")           # not a still picture we check
        self.make_theme(self.system, "bare")
        for slug in ("nord", "bare"):
            self.assertEqual(tc.apply_theme(slug),
                             {"ok": False, "error": "the theme has no wallpaper that passes the image checks"})
        self.run.assert_not_called()
        self.assertFalse((self.state / "background").exists())

    def test_apply_with_wallpaper_refuses_hostile_or_other_theme_paths(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        other = self.make_theme(self.system, "other", backgrounds=("2-b.png",))
        outside = self.base / "evil.png"
        outside.write_bytes(PNG)
        (nord / "backgrounds/link.png").symlink_to(outside)
        for bad in (
            str(other / "backgrounds/2-b.png"),
            str(outside),
            str(nord / "backgrounds/link.png"),
            str(nord / "preview.png"),
            "--help",
            "relative.png",
            f"{nord}/backgrounds/1-a.png\n--extra",
            f"{nord}/backgrounds/1-a.png\x00",
            "",
        ):
            self.assertFalse(tc.apply_theme("nord", bad)["ok"], repr(bad))
        self.run.assert_not_called()

    def test_set_wallpaper_requires_active_theme_and_verified_file(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png", "2-b.png"))
        wall_a = str(nord / "backgrounds/1-a.png")
        wall_b = str(nord / "backgrounds/2-b.png")
        # Another theme is active: refused without running omarchy-theme-bg-set.
        (self.state / "theme.name").write_text("other\n")
        self.assertEqual(tc.set_wallpaper("nord", wall_b), {"ok": False, "error": "theme is not active"})
        self.run.assert_not_called()
        (self.state / "theme.name").write_text("nord\n")
        self.assertEqual(tc.set_wallpaper("nord", wall_b), {"ok": True, "error": ""})
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.run.call_args.kwargs, {"timeout": 30, "max_bytes": 64 * 1024})
        self.assertEqual(self.snapshot_of(self.run.call_args.args[0]).read_bytes(), Path(wall_b).read_bytes())
        # Hostile path is refused.
        self.run.reset_mock()
        self.assertFalse(tc.set_wallpaper("nord", str(self.base / "nope.png"))["ok"])
        self.assertFalse(tc.set_wallpaper("nord", f"{wall_a}\n--bad")["ok"])
        self.run.assert_not_called()

    def test_snapshots_are_pruned_but_the_shown_one_stays(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        (self.state / "theme.name").write_text("nord\n")
        wall = str(nord / "backgrounds/1-a.png")
        made = []
        for _ in range(tc.KEEP_SNAPSHOTS + 4):
            self.assertTrue(tc.set_wallpaper("nord", wall)["ok"])
            made.append(self.snapshot_of(self.run.call_args.args[0]))
            if len(made) == 1:
                (self.state / "background").symlink_to(made[0])          # the shell linked the first one
        left = {p.parent.name for p in self.snapshots.iterdir() for p in [p / "1-a.png"]}
        self.assertIn(made[0].parent.name, left)
        self.assertIn(made[-1].parent.name, left)
        self.assertLessEqual(len(left), tc.KEEP_SNAPSHOTS + 2)
        # A snapshot on the desktop counts as the theme's wallpaper of that name.
        self.assertEqual(tc.current_background_name(), "1-a.png")

    def test_current_background_name_and_pinned_wallpaper(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png", "2-b.png"))
        (self.state / "theme.name").write_text("nord\n")
        staged_bg = self.state / "theme/backgrounds"
        staged_bg.mkdir(parents=True)
        (staged_bg / "2-b.png").write_bytes(PNG)
        (self.state / "background").symlink_to(staged_bg / "2-b.png")
        self.assertEqual(tc.current_background_name(), "2-b.png")
        self.assertEqual(self.themes()["nord"]["pinned_wallpaper"], str(nord / "backgrounds/2-b.png"))
        # Background pointing outside trusted roots is ignored.
        outside = self.base / "outside.png"
        outside.write_bytes(PNG)
        (self.state / "background").unlink()
        (self.state / "background").symlink_to(outside)
        self.assertEqual(tc.current_background_name(), "")
        self.assertIsNone(self.themes()["nord"]["pinned_wallpaper"])

    def test_symlinked_theme_folder_canonicalizes_wallpaper_and_rejects_control_chars(self):
        stock = self.make_theme(self.system, "stock", backgrounds=("1-a.png", "2-b.png"))
        (self.user / "alias").symlink_to(stock)
        (self.state / "theme.name").write_text("stock\n")
        listed_wall = self.themes()["alias"]["wallpapers"][1]
        self.assertEqual(tc.apply_theme("alias", listed_wall), {"ok": True, "error": ""})
        self.assertEqual(self.calls()[0], ["omarchy-theme-set", "alias"])
        self.assertEqual(self.snapshot_of(self.calls()[1]).name, "2-b.png")
        # Control characters in filenames are excluded from list_wallpapers and refused.
        self.run.reset_mock()
        (stock / "backgrounds/bad\rname.png").write_bytes(PNG)
        names = [os.path.basename(w) for w in self.themes()["stock"]["wallpapers"]]
        self.assertNotIn("bad\rname.png", names)
        self.assertFalse(tc.apply_theme("stock", str(stock / "backgrounds/bad\rname.png"))["ok"])
        self.run.assert_not_called()

    def test_original_swapped_or_grown_during_apply_never_reaches_the_shell(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        wall = nord / "backgrounds/1-a.png"
        checked = wall.read_bytes()
        outside = self.base / "evil.png"
        outside.write_bytes(PNG)
        for change in ("relink", "grow"):
            self.run.reset_mock()

            def during_theme_set(argv, **_kwargs):
                if argv[0] == "omarchy-theme-set":
                    wall.unlink()
                    if change == "relink":
                        wall.symlink_to(outside)
                    else:
                        wall.write_bytes(make_png(width=17000, height=2))
                return core.Result(0, "", "")

            self.run.side_effect = during_theme_set
            self.assertTrue(tc.apply_theme("nord", str(wall))["ok"], change)
            snap = self.snapshot_of(self.calls()[1])
            self.assertEqual(snap.read_bytes(), checked, change)          # the bytes checked, not the new file
            wall.unlink()
            wall.write_bytes(checked)

    def test_read_bytes_refuses_a_file_opened_outside_the_roots(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        wall = nord / "backgrounds/1-a.png"
        self.assertIsNotNone(tc.read_image(wall))
        # A folder swapped for a link between the path check and the open leads elsewhere.
        with mock.patch.object(tc, "_opened_path", return_value=str(self.base / "elsewhere.png")):
            self.assertIsNone(tc.read_image(wall))
        with mock.patch.object(tc, "_opened_path", return_value=""):
            self.assertIsNone(tc.read_image(wall))

    def test_write_theme_background_state_closes_fd_on_write_error(self):
        real_close = os.close
        closed = []

        def counting_close(fd):
            closed.append(fd)
            real_close(fd)

        with mock.patch.object(tc.os, "write", side_effect=OSError("disk full")), \
                mock.patch.object(tc.os, "close", side_effect=counting_close):
            tc._write_theme_background_state("nord", b"1-a.png\n")
        self.assertEqual(len(closed), 1)

    def test_wallpaper_ok_uses_the_preview_checks(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        wall = nord / "backgrounds/1-a.png"
        self.assertTrue(tc.wallpaper_ok(wall))
        cases = {
            "broken header": PNG,
            "truncated": make_png()[:-6],
            "too wide": make_png(width=20000, height=10),
            "too many pixels": make_png(width=9000, height=9000),
            "not an image": b"#!/bin/sh\n",
        }
        for label, data in cases.items():
            wall.write_bytes(data)
            self.assertFalse(tc.wallpaper_ok(wall), label)
        # Metadata the preview would strip, past the cap (the shell gets the original file).
        wall.write_bytes(make_png(extra=(png_chunk(b"tEXt", b"k\0" + b"x" * (tc.MAX_WALLPAPER_EXTRA + 1)),)))
        self.assertFalse(tc.wallpaper_ok(wall))
        wall.write_bytes(make_png() + b"\0" * (tc.MAX_WALLPAPER_EXTRA + 1))           # trailing bytes
        self.assertFalse(tc.wallpaper_ok(wall))
        wall.write_bytes(make_png(extra=(png_chunk(b"tEXt", b"k\0v"),)))               # small metadata is fine
        self.assertTrue(tc.wallpaper_ok(wall))

    def test_apply_and_set_wallpaper_refuse_wallpapers_failing_the_image_checks(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        wall = nord / "backgrounds/1-a.png"
        error = "wallpaper is too large or not a supported image"
        cases = {
            "oversized bytes": None,                       # a sparse file just past MAX_IMAGE_BYTES
            "oversized dimensions": make_png(width=17000, height=2),
            "broken header": PNG,
        }
        for label, data in cases.items():
            if data is None:
                wall.write_bytes(make_png())
                os.truncate(wall, tc.MAX_IMAGE_BYTES + 1)
            else:
                wall.write_bytes(data)
            self.run.reset_mock()
            (self.state / "theme.name").write_text("other\n")
            self.assertEqual(tc.apply_theme("nord", str(wall)), {"ok": False, "error": error}, label)
            (self.state / "theme.name").write_text("nord\n")
            self.assertEqual(tc.set_wallpaper("nord", str(wall)), {"ok": False, "error": error}, label)
            self.run.assert_not_called()

    def test_wallpaper_metadata_counted_inflated_and_animations_refused(self):
        nord = self.make_theme(self.system, "nord", backgrounds=("1-a.png",))
        wall = nord / "backgrounds/1-a.png"
        bomb = zlib.compress(b"\0" * (tc.MAX_WALLPAPER_EXTRA + 1024), 9)     # a few KiB on disk
        self.assertLess(len(bomb), 64 * 1024)
        refused = {
            "zTXt bomb": make_png(extra=(png_chunk(b"zTXt", b"Comment\0\0" + bomb),)),
            "iTXt bomb": make_png(extra=(png_chunk(b"iTXt", b"XML\0\x01\0en\0\0" + bomb),)),
            "iCCP bomb": make_png(extra=(png_chunk(b"iCCP", b"icc\0\0" + bomb),)),
            "broken zTXt": make_png(extra=(png_chunk(b"zTXt", b"Comment\0\0not zlib"),)),
            "cut iCCP": make_png(extra=(png_chunk(b"iCCP", b"icc\0\0" + zlib.compress(b"x" * 999)[:-4]),)),
            "APNG": make_png(extra=(png_chunk(b"acTL", b"\0\0\0\x02\0\0\0\0"),)),
            # empty stored deflate blocks: megabytes on disk that inflate to nothing
            "empty deflate blocks": make_png(extra=(png_chunk(b"zTXt", b"Comment\0\0\x78\x9c"
                                                              + b"\0\0\0\xff\xff" * (tc.MAX_WALLPAPER_EXTRA // 5 + 100)
                                                              + b"\x01\0\0\xff\xff\0\0\0\x01"),)),
            "big APP3": make_jpeg(app1=None).replace(b"\xff\xc0", jpeg_segment(0xE3, b"x" * 60000) * 40
                                                     + b"\xff\xc0", 1),
            "unknown WebP chunks": make_webp(chunks=[
                webp_chunk(b"VP8X", bytes([0, 0, 0, 0]) + (99).to_bytes(3, "little") + (49).to_bytes(3, "little")),
                webp_chunk(b"VP8L", bytes([0x2F]) + (99 | (49 << 14)).to_bytes(4, "little") + b"\0" * 4),
                *[webp_chunk(b"JUNK", b"x" * 60000)] * 40]),
        }
        for label, data in refused.items():
            wall.write_bytes(data)
            self.assertFalse(tc.wallpaper_ok(wall), label)
            self.run.reset_mock()
            (self.state / "theme.name").write_text("other\n")
            self.assertFalse(tc.apply_theme("nord", str(wall))["ok"], label)
            (self.state / "theme.name").write_text("nord\n")
            self.assertFalse(tc.set_wallpaper("nord", str(wall))["ok"], label)
            self.run.assert_not_called()
        # The preview drops this metadata unread, but an animation is never a still picture.
        self.assertIsNotNone(tc.safe_image(refused["zTXt bomb"]))
        self.assertIsNone(tc.safe_image(refused["APNG"]))
        # Normal metadata stays fine: a 600 KiB colour profile, a compressed iTXt, a JFIF APP0.
        profile = os.urandom(600 * 1024)
        for label, data in {
            "iCCP": make_png(extra=(png_chunk(b"iCCP", b"icc\0\0" + zlib.compress(profile)),)),
            "iTXt": make_png(extra=(png_chunk(b"iTXt", b"XML\0\x01\0en\0\0" + zlib.compress(b"<x/>" * 100)),)),
            "JPEG": make_jpeg(),
            "WebP": make_webp(),
        }.items():
            wall.write_bytes(data)
            self.assertTrue(tc.wallpaper_ok(wall), label)

    def test_jpeg_with_too_many_scans_is_refused(self):
        scan = jpeg_segment(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00") + b"\x12\x34"
        good = make_jpeg()
        head, tail = good.split(scan, 1)
        self.assertIsNotNone(tc.safe_image(head + scan * tc.MAX_JPEG_SCANS + tail))
        self.assertIsNone(tc.safe_image(head + scan * (tc.MAX_JPEG_SCANS + 1) + tail))

    def test_apply_and_undo_use_the_current_theme_from_the_page(self):
        import pages_theme

        app = mock.Mock()
        page = pages_theme.ThemePages(app)
        page.data = {"current": "nord", "can_apply": True}
        page.themes = {"nord": {"name": "Nord"}, "ocean": {"name": "Ocean"}}
        page.big_slug = "ocean"
        page.big_sources = page.themes["ocean"]["wallpapers"] = ["/ocean/blue.png"]
        page._busy_changed = mock.Mock()
        page._refresh_current = mock.Mock()

        def run_now(_app, worker, done, **kwargs):
            done(worker())

        with mock.patch.object(pages_theme, "run_async", run_now), \
                mock.patch.object(tc, "apply_theme", return_value={"ok": True}) as switch, \
                mock.patch.object(pages_theme.Adw, "Toast") as toast:
            page.apply("ocean")
            switch.assert_called_once_with("ocean", "/ocean/blue.png")
            self.assertEqual(page.applying, "")
            app.toasts.add_toast.assert_called_once_with(toast.return_value)
            toast.return_value.connect.call_args.args[1]()
            switch.assert_called_with("nord", None)
            self.assertEqual(page._refresh_current.call_count, 2)

    def test_pages_theme_set_current_updates_pinned_wallpaper(self):
        import pages_theme

        page = object.__new__(pages_theme.ThemePages)
        page.data = {"current": "nord"}
        page.themes = {
            "nord": {"slug": "nord", "current": False, "hidden": True, "wallpapers": ["/t/1-a.png", "/t/2-b.png"]},
            "other": {"slug": "other", "current": True, "hidden": False, "wallpapers": ["/t/x.png"], "pinned_wallpaper": "/t/x.png"},
        }
        page.cards = {}
        page.flow = None
        page._update_big = lambda: None
        page._update_status = lambda: None
        page._set_current("nord", "2-b.png")
        self.assertTrue(page.themes["nord"]["current"])
        self.assertFalse(page.themes["nord"]["hidden"])
        self.assertEqual(page.themes["nord"]["pinned_wallpaper"], "/t/2-b.png")
        self.assertFalse(page.themes["other"]["current"])
        self.assertIsNone(page.themes["other"]["pinned_wallpaper"])


class ThemeManagerTests(ThemeTestCase):
    def install(self, folder_name="ubruckhaus.theme-manager", mode=0o755) -> Path:
        folder = self.plugins / folder_name
        folder.mkdir()
        (folder / "manifest.json").write_text(json.dumps({"id": tc.THEME_MANAGER_ID}))
        script = folder / "theme-toggle"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(mode)
        return script

    def test_not_installed(self):
        self.assertIsNone(tc.theme_manager_toggle())
        with mock.patch.object(tc, "_launch") as launch:
            self.assertFalse(tc.open_theme_manager()["ok"])
        launch.assert_not_called()

    def test_opens_through_its_toggle_script(self):
        script = self.install(folder_name="tm-checkout")       # folder name ≠ id
        self.assertEqual(tc.theme_manager_toggle(), script)
        with mock.patch.object(tc, "_launch", return_value=(True, "")) as launch:
            self.assertTrue(tc.open_theme_manager()["ok"])
        launch.assert_called_once_with([str(script)])
        self.run.assert_not_called()

    def test_launch_is_detached_and_reports_exit(self):
        script = self.install()
        with mock.patch.object(core.subprocess, "Popen") as popen:
            popen.return_value.wait.return_value = 0
            self.assertEqual(tc._launch([str(script)]), (True, ""))
            kwargs = popen.call_args.kwargs
            self.assertTrue(kwargs["start_new_session"])
            for stream in ("stdin", "stdout", "stderr"):
                self.assertIs(kwargs[stream], core.subprocess.DEVNULL)
            popen.return_value.wait.return_value = 3
            self.assertEqual(tc._launch([str(script)]), (False, f"{script.name}: exit 3"))
            popen.return_value.wait.side_effect = [core.subprocess.TimeoutExpired("x", 2), 0]
            self.assertEqual(tc._launch([str(script)]), (True, ""))   # still running: its window is open
        self.assertEqual(tc._launch([]), (False, "invalid command"))
        self.assertEqual(tc._launch(["a\x00b"]), (False, "invalid command"))
        self.assertFalse(tc._launch(["/nonexistent/theme-toggle"])[0])

    def test_refuses_non_executable_writable_or_linked_script(self):
        script = self.install(mode=0o644)
        self.assertIsNone(tc.theme_manager_toggle())
        script.chmod(0o777)
        self.assertIsNone(tc.theme_manager_toggle())
        script.unlink()
        other = self.base / "evil.sh"
        other.write_text("#!/bin/sh\n")
        other.chmod(0o755)
        script.symlink_to(other)
        self.assertIsNone(tc.theme_manager_toggle())
        self.assertFalse(tc.open_theme_manager()["ok"])
        self.run.assert_not_called()

    def test_refuses_script_in_writable_folder(self):
        script = self.install()
        script.parent.chmod(0o777)
        try:
            self.assertIsNone(tc.theme_manager_toggle())
        finally:
            script.parent.chmod(0o755)
        self.assertEqual(tc.theme_manager_toggle(), script)

    def test_open_failure_is_reported(self):
        self.install()
        with mock.patch.object(tc, "_launch", return_value=(False, "exit 2")):
            self.assertEqual(tc.open_theme_manager(), {"ok": False, "error": "exit 2"})


if __name__ == "__main__":
    unittest.main()
