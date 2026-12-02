"""No page may be wider than the window: Uwe's tiled half-screen window (917 px at text scale 1.36)
cut the Apps page off on the right because the page stack was as wide as its widest page.

Builds the real window on a private, offscreen Broadway display (own XDG_RUNTIME_DIR and HOME, no
browser attached, nothing saved) and measures every page's minimum width."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk  # noqa: E402

BROADWAYD = shutil.which("gtk4-broadwayd")


def probe(width: int, scale: float) -> dict:
    tmp = tempfile.mkdtemp(prefix="sm-layout-")
    runtime = os.path.join(tmp, "run")
    home = os.path.join(tmp, "home")
    os.makedirs(runtime, mode=0o700)
    os.makedirs(home)
    display = ":%d" % (40 + os.getpid() % 50)
    env = dict(os.environ, XDG_RUNTIME_DIR=runtime, HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"),
               XDG_DATA_HOME=os.path.join(home, ".local/share"), XDG_STATE_HOME=os.path.join(home, ".local/state"),
               XDG_CACHE_HOME=os.path.join(home, ".cache"), GDK_BACKEND="broadway", BROADWAY_DISPLAY=display,
               GSK_RENDERER="cairo", PROBE_WIDTH=str(width), PROBE_SCALE=str(scale))
    env.pop("WAYLAND_DISPLAY", None)
    env.pop("DISPLAY", None)
    server = subprocess.Popen([BROADWAYD, display], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              preexec_fn=lambda: __import__("resource").setrlimit(
                                  __import__("resource").RLIMIT_CORE, (0, 0)))
    try:
        time.sleep(0.8)
        out = subprocess.run([sys.executable, os.path.join(HERE, "layout_probe.py")], env=env,
                             capture_output=True, text=True, timeout=60)
    finally:
        server.terminate()
        try:
            server.wait(5)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    for line in out.stdout.splitlines():
        if line.startswith("PROBE "):
            return json.loads(line[6:])
    raise AssertionError("probe printed nothing:\n" + out.stdout[-2000:] + out.stderr[-2000:])


@unittest.skipUnless(BROADWAYD, "gtk4-broadwayd is not installed")
class PageWidthTest(unittest.TestCase):
    def check(self, width: int, scale: float, collapsed: bool):
        data = probe(width, scale)
        self.assertFalse(data["hhomogeneous"], "the page stack must not take its widest page's width")
        self.assertEqual(data["collapsed"], collapsed)
        available = data["available"]
        too_wide = {name: w for name, w in data["pages"].items() if w > available}
        self.assertEqual(too_wide, {}, f"pages wider than {available} px at {width} px, scale {scale}")
        self.assertLessEqual(data["stack_min"], available)

    def test_half_screen_window_at_large_text(self):
        """Uwe's case: 917 px window, text scale 1.36, sidebar shown next to the page."""
        self.check(917, 1.3636, collapsed=False)

    def test_narrow_window_collapses_the_sidebar(self):
        self.check(560, 1.3636, collapsed=True)

    def test_narrowest_side_by_side_at_normal_text(self):
        """Just above the breakpoint (648 sp) the page keeps ~408 sp next to the sidebar."""
        self.check(660, 1.0, collapsed=False)


class ActionRowsWrapTest(unittest.TestCase):
    """Rows of buttons wrap: their minimum width is the widest button, not the sum."""

    def test_header_row_buttons_wrap(self):
        from ui_helpers import make_header_row
        buttons = tuple(Gtk.Button(label="A rather long button label %d" % i) for i in range(4))
        widest = max(b.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for b in buttons)
        total = sum(b.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for b in buttons)
        row = make_header_row("Some description that wraps", lambda: None, extra_widgets=buttons)
        self.assertLess(row.measure(Gtk.Orientation.HORIZONTAL, -1)[0], widest + 120)
        self.assertLess(widest + 120, total)

    def test_header_row_keeps_the_description_first(self):
        from ui_helpers import make_header_row
        row = make_header_row("Loading…", lambda: None)
        self.assertEqual(row.get_first_child().get_label(), "Loading…")


if __name__ == "__main__":
    unittest.main()
