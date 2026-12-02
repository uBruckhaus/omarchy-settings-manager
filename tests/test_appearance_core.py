"""Tests for appearance_core.py. Every command goes to a fake runner and HOME / XDG_* point at a
temporary folder: nothing here touches the real fonts, cursor, gsettings or configs."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import appearance_core as ac  # noqa: E402
import hypr_core  # noqa: E402
import plugins_core as core  # noqa: E402

FAMILIES = "Adwaita Sans\nAdwaita Mono\nNoto Sans,Noto Sans UI\nJetBrainsMono Nerd Font\nFont 3\nNoto Sans\n"
MONO = "Adwaita Mono\nJetBrainsMono Nerd Font\n"


class FakeSystem:
    """Fake gsettings / fc-list / omarchy / hyprctl / pkill with a call log."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.gsettings = {
            "font-name": "'Adwaita Sans 11'",
            "document-font-name": "'Adwaita Sans 12'",
            "text-scaling-factor": "1.0",
            "font-antialiasing": "'grayscale'",
            "font-hinting": "'slight'",
            "font-rgba-order": "'rgb'",
            "cursor-theme": "'Adwaita'",
            "cursor-size": "24",
        }
        self.defaults = dict(self.gsettings)
        self.monospace = "JetBrainsMono Nerd Font"
        self.cjk = "default"
        self.fail: set[str] = set()
        self.launched: list[list[str]] = []

    def run(self, argv, timeout=20.0, max_bytes=0, env=None):
        argv = list(argv)
        self.calls.append(argv)
        name = " ".join(argv[:3])
        if any(name.startswith(f) for f in self.fail):
            return core.Result(1, "", "boom")
        if argv[0] == "gsettings":
            op, _schema, key = argv[1], argv[2], argv[3]
            if op == "get":
                return core.Result(0, self.gsettings[key] + "\n")
            if op == "set":
                self.gsettings[key] = argv[4]
                return core.Result(0, "")
            if op == "reset":
                self.gsettings[key] = self.defaults[key]
                return core.Result(0, "")
        if argv[0] == "fc-list":
            return core.Result(0, MONO if ":spacing=100" in argv else FAMILIES)
        if argv[:3] == ["omarchy", "font", "list"]:
            return core.Result(0, MONO)
        if argv[:3] == ["omarchy", "font", "current"]:
            return core.Result(0, self.monospace + "\n")
        if argv[:3] == ["omarchy", "font", "set"]:
            self.monospace = argv[3]
            return core.Result(0, "")
        if argv[:3] == ["omarchy", "font", "cjk"]:
            if len(argv) == 3:
                return core.Result(0, self.cjk + "\n")
            self.cjk = argv[3]
            return core.Result(0, "")
        if argv[:3] == ["omarchy", "display", "text"]:
            return core.Result(0, "")
        if argv[0] in ("hyprctl", "pkill"):
            if argv[:2] == ["hyprctl", "configerrors"]:
                return core.Result(0, "\n")
            return core.Result(0, "ok")
        return core.Result(1, "", f"unexpected {argv}")

    def launch(self, argv, timeout=2.0):
        self.launched.append(list(argv))
        return True, ""


