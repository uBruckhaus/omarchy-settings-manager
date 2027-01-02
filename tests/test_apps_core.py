"""Unit and hostile-input tests for apps_core.py (Maprisma apps and System apps pages).

`plugins_core.run` is replaced by a fake that answers by argv; every path the module reads is
moved into a temporary folder, so nothing on this machine is read or changed.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import apps_core as ac  # noqa: E402
import plugins_core as core  # noqa: E402
import system_core  # noqa: E402

SHA = "a" * 64


def desktop(name: str, exec_line: str, icon: str = "", extra: str = "") -> str:
    return (f"[Desktop Entry]\nType=Application\nName={name}\nExec={exec_line}\nIcon={icon}\n{extra}"
            "[Desktop Action new]\nName=Not me\nExec=nothing\n")


class FakeRun:
    """Answers run(argv) from a table of argv prefixes; records every call."""

    def __init__(self, table: dict | None = None):
        self.table = table or {}
        self.calls: list[list[str]] = []

    def __call__(self, argv, timeout=20.0, max_bytes=core.MAX_OUTPUT, env=None):
        self.calls.append(list(argv))
        best = None
        for prefix, answer in self.table.items():
            if tuple(argv[:len(prefix)]) == prefix and (best is None or len(prefix) > len(best[0])):
                best = (prefix, answer)
        if best is None:
            return core.Result(None, "", f"{argv[0]}: not found")
        answer = best[1]
        return answer(argv) if callable(answer) else answer


class Sandbox(unittest.TestCase):
    """A fake home: user/system app folders, ~/Applications, ~/.local/bin|lib, autostart, /proc."""

    TOOLS = {"pacman", "checkupdates", "yay", "gio", "uwsm-app", "xdg-terminal-exec", "curl",
             "omarchy-pkg-drop", "omarchy-update", "omarchy-webapp-remove", "omarchy-tui-remove"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        self.user_apps = root / "home/.local/share/applications"
        self.sys_apps = root / "usr/share/applications"
        self.flatpak_apps = root / "var/lib/flatpak/exports/share/applications"
        self.applications = root / "home/Applications"
        self.local_bin = root / "home/.local/bin"
        self.local_lib = root / "home/.local/lib"
        self.local_opt = root / "home/.local/opt"
        self.autostart = root / "home/.config/autostart"
        self.proc = root / "proc"
        self.usr_bin = root / "usr/bin"
        for folder in (self.user_apps, self.sys_apps, self.flatpak_apps, self.applications, self.local_bin,
                       self.local_lib, self.local_opt, self.autostart, self.proc, self.usr_bin):
            folder.mkdir(parents=True)
        patches = {
            "USER_APPS": self.user_apps, "APPLICATIONS": self.applications, "LOCAL_BIN": self.local_bin,
            "LOCAL_LIB": self.local_lib, "LOCAL_OPT": self.local_opt, "AUTOSTART_DIR": self.autostart, "PROC": self.proc,
            "APPIMAGE_DIRS": [self.applications, self.local_bin], "FLATPAK_APP_DIRS": [self.flatpak_apps],
        }
        for name, value in patches.items():
            p = mock.patch.object(ac, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(system_core, "APP_DIRS", [self.sys_apps])
        p.start()
        self.addCleanup(p.stop)
        self.tools = set(self.TOOLS)
        p = mock.patch.object(ac, "_which", lambda tool: f"/usr/bin/{tool}" if tool in self.tools else None)
        p.start()
        self.addCleanup(p.stop)
        self.fake = FakeRun()
        p = mock.patch.object(core, "run", self.fake)
        p.start()
        self.addCleanup(p.stop)
        ac._release_cache.clear()
        ac._org_cache = None
        self.addCleanup(self.tmp.cleanup)

    def write(self, path: Path, text: str | bytes, mode: int = 0o644) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        os.chmod(path, mode)
        return path

    def process(self, pid: int, exe: str, *argv: str):
        folder = self.proc / str(pid)
        folder.mkdir()
        os.symlink(exe, folder / "exe")
        (folder / "cmdline").write_bytes(b"\x00".join(a.encode() for a in argv) + b"\x00")


# --- parsers and validators ---------------------------------------------------------------------

class ValidatorTests(unittest.TestCase):
    def test_package_names(self):
        for good in ("firefox", "lib32-glibc", "python-gobject", "gtk4", "c++utilities", "omarchy-chromium",
                     "@scope", "a"):
            self.assertTrue(ac.valid_package(good), good)
        for bad in ("", "-rf", ".hidden", "Firefox", "a b", "a;rm -rf /", "a\nb", "../etc", "a/b", "x" * 129,
                    None, 3, "$(id)", "a`b`"):
            self.assertFalse(ac.valid_package(bad), repr(bad))

    def test_flatpak_ids(self):
        self.assertTrue(ac.valid_flatpak_id("org.gnome.Calculator"))
        self.assertTrue(ac.valid_flatpak_id("com.github.tchx84.Flatseal"))
        for bad in ("org.gnome", "-org.a.b", "org..a.b", "org.a.b;id", "org.a.b c", "org/a/b", "a" * 300 + ".b.c", ""):
            self.assertFalse(ac.valid_flatpak_id(bad), bad)

    def test_launcher_names(self):
        for good in ("YouTube", "Google Maps", "HEY", "all", "Apple TV (4K)"):
            self.assertTrue(ac.valid_launcher_name(good), good)
        for bad in ("", "-rf", "../x", "a/b", "a\nb", "..", "a..b", "$(id)", "a;b", "x" * 200, " leading"):
            self.assertFalse(ac.valid_launcher_name(bad), bad)

    def test_versions(self):
        self.assertTrue(ac.newer("v0.10.2", "0.4.0"))
        self.assertTrue(ac.newer("2.2.0", "2.1.6"))
        self.assertFalse(ac.newer("0.5.1", "0.5.1"))
        self.assertFalse(ac.newer("0.5.0", "0.10.0"))
        self.assertFalse(ac.newer("", "1.0"))
        self.assertFalse(ac.newer("nightly", "1.0"))


class ParserTests(unittest.TestCase):
    def test_update_lines_take_only_well_formed_lines(self):
        text = ("firefox 120.0-1 -> 121.0-1\n"
                "nordvpn-bin 6.1.0-1 -> 6.1.1-1\n"
                "evil; rm -rf / 1 -> 2\n"
                "Upper 1 -> 2\n"
                "noarrow 1 2\n"
                ":: Synchronizing package databases...\n"
                "artcraft-launcher 0.20.1-1 -> 0.20.3-1 [1h11m]\n"     # yay's age note
                "held-bin 1 -> 2 [ignored]\n"
                + "x" * 500 + " 1 -> 2\n")
        self.assertEqual(ac.parse_update_lines(text), {"firefox": ("120.0-1", "121.0-1"),
                                                       "nordvpn-bin": ("6.1.0-1", "6.1.1-1"),
                                                       "artcraft-launcher": ("0.20.1-1", "0.20.3-1")})
        self.assertEqual(ac.parse_update_lines(""), {})
        self.assertEqual(ac.parse_update_lines(None), {})

    def test_owner_and_package_lines(self):
        owners = ac.parse_owner_lines("/usr/share/applications/firefox.desktop is owned by firefox 121.0-1\n"
                                      "error: No package owns /usr/share/applications/x.desktop\n"
                                      "/a.desktop is owned by BAD 1\n")
        self.assertEqual(owners, {"/usr/share/applications/firefox.desktop": "firefox"})
        self.assertEqual(ac.parse_package_lines("firefox 121.0-1\nbad line here\n-rf 1\nvlc 3.0-1\n"),
                         {"firefox": "121.0-1", "vlc": "3.0-1"})
        self.assertEqual(ac.parse_name_lines("a\nB\n-x\nok-pkg\n"), {"a", "ok-pkg"})

    def test_flatpak_list_skips_bad_ids_and_short_lines(self):
        text = ("org.gnome.Calculator\t46.1\tflathub\tsystem\tCalculator\n"
                "bad id\t1\tflathub\tuser\tX\n"
                "com.example.Short\n"
                "\n")
        apps = ac.parse_flatpak_list(text)
        self.assertEqual(set(apps), {"org.gnome.Calculator", "com.example.Short"})
        self.assertEqual(apps["org.gnome.Calculator"]["installation"], "system")
        self.assertEqual(apps["com.example.Short"]["version"], "")

    def test_info_joins_wrapped_lines(self):
        text = ("Name            : firefox\n"
                "Depends On      : gtk3  libxt  mime-types\n"
                "                  nss  ttf-font\n"
                "Required By     : None\n"
                "Description     : Fast <b>browser</b> & more\n")
        info = dict(ac.parse_info(text))
        self.assertEqual(info["Depends On"], "gtk3 libxt mime-types nss ttf-font")
        self.assertEqual(info["Description"], "Fast <b>browser</b> & more")   # escaped by the page
        self.assertEqual(len(ac.parse_info("Key : v\n" * 500)), 60)

    def test_exec_argv(self):
        self.assertEqual(ac.exec_argv('"/opt/My App/app" --flag %U'), ["/opt/My App/app", "--flag"])
        self.assertEqual(ac.exec_argv("env FOO=1 -u BAR firefox %u"), ["firefox"])
        self.assertEqual(ac.exec_argv('broken "quote'), [])
        self.assertEqual(ac.exec_argv(""), [])

    def test_classify_user_entries(self):
        def entry(exec_line):
            return {"exec": exec_line, "argv": ac.exec_argv(exec_line)}
        self.assertEqual(ac.classify_user_entry(entry("omarchy-launch-webapp https://x.com/")), ("webapp", "omarchy"))
        self.assertEqual(ac.classify_user_entry(entry("omarchy-webapp-handler-hey %u")), ("webapp", "omarchy"))
        self.assertEqual(ac.classify_user_entry(entry("/opt/google/chrome/google-chrome --profile-directory=Default "
                                                      "--app-id=abc")), ("webapp", "browser"))
        self.assertEqual(ac.classify_user_entry(entry("xdg-terminal-exec --app-id=TUI.tile -e lazydocker")),
                         ("local", "tui"))
        self.assertEqual(ac.classify_user_entry(entry('"/home/u/Applications/App-1.0-x86_64.AppImage" %F')),
                         ("appimage", "/home/u/Applications/App-1.0-x86_64.AppImage"))
        self.assertEqual(ac.classify_user_entry(entry("foot")), ("local", "app"))

    def test_appimage_base(self):
        self.assertEqual(ac.appimage_base("cadcraft-0.15.1-linux-x86_64.AppImage"), "cadcraft")
        self.assertEqual(ac.appimage_base("Maprisma-Settings-0.10.2-x86_64.AppImage"), "Maprisma-Settings")
        self.assertEqual(ac.appimage_base("Tool_v2.1_x86_64.AppImage"), "Tool")
        self.assertEqual(ac.appimage_base("plain-x86_64.AppImage"), "plain")


# --- desktop files, AppImages, autostart, processes ---------------------------------------------

class ScanTests(Sandbox):
    def test_user_entry_wins_and_hidden_user_entry_hides_system_one(self):
        self.write(self.sys_apps / "a.desktop", desktop("System A", "a"))
        self.write(self.user_apps / "a.desktop", desktop("User A", "a"))
        self.write(self.sys_apps / "b.desktop", desktop("System B", "b"))
        self.write(self.user_apps / "b.desktop", desktop("Gone B", "b", extra="NoDisplay=true\n"))
        self.write(self.sys_apps / "c.desktop", desktop("Link", "c", extra="Type=Link\n").replace("Type=Application\n", ""))
        self.write(self.sys_apps / "bad name;rm.desktop", desktop("Bad", "x"))
        self.write(self.sys_apps / "big.desktop", "[Desktop Entry]\nName=Big\n" + "#" * (ac.MAX_DESKTOP_BYTES + 10))
        entries = {e["id"]: e for e in ac.scan_desktop_entries()}
        self.assertEqual(entries["a.desktop"]["name"], "User A")
        self.assertTrue(entries["a.desktop"]["user"])
        self.assertNotIn("b.desktop", entries)
        self.assertNotIn("c.desktop", entries)
        self.assertNotIn("big.desktop", entries)
        self.assertEqual(set(entries), {"a.desktop"})

    def test_launcher_names_with_spaces(self):
        maps = self.write(self.user_apps / "Google Maps.desktop",
                          desktop("Google Maps", "omarchy-launch-webapp https://maps.google.com"))
        self.write(self.user_apps / "bad;name.desktop", desktop("Bad", "x"))
        self.write(self.user_apps / "-rf.desktop", desktop("Bad", "x"))
        entries = {e["id"]: e for e in ac.scan_desktop_entries()}
        self.assertEqual(set(entries), {"Google Maps.desktop"})
        entry = entries["Google Maps.desktop"]
        self.assertEqual(ac.open_argv(entry), ["uwsm-app", "-t", "service", "--", str(maps)])
        self.assertEqual(ac.open_argv({**entry, "path": str(self.user_apps / "Other.desktop")}), None)
        self.assertTrue(ac.valid_entry_id("Apple TV (4K).desktop"))
        self.assertFalse(ac.valid_entry_id("../x.desktop"))
        self.assertFalse(ac.valid_entry_id("a/b.desktop"))

    def test_symlinked_desktop_files(self):
        target = self.write(self.root / "elsewhere/real.desktop", desktop("Real", "real"))
        os.symlink(target, self.user_apps / "linked.desktop")
        os.symlink("/dev/zero", self.user_apps / "zero.desktop")
        os.symlink(self.root / "missing.desktop", self.user_apps / "dangling.desktop")
        fifo = self.user_apps / "fifo.desktop"
        os.mkfifo(fifo)
        entries = {e["id"]: e for e in ac.scan_desktop_entries()}
        self.assertEqual(set(entries), {"linked.desktop"})
        self.assertTrue(entries["linked.desktop"]["link"])

    def test_names_and_exec_are_cleaned(self):
        self.write(self.user_apps / "x.desktop", desktop("Evil\x1b[31m <b>&</b>\ttab", "x"))
        entry = ac.scan_desktop_entries()[0]
        self.assertNotIn("\x1b", entry["name"])
        self.assertNotIn("\t", entry["name"])
        self.assertIn("<b>&</b>", entry["name"])     # markup stays text; the page escapes it

    def test_appimages_dedup_links_and_skip_non_regular(self):
        real = self.write(self.applications / "Tool-1.2.0-x86_64.AppImage", b"\x7fELF", 0o755)
        os.symlink(real, self.local_bin / "tool.AppImage")
        os.symlink("/dev/null", self.local_bin / "null.AppImage")
        (self.applications / "dir.AppImage").mkdir()
        self.write(self.applications / "Tool-1.2.0-x86_64.AppImage.bak", b"x")
        images = ac.scan_appimages()
        self.assertEqual([i["file"] for i in images], ["Tool-1.2.0-x86_64.AppImage"])
        self.assertEqual(images[0]["version"], "1.2.0")
        self.assertTrue(images[0]["executable"])

    def test_autostart_ignores_links_and_hidden(self):
        self.write(self.autostart / "on.desktop", desktop("On", "on"))
        self.write(self.autostart / "off.desktop", desktop("Off", "off", extra="Hidden=true\n"))
        self.write(self.autostart / "gnome-off.desktop", desktop("G", "g", extra="X-GNOME-Autostart-enabled=false\n"))
        target = self.write(self.root / "t.desktop", desktop("T", "t"))
        os.symlink(target, self.autostart / "link.desktop")
        self.assertEqual(ac.autostart_ids(), {"on.desktop"})

    def test_running_processes_reads_fake_proc(self):
        self.process(100, "/usr/lib/firefox/firefox", "/usr/lib/firefox/firefox", "--new-window")
        self.process(101, "/usr/bin/python3.14", "python3", "/opt/tool/tool.py")
        (self.proc / "self").mkdir()
        (self.proc / "999").mkdir()          # no exe link: someone else's process
        procs = ac.running_processes()
        self.assertIn("/usr/lib/firefox/firefox", procs["exes"])
        self.assertIn("tool.py", procs["args"])
        self.assertTrue(ac._is_running(procs, "/usr/lib/firefox/firefox"))
        self.assertTrue(ac._is_running(procs, "", under="/usr/lib/firefox"))
        self.assertFalse(ac._is_running(procs, "/usr/bin/vlc"))

    def test_running_processes_skips_other_uid_proc_dirs(self):
        self.process(200, "/usr/bin/my-app", "/usr/bin/my-app")
        self.process(201, "/usr/bin/other-user-app", "/usr/bin/other-user-app")
        real_lstat = os.lstat

        class FakeStat:
            st_uid = os.getuid() + 1000

        def fake_lstat(path):
            if Path(path).name == "201":
                return FakeStat()
            return real_lstat(path)

        with mock.patch.object(ac.os, "lstat", side_effect=fake_lstat):
            procs = ac.running_processes()
        self.assertIn("/usr/bin/my-app", procs["exes"])
        self.assertNotIn("/usr/bin/other-user-app", procs["exes"])

    @staticmethod
    def _png(width: int, height: int) -> bytes:
        import struct
        import zlib

        def chunk(kind: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        rows = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(min(height, 4)))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))

    def test_icon_headers_are_checked_before_decoding(self):
        ok = self.write(self.root / "icons/ok.png", self._png(4, 4))
        huge = self.write(self.root / "icons/huge.png", self._png(32768, 32768))    # tiny file, huge canvas
        xpm = self.write(self.root / "icons/x.xpm", b"/* XPM */ static char *x[] = {};")
        fake = self.write(self.root / "icons/fake.png", b"\x89PNG not really")
        svg_bad = self.write(self.root / "icons/bad.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>x</script></svg>")
        apps = [{"icon": str(path)} for path in (ok, huge, xpm, fake, svg_bad)]
        got = ac.read_icon_files(apps)
        self.assertEqual(list(got), [str(ok)])

    def test_icon_files_are_capped_and_links_refused(self):
        small = self.write(self.root / "icons/a.png", self._png(2, 2))
        big = self.write(self.root / "icons/big.png", b"x" * (ac.MAX_ICON_BYTES + 1))
        os.symlink(small, self.root / "icons/link.png")
        other = self.write(self.root / "icons/notes.txt", b"text")
        apps = [{"icon": str(small)}, {"icon": str(big)}, {"icon": str(self.root / "icons/link.png")},
                {"icon": str(other)}, {"icon": "firefox"}, {"icon": "/dev/zero.png"}]
        self.assertEqual(list(ac.read_icon_files(apps)), [str(small)])

    def test_icon_total_is_never_overshot(self):
        one = self.write(self.root / "icons/one.png", self._png(4, 4))
        two = self.write(self.root / "icons/two.png", self._png(4, 5))
        apps = [{"icon": str(one)}, {"icon": str(two)}, {"icon": str(self.root / "icons/nul\0.png")}]
        real_lstat = ac._lstat

        def grown_later(path):                   # lstat saw an empty file; it grew before the open
            st = real_lstat(path)
            return None if st is None else os.stat_result((st.st_mode, *st[1:6], 0, *st[7:10]))

        cap = one.stat().st_size + two.stat().st_size - 1
        with mock.patch.object(ac, "MAX_ICON_TOTAL", cap), mock.patch.object(ac, "_lstat", side_effect=grown_later):
            got = ac.read_icon_files(apps)
        self.assertEqual(list(got), [str(one)])
        self.assertLessEqual(sum(len(v) for v in got.values()), cap)
        self.assertEqual(ac.read_icon_files([{"icon": "/tmp/nul\0.png"}]), {})

    def test_icon_cache_refreshes_prunes_and_is_bounded(self):
        made = []

        def make(data):
            made.append(data)
            return None if data == b"bad" else ("tex", data)

        cache = ac.IconCache(limit=3)
        cache.set_page("apps", {"/i/a.png": b"one", "/i/bad.png": b"bad", "relative.png": b"x", "/i/s": "str"})
        self.assertEqual(cache.get("/i/a.png", make), ("tex", b"one"))
        self.assertEqual(cache.get("/i/a.png", make), ("tex", b"one"))
        self.assertIsNone(cache.get("/i/bad.png", make))
        self.assertIsNone(cache.get("/i/bad.png", make))           # unusable bytes cached as None
        self.assertIsNone(cache.get("relative.png", make))
        self.assertEqual(made, [b"one", b"bad"])
        # The file changed on disk: the next load gives new bytes, so a new texture.
        cache.set_page("apps", {"/i/a.png": b"two"})
        self.assertEqual(cache.get("/i/a.png", make), ("tex", b"two"))
        self.assertEqual(len(cache.made), 1)                       # old texture and bad.png pruned
        # Removed from the page: no texture any more.
        cache.set_page("apps", {})
        self.assertIsNone(cache.get("/i/a.png", make))
        self.assertEqual(cache.made, {})
        # Bounded even when the pages return more icons than the limit.
        cache.set_page("system_apps", {f"/i/{n}.png": bytes([n + 1]) for n in range(10)})
        for n in range(10):
            cache.get(f"/i/{n}.png", make)
        self.assertLessEqual(len(cache.made), 3)

    def test_icon_cache_prefers_the_page_loaded_last(self):
        cache = ac.IconCache()
        cache.set_page("apps", {"/i/shared.png": b"old"})
        cache.set_page("system_apps", {"/i/shared.png": b"new"})   # the file changed, only this page reloaded
        self.assertEqual(cache.get("/i/shared.png", lambda data: data), b"new")
        cache.set_page("apps", {"/i/shared.png": b"newest"})
        self.assertEqual(cache.get("/i/shared.png", lambda data: data), b"newest")

    def test_parse_desktop_actions_and_open_action_argv(self):
        text = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Firefox\n"
            "Exec=firefox %u\n"
            "Actions=new-window;new-private-window;no-exec;../evil;\n\n"
            "[Desktop Action new-window]\n"
            "Name=Open a New Window\n"
            "Name[de]=Neues Fenster öffnen\n"
            "Exec=firefox --new-window\n\n"
            "[Desktop Action new-private-window]\n"
            "Name=Open a New Private Window\n"
            "Exec=firefox --private-window\n\n"
            "[Desktop Action no-exec]\n"
            "Name=Missing Exec\n"
        )
        en_acts = ac.parse_desktop_actions(text, lang="en_US")
        self.assertEqual(
            en_acts,
            [
                {"id": "new-window", "name": "Open a New Window"},
                {"id": "new-private-window", "name": "Open a New Private Window"},
            ],
        )
        de_acts = ac.parse_desktop_actions(text, lang="de_DE")
        self.assertEqual(de_acts[0]["name"], "Neues Fenster öffnen")
        self.assertEqual(de_acts[1]["name"], "Open a New Private Window")

        app = {"id": "firefox.desktop", "actions": en_acts}
        self.assertEqual(
            ac.open_action_argv(app, "new-private-window"),
            ["uwsm-app", "-t", "service", "--", "firefox.desktop:new-private-window"],
        )
        self.assertIsNone(ac.open_action_argv(app, "unknown-action"))
        self.assertIsNone(ac.open_action_argv(app, "../evil"))
        self.assertIsNone(ac.open_action_argv(app, "new-window;id"))


# --- System apps listing ------------------------------------------------------------------------

class SystemAppsTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.ff = self.write(self.sys_apps / "firefox.desktop", desktop("Firefox", "firefox %u", "firefox"))
        self.lib = self.write(self.sys_apps / "avahi-discover.desktop", desktop("Avahi", "avahi-discover"))
        self.aur = self.write(self.sys_apps / "code.desktop", desktop("VS Code", "code", "vscode"))
        self.orphan = self.write(self.sys_apps / "orphan.desktop", desktop("Orphan", "orphan"))
        self.write(self.flatpak_apps / "org.gnome.Calculator.desktop", desktop("Calculator", "flatpak run x"))
        self.write(self.flatpak_apps / "not-an-id.desktop", desktop("Bad flatpak", "x"))
        self.write(self.user_apps / "YouTube.desktop", desktop("YouTube", "omarchy-launch-webapp https://youtube.com/"))
        self.write(self.user_apps / "chrome-abc-Default.desktop",
                   desktop("Chrome app", "/opt/google/chrome/google-chrome --app-id=abc"))
        self.write(self.user_apps / "Docker.desktop", desktop("Docker", "xdg-terminal-exec --app-id=TUI.x -e lazydocker"))
        self.write(self.user_apps / "mytool.desktop", desktop("My tool", "/opt/mytool/run"))
        image = self.write(self.applications / "cadcraft-0.15.1-linux-x86_64.AppImage", b"ELF", 0o755)
        self.write(self.applications / "cadcraft-0.13.0-linux-x86_64.AppImage", b"ELF", 0o755)
        self.write(self.applications / "loose-1.0-x86_64.AppImage", b"ELF", 0o755)
        self.write(self.user_apps / "cad.desktop", desktop("CADCraft", f'"{image}" %F', "cad"))
        self.write(self.autostart / "firefox.desktop", desktop("Firefox", "firefox"))
        owners = (f"{self.ff} is owned by firefox 121.0-1\n{self.lib} is owned by avahi 0.8-1\n"
                  f"{self.aur} is owned by visual-studio-code-bin 1.95-1\n")
        self.fake.table.update({
            ("pacman", "-Q"): core.Result(0, "firefox 121.0-1\navahi 0.8-1\nvisual-studio-code-bin 1.95-1\n"),
            ("pacman", "-Qqe"): core.Result(0, "firefox\nvisual-studio-code-bin\n"),
            ("pacman", "-Qqm"): core.Result(0, "visual-studio-code-bin\n"),
            ("pacman", "-Qo"): core.Result(1, owners, f"error: No package owns {self.orphan}\n"),
            ("flatpak", "list"): core.Result(0, "org.gnome.Calculator\t46.1\tflathub\tsystem\tCalculator\n"),
            ("flatpak", "ps"): core.Result(0, "org.gnome.Calculator\n"),
        })
        self.tools.add("flatpak")

    def sections(self):
        data = ac.read_system_apps()
        self.assertTrue(data["ok"])
        return {k: {a["name"]: a for a in v} for k, v in data["sections"].items()}

    def test_sections(self):
        s = self.sections()
        self.assertEqual(set(s["pacman"]), {"Firefox"})                 # avahi: a dependency's launcher
        self.assertEqual(s["pacman"]["Firefox"]["version"], "121.0-1")
        self.assertTrue(s["pacman"]["Firefox"]["autostart"])
        self.assertEqual(set(s["aur"]), {"VS Code"})
        self.assertEqual(s["aur"]["VS Code"]["package"], "visual-studio-code-bin")
        self.assertEqual(set(s["flatpak"]), {"Calculator"})
        self.assertTrue(s["flatpak"]["Calculator"]["running"])
        self.assertEqual(s["webapp"]["YouTube"]["kind"], "omarchy")
        self.assertEqual(s["webapp"]["YouTube"]["url"], "https://youtube.com/")
        self.assertEqual(s["webapp"]["Chrome app"]["kind"], "browser")
        self.assertEqual(s["local"]["Docker"]["kind"], "tui")
        self.assertEqual(s["local"]["My tool"]["kind"], "app")
        self.assertEqual(s["local"]["Orphan"]["kind"], "system")
        self.assertEqual(set(s["appimage"]), {"CADCraft", "loose"})
        cad = s["appimage"]["CADCraft"]
        self.assertEqual(cad["version"], "0.15.1")
        self.assertEqual([o["version"] for o in cad["older"]], ["0.13.0"])
        self.assertEqual(cad["id"], "cad.desktop")
        owner_call = next(c for c in self.fake.calls if c[:2] == ["pacman", "-Qo"])
        self.assertEqual(owner_call[2], "--")
        self.assertNotIn(str(self.user_apps / "YouTube.desktop"), owner_call)   # user files: no pacman

    def test_missing_tools(self):
        self.tools -= {"pacman", "flatpak"}
        s = self.sections()
        self.assertEqual(s["pacman"], {})
        self.assertEqual(s["flatpak"]["Calculator"]["version"], "")     # its launcher is still there
        self.assertIn("Orphan", s["local"])                 # unowned system launcher, no pacman to ask
        self.assertFalse(any(c[0] in ("pacman", "flatpak") for c in self.fake.calls))

    def test_huge_or_failing_output(self):
        self.fake.table[("pacman", "-Q")] = core.Result(None, "garbage " * 10000, "(output too long; stopped)")
        self.fake.table[("pacman", "-Qo")] = core.Result(None, "", "(timed out)")
        data = ac.read_system_apps()
        self.assertTrue(data["ok"])
        self.assertTrue(data["errors"])
        names = {a["name"] for a in data["sections"]["local"]}
        self.assertIn("Firefox", names)                     # no owner answer: listed as a local launcher

    def test_many_owner_paths_are_chunked(self):
        paths = [f"/usr/share/applications/app{i}.desktop" for i in range(ac.OWNER_CHUNK * 2 + 5)]
        ac.pacman_owners(paths + ["relative.desktop", "/bad\npath.desktop"])
        calls = [c for c in self.fake.calls if c[:2] == ["pacman", "-Qo"]]
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(len(c) <= ac.OWNER_CHUNK + 3 for c in calls))
        self.assertFalse(any("relative.desktop" in c or "/bad\npath.desktop" in c for c in calls))


class UpdateCheckTests(Sandbox):
    def test_all_sources(self):
        self.tools.add("flatpak")
        self.fake.table.update({
            ("checkupdates",): core.Result(0, "firefox 121.0-1 -> 122.0-1\n"),
            ("yay", "-Qua"): core.Result(0, "visual-studio-code-bin 1.95-1 -> 1.96-1\n"),
            ("flatpak", "remote-ls"): core.Result(0, "org.gnome.Calculator\t47.0\n"),
        })
        out = ac.check_system_updates()
        self.assertEqual(out["pacman"], {"firefox": ("121.0-1", "122.0-1")})
        self.assertEqual(out["aur"], {"visual-studio-code-bin": ("1.95-1", "1.96-1")})
        self.assertEqual(out["flatpak"], {"org.gnome.Calculator": "47.0"})
        self.assertEqual(out["errors"], [])

    def test_nothing_to_update_exit_codes(self):
        self.fake.table.update({("checkupdates",): core.Result(2, ""), ("yay", "-Qua"): core.Result(1, "")})
        out = ac.check_system_updates()
        self.assertEqual(out["pacman"], {})
        self.assertEqual(out["aur"], {})
        self.assertIsNone(out["flatpak"])                   # no flatpak here

    def test_failures_and_missing_tools(self):
        self.fake.table.update({("checkupdates",): core.Result(1, "", "==> ERROR: Cannot fetch updates")})
        self.tools -= {"yay"}
        out = ac.check_system_updates()
        self.assertIsNone(out["pacman"])
        self.assertIsNone(out["aur"])
        self.assertIn("checkupdates: ==> ERROR: Cannot fetch updates", out["errors"])
        self.assertFalse(any(c[0] in ("yay", "paru") for c in self.fake.calls))

    def test_paru_when_no_yay(self):
        self.tools -= {"yay"}
        self.tools.add("paru")
        self.fake.table.update({("paru", "-Qua"): core.Result(0, "x-bin 1 -> 2\n"), ("checkupdates",): core.Result(2)})
        self.assertEqual(ac.check_system_updates()["aur"], {"x-bin": ("1", "2")})


# --- commands -----------------------------------------------------------------------------------

class CommandTests(Sandbox):
    def test_terminal_argv_passes_the_command_as_arguments(self):
        argv = ac.terminal_argv(["omarchy-pkg-drop", "firefox"])
        self.assertEqual(argv[:5], ["uwsm-app", "-t", "service", "--", "xdg-terminal-exec"])
        self.assertIn("--app-id=org.omarchy.terminal", argv)
        self.assertEqual(argv[argv.index("-c") + 1], ac.PRESENTATION)
        self.assertEqual(argv[-2:], ["omarchy-pkg-drop", "firefox"])
        self.assertNotIn("firefox", ac.PRESENTATION)
        for bad in ([], ["x\ny"], ["a", "b\x00c"], ["a", ""], ["a", "\r"]):
            self.assertIsNone(ac.terminal_argv(bad), bad)

    def test_uninstall_commands(self):
        self.assertEqual(ac.uninstall_command({"source": "pacman", "package": "firefox"}),
                         ["omarchy-pkg-drop", "firefox"])
        self.assertEqual(ac.uninstall_command({"source": "aur", "package": "x-bin"}), ["omarchy-pkg-drop", "x-bin"])
        self.assertIsNone(ac.uninstall_command({"source": "pacman", "package": "-rf"}))
        self.assertIsNone(ac.uninstall_command({"source": "pacman", "package": "a;reboot"}))
        self.assertEqual(ac.uninstall_command({"source": "flatpak", "flatpak": "org.gnome.Calculator"}),
                         ["flatpak", "uninstall", "--app", "--", "org.gnome.Calculator"])
        self.assertIsNone(ac.uninstall_command({"source": "flatpak", "flatpak": "--system"}))
        all_app = self.write(self.user_apps / "all.desktop", desktop("all", "omarchy-launch-webapp https://all.example"))
        # Omarchy's `omarchy webapp remove all` would remove every web app: the script is called directly.
        self.assertEqual(ac.uninstall_command({"source": "webapp", "kind": "omarchy", "path": str(all_app)}),
                         ["omarchy-webapp-remove", "all"])
        tui = self.write(self.user_apps / "Docker.desktop", desktop("Docker", "xdg-terminal-exec -e x"))
        self.assertEqual(ac.uninstall_command({"source": "local", "kind": "tui", "path": str(tui)}),
                         ["omarchy-tui-remove", "Docker"])
        self.assertIsNone(ac.uninstall_command({"source": "webapp", "kind": "browser", "path": str(all_app)}))
        self.assertIsNone(ac.uninstall_command({"source": "local", "kind": "app", "path": str(tui)}))

    def test_launcher_names_refuse_links_subfolders_and_other_folders(self):
        target = self.write(self.root / "x/YouTube.desktop", desktop("Y", "omarchy-launch-webapp https://y"))
        os.symlink(target, self.user_apps / "Linked.desktop")
        nested = self.write(self.user_apps / "sub/Nested.desktop", desktop("N", "omarchy-launch-webapp https://n"))
        hostile = self.write(self.user_apps / "-rf.desktop", desktop("R", "omarchy-launch-webapp https://r"))
        for path, link in ((self.user_apps / "Linked.desktop", True), (nested, False), (target, False), (hostile, False)):
            self.assertEqual(ac.launcher_name({"path": str(path), "link": link}), "", path)
            self.assertIsNone(ac.uninstall_command({"source": "webapp", "kind": "omarchy", "path": str(path),
                                                    "link": link}))

    def test_flatpak_restart_is_limited_to_confirmed_old_instances(self):
        ref = "org.a.B/x86_64/stable"
        active = "org.a.B x86_64 stable bbbbbbbbbbbb\norg.other.C x86_64 stable bbbbbbbbbbbb"
        running = ("14 org.a.B x86_64 stable aaaaaaaa\n15 org.a.B x86_64 beta aaaaaaaa\n"
                   "16 org.a.B x86_64 stable bbbbbbbb\n17 org.other.C x86_64 stable aaaaaaaa\n"
                   "--all org.a.B x86_64 stable aaaaaaaa")
        before = {ref: "aaaaaaaaaaaa"}
        killed = []

        def run(argv, **kwargs):
            if argv[1] == "kill":
                killed.append(argv[2])
                return core.Result(0)
            return core.Result(0, active if argv[1] == "list" else running)

        with mock.patch.object(core, "run", side_effect=run), mock.patch.object(ac, "launch", return_value=(True, "")) as start:
            approved = ac.flatpak_restarts(before)
            self.assertEqual(approved, {"14": ref})
            running += "\n19 org.a.B x86_64 stable aaaaaaaa"
            self.assertEqual(ac.restart_flatpaks(before, approved), (True, ""))
            start.assert_called_once_with(["uwsm-app", "-t", "service", "--", "flatpak", "run", ref])
            self.assertEqual(killed, ["14"])
            self.assertFalse(ac.flatpak_restarts({ref: "bbbbbbbbbbbb"}))
            active += "\norg.a.B x86_64 stable cccccccccc"
            self.assertFalse(ac.flatpak_restarts(before))

    def test_update_commands(self):
        self.assertEqual(ac.update_command("pacman"), ["omarchy-update"])
        self.assertEqual(ac.update_command("aur"), ["omarchy-update"])
        self.assertEqual(ac.update_command("flatpak"), ["flatpak", "update", "--app"])
        self.assertEqual(ac.update_command("flatpak", "org.a.B"), ["flatpak", "update", "--app", "--", "org.a.B"])
        self.assertIsNone(ac.update_command("flatpak", "--user"))
        self.assertIsNone(ac.update_command("webapp"))

    def test_open_argv(self):
        self.assertEqual(ac.open_argv({"id": "firefox.desktop"}), ["uwsm-app", "-t", "service", "--", "firefox.desktop"])
        image = self.write(self.applications / "A-1.0-x86_64.AppImage", b"x", 0o755)
        self.assertEqual(ac.open_argv({"file": str(image)}), ["uwsm-app", "-t", "service", "--", str(image)])
        not_exec = self.write(self.applications / "B-1.0-x86_64.AppImage", b"x", 0o644)
        self.assertIsNone(ac.open_argv({"file": str(not_exec)}))
        self.assertIsNone(ac.open_argv({"id": "../evil.desktop"}))
        self.assertIsNone(ac.open_argv({"file": "relative/app"}))
        self.assertEqual(ac.open_argv({"program": str(image)}, ("--page", "apps"))[-2:], ["--page", "apps"])
        self.assertIsNone(ac.open_argv({"program": str(image)}, ("--page", "a\nb")))

    def test_launch_is_detached_and_never_uses_run(self):
        class Proc:
            def __init__(self, code):
                self.code = code

            def wait(self, timeout=None):
                if self.code is None and timeout is not None:
                    raise core.subprocess.TimeoutExpired("x", timeout)
                return self.code

        with mock.patch.object(core.subprocess, "Popen", return_value=Proc(0)) as popen:
            self.assertEqual(ac.run_in_terminal(["omarchy-update"]), (True, ""))
            argv = popen.call_args.args[0]
            kwargs = popen.call_args.kwargs
            self.assertEqual(argv[0], "/usr/bin/uwsm-app")
            self.assertEqual(argv[-1], "omarchy-update")
            self.assertTrue(kwargs["start_new_session"])
            for stream in ("stdin", "stdout", "stderr"):
                self.assertIs(kwargs[stream], core.subprocess.DEVNULL)
            self.assertEqual(ac.run_in_terminal(["bad\ncommand"]), (False, "invalid command"))
            self.assertEqual(ac.launch(None), (False, "nothing to start"))
            self.assertEqual(ac.launch(["uwsm-app", "a\x00b"]), (False, "invalid command"))
            self.assertEqual(popen.call_count, 1)
        with mock.patch.object(core.subprocess, "Popen", return_value=Proc(None)):
            self.assertEqual(ac.launch(["uwsm-app", "x"]), (True, ""))          # still running: its window
        with mock.patch.object(core.subprocess, "Popen", return_value=Proc(1)):
            self.assertEqual(ac.launch(["uwsm-app", "x"]), (False, "uwsm-app: exit 1"))
        with mock.patch.object(core.subprocess, "Popen", side_effect=OSError("denied")):
            self.assertEqual(ac.launch(["uwsm-app", "x"]), (False, "denied"))
        self.tools.discard("uwsm-app")
        self.assertEqual(ac.launch(["uwsm-app", "x"]), (False, "uwsm-app: not found"))
        self.assertEqual(self.fake.calls, [])

    def test_trash_refuses_links_folders_and_other_places(self):
        self.fake.table[("gio", "trash")] = core.Result(0)
        image = self.write(self.applications / "A-1.0-x86_64.AppImage", b"x")
        os.symlink(image, self.applications / "link.AppImage")
        outside = self.write(self.root / "etc/passwd", b"root")
        (self.applications / "folder.AppImage").mkdir()
        for bad in (str(self.applications / "link.AppImage"), str(outside), str(self.applications / "folder.AppImage"),
                    "relative.AppImage", str(self.applications / "missing.AppImage"),
                    str(self.applications / "../etc/passwd"), str(image) + "\n"):
            self.assertEqual(ac.trash_appimages([bad])[0], False, bad)
        self.assertFalse(any(c[0] == "gio" for c in self.fake.calls))
        self.assertEqual(ac.trash_appimages([str(image)]), (True, ""))
        self.assertEqual(self.fake.calls[-1], ["gio", "trash", "--", str(image)])

    def test_trash_launcher(self):
        self.fake.table[("gio", "trash")] = core.Result(0)
        launcher = self.write(self.user_apps / "mytool.desktop", desktop("My", "x"))
        self.assertEqual(ac.trash_launcher({"path": str(launcher), "link": True})[0], False)
        system = self.write(self.sys_apps / "sys.desktop", desktop("S", "x"))
        self.assertEqual(ac.trash_launcher({"path": str(system)})[0], False)
        self.assertEqual(ac.trash_launcher({"path": str(launcher)}), (True, ""))

    def test_package_info_and_required_by(self):
        self.fake.table[("pacman", "-Qi")] = core.Result(0, "Name : firefox\nRequired By : foo  bar\n  baz\n")
        info = ac.package_info({"source": "pacman", "package": "firefox"})
        self.assertTrue(info["ok"])
        self.assertIn(("Name", "firefox"), info["facts"])
        self.assertEqual(self.fake.calls[-1], ["pacman", "-Qi", "--", "firefox"])
        self.assertEqual(ac.required_by("firefox"), ["foo", "bar", "baz"])
        self.fake.table[("pacman", "-Qi")] = core.Result(0, "Required By : None\n")
        self.assertEqual(ac.required_by("firefox"), [])
        calls = len(self.fake.calls)
        self.assertEqual(ac.required_by("-rf"), [])
        self.assertEqual(ac.package_info({"source": "pacman", "package": "$(id)"}), {"ok": True, "facts": []})
        self.assertEqual(len(self.fake.calls), calls)
        self.fake.table[("flatpak", "info")] = core.Result(1, "", "error: org.a.B not installed")
        self.assertEqual(ac.package_info({"source": "flatpak", "flatpak": "org.a.B"})["ok"], False)


# --- Maprisma apps ------------------------------------------------------------------------------

def release_json(repo="maprisma/theme", tag="v0.7.2", name="Maprisma-Theme-0.7.2-x86_64.AppImage", **over):
    asset = {"name": name, "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
             "digest": "sha256:" + SHA, "size": 1000}
    asset.update(over)
    return {"tag_name": tag, "draft": False, "prerelease": False,
            "assets": [{"name": name + ".sha256", "browser_download_url": "x", "digest": "sha256:" + SHA}, asset]}


class ReleaseTests(Sandbox):
    def test_parse_release_accepts_only_the_exact_asset(self):
        r = ac.parse_release(release_json(), "maprisma/theme", arch="x86_64")
        self.assertEqual(r["version"], "0.7.2")
        self.assertEqual(r["appimage"]["sha256"], SHA)
        self.assertEqual(r["page"], "https://github.com/maprisma/theme/releases/tag/v0.7.2")
        bad_url = release_json(browser_download_url="https://evil.example/Maprisma-Theme-0.7.2-x86_64.AppImage")
        self.assertIsNone(ac.parse_release(bad_url, "maprisma/theme", arch="x86_64")["appimage"])
        other_repo = release_json(browser_download_url="https://github.com/evil/theme/releases/download/v0.7.2/"
                                                       "Maprisma-Theme-0.7.2-x86_64.AppImage")
        self.assertIsNone(ac.parse_release(other_repo, "maprisma/theme", arch="x86_64")["appimage"])
        for digest in ("sha1:abc", "sha256:XYZ", None, "sha256:" + "a" * 63):
            self.assertIsNone(ac.parse_release(release_json(digest=digest), "maprisma/theme", arch="x86_64")["appimage"])
        self.assertIsNone(ac.parse_release(release_json(), "maprisma/theme", arch="aarch64")["appimage"])
        hostile = release_json(name="../../.bashrc.AppImage")
        self.assertIsNone(ac.parse_release(hostile, "maprisma/theme", arch="x86_64")["appimage"])
        for tag in ("../x", "v1 2", "", ".."):
            self.assertIsNone(ac.parse_release(release_json(tag=tag), "maprisma/theme", arch="x86_64"), tag)
        pre = release_json()
        pre["prerelease"] = True
        self.assertIsNone(ac.parse_release(pre, "maprisma/theme"))
        self.assertIsNone(ac.parse_release(["not", "a", "dict"], "maprisma/theme"))

    def test_fetch_release_and_cache(self):
        answer = core.Result(0, json.dumps(release_json()))
        self.fake.table[("curl",)] = answer
        first = ac.check_releases(["maprisma/theme", "maprisma/theme"])
        second = ac.check_releases(["maprisma/theme"])
        self.assertEqual(first, second)
        curl_calls = [c for c in self.fake.calls if c[0] == "curl"]
        self.assertEqual(len(curl_calls), 1)
        self.assertEqual(curl_calls[0][-1], "https://api.github.com/repos/maprisma/theme/releases/latest")
        self.assertIn("=https", curl_calls[0])

    def test_fetch_release_failures(self):
        self.assertIsNone(ac.fetch_release("evil/../x"))
        self.assertIsNone(ac.fetch_release("not a slug"))
        self.assertEqual(self.fake.calls, [])
        self.fake.table[("curl",)] = core.Result(22, "", "curl: (22) 403")
        self.assertIsNone(ac.fetch_release("maprisma/theme"))
        self.fake.table[("curl",)] = core.Result(0, "{not json")
        self.assertIsNone(ac.fetch_release("maprisma/theme"))
        self.fake.table[("curl",)] = core.Result(0, "[" * 100000)
        self.assertIsNone(ac.fetch_release("maprisma/theme"))
        self.assertEqual(ac.check_releases(["maprisma/theme"]), {"maprisma/theme": None})
        self.tools.discard("curl")
        self.assertEqual(ac.check_releases(["maprisma/settings"]), {"maprisma/settings": None})

    def test_install_command(self):
        """Install takes the release pinned in release_pins.py, never GitHub's answer (mutable releases)."""
        import release_pins
        tag, files = release_pins.RELEASE_PINS["maprisma/theme"]
        name, sha, _size = files["x86_64"]
        with mock.patch("platform.machine", return_value="x86_64"):
            cmd = ac.install_command("maprisma/theme")
            self.assertEqual(cmd[:2], ["sh", "-c"])
            self.assertEqual(cmd[2], ac.INSTALL_SCRIPT)
            self.assertNotIn("\n", ac.INSTALL_SCRIPT)
            self.assertEqual(cmd[4:], [str(self.applications),
                                       f"https://github.com/maprisma/theme/releases/download/{tag}/{name}", sha,
                                       str(self.applications / name), str(_size)])
            self.assertIsNotNone(ac.terminal_argv(cmd))
            self.assertIsNone(ac.install_command("maprisma/other"))                  # no pin
            self.assertIsNone(ac.install_command("maprisma/.."))
            self.write(self.applications / name, b"x")
            self.assertIsNone(ac.install_command("maprisma/theme"))                  # never over a file
            other = self.root / "other-apps"
            other.mkdir()
            link = self.root / "linked-Applications"
            os.symlink(other, link)
            with mock.patch.object(ac, "APPLICATIONS", link):
                self.assertIsNone(ac.install_command("maprisma/theme"))              # a linked ~/Applications


