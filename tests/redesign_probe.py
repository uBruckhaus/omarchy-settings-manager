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
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

import settings_manager as sm  # noqa: E402

WIDTH = int(os.environ["PROBE_WIDTH"])
SCALE = float(os.environ.get("PROBE_SCALE", "1"))

sm.APP_ID = "org.omarchy.settingsmanager.layoutprobe"
sm.save_setting = lambda *a, **k: None
sm.SettingsManager._persist_window_size = lambda self: None
sm.SettingsManager._schedule_save_window_size = lambda self: None
sm.SettingsManager.focus_window = lambda self: None
sm.SettingsManager.reload = lambda self, *a, **k: None  # no plugin scan, no update check


def min_width(widget) -> int:
    return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]


sm.i18n._lang = os.environ.get("TEST_LANG", "en")
app = sm.SettingsManager()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)  # never registers on any bus
app.settings["window_size"] = [WIDTH, 760]
Gtk.Settings.get_default().set_property("gtk-xft-dpi", int(96 * SCALE * 1024))

import hypr_core
import system_core as sc
import pages_wallpaper as wallpaper
from pathlib import Path
from unittest.mock import Mock, patch

app.settings["welcome_seen"] = True
app._plugins_found = True
app._maprisma_found = True
app.loaded_pages.update(("home", "system_apps"))
app.settings["sidebar_pinned"] = ["sound"]
app.settings["hidden_pages"] = ["time"]
hypr_core.list_monitors = lambda: {
    "ok": True,
    "monitors": [
        {
            "name": "Monitor-A",
            "width": 1920,
            "height": 1080,
            "enabled": True,
            "mode": "1920x1080@60",
            "available_modes": ["1920x1080@60"],
            "scale": 1,
            "hdr": False,
        }
    ],
}
hypr_core.compare_overrides = lambda **kwargs: [
    dict(page="input", key="repeat_delay", saved=220, live=250, matches=False, output="")
]
demo = wallpaper.lib.core.ThemeInfo("nord", "Nord", Path.home(), "system", True, None)
wallpaper.lib.load = lambda slug: dict(
    choices=[demo],
    theme=demo,
    files=[],
    current=None,
    workspaces={},
    assignments={},
    settings={},
    helpers=[],
    running=False,
)
sc.read_system_details = lambda: dict(
    hardware={
        "model": "Demo PC",
        "cpu": "8 cores",
        "memory": dict(used_bytes=8 << 30, total_bytes=32 << 30, use_pct=25),
    },
    software={"os": "Omarchy"},
)