class AppearanceTestBase(unittest.TestCase):
    which_map = {"gsettings": "/bin/gsettings", "omarchy": "/bin/omarchy", "alacritty": "/bin/alacritty",
                 "kitty": "/bin/kitty", "ghostty": "/bin/ghostty", "foot": "/bin/foot"}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        (self.home / ".config").mkdir(mode=0o755)
        self.sys_icons = self.root / "usr-share-icons"
        self.sys_icons.mkdir()
        self.fake = FakeSystem()
        env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
               "XDG_DATA_HOME": str(self.home / ".local/share"), "OMARCHY_PATH": str(self.root / "omarchy")}
        self.patches = [
            mock.patch.dict(os.environ, env),
            mock.patch.object(core, "run", self.fake.run),
            mock.patch.object(core, "launch", self.fake.launch),
            mock.patch.object(ac, "_which", lambda name: self.which_map.get(name)),
            mock.patch.object(ac, "SYSTEM_ICON_DIRS", (self.sys_icons,)),
            mock.patch.object(hypr_core, "HYPR_DIR", self.home / ".config/hypr"),
            mock.patch.object(hypr_core, "STATE_FILE", self.home / ".config/omarchy/settings-manager/hypr-state.json"),
        ]
        os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        for p in self.patches:
            p.start()
        os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class GVariantTests(unittest.TestCase):
    def test_parse_values(self):
        self.assertEqual(ac.parse_gvariant("'Adwaita Sans 11'\n"), "Adwaita Sans 11")
        self.assertEqual(ac.parse_gvariant('"It\'s 11"'), "It's 11")
        self.assertEqual(ac.parse_gvariant("'a\\'b'"), "a'b")
        self.assertEqual(ac.parse_gvariant("1.3635999999999999"), 1.3635999999999999)
        self.assertEqual(ac.parse_gvariant("uint32 24"), 24)
        self.assertIsNone(ac.parse_gvariant("nan"))
        self.assertIsNone(ac.parse_gvariant(""))

    def test_quote_round_trip(self):
        for text in ("plain", "it's", "back\\slash"):
            self.assertEqual(ac.parse_gvariant(ac.gvariant_string(text)), text)


class FontNameTests(unittest.TestCase):
    def test_parse_and_format(self):
        self.assertEqual(ac.parse_font_name("Adwaita Sans 11"), ("Adwaita Sans", 11.0))
        self.assertEqual(ac.parse_font_name("Noto Sans Bold 10.5"), ("Noto Sans Bold", 10.5))
        self.assertEqual(ac.parse_font_name("Font 3, 11"), ("Font 3", 11.0))
        self.assertEqual(ac.parse_font_name("Sans"), ("Sans", None))
        self.assertEqual(ac.parse_font_name(None), ("", None))
        self.assertEqual(ac.format_font_name("Adwaita Sans", 11.0), "Adwaita Sans 11")
        self.assertEqual(ac.format_font_name("Font 3", 10.5), "Font 3, 10.5")

    def test_split_style_finds_listed_family(self):
        self.assertEqual(ac.split_style("Noto Sans Bold Italic", ["Noto Sans"]), "Noto Sans")
        self.assertEqual(ac.split_style("noto sans", ["Noto Sans"]), "Noto Sans")
        self.assertEqual(ac.split_style("Unknown Bold", ["Noto Sans"]), "Unknown Bold")

    def test_clean_family_rejects_controls_and_long(self):
        self.assertEqual(ac.clean_family("ok\n"), "ok")
        self.assertEqual(ac.clean_family("bad\x1bname"), "")
        self.assertEqual(ac.clean_family("x" * 200), "")