class MaprismaAppsTests(Sandbox):
    def test_mail_release_uses_reviewed_build_only(self):
        lib = self.local_lib / "maprisma-mail"
        self.write(lib / "maprisma-mail", b"ELF", 0o755)
        self.write(lib / "data/flutter_assets/version.json", json.dumps({"version": "0.11.9"}))
        self.write(self.user_apps / "com.maprisma.Mail.desktop", desktop("Mail", f"{lib}/maprisma-mail"))
        mail, = ac.read_maprisma_apps()["installed"]
        self.assertEqual(mail["repo"], "maprisma/mail")
        releases = {"maprisma/mail": {"version": "99.0.0"}}
        self.assertTrue(ac.can_compare_release(mail, {}))
        self.assertFalse(ac.can_compare_release(dict(mail, version=""), releases))
        self.assertEqual(ac.maprisma_update(mail, releases), "0.11.15")
        self.assertEqual(mail["key"], "mail")

    def test_detection(self):
        # Maprisma Settings: a release archive in ~/.local/lib with version.json, running.
        lib = self.local_lib / "maprisma-settings"
        self.write(lib / "maprisma-settings", b"ELF", 0o755)
        self.write(lib / "data/flutter_assets/version.json", json.dumps({"version": "0.4.0"}))
        os.symlink(lib / "maprisma-settings", self.local_bin / "maprisma-settings")
        self.write(self.user_apps / "com.maprisma.Settings.desktop",
                   desktop("Maprisma Settings", f'"{self.local_bin}/maprisma-settings"', "com.maprisma.Settings"))
        self.process(10, str(lib / "maprisma-settings"), str(self.local_bin / "maprisma-settings"))
        # Maprisma: AppImages, the link picks the installed one.
        for v in ("2.1.5", "2.1.6", "2.2.0-rc"):
            self.write(self.applications / f"Maprisma-{v}-x86_64.AppImage", b"ELF", 0o755)
        os.symlink(self.applications / "Maprisma-2.1.5-x86_64.AppImage", self.local_bin / "maprisma")
        # Lights: built from source (a binary in ~/.local/bin only).
        self.write(self.local_bin / "maprisma-hue-lights", b"ELF", 0o755)
        # An extra com.maprisma app, not in the catalog; its Toggle variant is left out.
        other = self.local_lib / "maprisma-my-apps"
        self.write(other / "maprisma-my-apps", b"ELF", 0o755)
        self.write(other / "data/flutter_assets/version.json", json.dumps({"version": "0.1.0"}))
        self.write(self.user_apps / "com.maprisma.MyApps.desktop", desktop("My Apps", f"{other}/maprisma-my-apps"))
        self.write(self.user_apps / "com.maprisma.MyApps.Toggle.desktop",
                   desktop("My Apps (toggle)", f"{other}/maprisma-my-apps --toggle"))
        # Bad version.json content is not shown.
        theme = self.local_lib / "maprisma-theme"
        self.write(theme / "data/flutter_assets/version.json", json.dumps({"version": "<b>1</b>; rm"}))
        self.fake.table[("pacman", "-Q", "--")] = core.Result(1, "", "error: package 'maprisma-bin' was not found")

        data = ac.read_maprisma_apps()
        apps = {a["key"]: a for a in data["installed"]}
        self.assertEqual(apps["settings"]["how"], "tarball")
        self.assertEqual(apps["settings"]["version"], "0.4.0")
        self.assertTrue(apps["settings"]["running"])
        self.assertEqual(apps["settings"]["id"], "com.maprisma.Settings.desktop")
        self.assertEqual(apps["maprisma"]["how"], "appimage")
        self.assertEqual(apps["maprisma"]["version"], "2.1.5")
        self.assertEqual(sorted(o["version"] for o in apps["maprisma"]["older"]), ["2.1.6"])
        self.assertFalse(apps["maprisma"]["running"])
        self.assertEqual(apps["lights"]["how"], "source")
        self.assertEqual(apps["theme"]["version"], "")
        self.assertEqual(apps["desktop:com.maprisma.MyApps.desktop"]["how"], "tarball")
        self.assertEqual(apps["desktop:com.maprisma.MyApps.desktop"]["version"], "0.1.0")
        self.assertNotIn("desktop:com.maprisma.MyApps.Toggle.desktop", apps)
        self.assertEqual(data["settings_program"], str(lib / "maprisma-settings"))
        self.assertIn("launcher", {a["key"] for a in data["available"]})
        self.assertEqual(ac.maprisma_settings_argv(data["settings_program"])[-2:], ["--page", "apps"])

    def test_bundles_only_in_own_private_folders(self):
        def bundle(base, name="maprisma-settings"):
            folder = base / name
            self.write(folder / name, b"ELF", 0o755)
            self.write(folder / "data/flutter_assets/version.json", json.dumps({"version": "0.4.0"}))
            return folder
        folder = bundle(self.local_opt)
        self.assertEqual(ac._find_tarball_bundle("maprisma-settings"), (folder, "0.4.0"))
        self.assertIsNone(ac._find_tarball_bundle("../maprisma-settings"))
        self.assertIsNone(ac._find_tarball_bundle(".."))
        # a bundle folder others can write to is not a bundle
        os.chmod(folder, 0o777)
        self.assertIsNone(ac._find_tarball_bundle("maprisma-settings"))
        os.chmod(folder, 0o755)
        # nor one in a ~/.local/opt others can write to
        os.chmod(self.local_opt, 0o775)
        self.assertIsNone(ac._find_tarball_bundle("maprisma-settings"))
        os.chmod(self.local_opt, 0o755)
        # a program others can write to is not offered to run
        os.chmod(folder / "maprisma-settings", 0o775)
        self.assertEqual(ac._bundle_program(folder, "maprisma-settings"), "")
        os.chmod(folder / "maprisma-settings", 0o755)
        self.assertEqual(ac._bundle_program(folder, "maprisma-settings"), str(folder / "maprisma-settings"))
        self.assertEqual(ac._bundle_program(folder, "../x"), "")
        # a linked version.json or data folder gives no version (still the bundle, version unknown)
        real = folder / "data/flutter_assets/version.json"
        os.replace(real, folder / "v.json")
        os.symlink(folder / "v.json", real)
        self.assertEqual(ac._find_tarball_bundle("maprisma-settings"), (folder, ""))

    def test_linked_opt_folder_is_not_searched(self):
        elsewhere = self.root / "shared-opt"
        folder = elsewhere / "maprisma-settings"
        self.write(folder / "maprisma-settings", b"ELF", 0o755)
        self.write(folder / "data/flutter_assets/version.json", json.dumps({"version": "0.4.0"}))
        if self.local_opt.exists():
            os.rmdir(self.local_opt)
        os.symlink(elsewhere, self.local_opt)
        self.assertIsNone(ac._find_tarball_bundle("maprisma-settings"))
        self.write(self.user_apps / "com.maprisma.Other.desktop",
                   desktop("Other", f"{self.local_opt}/maprisma-settings/maprisma-settings", "com.maprisma.Other"))
        apps = {a["key"]: a for a in ac.read_maprisma_apps()["installed"]}
        self.assertNotEqual(apps["desktop:com.maprisma.Other.desktop"]["how"], "tarball")

    def test_settings_found_only_by_its_launcher_link(self):
        real = self.write(self.root / "opt/maprisma-settings/maprisma-settings", b"ELF", 0o755)
        os.symlink(real, self.local_bin / "maprisma-settings")
        self.write(self.user_apps / "com.maprisma.Settings.desktop",
                   desktop("Maprisma Settings", str(self.local_bin / "maprisma-settings"), "/abs/icon.png"))
        self.tools.discard("pacman")
        data = ac.read_maprisma_apps()
        self.assertIn("icons", data)
        program = data["settings_program"]
        self.assertTrue(program)
        self.assertEqual(ac.maprisma_settings_argv(program),
                         ["uwsm-app", "-t", "service", "--", str(real), "--page", "apps"])

    def test_pacman_install_and_symlinked_lib_folder(self):
        self.fake.table[("pacman", "-Q", "--")] = core.Result(0, "maprisma-bin 2.2.0-1\n")
        real = self.root / "elsewhere/maprisma-launcher"
        self.write(real / "data/flutter_assets/version.json", json.dumps({"version": "9.9.9"}))
        os.symlink(real, self.local_lib / "maprisma-launcher")
        data = ac.read_maprisma_apps()
        apps = {a["key"]: a for a in data["installed"]}
        self.assertEqual(apps["maprisma"]["how"], "pacman")
        self.assertEqual(apps["maprisma"]["version"], "2.2.0-1")
        self.assertNotIn("launcher", apps)                  # a linked lib folder isn't trusted
        self.assertEqual(data["settings_program"], "")

    def test_nothing_installed(self):
        self.tools.discard("pacman")
        data = ac.read_maprisma_apps()
        self.assertEqual(data["installed"], [])
        self.assertEqual(len(data["available"]), len(ac.CATALOG))
        self.assertEqual(self.fake.calls, [])

    def test_new_catalog_apps_detection_and_pin_invariant(self):
        import release_pins
        new_keys = ("chords", "radio", "ai-monitor", "control")
        self.tools.discard("pacman")

        # Private repo price-watch must not appear in catalog; pinned apps have release=True, radio is tarball-only.
        data = ac.read_maprisma_apps()
        avail = {a["key"]: a for a in data["available"]}
        self.assertNotIn("price-watch", avail)
        for key in ("chords", "ai-monitor", "control"):
            self.assertIn(key, avail)
            self.assertTrue(avail[key]["release"])
            self.assertIsNotNone(release_pins.pinned_release(avail[key]["repo"], arch="x86_64"))
        self.assertIn("radio", avail)
        self.assertFalse(avail["radio"]["release"])
        self.assertTrue(avail["radio"]["github_ready"])
        self.assertIsNone(release_pins.pinned_release(avail["radio"]["repo"]))
        self.assertIsNone(ac.install_command(avail["radio"]["repo"]))
        self.assertEqual(self.fake.calls, [])

        # Install each of the 4 via a different realistic mechanism:
        # 1. chords: tarball in ~/.local/lib/maprisma-chords
        chords_lib = self.local_lib / "maprisma-chords"
        self.write(chords_lib / "maprisma-chords", b"ELF", 0o755)
        self.write(chords_lib / "data/flutter_assets/version.json", json.dumps({"version": "1.7.15"}))
        # 2. radio: AppImage in ~/Applications
        self.write(self.applications / "Maprisma-Radio-0.9.12-x86_64.AppImage", b"ELF", 0o755)
        # 3. ai-monitor: tarball bundle in ~/.local/opt/maprisma-ai-monitor (with symlink in ~/.local/bin)
        ai_opt = self.local_opt / "maprisma-ai-monitor"
        ai_bin = self.write(ai_opt / "maprisma-ai-monitor", b"ELF", 0o755)
        self.write(ai_opt / "data/flutter_assets/version.json", json.dumps({"version": "0.1.0"}))
        os.symlink(ai_bin, self.local_bin / "maprisma-ai-monitor")
        # 4. control: binaries in ~/.local/bin, with only maprisma-control-tray running
        self.write(self.local_bin / "maprisma-applet", b"ELF", 0o755)
        tray = self.write(self.local_bin / "maprisma-control-tray", b"ELF", 0o755)
        self.process(42, str(tray), str(tray))

        data2 = ac.read_maprisma_apps()
        inst = {a["key"]: a for a in data2["installed"]}
        avail2 = {a["key"] for a in data2["available"]}
        for key in new_keys:
            self.assertIn(key, inst)
            self.assertNotIn(key, avail2)
        self.assertEqual(inst["chords"]["how"], "tarball")
        self.assertEqual(inst["chords"]["version"], "1.7.15")
        self.assertEqual(inst["radio"]["how"], "appimage")
        self.assertEqual(inst["radio"]["version"], "0.9.12")
        self.assertEqual(inst["ai-monitor"]["how"], "tarball")
        self.assertEqual(inst["ai-monitor"]["version"], "0.1.0")
        self.assertEqual(inst["ai-monitor"]["folder"], str(ai_opt))
        self.assertEqual(inst["ai-monitor"]["program"], str(ai_bin))
        self.assertEqual(inst["control"]["how"], "source")
        self.assertTrue(inst["control"]["running"])


