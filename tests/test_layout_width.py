"""No page may be wider than the window: Uwe's tiled half-screen window (917 px at text scale 1.36)
cut the Apps page off on the right because the page stack was as wide as its widest page.

Everything GTK runs in a child process (tests/layout_probe.py) on a private, offscreen Broadway
display: its own 0700 runtime folder (the Broadway HTTP endpoint is a unix socket in it, no TCP
port), its own HOME, no session D-Bus, no Hyprland socket, settings in memory, nothing saved. This
process never imports Gtk, so it never touches the real display."""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BROADWAYD = shutil.which("gtk4-broadwayd")
# Only these variables reach the display server and the probe; everything else (session bus,
# Wayland/X11, Hyprland, GTK theme and scale overrides) stays behind.
PASS_ENV = ("PATH", "PYTHONPATH", "GI_TYPELIB_PATH", "LD_LIBRARY_PATH")


def _no_core():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def probe(width: int, scale: float, *, populated=False, language="en") -> dict:
    with tempfile.TemporaryDirectory(prefix="sm-layout-") as tmp:
        runtime = os.path.join(tmp, "run")
        home = os.path.join(tmp, "home")
        os.makedirs(runtime, mode=0o700)
        os.makedirs(home)
        display = ":%d" % (40 + os.getpid() % 50)
        env = {key: os.environ[key] for key in PASS_ENV if key in os.environ}
        env.update(XDG_RUNTIME_DIR=runtime, HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"),
                   XDG_DATA_HOME=os.path.join(home, ".local/share"), XDG_STATE_HOME=os.path.join(home, ".local/state"),
                   XDG_CACHE_HOME=os.path.join(home, ".cache"), LANG="C.UTF-8", GSETTINGS_BACKEND="memory",
                   GDK_BACKEND="broadway", BROADWAY_DISPLAY=display, GSK_RENDERER="cairo", GTK_A11Y="test" if populated else "none",
                   PROBE_WIDTH=str(width), PROBE_SCALE=str(scale), TEST_LANG=language)
        server = subprocess.Popen([BROADWAYD, "--unixsocket", os.path.join(runtime, "broadway-http.sock"), display],
                                  env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_no_core)
        try:
            deadline = time.monotonic() + 10
            while not glob.glob(os.path.join(runtime, "broadway*.socket")):
                if server.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError("gtk4-broadwayd did not start")
                time.sleep(0.05)
            out = subprocess.run([sys.executable, os.path.join(HERE, "redesign_probe.py" if populated else "layout_probe.py")], env=env,
                                 capture_output=True, text=True, timeout=60, preexec_fn=_no_core)
        finally:
            server.terminate()
            try:
                server.wait(5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(5)
    if out.returncode or "Traceback" in out.stderr or "CRITICAL" in out.stderr or "Failed to set text" in out.stderr:
        raise AssertionError(out.stderr[-2000:])
    for line in out.stdout.splitlines():
        if line.startswith("PROBE "):
            return json.loads(line[6:])
    raise AssertionError("probe printed nothing:\n" + out.stdout[-2000:] + out.stderr[-2000:])


@unittest.skipUnless(BROADWAYD, "gtk4-broadwayd is not installed")
class PageWidthTest(unittest.TestCase):
    def check(self, width: int, scale: float, collapsed: bool) -> dict:
        data = probe(width, scale)
        self.assertFalse(data["hhomogeneous"], "the page stack must not take its widest page's width")
        self.assertEqual(data["collapsed"], collapsed)
        available = data["available"]
        too_wide = {name: w for name, w in data["pages"].items() if w > available}
        self.assertEqual(too_wide, {}, f"pages wider than {available} px at {width} px, scale {scale}")
        self.assertLessEqual(data["stack_min"], available)
        return data

    def test_half_screen_window_at_large_text(self):
        """Uwe's case: 917 px window, text scale 1.36, sidebar shown next to the page."""
        data = self.check(917, 1.3636, collapsed=False)
        # Rows of buttons wrap: a header with four long buttons is about as wide as one of them.
        header = data["header_row"]
        self.assertLess(header["row"], header["widest"] + 160)
        self.assertLess(header["widest"] + 160, header["sum"])
        self.assertTrue(header["first_is_description"])

    def test_populated_navigation_and_storage(self):
        self.assertEqual(probe(917, 1.36, populated=True, language="de"), {})

    def test_narrow_window_collapses_the_sidebar(self):
        self.check(560, 1.3636, collapsed=True)

    def test_narrowest_side_by_side_at_normal_text(self):
        """Just above the breakpoint (648 sp) the page keeps ~408 sp next to the sidebar."""
        self.check(660, 1.0, collapsed=False)


if __name__ == "__main__":
    unittest.main()