class FontsTests(AppearanceTestBase):
    def test_read_fonts(self):
        data = ac.read_fonts()
        self.assertIn("Noto Sans", data["families"])
        self.assertEqual(data["families"].count("Noto Sans"), 1)
        self.assertEqual(data["interface"]["family"], "Adwaita Sans")
        self.assertEqual(data["interface"]["size"], 11.0)
        self.assertEqual(data["document"]["size"], 12.0)
        self.assertEqual(data["monospace"], "JetBrainsMono Nerd Font")
        self.assertEqual(data["monospace_families"], ["Adwaita Mono", "JetBrainsMono Nerd Font"])
        by_pkg = {f["package"]: f for f in data["nerd_fonts"]}
        self.assertEqual(len(by_pkg), 6)   # Omarchy's menu file missing → the built-in list
        self.assertFalse(by_pkg["ttf-firacode-nerd"]["installed"])

    def test_set_font_validates_family_and_clamps(self):
        ok, _ = ac.set_font("font-name", "noto sans", 200)
        self.assertTrue(ok)
        self.assertEqual(self.fake.gsettings["font-name"], "'Noto Sans 72'")
        ok, _ = ac.set_font("document-font-name", "Font 3", 10.3)
        self.assertTrue(ok)
        self.assertEqual(self.fake.gsettings["document-font-name"], "'Font 3, 10.5'")
        ok, msg = ac.set_font("font-name", "Comic'; rm -rf /", 11)
        self.assertFalse(ok)
        self.assertIn("not found", msg)
        ok, _ = ac.set_font("monospace-font-name", "Noto Sans", 11)
        self.assertFalse(ok)

    def test_set_monospace_only_listed(self):
        ok, _ = ac.set_monospace("Adwaita Mono")
        self.assertTrue(ok)
        self.assertIn(["omarchy", "font", "set", "Adwaita Mono"], self.fake.calls)
        ok, _ = ac.set_monospace("Noto Sans")
        self.assertFalse(ok)

    def test_reset_fonts_restores_defaults_and_omarchy_monospace(self):
        self.fake.gsettings["font-name"] = "'Noto Sans 20'"
        self.fake.monospace = "Adwaita Mono"
        ok, _ = ac.reset_fonts()
        self.assertTrue(ok)
        self.assertEqual(self.fake.gsettings["font-name"], "'Adwaita Sans 11'")
        self.assertEqual(self.fake.monospace, "JetBrainsMono Nerd Font")

    def test_nerd_font_install_uses_menu_list_and_visible_terminal(self):
        menu = self.root / "omarchy/default/omarchy/omarchy-menu.jsonc"
        menu.parent.mkdir(parents=True)
        menu.write_text(
            '{\n  "install.style.font": {"icon":"x","label":"Font"},\n'
            '  "install.style.font.fira": {"icon":"","label":"Fira Code","action":"omarchy-install-font '
            "'Fira Code' ttf-firacode-nerd 'FiraCode Nerd Font'\"},\n"
            '  "install.style.font.bad": {"label":"Bad","action":"omarchy-install-font x \'Bad;pkg\' y"},\n'
            '  "install.style.font.evil": {"label":"Evil","action":"rm -rf / a b"}\n}\n')
        fonts = ac.nerd_fonts()
        self.assertEqual(fonts, [("Fira Code", "Fira Code", "ttf-firacode-nerd", "FiraCode Nerd Font")])
        ok, _ = ac.install_nerd_font("ttf-firacode-nerd")
        self.assertTrue(ok)
        self.assertEqual(self.fake.launched,
                         [["omarchy", "install", "font", "Fira Code", "ttf-firacode-nerd", "FiraCode Nerd Font"]])
        ok, _ = ac.install_nerd_font("ttf-evil")
        self.assertFalse(ok)
        self.assertEqual(len(self.fake.launched), 1)