def org_repo(name: str, **over) -> dict:
    item = {
        "name": name,
        "full_name": f"maprisma/{name}",
        "private": False,
        "visibility": "public",
        "archived": False,
        "fork": False,
        "disabled": False,
        "is_template": False,
        "size": 120,
        "description": f"Description of {name}",
    }
    item.update(over)
    return item


class OrgDiscoveryTests(Sandbox):
    def test_parse_org_repos_filters_strictly(self):
        payload = [
            org_repo("inbox", description="Fast desktop email"),
            org_repo("spark-amp", description="Guitar amp controller"),
            org_repo("ai-tools", description="AI helper tools"),
            # Duplicates (case-insensitive)
            org_repo("Inbox", description="Duplicate"),
            # Already in CATALOG (exact and different case)
            org_repo("chords"),
            org_repo("mail"),
            org_repo("Settings"),
            org_repo("maprisma"),
            # Non-app repos and prefixes
            org_repo("website"),
            org_repo("maprisma-kit"),
            org_repo("maprisma-kit-rs"),
            org_repo("maprisma-addons"),
            org_repo("maprisma-de-redirect"),
            org_repo("maprisma-kwin-scripts"),
            org_repo("libcosmic"),
            org_repo("shell"),
            org_repo("icons"),
            org_repo("macos-maprisma"),
            org_repo("omarchy-maprisma"),
            org_repo("aur-maprisma-bin"),
            # Not ready / not public
            org_repo("secret", private=True),
            org_repo("missing-private", private=None),
            {k: v for k, v in org_repo("no-private-key").items() if k != "private"},
            org_repo("internal-app", visibility="internal"),
            org_repo("old-app", archived=True),
            org_repo("forked-app", fork=True),
            org_repo("disabled-app", disabled=True),
            org_repo("template-app", is_template=True),
            org_repo("empty-app", size=0),
            org_repo("bool-size", size=True),
            # Hostile / invalid repo names and mismatched org
            org_repo("../etc"),
            org_repo(".github"),
            org_repo("bad name"),
            org_repo("a/b"),
            org_repo("-leading-dash"),
            org_repo("a..b"),
            org_repo("x" * 120),
            org_repo("spoofed", full_name="evil/spoofed"),
            "not-a-dict",
            None,
        ]
        found = ac.parse_org_repos(payload)
        self.assertEqual([a["repo"] for a in found], [
            "maprisma/ai-tools",
            "maprisma/inbox",
            "maprisma/spark-amp",
        ])
        self.assertEqual([a["name"] for a in found], [
            "Maprisma AI Tools",
            "Maprisma Inbox",
            "Maprisma Spark Amp",
        ])
        for app in found:
            self.assertFalse(app["release"])
            self.assertTrue(app["discovered"])
            self.assertTrue(app["github_ready"])
            self.assertIsNone(ac.install_command(app["repo"]))
            self.assertIsNone(ac.offered_release(app, {app["repo"]: {"tag": "v1.0.0", "version": "1.0.0"}}))

    def test_parse_org_repos_bounds_and_sanitizes_hostile_descriptions(self):
        # Non-list (e.g. GitHub rate-limit error object) -> None
        self.assertIsNone(ac.parse_org_repos({"message": "API rate limit exceeded"}))
        self.assertIsNone(ac.parse_org_repos("not json"))

        # Hostile markup, ANSI escapes, control chars, and oversized description
        hostile_desc = "\x1b[31m<b>Evil</b> & <i>tag</i>\n\t\x00" + "A" * 300
        found = ac.parse_org_repos([org_repo("inbox", description=hostile_desc)])
        self.assertEqual(len(found), 1)
        desc = found[0]["description"]
        self.assertNotIn("\x1b", desc)
        self.assertNotIn("\n", desc)
        self.assertNotIn("\t", desc)
        self.assertNotIn("\x00", desc)
        self.assertLessEqual(len(desc), 180)
        self.assertIn("<b>Evil</b> & <i>tag</i>", desc)

        # Page escaping neutralizes Pango markup cleanly
        import ui_helpers
        escaped = ui_helpers.escape(desc)
        self.assertNotIn("<b>", escaped)
        self.assertIn("&lt;b&gt;Evil&lt;/b&gt; &amp; &lt;i&gt;tag&lt;/i&gt;", escaped)

        # Bounded count: > MAX_ORG_REPOS entries are truncated at MAX_ORG_REPOS
        many = [org_repo(f"app-{i:03d}") for i in range(ac.MAX_ORG_REPOS + 50)]
        self.assertEqual(len(ac.parse_org_repos(many)), ac.MAX_ORG_REPOS)

    def test_discover_github_apps_https_only_cached_and_safe_on_errors(self):
        def fake_curl(argv):
            url = argv[-1]
            if url == ac.GITHUB_ORG_REPOS_URL:
                return core.Result(0, json.dumps([org_repo("inbox", description="Inbox app")]))
            if url == ac.GITHUB_AUTHOR_REPOS_URL:
                return core.Result(0, json.dumps([
                    org_repo("maprisma-inbox", full_name="uBruckhaus/maprisma-inbox", owner={"login": "uBruckhaus"}),
                    org_repo("maprisma-notes", full_name="uBruckhaus/maprisma-notes", owner={"login": "uBruckhaus"},
                             description="Notes app"),
                ]))
            return core.Result(1, "", "unexpected url")

        self.fake.table[("curl",)] = fake_curl
        first = ac.discover_github_apps()
        second = ac.discover_github_apps()
        self.assertEqual(first, second)
        self.assertEqual([a["repo"] for a in first], ["maprisma/inbox", "uBruckhaus/maprisma-notes"])
        curl_calls = [c for c in self.fake.calls if c[0] == "curl"]
        self.assertEqual(len(curl_calls), 2)
        self.assertEqual([c[-1] for c in curl_calls], [ac.GITHUB_ORG_REPOS_URL, ac.GITHUB_AUTHOR_REPOS_URL])
        for argv in curl_calls:
            self.assertEqual(argv[:2], ["curl", "-q"])
            self.assertIn("--proto", argv)
            self.assertEqual(argv[argv.index("--proto") + 1], "=https")
            self.assertEqual(argv[argv.index("--max-redirs") + 1], "0")
            self.assertNotIn("--location", argv)
            self.assertNotIn("-L", argv)
            self.assertIn("--max-filesize", argv)

        # Offline / bad JSON / deeply nested JSON / missing curl fail safely with None,
        # and an offline failure is briefly cached so repeated calls don't re-run curl immediately.
        ac._org_cache = None
        self.fake.table[("curl",)] = core.Result(6, "", "Could not resolve host")
        self.assertIsNone(ac.discover_github_apps())
        calls_after_fail = len(self.fake.calls)
        self.assertIsNone(ac.discover_github_apps())
        self.assertEqual(len(self.fake.calls), calls_after_fail)
        ac._org_cache = None
        self.fake.table[("curl",)] = core.Result(0, "{broken json")
        self.assertIsNone(ac.discover_github_apps())
        ac._org_cache = None
        self.fake.table[("curl",)] = core.Result(0, "[" * 100000)
        self.assertIsNone(ac.discover_github_apps())
        ac._org_cache = None
        self.tools.discard("curl")
        calls_before = len(self.fake.calls)
        self.assertIsNone(ac.discover_github_apps())
        self.assertEqual(len(self.fake.calls), calls_before)

    def test_parse_user_maprisma_repos_filters_strictly_and_dedupes(self):
        def user_repo(name: str, **over) -> dict:
            base = {"full_name": f"uBruckhaus/{name}", "owner": {"login": "uBruckhaus"}}
            base.update(over)
            return org_repo(name, **base)

        payload = [
            user_repo("maprisma-notes", description="Fast notes"),
            user_repo("maprisma-hdr-cli-tts", description="HDR CLI TTS tool"),
            # Duplicates (case-insensitive)
            user_repo("Maprisma-Notes", description="Dup"),
            # Already in CATALOG (via stripped slug)
            user_repo("maprisma-chords"),
            user_repo("maprisma-ai-monitor"),
            user_repo("maprisma-hue-lights"),
            # Non-maprisma repos & non-app repos
            user_repo("omarchy-ai-monitor"),
            user_repo("Asterism"),
            user_repo("maprisma-"),
            user_repo("maprisma-kit"),
            user_repo("maprisma-kit-rs"),
            user_repo("maprisma-addons"),
            user_repo("maprisma-website"),
            user_repo("maprisma-omarchy-bridge"),
            # Private / archived / fork / disabled / template / empty / wrong owner
            user_repo("maprisma-secret", private=True),
            user_repo("maprisma-old", archived=True),
            user_repo("maprisma-fork", fork=True),
            user_repo("maprisma-disabled", disabled=True),
            user_repo("maprisma-tmpl", is_template=True),
            user_repo("maprisma-empty", size=0),
            user_repo("maprisma-spoof", owner={"login": "evil"}, full_name="evil/maprisma-spoof"),
        ]
        found = ac.parse_user_maprisma_repos(payload)
        self.assertEqual([a["repo"] for a in found], [
            "uBruckhaus/maprisma-hdr-cli-tts",
            "uBruckhaus/maprisma-notes",
        ])
        self.assertEqual([a["name"] for a in found], [
            "Maprisma HDR CLI TTS",
            "Maprisma Notes",
        ])
        for app in found:
            self.assertFalse(app["release"])
            self.assertTrue(app["discovered"])
            self.assertTrue(app["github_ready"])

    def test_repo_display_name_formats_all_acronyms(self):
        cases = (
            ("ai-monitor", "Maprisma AI Monitor"),
            ("maprisma-ai-monitor", "Maprisma AI Monitor"),
            ("llm-wlan-mcp", "Maprisma LLM WLAN MCP"),
            ("hdr-ui-cli-tts-pdf", "Maprisma HDR UI CLI TTS PDF"),
            ("maprisma-tts-reader", "Maprisma TTS Reader"),
        )
        for slug, want in cases:
            with self.subTest(slug=slug):
                self.assertEqual(ac._repo_display_name(slug), want)

    def test_filter_discovered_apps_excludes_installed_catalog_and_hostile(self):
        discovered = [
            {"key": "github:mail", "name": "Maprisma Mail", "repo": "maprisma/mail", "release": False,
             "discovered": True, "github_ready": True, "description": "Mail"},
            {"key": "github:my-apps", "name": "Maprisma My Apps", "repo": "maprisma/my-apps", "release": False,
             "discovered": True, "github_ready": True, "description": "My Apps"},
            {"key": "github:spark-amp", "name": "Maprisma Spark Amp", "repo": "maprisma/spark-amp", "release": False,
             "discovered": True, "github_ready": True, "description": "Amp"},
            # uBruckhaus maprisma-* duplicate of spark-amp should be deduped, while unique one is kept
            {"key": "github:ubruckhaus/maprisma-spark-amp", "name": "Maprisma Spark Amp",
             "repo": "uBruckhaus/maprisma-spark-amp", "release": False, "discovered": True, "github_ready": True},
            {"key": "github:ubruckhaus/maprisma-notes", "name": "Maprisma Notes",
             "repo": "uBruckhaus/maprisma-notes", "release": False, "discovered": True, "github_ready": True},
            # uBruckhaus maprisma-* matching installed app or catalog is excluded
            {"key": "github:ubruckhaus/maprisma-chords", "name": "Maprisma Chords",
             "repo": "uBruckhaus/maprisma-chords", "release": False, "discovered": True, "github_ready": True},
            {"key": "github:chords", "name": "Maprisma Chords", "repo": "maprisma/chords", "release": False,
             "discovered": True, "github_ready": True, "description": "Chords"},
            # Hostile entries: release=True, foreign org, non-maprisma uBruckhaus repo, or path traversal
            {"key": "github:evil1", "name": "Evil 1", "repo": "maprisma/evil1", "release": True},
            {"key": "github:evil2", "name": "Evil 2", "repo": "otherorg/evil2", "release": False},
            {"key": "github:evil3", "name": "Evil 3", "repo": "maprisma/../evil3", "release": False},
            {"key": "github:evil4", "name": "Evil 4", "repo": "uBruckhaus/omarchy-ai-monitor", "release": False},
            {"key": "github:evil5", "name": "Evil 5", "repo": "evil/maprisma-notes", "release": False},
        ]
        installed = [
            {"key": "desktop:com.maprisma.MyApps.desktop", "name": "My Apps", "repo": "",
             "id": "com.maprisma.MyApps.desktop", "program": "/home/u/.local/lib/maprisma-my-apps/maprisma-my-apps"},
            {"key": "desktop:mail", "name": "Mail", "repo": "", "id": "", "program": "/home/u/.local/bin/maprisma-mail"},
        ]
        available = [
            {"key": "chords", "name": "Maprisma Chords", "repo": "maprisma/chords", "release": False},
        ]
        kept = ac.filter_discovered_apps(discovered, installed, available)
        self.assertEqual([a["repo"] for a in kept], ["maprisma/spark-amp", "uBruckhaus/maprisma-notes"])


if __name__ == "__main__":
    unittest.main()
