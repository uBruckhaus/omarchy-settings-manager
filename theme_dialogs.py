"""Omarchy Theme Marketplace and per-theme appearance dialogs."""
from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

import theme_market as market
from i18n import _
from pages_theme import CARD_SIZE, RatioBin, Thumbnails, _picture
from ui_helpers import escape, guard_text_fields, label, page_box, run_async, scrolled
from wallpaper import theme_looks as looks


def _dialog(title, width, height):
    dialog = Adw.Dialog(title=title, content_width=width, content_height=height)
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar())
    dialog.set_child(view)
    box = page_box()
    box.set_margin_top(8)
    box.set_spacing(12)
    view.set_content(box)
    return dialog, box


class Marketplace:
    """One explicit search per Enter or button press. Never send local filter keystrokes."""

    def __init__(self, page):
        self.page = page
        self.app = page.app
        self.dialog, box = _dialog(_("Omarchy Themes"), 830, 680)
        self.dialog.connect("closed", self.closed)
        self.generation = 0
        self.number = 1
        self.more = False
        self.query = ""
        self.thumbs = Thumbnails(gallery=True)
        self.search = Gtk.SearchEntry(placeholder_text=_("Search themes…"), hexpand=True)
        self.search.connect("activate", lambda *_: self.load())
        row = Gtk.Box(spacing=8)
        row.append(self.search)
        self.go = Gtk.Button(icon_name="system-search-symbolic", tooltip_text=_("Search"))
        self.go.add_css_class("suggested-action")
        self.go.connect("clicked", lambda *_: self.load())
        row.append(self.go)
        guard_text_fields(row, self.app)
        box.append(row)
        self.grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                min_children_per_line=1, max_children_per_line=3,
                                column_spacing=8, row_spacing=8, valign=Gtk.Align.START)
        self.scroll = scrolled(self.grid)
        box.append(self.scroll)
        footer = Gtk.Box(spacing=8)
        self.spinner = Gtk.Spinner()
        footer.append(self.spinner)
        self.status = label("", ("sm-dim",), wrap=True)
        self.status.set_hexpand(True)
        footer.append(self.status)
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Previous"))
        self.next = Gtk.Button(icon_name="go-next-symbolic", tooltip_text=_("Next"))
        self.back.connect("clicked", lambda *_: self.load(self.number - 1))
        self.next.connect("clicked", lambda *_: self.load(self.number + 1))
        footer.append(self.back)
        footer.append(self.next)
        box.append(footer)
        self.dialog.present(self.app.window)
        self.search.grab_focus()
        self.load()

    def closed(self, *_):
        self.generation += 1

    def busy(self, text=""):
        self.spinner.set_spinning(bool(text))
        self.status.set_text(text)
        for widget in (self.go, self.grid, self.back, self.next):
            widget.set_sensitive(not text)

    def load(self, number=None):
        if self.spinner.get_spinning():
            return
        self.generation += 1
        generation = self.generation
        query = self.search.get_text() if number is None else self.query
        number = number or 1
        self.search.set_text(query)
        self.busy(_("Loading themes…"))

        def done(result):
            if generation != self.generation:
                return
            self.busy()
            if isinstance(result, dict):
                self.status.set_text(result["error"])
                self.back.set_sensitive(self.number > 1)
                self.next.set_sensitive(self.more)
                return
            entries, more = result
            self.grid.remove_all()
            self.scroll.get_vadjustment().set_value(0)
            self.query, self.number, self.more = query, number, more
            self.back.set_sensitive(number > 1)
            self.next.set_sensitive(self.more)
            empty = _("No themes match “{0}”.").format(query) if query else _("No results")
            self.status.set_text(_("Page {0}").format(number) if entries else empty)
            jobs = []
            for entry in entries:
                card = Gtk.Button(tooltip_text=entry.name, hexpand=True)
                card.add_css_class("card")
                card.connect("clicked", lambda _, e=entry: self.choose(e))
                content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_bottom=8)
                pic = _picture()
                content.append(RatioBin(pic, min_width=160, natural_width=240))
                for title, css in ((entry.name, "heading"), (entry.artist, "dim-label")):
                    caption = label(title, (css,), xalign=0.5)
                    caption.set_ellipsize(Pango.EllipsizeMode.END)
                    caption.set_max_width_chars(16)
                    content.append(caption)
                card.set_child(content)
                self.grid.append(card)
                jobs.append((entry, pic))
            self.fetch_previews(jobs, generation)

        run_async(self.app, lambda: market.search(query, number), done)

    def fetch_previews(self, jobs, generation):
        def show(pic, path):
            if generation != self.generation:
                return
            tex = self.thumbs.get(str(path), CARD_SIZE, pic.set_paintable)
            if tex:
                pic.set_paintable(tex)

        def worker(chunk):
            for entry, pic in chunk:
                if generation != self.generation:
                    return
                try:
                    path = market.preview(entry)
                except OSError:
                    continue
                if path:
                    GLib.idle_add(show, pic, path)

        for i in range(min(3, len(jobs))):
            threading.Thread(target=worker, args=(jobs[i::3],), daemon=True).start()

    def choose(self, entry):
        generation = self.generation
        self.busy(_("Loading themes…"))

        def done(repo):
            if generation != self.generation:
                return
            self.busy()
            self.back.set_sensitive(self.number > 1)
            self.next.set_sensitive(self.more)
            if isinstance(repo, dict):
                self.status.set_text(repo["error"])
                return
            slug = market.slug_for(repo)
            installed = slug in self.page.themes
            dialog = Adw.AlertDialog(heading=entry.name, body=repo, heading_use_markup=False, body_use_markup=False)
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("install", _("Show installed theme") if installed else _("Install"))
            if not installed and self.page.data.get("can_apply"):
                dialog.add_response("apply", _("Install and apply"))
                dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_close_response("cancel")

            def respond(_, answer):
                if answer == "cancel":
                    return
                if installed:
                    self.dialog.close()
                    self.page.reveal_theme(slug)
                else:
                    self.install(repo, answer == "apply")

            dialog.connect("response", respond)
            dialog.present(self.dialog)

        run_async(self.app, lambda: market.repository(entry), done)

    def install(self, repo, apply):
        self.dialog.set_can_close(False)
        self.search.set_sensitive(False)
        self.busy(_("Installing…"))

        def done(result):
            self.dialog.set_can_close(True)
            self.search.set_sensitive(True)
            self.busy()
            if isinstance(result, dict):
                self.status.set_text(result["error"])
                self.back.set_sensitive(self.number > 1)
                self.next.set_sensitive(self.more)
                return
            self.dialog.close()
            self.page.reveal_theme(result, apply)

        run_async(self.app, lambda: market.install(repo), done)