class TextSizeTests(AppearanceTestBase):
    ALACRITTY = ('general.import = [ "~/.local/state/omarchy/current/theme/alacritty.toml" ]\n\n'
                 "[window]\npadding.x = 14\n\n[font]\nnormal = { family = \"JetBrainsMono Nerd Font\" }\n"
                 "size = 12\n\n[keyboard]\nbindings = []\n")

    def test_scaling_clamped(self):
        ok, _ = ac.set_text_scaling(500)
        self.assertTrue(ok)
        self.assertEqual(self.fake.gsettings["text-scaling-factor"], "3.0")
        ac.set_text_scaling(125)
        self.assertEqual(self.fake.gsettings["text-scaling-factor"], "1.25")
        ac.set_text_scaling("x")
        self.assertEqual(self.fake.gsettings["text-scaling-factor"], "1.0")

    def test_desktop_text_size_reads_shell_toml_and_runs_omarchy(self):
        self.assertEqual(ac.read_desktop_text_size(), 12)
        self.write(".config/omarchy/shell.toml", "[bar]\nbase-size = 99\n[font]\nbase-size = 16\n")
        self.assertEqual(ac.read_desktop_text_size(), 16)
        ac.set_desktop_text_size(40)
        self.assertIn(["omarchy", "display", "text", "size", "20"], self.fake.calls)
        ac.reset_text_size()
        self.assertIn(["omarchy", "display", "text", "size", "reset"], self.fake.calls)

    def test_alacritty_size_only_in_font_table(self):
        path = self.write(".config/alacritty/alacritty.toml", self.ALACRITTY)
        os.chmod(path, 0o640)
        terms = {t["id"]: t for t in ac.read_terminals()}
        self.assertEqual(terms["alacritty"]["size"], 12.0)
        ok, msg = ac.set_terminal_size("alacritty", 10.5)
        self.assertTrue(ok, msg)
        text = path.read_text()
        self.assertEqual(text, self.ALACRITTY.replace("size = 12", "size = 10.5"))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)

    def test_alacritty_without_font_table_appends_one(self):
        path = self.write(".config/alacritty/alacritty.toml", "[window]\nsize = 3\n")
        ac.set_terminal_size("alacritty", 11)
        self.assertEqual(path.read_text(), "[window]\nsize = 3\n\n[font]\nsize = 11\n")
        path.write_text("font.size = 8\n[window]\nx = 1\n")
        ac.set_terminal_size("alacritty", 9)
        self.assertEqual(path.read_text(), "font.size = 9\n[window]\nx = 1\n")

    def test_kitty_and_ghostty_keys(self):
        kitty = self.write(".config/kitty/kitty.conf", "include x.conf\n# font_size 12\nfont_size 12.0\nfont_family X\n")
        ghostty = self.write(".config/ghostty/config", "font-family = \"X\"\nfont-size = 12\nresize-overlay = never\n")
        self.assertTrue(ac.set_terminal_size("kitty", 14)[0])
        self.assertTrue(ac.set_terminal_size("ghostty", 13.5)[0])
        self.assertEqual(kitty.read_text(), "include x.conf\n# font_size 12\nfont_size 14.0\nfont_family X\n")
        self.assertEqual(ghostty.read_text(), "font-family = \"X\"\nfont-size = 13.5\nresize-overlay = never\n")
        self.assertIn(["pkill", "-USR1", "-x", "kitty"], self.fake.calls)
        self.assertIn(["pkill", "-USR2", "-x", "ghostty"], self.fake.calls)

    def test_kitty_created_when_missing_others_refused(self):
        ok, _ = ac.set_terminal_size("kitty", 11)
        self.assertTrue(ok)
        self.assertEqual((self.home / ".config/kitty/kitty.conf").read_text(), "font_size 11.0\n")
        ok, msg = ac.set_terminal_size("ghostty", 11)
        self.assertFalse(ok)
        ok, _ = ac.set_terminal_size("../../etc", 11)
        self.assertFalse(ok)

    def test_foot_primary_font_size(self):
        path = self.write(".config/foot/foot.ini",
                          "include=x.ini\n\n[main]\nfont=JetBrainsMono Nerd Font:size=12,Noto:size=8\n[colors]\nfont=z\n")
        self.assertEqual({t["id"]: t for t in ac.read_terminals()}["foot"]["size"], 12.0)
        ac.set_terminal_size("foot", 10)
        self.assertIn("font=JetBrainsMono Nerd Font:size=10,Noto:size=8\n", path.read_text())
        self.assertIn("[colors]\nfont=z\n", path.read_text())

    def test_symlinked_config_is_followed_and_kept_a_link(self):
        real = self.write("dotfiles/ghostty", "font-size = 12\n")
        link = self.home / ".config/ghostty/config"
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        self.assertTrue(ac.set_terminal_size("ghostty", 15)[0])
        self.assertTrue(link.is_symlink())
        self.assertEqual(real.read_text(), "font-size = 15\n")

    def test_uninstalled_terminal_hidden(self):
        with mock.patch.object(ac, "_which", lambda name: None):
            self.assertEqual(ac.read_terminals(), [])


