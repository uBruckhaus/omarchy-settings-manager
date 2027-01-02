"""Settings Manager updates and shortcuts to the source-specific review pages."""
from __future__ import annotations

import time

from gi.repository import Adw, GLib, Gtk

from i18n import _, ngettext
import plugins_core as core
import self_update as updater
from ui_helpers import escape, run_async


def update_button(callback, *, hint="", blocked="", external=False):
    """A consistent, keyboard-accessible action in app and plugin rows."""
    button = Gtk.Button(label=_("Release page") if external else _("Update"), valign=Gtk.Align.CENTER,
                        css_classes=["sm-update", "suggested-action"] if not blocked else ["sm-update"])
    if hint or blocked:
        button.set_tooltip_text(blocked or hint)
    button.set_sensitive(not blocked)
    button.connect("clicked", lambda *_: callback())
    return button


def mark_update(row, detail, button, *, extra=""):
    """Keep availability readable without forcing a wide badge into the suffix area."""
    row.set_subtitle_lines(0)
    text = f"<b>{escape(_('Update available'))}</b> · {escape(detail)}"
    if extra:
        text += " · " + escape(extra)
    row.set_subtitle(text)
    if button is not None:
        row.add_suffix(button)


class Updates:
    def __init__(self, app, version):
        self.app = app
        self.counts = {"plugins": 0, "apps": 0, "system_apps": 0}
        self.sources = {}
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
        self.action.connect("clicked", lambda *_: self.app.confirm_restart() if self.installed
                            else self.install() if self.candidate else self.check())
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
        self.sources.clear()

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
            self.sources[key] = (row, name, info)
        check = Adw.SwitchRow(title=_("Check plugins on startup"), active=prefs["check_updates"])
        check.connect("notify::active", lambda r, _p: self.app.set_setting("check_updates", r.get_active()))
        manual.add(check)
        apps_check = Adw.SwitchRow(title=_("Check apps on startup"), active=prefs["check_app_updates"])
        apps_check.connect("notify::active", lambda r, _p: self.app.set_setting("check_app_updates", r.get_active()))
        manual.add(apps_check)
        box.append(manual)
        self.sync()

    def set_count(self, key, count):
        if self.counts[key] == count:
            return
        self.counts[key] = count
        self.sync_sources()

    def sync_sources(self):
        """Keep all entry points in sync, even after reordering the sidebar or changing filters."""
        if not self.sources or self.closed:
            return
        summary = []
        if self.candidate:
            summary.append(_("Settings Manager") + " " + self.candidate.version)
        for key, (row, name, info) in self.sources.items():
            visible = not self.app.system_page_hidden(key)
            row.set_visible(visible)
            count = self.counts[key]
            pill = self.app.sidebar_view.update_pills.get(key)
            if pill is not None:
                pill.set_text(str(count))
                pill.set_visible(count > 0)
            if count and visible:
                detail = ngettext("{0} update", "{0} updates", count).format(count)
                row.set_subtitle(escape(detail))
                row.add_css_class("sm-has-updates")
                summary.append(f"{name} ({count})")
            else:
                row.set_subtitle(escape(info))
                row.remove_css_class("sm-has-updates")
        hint = " · ".join(summary)
        button = self.app.update_button
        if hint:
            button.add_css_class("suggested-action")
            button.remove_css_class("flat")
            button.set_tooltip_text(_("Updates available") + "\n" + hint)
        else:
            button.remove_css_class("suggested-action")
            button.add_css_class("flat")
            button.set_tooltip_text(self.status if self.installed else _("Updates"))
        self.app.home_pages.show_update_hint(hint)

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
        self.action.set_sensitive(not (self.checking or self.installing))
        self.action.set_label(_("Restart") if self.installed else _("Update") if self.candidate else _("Check now"))
        if self.candidate:
            self.action.add_css_class("suggested-action")
        else:
            self.action.remove_css_class("suggested-action")
        self.sync_sources()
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
                self.app.confirm_restart()
            self.sync()

        self.app.job(self.status, lambda: updater.install(candidate), after=done)