def drives():
    disks = []
    for i, (name, model, size, pct) in enumerate(
        [("nvme0n1", "System NVMe", 1000, 40), ("sda", "Data SSD", 500, 60), ("sdb", "Archive SSD", 2000, 93)]
    ):
        n = size if i else 800
        children = [
            dict(
                name=name + "1",
                type="part",
                size=n << 30,
                fstype="btrfs" if not i else "ext4",
                fsused=(n * pct // 100) << 30,
                fsavail=(n * (100 - pct) // 100) << 30,
                mountpoints=["/", "/home"] if not i else ["/mnt/" + model.split()[0]],
            )
        ]
        if not i:
            children.append(dict(name=name + "2", type="part", size=100 << 30, fstype="crypto_LUKS"))
        disks.append(
            dict(
                name=name,
                model=model,
                type="disk",
                size=size << 30,
                children=children,
                tran="usb" if i else "nvme",
                **{"disk-seq": i + 1},
            )
        )
    return sc._parse_lsblk_drives(json.dumps(dict(blockdevices=disks)), {}, set())


sc.read_drives = drives


def update_hints():
    """Exercise startup checks and actual GTK buttons, with every installer replaced."""
    import apps_core

    def button(row):
        return next((w for w in sm.walk_widgets(row) if w.has_css_class("sm-update")), None)

    pages = app.apps_pages
    mail = dict(name="Mail", how="tarball", version="0.11.9", repo="maprisma/mail", release=True,
                key="mail", program="/bin/false", id="", icon="")
    data = {"ok": True, "installed": [mail], "available": [], "settings_program": "/bin/false"}
    releases = {"maprisma/mail": {"version": "1.1", "tag": "v1.1"}}
    system = {"pacman": {"example": ("1", "2")}, "aur": {}, "flatpak": {"org.example.App": "2"}}
    app.loaded_pages.discard("system_apps")
    with patch.object(apps_core, "read_maprisma_apps", return_value=data), \
            patch.object(apps_core, "check_releases", return_value=releases), \
            patch.object(apps_core, "check_system_updates", return_value=system):
        pages.check_on_startup()
        for _attempt in range(40):
            yield 25
            if app.updates.counts == {"plugins": 0, "apps": 1, "system_apps": 2}:
                break
        assert app.updates.counts == {"plugins": 0, "apps": 1, "system_apps": 2}
    assert app.update_button.has_css_class("suggested-action")
    app.home_pages._render(app.home_pages.content["home"], {})
    assert app.home_pages.review_button.get_visible()
    app.sidebar_view.rebuild()
    assert app.sidebar_view.update_pills["system_apps"].get_text() == "2"
    assert app.sidebar_view.update_pills["apps"].get_visible()

    with patch.object(pages, "launch") as launch, patch.object(pages, "terminal") as terminal, \
            patch.object(app, "open_uri") as browser, patch.object(pages, "confirm") as confirm, \
            patch("app_updates.install", return_value=Path.home() / "previous") as install:
        row = pages.maprisma_row(mail, data)
        icons = {w.get_icon_name(): w for w in sm.walk_widgets(row) if w.has_css_class("sm-symbol")}
        with patch.object(pages, "maprisma_details") as details:
            icons["help-about-symbolic"].emit("clicked")
            details.assert_called_once_with(mail)
        with patch.object(pages, "_add_shortcut") as add:
            icons["input-keyboard-symbolic"].emit("clicked")
            add.assert_called_once_with(mail)
        icons["adw-external-link-symbolic"].emit("clicked")
        browser.assert_called_once_with("https://github.com/maprisma/mail")
        browser.reset_mock()
        assert sm._("Update available") in row.get_subtitle() and "0.11.9 → 0.11.15" in row.get_subtitle()
        assert button(row).get_label() == sm._("Update")
        button(row).emit("clicked")
        confirm.assert_called_once()
        install.assert_not_called()
        confirm.call_args.args[3]()
        yield 350
        install.assert_called_once()
        assert install.call_args.args[0] == mail and not app.busy
        launch.assert_not_called()
        terminal.assert_not_called()
        browser.assert_not_called()
        result = app.window.get_visible_dialog()
        assert "0.11.15" in result.get_heading()
        # The real capture controller must handle F12 even above a modal update result.
        keys = next(k for k in app.window.observe_controllers() if isinstance(k, Gtk.EventControllerKey)
                    and k.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)

        def f12(state=Gdk.ModifierType(0)):
            return keys.emit("key-pressed", Gdk.KEY_F12, 0, state)

        app.settings["screenshot_key"] = False
        assert not f12()
        app.settings["screenshot_key"] = True
        assert not f12(Gdk.ModifierType.CONTROL_MASK)
        assert f12()
        for attempt in range(65):
            yield 50
            if app.window.get_visible_dialog() is not result:
                break
        note = app.window.get_visible_dialog()
        assert note.get_heading() == sm._("Screenshot saved")
        assert f12() and app.window.get_visible_dialog() is note
        note.get_extra_child().set_text("Modal capture")
        note.force_close()
        yield 300
        shot, = sm.screenshot.folder().glob("*.png")
        assert shot.read_bytes().startswith(b"\x89PNG") and shot.with_suffix(".txt").read_text().strip() == "Modal capture"
        assert app.window.get_visible_dialog() is result
        result.force_close()
        yield 300
        assert not button(pages.maprisma_row(dict(mail, version="0.11.15"), data))
    package = dict(name="Example", package="example", source="pacman", version="1", icon="")
    flatpak = dict(package, source="flatpak", flatpak="org.example.App")
    with patch.object(pages, "confirm_update_all") as full, patch.object(pages, "confirm_flatpak_update") as single:
        button(pages.system_row(package)).emit("clicked")
        full.assert_called_once_with("pacman")
        button(pages.system_row(flatpak)).emit("clicked")
        single.assert_called_once_with(flatpak)
        assert not button(pages.system_row(dict(package, version="2")))

    plugin = dict(name="Clock", id="example.clock", installed=True, git=True, kind="bar-widget",
                  kinds=["bar-widget"], version="1.0", places=[], author="", firstParty=False,
                  link=False, allowMultiple=True, inBar=False)
    app.behind[plugin["id"]] = 2
    with patch.object(app, "act_update") as update:
        assert not button(app.plugin_row(dict(plugin, dirty=True))).get_sensitive()
        button(app.plugin_row(plugin)).emit("clicked")
        update.assert_called_once_with(plugin)
    app.behind.clear()
    assert not button(app.plugin_row(plugin))
    pages.data["apps"] = None
    pages.updates = None
    pages.refresh_count("apps")
    pages.refresh_count("system_apps")
    assert not app.home_pages.review_button.get_visible()
    assert not app.update_button.has_css_class("suggested-action")
    assert not app.sidebar_view.update_pills["apps"].get_visible()
    app.loaded_pages.add("system_apps")


def browse_themes():
    import theme_market as market

    def search(query, number):
        if query:
            return [market.Entry("Nord", "nord")], False
        if number == 2 and search.retry:
            search.retry = False
            raise OSError("offline")
        # Adjacent pages can overlap when the gallery order changes.
        start = 23 * (number - 1)
        return [market.Entry(f"Theme {i}", f"theme-{i}") for i in range(start, start + 24)], number < 3

    search.retry = True
    with patch.object(market, "preview", return_value=None), patch.object(market, "search", side_effect=search):
        gallery = app.theme_pages._open_market()
        yield 500
        assert gallery.model.get_n_items() == 24 and gallery.more
        adj = gallery.adjustment
        adj.set_value(adj.get_upper() - adj.get_page_size())
        yield 300
        assert gallery.retry and gallery.number == 1 and gallery.model.get_n_items() == 24
        previous_height = adj.get_upper()
        gallery.next.emit("clicked")
        for attempt in range(50):
            yield 50
            if adj.get_upper() > previous_height:
                break
        assert gallery.number == 2 and gallery.model.get_n_items() == 47 and adj.get_value() > 0
        adj.set_value(adj.get_upper() - adj.get_page_size())
        yield 300
        assert gallery.number == 3 and gallery.model.get_n_items() == 70 and not gallery.more
        gallery.top.emit("clicked")
        assert adj.get_value() == 0
        gallery.search.set_text("nord")
        gallery.search.emit("activate")
        yield 300
        assert gallery.model.get_n_items() == 1 and gallery.model.get_string(0) == "nord"
        gallery.all.emit("clicked")
        yield 300
        assert gallery.model.get_n_items() == 24 and gallery.search.get_text() == ""
        # Leave while three workers have outstanding preview requests.
        import threading
        started, release = threading.Event(), threading.Event()

        def slow_preview(entry):
            started.set()
            release.wait(5)
            return "/unused"

        with patch.object(market, "preview", side_effect=slow_preview):
            gallery.search.set_text("nord")
            gallery.search.emit("activate")
            yield 300
            assert started.is_set() and gallery.pictures
            gallery.dialog.close()
            yield 400
            assert not gallery.pictures
            release.set()
            yield 100


def check_symbols():
    from ui_helpers import symbol_button

    controls = [w for w in sm.walk_widgets(app.window) if w.has_css_class("sm-symbol")]
    assert len(controls) >= 12
    for control in controls:
        assert control.get_tooltip_text() and control.get_focusable()
        assert control.get_icon_name() or control.get_label()
        assert Gtk.test_accessible_has_property(control, Gtk.AccessibleProperty.LABEL)
    fallback = symbol_button("missing-settings-manager-icon", "Fallback")
    assert fallback.get_label() == fallback.get_tooltip_text() == "Fallback"

    shortcuts = app.shortcuts_pages
    assert shortcuts._copy_btn.get_icon_name() == "edit-copy-symbolic"
    with patch.object(shortcuts, "_copy_cheatsheet") as copy:
        shortcuts._copy_btn.emit("clicked")
        copy.assert_called_once()
    network = app.desktop_pages
    copy_table = next(w for w in controls if w.get_tooltip_text() == sm._("Copy Markdown summary table to clipboard"))
    with patch.object(network, "_act_copy_monitor_table") as copy:
        copy_table.emit("clicked")
        copy.assert_called_once()
    about = next(w for w in controls if w.get_tooltip_text() == sm._("Copy details…"))
    with patch.object(app.system_pages, "_copy_all_about") as copy:
        about.emit("clicked")
        copy.assert_called_once()
    with patch.object(app, "plugin_groups", Gtk.Box()), patch.object(app, "discover_new_plugins") as discover:
        app._append_new_plugins_group([], [], "")
        group = app.plugin_groups.get_first_child()
        row = next(w for w in sm.walk_widgets(group) if isinstance(w, sm.Adw.ActionRow))
        assert row.get_activatable_widget() is group.get_header_suffix()
        group.get_header_suffix().emit("clicked")
        discover.assert_called_once_with(force=False)
    themes = app.theme_pages
    with patch.object(themes, "_refilter"):
        for control, inactive, active in ((themes.fav_btn, "non-starred-symbolic", "starred-symbolic"),
                                          (themes.hidden_btn, "view-reveal-symbolic", "view-conceal-symbolic"),
                                          (app.wallpaper_pages.hidden, "view-reveal-symbolic", "view-conceal-symbolic")):
            before = control.get_tooltip_text()
            control.set_active(True)
            assert control.get_icon_name() == active and control.get_tooltip_text() != before
            control.set_active(False)
            assert control.get_icon_name() == inactive


def check_shortcut_action():
    import pages_shortcuts as shortcuts
    import shortcuts_core as sc
    path = "/test/demo.desktop"
    action = dict(id="private", name="Private", action_kind="launch", action_value=path + ":private")
    target = dict(name="Browser", desktop_id="demo.desktop", desktop_path=path, action_kind="launch",
                  action_value=path, actions=[action])
    item = dict(id="demo", entry_type="custom", category="custom", description="Private browsing",
                action_kind="launch", action_value=action["action_value"], combo=dict(mods=["SUPER"], key="K"))
    with patch.object(shortcuts, "run_async", side_effect=lambda app, work, done: done([target])):
        dialog = shortcuts.ShortcutDialog(app.shortcuts_pages, sc.ShortcutSnapshot({}), item=item)
        dialog._app_search.set_text("Browser")
        dialog._render_app_list()
        assert dialog._app_action_dropdown.get_selected() == 1
        assert dialog._resolved_target() == ("Private browsing", "launch", path + ":private", "custom")
        dialog._app_action_dropdown.set_selected(0)
        dialog._render_app_list()
        assert dialog._resolved_target()[2] == path
        dialog._closed = True
        dialog.destroy()


def check_close_guard():
    with patch.object(app, "toast"), patch.object(app.updates, "stop") as stop:
        for obj, flag in ((app, "busy"), (app.apps_pages, "updating_app"),
                          (app.theme_pages, "applying"), (app.wallpaper_pages, "busy"),
                          (app.presets_pages, "_mutating"), (app.shortcuts_pages, "_mutating")):
            with patch.object(obj, flag, True):
                assert app._on_window_close(), flag
        with patch.object(app.wallpaper_pages, "ask_jobs", 1), patch.object(app.wallpaper_pages, "cancel_search") as cancel:
            assert app._on_window_close()
            cancel.assert_called_once()
        stop.assert_not_called()


def check():
    check_shortcut_action()
    check_close_guard()
    app.wallpaper_pages.save = Mock()
    check_symbols()
    yield from update_hints()
    yield from browse_themes()
    if WIDTH > 1024:
        app.window.set_size_request(WIDTH, 480)
    side = app.sidebar_view
    side.rebuild()
    assert "time" not in side.rows
    assert "sound" in side.pins and "sound" not in side.rows
    assert side.footer.get_visible()
    app.show_page("settings")
    app.previous_btn.emit("clicked")
    assert app.current_page() == "home"
    app.next_btn.emit("clicked")
    assert app.current_page() == "settings"
    app.pin_button.emit("clicked")
    assert "settings" in side.pins and "settings" not in side.rows
    app.pin_button.emit("clicked")
    assert "settings" not in side.pins and side.footer.get_visible()
    app.update_button.emit("clicked")
    yield 450
    assert app._found_widget is app.updates.row
    assert not app.updates.auto.get_active()
    app.updates.auto.set_active(True)
    assert app.settings["self_auto_update"]
    app.updates.schedule.set_selected(0)
    assert not app.settings["self_auto_update"] and not app.updates.auto.is_sensitive()
    app.updates.schedule.set_selected(2)
    assert app.updates.auto.is_sensitive() and not app.updates.auto.get_active()
    app.updates.action.emit("clicked")
    yield 150
    assert not app.updates.checking and not app.updates.candidate
    candidate = sm.self_update.Check("available", "old", "new", "2.0.0")
    with patch.object(sm.self_update, "check", return_value=candidate), patch.object(app, "job") as job:
        app.updates.check(scheduled=True)
        yield 150
        job.assert_not_called()
        assert app.updates.candidate == candidate
        app.updates.auto.set_active(True)
        app.updates.check()
        yield 150
        job.assert_not_called()
        app.busy = True
        app.updates.check(scheduled=True)
        yield 150
        assert app.updates.pending
        job.assert_not_called()
        app.busy = False
        with patch.object(sm.self_update, "install", return_value=sm.core.Result(0)) as install:
            app.updates.resume()
            job.assert_called_once()
            result = job.call_args.args[1]()
            install.assert_called_once_with(candidate)
            job.call_args.kwargs["after"](result)
        assert app.updates.installed
        prompt = app.window.get_visible_dialog()
        assert prompt.get_default_response() == "cancel"
        prompt.force_close()
        yield 300
        assert app.updates.action.get_label() == sm._("Restart")
        assert not getattr(app, "restart_page", "")
    app.updates.auto.set_active(False)
    for _i in range(20):
        side.select("sound")
        assert sum(b.get_selected_row() is not None for b in side.lists) == 1
        side.select("home")
    side.toggle_edit()
    assert "sound" in side.rows and not side.pins
    assert "time" in side.rows
    assert any(isinstance(c, Gtk.DragSource) for c in side.rows["home"].observe_controllers())
    side.toggle_edit()
    yield 150
    assert all(not isinstance(c, Gtk.DragSource) for row in side.rows.values() for c in row.observe_controllers())
    assert "time" not in side.rows
    for key, target in [
        ("storage", "space"),
        ("wallpaper", "slideshow"),
        ("displays", "hdr"),
        ("settings", "changes"),
    ]:
        app.focus_setting(key, target)
        for i in range(50):
            yield 80
            if getattr(app, "_found_widget", None):
                break
        assert getattr(app, "_found_widget", None), key
        yield 260
        page = app.stack.get_child_by_name(key)
        assert app._found_widget.get_name().endswith(target)
        if key == "storage":
            pg = app.system_pages
            assert len(pg._drive_headers) == 3
            assert not any(b.get_active() for b in pg._drive_headers.values())
            assert pg._drive_box.get_sensitive()
            for btn in pg._drive_headers.values():
                btn.set_active(True)
            yield 250
            assert min_width(page) <= WIDTH
            pg.refresh("storage")
            yield 300
            assert all(b.get_active() for b in pg._drive_headers.values())
            sc.read_drives = lambda: None
            pg.refresh("storage")
            yield 180
            assert pg._scan_status.get_revealed() and not pg._drive_box.get_sensitive()
        if key == "settings":
            app._found_widget.set_expanded(True)
            yield 200
    app.wallpaper_pages.save.assert_not_called()
    app.open_quick_search()
    yield 180
    dialog = app.window.get_visible_dialog()
    entry = next(w for w in sm.walk_widgets(dialog) if isinstance(w, Gtk.SearchEntry))
    entry.set_text("slideshow")
    result = next(w for w in sm.walk_widgets(dialog) if getattr(w, "target", "") == "slideshow")
    result.get_parent().emit("row-activated", result)
    yield 640
    assert app.current_page() == "wallpaper" and app.wallpaper_pages.options.get_expanded()
    app.wallpaper_pages.save.assert_not_called()
    app.focus_setting("wallpaper", "slideshow")
    app.show_page("settings")
    yield 180
    assert not app._found_widget
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    assert app.stack.get_transition_duration() == 0
    assert all(r.get_transition_duration() == 0 for _, r, _ in side.folds.values())
    assert app.window.get_width() == WIDTH, (app.window.get_width(), WIDTH)
    available = app.window.get_width() - (0 if app.split_view.get_collapsed() else side.outer.get_width())
    widths = {p.get_name(): min_width(p.get_child()) for p in app.stack.get_pages()}
    print("PROBE", json.dumps({k: v for k, v in widths.items() if v > available}))
    app.quit()


it = check()


def nxt():
    try:
        GLib.timeout_add(next(it), nxt)
    except StopIteration:
        pass
    except Exception:
        import traceback

        traceback.print_exc()
        app.quit()
    return False


GLib.timeout_add(260, nxt)
app.run(["settings-manager"])