class RenderingTests(AppearanceTestBase):
    def test_apply_writes_gsettings_and_managed_file(self):
        ok, msg = ac.set_rendering("rgba", "full", "bgr")
        self.assertTrue(ok, msg)
        self.assertEqual(self.fake.gsettings["font-antialiasing"], "'rgba'")
        self.assertEqual(self.fake.gsettings["font-rgba-order"], "'bgr'")
        path = ac.rendering_file()
        self.assertEqual(path, self.home / ".config/fontconfig/conf.d/60-settings-manager-rendering.conf")
        text = path.read_text()
        self.assertIn(ac.RENDERING_MARKER, text)
        self.assertIn("<const>hintfull</const>", text)
        self.assertIn("<const>bgr</const>", text)
        data = ac.read_rendering()
        self.assertTrue(data["managed"])
        self.assertEqual((data["antialiasing"], data["hinting"], data["rgba"]), ("rgba", "full", "bgr"))

    def test_grayscale_and_none(self):
        text = ac.render_fontconfig("none", "none", "rgb")
        self.assertIn("<bool>false</bool></edit>", text)
        self.assertIn("<const>none</const>", text)
        self.assertIn("<const>hintnone</const>", text)

    def test_invalid_choices_refused(self):
        self.assertFalse(ac.set_rendering("subpixel", "slight", "rgb")[0])
        self.assertFalse(ac.set_rendering("rgba", "slight", "xyz")[0])
        self.assertFalse(ac.rendering_file().exists())

    def test_reset_removes_only_our_file_and_never_omarchys(self):
        omarchy_conf = self.write(".config/fontconfig/fonts.conf", "<fontconfig/>")
        cjk = self.write(".config/fontconfig/conf.d/50-omarchy-input-method.conf", "<fontconfig/>")
        ac.set_rendering("grayscale", "slight", "rgb")
        self.fake.gsettings["font-hinting"] = "'full'"
        self.assertTrue(ac.reset_rendering()[0])
        self.assertFalse(ac.rendering_file().exists())
        self.assertEqual(self.fake.gsettings["font-hinting"], "'slight'")
        self.assertTrue(omarchy_conf.exists() and cjk.exists())

    def test_foreign_file_with_our_name_left_alone(self):
        path = self.write(".config/fontconfig/conf.d/60-settings-manager-rendering.conf", "<fontconfig>mine</fontconfig>")
        ok, msg = ac.set_rendering("grayscale", "slight", "rgb")
        self.assertFalse(ok)
        self.assertIn("left alone", msg)
        ok, _ = ac.reset_rendering()
        self.assertFalse(ok)
        self.assertEqual(path.read_text(), "<fontconfig>mine</fontconfig>")


class CjkTests(AppearanceTestBase):
    def test_read_and_set(self):
        self.assertEqual(ac.read_cjk()["variant"], "default")
        self.assertTrue(ac.set_cjk("jp")[0])
        self.assertEqual(ac.read_cjk()["variant"], "jp")
        self.assertFalse(ac.set_cjk("xx; reboot")[0])


