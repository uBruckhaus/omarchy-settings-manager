"""Tests for appearance_core.py. Every command goes to a fake runner and HOME / XDG_* point at a
temporary folder: nothing here touches the real fonts, cursor, gsettings or configs."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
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
        self.killed: list[tuple[int, int]] = []
        (self.root / "proc").mkdir()
        env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
               "XDG_DATA_HOME": str(self.home / ".local/share"), "OMARCHY_PATH": str(self.root / "omarchy")}
        self.patches = [
            mock.patch.dict(os.environ, env),
            mock.patch.object(core, "run", self.fake.run),
            mock.patch.object(core, "launch", self.fake.launch),
            mock.patch.object(ac, "_which", lambda name: self.which_map.get(name)),
            mock.patch.object(ac, "SYSTEM_ICON_DIRS", (self.sys_icons,)),
            mock.patch.object(ac, "PROC_DIR", str(self.root / "proc")),
            mock.patch.object(ac.os, "kill", self._fake_kill),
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

    def _fake_kill(self, pid, sig):
        self.killed.append((pid, sig))

    def fake_process(self, pid: int, exe: str) -> None:
        proc = self.root / "proc" / str(pid)
        proc.mkdir()
        (proc / "exe").symlink_to(exe)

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

    def test_nerd_font_menu_owned_by_root_is_read_foreign_or_writable_is_not(self):
        menu = self.root / "omarchy/default/omarchy/omarchy-menu.jsonc"
        menu.parent.mkdir(parents=True)
        menu.write_text('{\n  "install.style.font.fira": {"label":"Fira Code","action":"omarchy-install-font '
                        "'Fira Code' ttf-firacode-nerd 'FiraCode Nerd Font'\"},\n"
                        '  "install.style.font.dash": {"label":"Dash","action":"omarchy-install-font '
                        "-x ttf-dash-nerd 'Dash Nerd Font'\"}\n}\n")
        os.chmod(menu, 0o644)
        fira = [("Fira Code", "Fira Code", "ttf-firacode-nerd", "FiraCode Nerd Font")]
        real_fstat = os.fstat

        def fstat_as(uid):
            def fake(fd):
                st = real_fstat(fd)
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, uid, st.st_gid,
                                       st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
            return fake

        with mock.patch.object(ac.os, "fstat", fstat_as(0)):            # /usr/share/omarchy is root's
            self.assertEqual(ac.nerd_fonts(), fira)                      # and a name starting "-" is dropped
        with mock.patch.object(ac.os, "fstat", fstat_as(os.getuid() + 4242)):   # another user's file
            self.assertEqual(ac.nerd_fonts(), list(ac.NERD_FONTS_FALLBACK))
        os.chmod(menu, 0o664)                                            # group-writable
        self.assertEqual(ac.nerd_fonts(), list(ac.NERD_FONTS_FALLBACK))
        os.chmod(menu, 0o644)
        link = menu.with_name("link.jsonc")
        link.symlink_to(menu)
        self.assertIsNone(ac._read_system_text(link))                    # never through a link
        fifo = menu.with_name("fifo.jsonc")
        os.mkfifo(fifo)
        self.assertIsNone(ac._read_system_text(fifo))                    # never blocks on a FIFO
        self.assertIsNone(ac._read_system_text(menu, max_bytes=10))      # oversized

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
        self.assertFalse([c for c in self.fake.calls if c[0] == "pkill"])   # never by name

    def test_reload_signal_only_to_own_processes_of_the_real_binary(self):
        import signal
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        kitty, ghostty, other = bin_dir / "kitty", bin_dir / "ghostty", bin_dir / "kitty-lookalike"
        for f in (kitty, ghostty, other):
            f.write_text("")
        (bin_dir / "kitty-link").symlink_to(kitty)
        self.which_map = dict(self.which_map, kitty=str(bin_dir / "kitty-link"), ghostty=str(ghostty))
        self.fake_process(101, str(kitty))                    # the real kitty: signalled
        self.fake_process(102, str(kitty) + " (deleted)")     # kitty after an upgrade: signalled
        self.fake_process(103, str(other))                    # a process merely named kitty: left alone
        self.fake_process(104, str(ghostty))
        self.fake_process(os.getpid(), str(kitty))            # never this process
        (self.root / "proc" / "self").mkdir()                 # non-numeric entries skipped
        (self.root / "proc" / "105").mkdir()                  # exe unreadable (another user's): skipped
        real_stat = os.stat

        def stat_uid(path, *a, **kw):
            st = real_stat(path, *a, **kw)
            if str(path).endswith("/proc/104"):              # ghostty of another user
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, os.getuid() + 1,
                                       st.st_gid, st.st_size, 0, 0, 0))
            return st

        with mock.patch.object(ac, "_which", lambda name: self.which_map.get(name)), \
                mock.patch.object(ac.os, "stat", stat_uid):
            self.assertEqual(ac.signal_own_terminals("kitty"), 2)
            self.assertEqual(ac.signal_own_terminals("ghostty"), 0)
            self.assertEqual(ac.signal_own_terminals("alacritty"), 0)
            self.assertEqual(ac.signal_own_terminals("../x"), 0)
        self.assertEqual(sorted(self.killed), [(101, signal.SIGUSR1), (102, signal.SIGUSR1)])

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

    def _overlap_animation_and_cursor(self, animation_reload_fails: bool):
        """Animations (thread A) stop inside their Hyprland reload; a cursor save (B) starts then."""
        self.make_theme(self.home / ".icons", "Bibata", hyprcursor=True)
        (self.home / ".config/hypr").mkdir()
        (self.home / ".config/hypr/hyprland.lua").write_text("-- user config\n")
        entered, release = threading.Event(), threading.Event()
        fake_run = self.fake.run

        def run(argv, **kwargs):
            if list(argv[:2]) == ["hyprctl", "reload"] and threading.current_thread().name == "A" \
                    and not entered.is_set():
                entered.set()
                release.wait(10)
                if animation_reload_fails:
                    return core.Result(1, "", "reload failed")
            return fake_run(argv, **kwargs)

        results = {}

        def worker(name, fn):
            results[name] = fn()

        with mock.patch.object(core, "run", run), \
                mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "test"}):
            a = threading.Thread(target=worker, name="A", daemon=True, args=(
                "A", lambda: hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"})))
            a.start()
            self.assertTrue(entered.wait(5))
            b = threading.Thread(target=worker, name="B", daemon=True, args=(
                "B", lambda: ac.set_cursor("Bibata", 32)))
            b.start()
            b.join(0.3)
            self.assertTrue(b.is_alive(), "cursor save did not wait for the animation save")
            self.assertNotIn(["hyprctl", "setcursor", "Bibata", "32"], self.fake.calls)
            release.set()
            a.join(10)
            b.join(10)
        return results["A"], results["B"]

    def test_overlapping_animation_and_cursor_saves_both_survive(self):
        res_a, res_b = self._overlap_animation_and_cursor(animation_reload_fails=False)
        self.assertTrue(res_a[0], res_a)
        self.assertTrue(res_b[0], res_b)
        state = hypr_core.read_managed_state()
        self.assertEqual(state["animations"]["windows_style"], "gnomed")
        self.assertEqual(state["cursor"]["theme"], "Bibata")
        lua = (self.home / ".config/hypr/settings-manager.lua").read_text()
        self.assertIn('style = "gnomed"', lua)
        self.assertIn('hl.env("XCURSOR_THEME", "Bibata")', lua)

    def test_failed_animation_save_rolls_back_only_itself_not_the_cursor(self):
        res_a, res_b = self._overlap_animation_and_cursor(animation_reload_fails=True)
        self.assertFalse(res_a[0])
        self.assertTrue(res_b[0], res_b)
        state = hypr_core.read_managed_state()
        self.assertEqual(state["animations"], {})
        self.assertEqual(state["cursor"]["theme"], "Bibata")
        lua = (self.home / ".config/hypr/settings-manager.lua").read_text()
        self.assertNotIn("gnomed", lua)
        self.assertIn('hl.env("XCURSOR_THEME", "Bibata")', lua)

    def test_failed_cursor_save_keeps_a_saved_animation(self):
        self.make_theme(self.home / ".icons", "Bibata", hyprcursor=True)
        (self.home / ".config/hypr").mkdir()
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "test"}):
            self.assertTrue(hypr_core.save_animations({"enabled": True, "windows_style": "gnomed"})[0])
            self.fake.fail.add("hyprctl reload")
            ok, _msg = ac.set_cursor("Bibata", 32)
        self.assertFalse(ok)
        state = hypr_core.read_managed_state()
        self.assertEqual(state["animations"]["windows_style"], "gnomed")
        self.assertNotIn("cursor", state)
        lua = (self.home / ".config/hypr/settings-manager.lua").read_text()
        self.assertIn('style = "gnomed"', lua)
        self.assertNotIn("XCURSOR", lua)

    def test_render_lua_ignores_bad_cursor_state(self):
        lua = hypr_core.render_lua({"cursor": {"theme": 'x")\nos.execute("y', "size": 24}})
        self.assertNotIn("XCURSOR", lua)
        lua = hypr_core.render_lua({"cursor": {"theme": "Adwaita", "size": True}})
        self.assertNotIn("XCURSOR", lua)


class ShellTextColourTests(AppearanceTestBase):
    SECTIONS = ac.SHELL_TEXT_SECTIONS

    def shell(self) -> Path:
        return self.home / ".config/omarchy/shell.toml"

    def parse_like_omarchy(self, text: str) -> dict:
        """Commons/Color.qml parseShell: comments skipped, later keys win."""
        import re
        parsed, section = {}, ""
        for raw in text.split("\n"):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^\[([A-Za-z0-9_-]+)\]\s*(#.*)?$", line)
            if m:
                section = m.group(1)
                continue
            kv = re.match(r"""^([A-Za-z0-9_-]+)\s*=\s*["']([^"']+)["']\s*(#.*)?$""", line) \
                or re.match(r"^([A-Za-z0-9_-]+)\s*=\s*(-?\d+(?:\.\d+)?)\s*(#.*)?$", line)
            if kv and section:
                parsed[f"{section}.{kv.group(1)}"] = kv.group(2)
        return parsed

    def test_set_writes_every_surface_and_keeps_other_keys(self):
        path = self.write(".config/omarchy/shell.toml", "# mine\n[font]\nbase-size = 16\n\n[bar]\nbackground = \"#000000\"\n")
        ino = os.stat(path).st_ino
        res = ac.set_shell_text("#A1B2C3")
        self.assertTrue(res["ok"], res)
        text = path.read_text()
        parsed = self.parse_like_omarchy(text)
        for name in self.SECTIONS:
            self.assertEqual(parsed[f"{name}.text"], "#a1b2c3", name)
        self.assertEqual(parsed["font.base-size"], "16")
        self.assertEqual(parsed["bar.background"], "#000000")
        self.assertTrue(text.startswith("# mine\n[font]\nbase-size = 16\n"))
        self.assertIn('[bar]\nbackground = "#000000"\ntext = "#a1b2c3" # settings-manager\n', text)
        self.assertEqual(os.stat(path).st_ino, ino)    # written in place (the shell watches it)
        self.assertEqual(ac.read_shell_text()["color"], "#a1b2c3")
        # Applying again replaces our lines, never adds a second one
        ac.set_shell_text("#000001")
        self.assertEqual(path.read_text().count('text = "#000001" # settings-manager'), len(self.SECTIONS))
        self.assertNotIn("#a1b2c3", path.read_text())
        self.assertEqual(ac.read_shell_text()["color"], "#000001")

    def test_missing_file_created_and_reset_leaves_it_empty(self):
        self.assertTrue(ac.set_shell_text("#ffffff")["ok"])
        self.assertEqual(self.parse_like_omarchy(self.shell().read_text())["menu.text"], "#ffffff")
        self.assertTrue(ac.reset_shell_text()[0])
        self.assertEqual(self.shell().read_text(), "")

    def test_hostile_values_refused_and_nothing_written(self):
        for bad in ("#fff", "ffffff", "#ffffff\n[bar]", '#ffffff" # x', "#gggggg", " ", None, 0xFFFFFF, ["#ffffff"]):
            res = ac.set_shell_text(bad)
            self.assertFalse(res["ok"], bad)
        self.assertFalse(self.shell().exists())
        with mock.patch.object(ac, "_which", lambda name: None):
            self.assertFalse(ac.set_shell_text("#ffffff")["ok"])
            self.assertFalse(ac.read_shell_text()["available"])

    def test_reset_removes_only_our_lines(self):
        original = "[font]\nbase-size = 14\n\n[bar]\nbackground = \"#111111\"\n"
        path = self.write(".config/omarchy/shell.toml", original)
        ac.set_shell_text("#123456")
        ok, msg = ac.reset_shell_text()
        self.assertTrue(ok, msg)
        text = path.read_text()
        self.assertNotIn("settings-manager", text)
        self.assertTrue(text.startswith(original))
        self.assertNotIn("bar.text", self.parse_like_omarchy(text))
        self.assertIsNone(ac.read_shell_text()["color"])

    def test_users_own_text_line_set_aside_and_restored(self):
        original = "[bar]\ntext = \"#abcdef\" # mine\nactive = \"#ff0000\"\n"
        path = self.write(".config/omarchy/shell.toml", original)
        res = ac.set_shell_text("#010203")
        self.assertTrue(res["ok"])
        parsed = self.parse_like_omarchy(path.read_text())
        self.assertEqual(parsed["bar.text"], "#010203")
        self.assertEqual(parsed["bar.active"], "#ff0000")
        ac.set_shell_text("#040506")     # a second Apply keeps the saved line once
        self.assertEqual(path.read_text().count(ac.SHELL_SAVED_PREFIX), 1)
        self.assertTrue(res["undo"]()[0])   # Undo of the first Apply → reset → user line back
        self.assertEqual(self.parse_like_omarchy(path.read_text())["bar.text"], "#abcdef")
        self.assertIn('text = "#abcdef" # mine', path.read_text())
        self.assertNotIn("settings-manager", path.read_text())

    def test_palette_only_valid_colours_and_no_colour_dialog(self):
        theme = {"foreground": "#CDD6F4", "accent": "#89b4faff", "red": "#f04452\n[x]", "muted": "red",
                 "green": 7, "yellow": "#cdd6f4", "bad": "#12345", "evil": '#123456" # x'}
        palette = ac.palette_colours(theme)
        self.assertEqual(palette[:2], ["#cdd6f4", "#89b4fa"])         # alpha dropped, lower case, no duplicates
        self.assertTrue(all(ac.clean_hex_colour(c) == c for c in palette))
        self.assertLessEqual(len(palette), 24)
        self.assertEqual(ac.palette_colours("junk"), list(ac.PALETTE_GREYS))
        self.assertEqual(len(ac.palette_colours({str(i): f"#{i:06x}" for i in range(100)})), 24)
        # Gtk.ColorDialog opens its own window with an unguarded text field and drop targets.
        source = (Path(__file__).resolve().parent.parent / "pages_desktop.py").read_text()
        self.assertNotIn("Gtk.ColorDialog", source)

    def test_undo_restores_previous_colour(self):
        ac.set_shell_text("#111111")
        res = ac.set_shell_text("#222222")
        self.assertTrue(res["undo"]()["ok"])
        self.assertEqual(ac.read_shell_text()["color"], "#111111")

    def test_foreign_marker_lookalike_and_other_tables_untouched(self):
        original = ('[bar]\n# text = "#999999" # settings-manager (a comment)\n'
                    '[[launcher]]\ntext = "#555555"\n[lock]\ntext = "#444444"\n')
        path = self.write(".config/omarchy/shell.toml", original)
        ac.set_shell_text("#0a0b0c")
        ac.reset_shell_text()
        self.assertEqual(path.read_text(), original)

    def test_symlink_followed_fifo_and_big_file_refused(self):
        real = self.write("dotfiles/shell.toml", "[font]\nbase-size = 13\n")
        self.shell().parent.mkdir(parents=True, exist_ok=True)
        self.shell().symlink_to(real)
        self.assertTrue(ac.set_shell_text("#abcdef")["ok"])
        self.assertTrue(self.shell().is_symlink())
        self.assertIn("#abcdef", real.read_text())
        self.shell().unlink()
        os.mkfifo(self.shell())
        self.assertFalse(ac.set_shell_text("#abcdef")["ok"])
        self.assertFalse(ac.reset_shell_text()[0])
        self.shell().unlink()
        big = "# x\n" * (ac.SHELL_TOML_MAX // 4 + 10)
        self.write(".config/omarchy/shell.toml", big)
        res = ac.set_shell_text("#abcdef")
        self.assertFalse(res["ok"])
        self.assertEqual(self.shell().read_text(), big)
        self.assertIn("error", ac.read_shell_text())
        self.shell().unlink()
        self.shell().symlink_to(self.root / "nowhere")
        self.assertFalse(ac.set_shell_text("#abcdef")["ok"])
        self.assertFalse((self.root / "nowhere").exists())

    def test_reset_without_file_writes_nothing(self):
        self.assertEqual(ac.reset_shell_text(), (True, ""))
        self.assertFalse(self.shell().exists())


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