class LookEditor:
    """Edit a saved look without changing the theme's source files."""

    def __init__(self, page, slug):
        self.app = page.app
        self.slug = slug
        self.dialog, self.box = _dialog(_("Font & effects — {0}").format(page.themes[slug]["name"]), 540, 520)
        self.closed = False
        self.dialog.connect("closed", lambda *_: setattr(self, "closed", True))
        self.status = label(_("Loading…"), ("sm-dim",), wrap=True)
        self.box.append(self.status)
        self.dialog.present(self.app.window)
        run_async(self.app, lambda: looks.look_data(slug), self.fill)

    def fill(self, data):
        if self.closed:
            return
        if "error" in data:
            self.status.set_text(data["error"])
            return
        self.data = data
        self.edited = data["look"].copy()
        contents = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.box.prepend(scrolled(contents))
        contents.append(label(_("Used whenever this theme is applied; the theme files stay as they are. "
                                "Themes without a choice give your own font and window style back."),
                              ("sm-dim",), wrap=True))
        group = Adw.PreferencesGroup()
        contents.append(group)
        fonts = list(data["fonts"])
        saved = self.edited.get("mono_font")
        if saved and saved not in fonts:
            fonts.insert(0, saved)
        self.font = self.combo(group, "mono_font", _("Font"), fonts,
                               lambda f: f if f in data["fonts"] else _("{0} (not installed)").format(f))
        if "windows" in data["caps"]:
            modes = {"opaque": _("Opaque"), "transparent": _("Transparent"), "glassy": _("Glassy (blur)")}
            self.windows = self.combo(group, "windows", _("Windows"), list(modes), modes.get)
        colors = data["colors"]
        if "text_color" in data["caps"] and {"background", "foreground"} <= colors.keys():
            self.color_row = Adw.ActionRow(title=_("Text colour"))
            self.color = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
            self.color.set_tooltip_text(_("Pick a color"))
            self.reset = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text=_("Theme's own"), valign=Gtk.Align.CENTER)
            self.reset.connect("clicked", lambda *_: self.set_color(None))
            self.color_row.add_suffix(self.color)
            self.color_row.add_suffix(self.reset)
            group.add(self.color_row)
            self.color.connect("notify::rgba", self.picked)
        self.sample = label("", wrap=True)
        self.sample.set_max_width_chars(32)
        self.sample.set_hexpand(True)
        self.provider = Gtk.CssProvider()
        self.sample.get_style_context().add_provider(self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        contents.append(self.sample)
        self.warning = label("", ("warning",), wrap=True)
        contents.append(self.warning)
        self.save = Gtk.Button(halign=Gtk.Align.END)
        self.save.add_css_class("suggested-action")
        self.save.connect("clicked", self.commit)
        self.box.append(self.save)
        self.update()

    def combo(self, group, key, title, values, describe):
        default = self.data["theme"].get(key) or self.data["own"].get(key)
        first = _("Theme default ({0})").format(describe(default)) if default else _("Theme default")
        row = Adw.ComboRow(title=title, use_subtitle=True,
                           model=Gtk.StringList.new([first] + [describe(value) for value in values]))
        selected = self.edited.get(key)
        row.set_selected(values.index(selected) + 1 if selected in values else 0)

        def changed(widget, _param):
            index = widget.get_selected()
            if 0 < index <= len(values):
                self.edited[key] = values[index - 1]
            else:
                self.edited.pop(key, None)
            self.update()

        row.connect("notify::selected", changed)
        group.add(row)
        return row

    def picked(self, button, _param):
        if self.setting_color:
            return
        c = button.get_rgba()
        self.set_color("#%02x%02x%02x" % tuple(round(x * 255) for x in (c.red, c.green, c.blue)))

    def set_color(self, value):
        if value:
            self.edited["text_color"] = value
        else:
            self.edited.pop("text_color", None)
        self.update()

    def update(self):
        data = self.data
        colors = data["colors"]
        text = self.edited.get("text_color") or colors.get("foreground", "#ffffff")
        background = colors.get("background", "#202020")
        if hasattr(self, "color"):
            self.setting_color = True
            rgba = Gdk.RGBA()
            rgba.parse(text)
            self.color.set_rgba(rgba)
            self.setting_color = False
            self.reset.set_sensitive("text_color" in self.edited)
            self.color_row.set_subtitle(text if self.reset.get_sensitive() else _("Theme's own: {0}").format(text))
        ratio = looks.contrast_ratio(text, background)
        self.warning.set_visible(ratio < looks.MIN_CONTRAST)
        self.warning.set_text(_("Hard to read on this theme's background: contrast {0}:1, at least 3:1 is "
                                "better.").format(f"{ratio:.1f}"))
        font = self.edited.get("mono_font") or data["theme"].get("mono_font") or data["own"].get("mono_font")
        self.provider.load_from_string(
            f'label {{background: {background}; color: {text}; font-family: "{font or "monospace"}"; '
            'border-radius: 10px; padding: 14px;}')
        self.sample.set_text(_("The quick brown fox jumps over the lazy dog") + "\n~/.config/omarchy $ ls")
        changed = self.edited != data["look"]
        pending = data["pending"]
        names = {"mono_font": _("Font"), "windows": _("Windows"), "text_color": _("Text colour")}
        self.status.set_text(_("Not on the desktop yet: {0}").format(", ".join(names[k] for k in pending)))
        self.status.set_visible(bool(pending) and not changed)
        self.save.set_sensitive(changed or bool(pending))
        self.save.set_label((_("Apply") if changed else _("Reapply")) if data["in_use"] else _("Save"))

    def commit(self, *_args):
        self.dialog.set_can_close(False)
        self.box.set_sensitive(False)
        self.status.set_text(_("Applying…"))
        self.status.set_visible(True)
        edited = self.edited.copy()
        changed = edited != self.data["look"]

        def work():
            previous = looks.set_look(self.slug, edited) if changed else None
            if looks.theme_core.current_theme() == self.slug:
                looks.apply_look(self.slug)
            return previous, looks.pending(self.slug), looks.theme_core.current_theme() == self.slug

        def done(result):
            self.dialog.set_can_close(True)
            self.box.set_sensitive(True)
            if isinstance(result, dict):
                self.status.set_text(result["error"])
                return
            previous, pending, active = result
            self.data.update(look=edited, pending=pending, in_use=active)
            if pending:
                self.update()
                return
            self.dialog.close()
            text = _("Font & effects saved and applied") if active else _("Font & effects saved for {0}").format(self.data["name"])
            toast = Adw.Toast(title=escape(text), timeout=8)
            if previous is not None:
                toast.set_button_label(_("Undo"))
                toast.connect("button-clicked", lambda *_: self.undo(previous, edited))
            self.app.toasts.add_toast(toast)

        run_async(self.app, work, done)

    def undo(self, previous, edited):
        def work():
            with looks._locked():
                if looks.look_of(self.slug) != edited:
                    raise ValueError(_("Font & effects changed since you saved."))
                looks.set_look(self.slug, previous)
            looks.apply_look(self.slug)
            return looks.pending(self.slug)

        def done(result):
            if isinstance(result, dict):
                self.app.toast(result["error"])
            elif result:
                self.app.toast(_("Could not save Font & effects"))

        run_async(self.app, work, done, busy_text=_("Applying…"))