class CursorTests(AppearanceTestBase):
    def make_theme(self, base: Path, name: str, hyprcursor: bool = False):
        folder = base / name
        (folder / "cursors").mkdir(parents=True)
        if hyprcursor:
            (folder / "manifest.hl").write_text("name = x\n")

    def test_list_themes(self):
        self.make_theme(self.sys_icons, "Adwaita")
        self.make_theme(self.home / ".local/share/icons", "Bibata", hyprcursor=True)
        (self.sys_icons / "hicolor").mkdir()            # icons only, no cursors
        (self.sys_icons / "bad;name").mkdir()
        names = [t["name"] for t in ac.list_cursor_themes()]
        self.assertEqual(names, ["Adwaita", "Bibata"])

    def test_set_cursor_writes_gsettings_lua_and_live(self):
        self.make_theme(self.home / ".icons", "Bibata", hyprcursor=True)
        (self.home / ".config/hypr").mkdir()
        (self.home / ".config/hypr/hyprland.lua").write_text("-- user config\n")
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "test"}):
            ok, msg = ac.set_cursor("Bibata", 500)
        self.assertTrue(ok, msg)
        self.assertEqual(self.fake.gsettings["cursor-theme"], "'Bibata'")
        self.assertEqual(self.fake.gsettings["cursor-size"], "128")
        lua = (self.home / ".config/hypr/settings-manager.lua").read_text()
        self.assertIn('hl.env("XCURSOR_THEME", "Bibata")', lua)
        self.assertIn('hl.env("HYPRCURSOR_THEME", "Bibata")', lua)
        self.assertIn('hl.env("XCURSOR_SIZE", "128")', lua)
        self.assertIn(["hyprctl", "setcursor", "Bibata", "128"], self.fake.calls)
        self.assertIn(["hyprctl", "reload"], self.fake.calls)
        self.assertEqual(ac.read_cursor()["theme"], "Bibata")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "test"}):
            ok, msg = ac.reset_cursor()
        self.assertTrue(ok, msg)
        lua = (self.home / ".config/hypr/settings-manager.lua").read_text()
        self.assertNotIn("XCURSOR", lua)
        self.assertEqual(self.fake.calls[-1], ["hyprctl", "setcursor", "Adwaita", "24"])
        self.assertNotIn("cursor", hypr_core.read_managed_state())

    def test_unknown_theme_refused(self):
        ok, _ = ac.set_cursor("Nope", 24)
        self.assertFalse(ok)
        self.assertFalse(any(c[0] == "hyprctl" for c in self.fake.calls))

    def test_off_hyprland_no_hyprctl(self):
        self.make_theme(self.sys_icons, "Adwaita")
        ok, msg = ac.set_cursor("Adwaita", 32)
        self.assertTrue(ok, msg)
        self.assertFalse(any(c[0] == "hyprctl" for c in self.fake.calls))

    def test_render_lua_ignores_bad_cursor_state(self):
        lua = hypr_core.render_lua({"cursor": {"theme": 'x")\nos.execute("y', "size": 24}})
        self.assertNotIn("XCURSOR", lua)
        lua = hypr_core.render_lua({"cursor": {"theme": "Adwaita", "size": True}})
        self.assertNotIn("XCURSOR", lua)


class UndoAndReadAllTests(AppearanceTestBase):
    def test_snapshot_restore(self):
        snap = ac.gsettings_snapshot(["font-name", "text-scaling-factor", "cursor-size"])
        ac.set_text_scaling(150)
        ac.set_font("font-name", "Noto Sans", 14)
        self.assertTrue(ac.restore_gsettings(snap)[0])
        self.assertEqual(self.fake.gsettings["font-name"], "'Adwaita Sans 11'")
        self.assertEqual(self.fake.gsettings["text-scaling-factor"], "1.0")
        self.assertFalse(ac.restore_gsettings({"font-name": "bad\nvalue"})[0])
        self.assertFalse(ac.restore_gsettings({"not-a-key": 1})[0])

    def test_read_all_isolates_failures(self):
        with mock.patch.object(ac, "read_cjk", side_effect=RuntimeError("broken")):
            data = ac.read_all()
        self.assertEqual(data["cjk"], {"error": "broken"})
        self.assertIn("families", data["fonts"])

    def test_gsettings_failure_reported(self):
        self.fake.fail.add("gsettings set")
        ok, msg = ac.set_text_scaling(110)
        self.assertFalse(ok)
        self.assertIn("boom", msg)


if __name__ == "__main__":
    unittest.main()
