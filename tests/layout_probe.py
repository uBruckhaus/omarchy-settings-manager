"""Child process of test_layout_width.py: builds Settings Manager on a private Broadway display at one
window width and text scale, then prints the minimum width of every page as JSON. Nothing is saved."""
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

import settings_manager as sm  # noqa: E402

WIDTH = int(os.environ["PROBE_WIDTH"])
SCALE = float(os.environ.get("PROBE_SCALE", "1"))

sm.APP_ID = "org.omarchy.settingsmanager.layoutprobe"
sm.save_setting = lambda *a, **k: None
sm.SettingsManager._persist_window_size = lambda self: None
sm.SettingsManager._schedule_save_window_size = lambda self: None
sm.SettingsManager.focus_window = lambda self: None
sm.SettingsManager.reload = lambda self, *a, **k: None          # no plugin scan, no update check
sm.SettingsManager.show_page = lambda self, key: self.stack.set_visible_child_name(key)  # no page loads


def min_width(widget) -> int:
    return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]


app = sm.SettingsManager()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)   # never registers on any bus
app.settings["window_size"] = [WIDTH, 760]
Gtk.Settings.get_default().set_property("gtk-xft-dpi", int(96 * SCALE * 1024))
result = {}


def probe():
    win = app.window
    split = app.split_view
    side = 0 if split.get_collapsed() or not split.get_show_sidebar() else split.get_sidebar().get_width()
    result.update({
        "window": win.get_width(),
        "collapsed": split.get_collapsed(),
        "available": win.get_width() - side,
        "hhomogeneous": app.stack.get_hhomogeneous(),
        "stack_min": min_width(app.stack),
        "pages": {page.get_name(): min_width(page.get_child()) for page in app.stack.get_pages()},
    })
    from ui_helpers import make_header_row
    buttons = tuple(Gtk.Button(label="A rather long button label %d" % i) for i in range(4))
    widths = [min_width(b) for b in buttons]
    header = make_header_row("Some description that wraps", lambda: None, extra_widgets=buttons)
    result["header_row"] = {"row": min_width(header), "widest": max(widths), "sum": sum(widths),
                            "first_is_description": isinstance(header.get_first_child(), Gtk.Label)}
    print("PROBE " + json.dumps(result), flush=True)
    app.quit()
    return False


GLib.timeout_add(1500, probe)
GLib.timeout_add(20000, lambda: (app.quit(), False)[1])
app.run(["settings-manager"])
