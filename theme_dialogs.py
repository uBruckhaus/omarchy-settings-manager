"""Omarchy Theme Marketplace and per-theme appearance dialogs."""
from __future__ import annotations

import queue
import threading
import weakref

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

import theme_market as market
from i18n import _
from pages_theme import CARD_SIZE, RatioBin, Thumbnails, _picture
from ui_helpers import escape, guard_text_fields, label, page_box, run_async, scrolled, symbol_button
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
        self.number = 0
        self.more = False
        self.loading = self.retry = self.locked = False
        self.query = ""
        self.entries = {}
        self.thumbs = Thumbnails(gallery=True)
        self.previews = queue.Queue()
        self.pictures = {}  # GTK references belong only to the main loop
        for _worker in range(3):
            threading.Thread(target=self._fetch, args=(self.previews, weakref.ref(self)), daemon=True).start()

        row = Gtk.Box(spacing=8)
        self.all = Gtk.Button(label=_("All themes"))
        self.all.connect("clicked", lambda *_: self.show_all())
        row.append(self.all)
        self.search = Gtk.SearchEntry(placeholder_text=_("Search themes…"), hexpand=True)
        self.search.connect("activate", lambda *_: self.load())
        row.append(self.search)
        self.go = symbol_button("system-search-symbolic", _("Search"))
        self.go.add_css_class("suggested-action")
        self.go.connect("clicked", lambda *_: self.load())
        row.append(self.go)
        guard_text_fields(row, self.app)
        box.append(row)

        # GridView recycles off-screen cards so long browsing sessions keep a bounded
        # number of widgets and decoded pictures. Slugs are unique across pages.
        self.model = Gtk.StringList()
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        factory.connect("unbind", self._unbind)
        self.grid = Gtk.GridView(model=Gtk.NoSelection(model=self.model), factory=factory,
                                 min_columns=1, max_columns=3, single_click_activate=True)
        self.grid.connect("activate", lambda _, pos: self.choose(self.entries[self.model.get_string(pos)]))
        self.scroll = Gtk.ScrolledWindow(child=self.grid, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.adjustment = self.scroll.get_vadjustment()
        self.adjustment.connect("value-changed", self._scroll)
        self.adjustment.connect("changed", self._scroll)
        box.append(self.scroll)
        footer = Gtk.Box(spacing=8)
        self.spinner = Gtk.Spinner()
        footer.append(self.spinner)
        self.status = label("", ("sm-dim",), wrap=True)
        self.status.set_hexpand(True)
        footer.append(self.status)
        self.next = Gtk.Button(label=_("Load more"), visible=False)
        self.next.connect("clicked", lambda *_: self.load(append=True))
        footer.append(self.next)
        self.top = symbol_button("go-top-symbolic", _("Back to top"), sensitive=False)
        self.top.connect("clicked", lambda *_: self.adjustment.set_value(0))
        footer.append(self.top)
        box.append(footer)
        self.dialog.present(self.app.window)
        self.search.grab_focus()
        self.load()

    def closed(self, *_):
        self.generation += 1
        self.locked = True
        for token in self.pictures:
            token.set()
        self.pictures.clear()
        for _worker in range(3):
            self.previews.put(None)

    def _setup(self, _factory, item):
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["card"],
                          overflow=Gtk.Overflow.HIDDEN)
        pic = _picture()
        content.append(RatioBin(pic, min_width=150, natural_width=220))
        for css in ("heading", "dim-label"):
            caption = Gtk.Label(css_classes=[css], ellipsize=Pango.EllipsizeMode.END, max_width_chars=16)
            content.append(caption)
        caption.set_margin_bottom(8)
        item.set_child(content)

    def _bind(self, _factory, item):
        entry = self.entries[item.get_item().get_string()]
        card = item.get_child()
        card.set_tooltip_text(entry.name)
        card.get_last_child().get_prev_sibling().set_text(entry.name)
        card.get_last_child().set_text(entry.artist)
        pic = card.get_first_child().child
        token = pic.preview_token = threading.Event()
        self.pictures[token] = pic
        self.previews.put((self.generation, entry, token))

    def _unbind(self, _factory, item):
        pic = item.get_child().get_first_child().child
        pic.preview_token.set()
        self.pictures.pop(pic.preview_token, None)
        pic.set_paintable(None)

    @staticmethod
    def _fetch(previews, owner):
        while (job := previews.get()) is not None:
            generation, entry, token = job
            if token.is_set():
                continue
            try:
                path = market.preview(entry)
            except OSError:
                continue
            if path and not token.is_set():
                GLib.idle_add(Marketplace._preview, owner, generation, token, path)

    @staticmethod
    def _preview(owner, generation, token, path):
        gallery = owner()
        if not gallery or generation != gallery.generation or token.is_set():
            return

        def show(texture):
            pic = gallery.pictures.get(token)
            if generation == gallery.generation and pic is not None:
                pic.set_paintable(texture)

        texture = gallery.thumbs.get(str(path), CARD_SIZE, show)
        if texture:
            show(texture)

    def _scroll(self, adj):
        height = adj.get_page_size()
        self.top.set_sensitive(adj.get_value() > 0)
        if (height and adj.get_upper() > 0 and adj.get_upper() - adj.get_value() < height * 1.6
                and self.more and not self.retry and not self.loading and not self.locked):
            self.load(append=True)

    def show_all(self):
        self.search.set_text("")
        self.load()

    def busy(self, text=""):
        self.locked = bool(text)
        for widget in (self.go, self.all, self.grid, self.search):
            widget.set_sensitive(not self.locked)
        self._status(text)

    def _status(self, text=""):
        self.spinner.set_spinning(self.locked or self.loading)
        self.next.set_visible((self.more or self.retry) and not self.locked and not self.loading)
        self.next.set_label(_("Retry") if self.retry else _("Load more"))
        if self.entries:
            count = _("{0} loaded").format(len(self.entries))
            summary = f"“{self.query}” · {count}" if self.query else count
        else:
            summary = _("No themes match “{0}”.").format(self.query) if self.query else _("No results")
        self.status.set_text(text or summary)

    def load(self, *, append=False):
        if self.locked or (self.loading and (append or self.query == self.search.get_text().strip()[:120])):
            return
        if not append:
            self.generation += 1
            self.query = self.search.get_text().strip()[:120]
            self.number = 0
            self.more = False
            self.adjustment.set_value(0)
            self.model.splice(0, self.model.get_n_items(), [])
            self.entries.clear()
        generation, query, number = self.generation, self.query, self.number + 1
        self.loading, self.retry = True, False
        self._status(_("Loading themes…"))

        def done(result):
            if generation != self.generation:
                return
            if isinstance(result, dict):
                self.loading, self.retry = False, True
                self._status(result["error"])
                return
            entries, more = result
            new = []
            for entry in entries:
                if entry.slug not in self.entries:
                    self.entries[entry.slug] = entry
                    new.append(entry.slug)
            self.number, self.more = number, bool(more and new)
            self.model.splice(self.model.get_n_items(), 0, new)
            self.loading = False
            self._status()

        run_async(self.app, lambda: market.search(query, number), done)

    def choose(self, entry):
        if self.locked:
            return
        generation = self.generation
        self.grid.grab_focus()
        self.busy(_("Loading themes…"))

        def done(repo):
            if generation != self.generation:
                return
            self.busy()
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
        self.busy(_("Installing…"))

        def done(result):
            self.dialog.set_can_close(True)
            self.busy()
            if isinstance(result, dict):
                self.status.set_text(result["error"])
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
