"""Settings Manager updates and shortcuts to the source-specific review pages."""
from __future__ import annotations

import time

from gi.repository import Adw, GLib, Gtk

from i18n import _
import plugins_core as core
import self_update as updater
from ui_helpers import escape, run_async


class Updates:
    def __init__(self, app, version):
        self.app = app
        self.version = version
        self.checking = self.installing = self.installed = False
        self.candidate = None
        self.status = ""
        self.timer = 0
        self.last_attempt = 0
        self.closed = False
        self.pending = False

    def start(self):
        if not self.timer:
            self.timer = GLib.timeout_add_seconds(900, self.tick)
            self.tick(startup=True)

    def stop(self):
        self.closed = True
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def tick(self, startup=False):
        prefs = self.app.settings
        # A failed check also consumes this interval while the window stays open.
        last = max(self.last_attempt, prefs["self_last_checked"])
        if updater.due(prefs["self_update_schedule"], last, int(time.time()), startup):
            self.check(scheduled=True)
        return True

    def build(self, box):
        prefs = self.app.settings
        group = Adw.PreferencesGroup(title=_("Updates"))
        self.row = Adw.ActionRow(title=escape(_("Settings Manager {0}").format(self.version)), activatable=True)
        self.row.set_name("sm-updates")
        self.action = Gtk.Button(valign=Gtk.Align.CENTER)
        self.row.add_suffix(self.action)
        self.row.set_activatable_widget(self.action)
        self.action.connect("clicked", lambda *_: self.install() if self.candidate else self.check())
        group.add(self.row)
        schedule = Adw.ComboRow(title=_("Check for updates"), model=Gtk.StringList.new(
            [_("Off"), _("On startup"), _("Daily"), _("Weekly")]))
        self.schedule = schedule
        schedule.set_selected(updater.SCHEDULES.index(prefs["self_update_schedule"]))
        group.add(schedule)
        self.auto = Adw.SwitchRow(title=_("Install automatically"),
                                  subtitle=_("Only Settings Manager, while this window is open."),
                                  active=prefs["self_auto_update"])
        self.auto.connect("notify::active", self.toggle)
        schedule.connect("notify::selected", self.schedule_changed)
        group.add(self.auto)
        box.append(group)
        self.sync()

        manual = Adw.PreferencesGroup(title=_("Review updates"))
        for key, icon, name, info in (
                ("plugins", "application-x-addon-symbolic", _("Plugins"), _("Installed Omarchy plugins")),
                ("apps", "view-app-grid-symbolic", _("Maprisma Apps"), _("Maprisma apps, releases, updates, install")),
                ("system_apps", "system-software-install-symbolic", _("Apps"), "Omarchy · pacman · AUR · Flatpak")):
            row = Adw.ActionRow(title=escape(name), subtitle=escape(info), activatable=True)
            row.add_prefix(Gtk.Image(icon_name=icon))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _r, k=key: self.review(k))
            manual.add(row)
            if key == "plugins":
                self.plugins = row
            elif key == "apps":
                self.maprisma = row
        check = Adw.SwitchRow(title=_("Check plugins on startup"), active=prefs["check_updates"])
        check.connect("notify::active", lambda r, _p: self.app.set_setting("check_updates", r.get_active()))
        manual.add(check)
        box.append(manual)
        self.sync_sources()

    def sync_sources(self):
        self.plugins.set_visible(not self.app.system_page_hidden("plugins"))
        self.maprisma.set_visible(not self.app.system_page_hidden("apps"))

    def review(self, key):
        if key == "plugins":
            self.app.plugin_search.set_text("")
            self.app.show_page(key, return_to="settings")
            self.app.check_updates()
        else:
            pages = self.app.apps_pages
            pages.search[key].set_text("")
            tabs = pages._sys_tab_buttons if key == "system_apps" else pages._maprisma_tab_buttons
            tabs["updates"].set_active(True)
            loaded = key in self.app.loaded_pages
            pages.updates_at = 0.0
            self.app.show_page(key, return_to="settings")
            if loaded:
                pages.refresh(key)

    def toggle(self, row, _param):
        if row.get_active() != self.app.settings["self_auto_update"]:
            self.app.set_setting("self_auto_update", row.get_active())
            self.sync()

    def schedule_changed(self, row, _param):
        prefs = self.app.settings
        if row.get_selected() >= len(updater.SCHEDULES):
            return
        schedule = updater.SCHEDULES[row.get_selected()]
        if schedule == prefs["self_update_schedule"]:
            return
        if schedule == "off" and prefs["self_auto_update"]:
            self.auto.set_active(False)
            if prefs["self_auto_update"]:
                row.set_selected(updater.SCHEDULES.index(prefs["self_update_schedule"]))
                return
        self.app.set_setting("self_update_schedule", schedule)
        row.set_selected(updater.SCHEDULES.index(prefs["self_update_schedule"]))
        self.sync()

    def sync(self):
        prefs = self.app.settings
        self.auto.set_active(prefs["self_auto_update"])
        self.schedule.set_sensitive(not self.installing)
        self.auto.set_sensitive(prefs["self_update_schedule"] != "off" and not self.installing)
        self.action.set_sensitive(not (self.checking or self.installing or self.installed))
        self.action.set_visible(not self.installed)
        self.action.set_label(_("Update") if self.candidate else _("Check now"))
        for widget in (self.action, self.app.update_button):
            if self.candidate:
                widget.add_css_class("suggested-action")
            else:
                widget.remove_css_class("suggested-action")
        last = prefs["self_last_checked"]
        stamp = _("Last checked {0}").format(time.strftime("%x %H:%M", time.localtime(last))) if last else ""
        self.row.set_subtitle(escape(" · ".join(filter(None, (self.status, stamp)))))

    def check(self, scheduled=False):
        if self.checking or self.installing or self.installed:
            return
        self.checking = True
        self.last_attempt = int(time.time())
        self.pending = False
        self.status = _("Checking for updates…")
        self.candidate = None
        self.sync()
        automatic = scheduled and self.app.settings["self_auto_update"]

        def done(result):
            self.checking = False
            if self.closed:
                return
            if not isinstance(result, updater.Check):
                result = updater.Check("failed")
            if result.status in ("current", "available"):
                self.app.set_setting("self_last_checked", int(time.time()))
            if result.status == "available":
                self.candidate = result
                self.status = _("Update available: {0}").format(result.version)
                if automatic and self.app.settings["self_auto_update"]:
                    self.pending = True
                    self.resume()
                    return
            elif result.status == "local":
                self.status = _("Local build or changes. Updates paused.")
            elif result.status == "current":
                self.status = _("Up to date")
            else:
                self.status = _("Update check failed")
            self.sync()

        run_async(self.app, updater.check, done)

    def resume(self):
        if self.pending and not self.app.busy and not self.closed:
            self.pending = False
            if self.app.settings["self_auto_update"]:
                self.install()
                return
        self.sync()

    def install(self):
        if not self.candidate or self.closed:
            return
        if self.app.busy or self.installing:
            self.app.toast(_("Wait until the running task is done."))
            return
        candidate = self.candidate
        self.installing = True
        self.status = _("Updating {0}…").format(_("Settings Manager"))
        self.sync()

        def done(result):
            self.installing = False
            self.installed = result.ok
            self.candidate = None
            self.status = (_("Reopen Settings Manager to use {0}.").format(candidate.version)
                           if result.ok else _("Update failed"))
            if result.ok:
                self.app.toast(self.status)
                self.app.update_button.set_tooltip_text(self.status)
                self.app.behind.pop(core.OWN_ID, None)
            self.sync()

        self.app.job(self.status, lambda: updater.install(candidate), after=done)
