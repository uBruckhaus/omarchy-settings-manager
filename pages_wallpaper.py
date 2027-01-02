"""Appearance → Wallpaper. Uses Theme Manager's library and automation settings."""
from __future__ import annotations

import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from i18n import _
from pages_base import PageGroup
from pages_theme import RatioBin, Thumbnails, CARD_SIZE, _picture
from ui_helpers import action_wrap, clear, escape, guard_text_fields, label, page_box, run_async, scrolled, set_symbol, symbol_button
from wallpaper import library as lib, theme_core as core, theme_auto as auto, theme_ai as ai
from wallpaper import theme_custom as custom, web_images
from wallpaper.imports import drop_source_kind, read_drop


def button(text, callback, icon=None):
    btn = symbol_button(icon, text) if icon else Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    btn.connect("clicked", lambda *_: callback())
    return btn


def dropdown(names, current, on_change):
    field = Gtk.DropDown.new_from_strings(names)
    field.set_selected(current)
    field.connect("notify::selected", lambda d, _p: on_change(d.get_selected()))
    return field


class WallpaperPages(PageGroup):
    PAGE_KEYS = ("wallpaper",)

    def __init__(self, app):
        super().__init__(app)
        self.thumbs = Thumbnails(gallery=True)
        self.slug = ""
        self.theme = None
        self.filling = False
        self.web = False
        self.busy = False
        self.preview = lib.Preview()
        self.timer = 0
        self.held = False
        self.epoch = 0
        self.batch = None
        self.undo = None
        self.ask_jobs = 0
        self.asking = False
        self.web_slots = threading.Semaphore(3)
        self.ai_words = ""
        self.seen = []
        self.rejected = []

    def build(self, stack, key):
        box = page_box()
        box.set_spacing(12)
        self.content[key] = box
        self.app.window.connect("notify::is-active", lambda w, _p: self.stop_held(Gdk.KEY_space) if not w.is_active() else None)
        self.view = scrolled(box)
        stack.add_named(self.view, key)
        self.view.connect("unmap", self._leave)
        self.view.connect("map", self._mapped)

        top = Gtk.Box(spacing=8)
        self.picker = Gtk.DropDown(hexpand=True, enable_search=True, tooltip_text=_("Theme"))
        self.picker.connect("notify::selected", self._pick)
        top.append(self.picker)
        self.previous = button(_("Previous wallpaper"), lambda: self.step(-1), "go-previous-symbolic")
        self.next = button(_("Next wallpaper"), lambda: self.step(1), "go-next-symbolic")
        top.append(self.previous)
        top.append(self.next)
        top.append(button(_("Refresh"), self.reload, "view-refresh-symbolic"))
        box.append(top)

        self.options = Adw.ExpanderRow(title=_("Change the wallpaper"))
        group = Adw.PreferencesGroup()
        group.add(self.options)
        box.append(group)

        row = action_wrap(6, Gtk.Align.START)
        self.add = button(_("Add wallpapers…"), self.choose_files)
        self.add.add_css_class("suggested-action")
        self.paste = button(_("Paste"), self.paste_image, "edit-paste-symbolic")
        self.hidden = symbol_button("view-reveal-symbolic", _("Show hidden"), toggle=True)
        self.hidden.connect("toggled", self.toggle_hidden)
        self.online = Gtk.ToggleButton(label=_("Search the web"))
        self.online.set_name("sm-web")
        self.online.set_tooltip_text(_("Search the web for wallpapers") + " · Ctrl+F")
        self.online.connect("toggled", self.toggle_web)
        for widget in (self.add, self.paste, self.hidden, self.online):
            row.append(widget)
        box.append(row)
        self.filter = Gtk.SearchEntry(placeholder_text=_("Filter local wallpapers"))
        self.filter.connect("search-changed", lambda *_: self.render_local())
        box.append(self.filter)
        self.build_search(box)
        self.hint = label(_("Loading themes…"), ("sm-dim", "caption"), wrap=True)
        box.append(self.hint)
        self.grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                min_children_per_line=1, max_children_per_line=4,
                                column_spacing=10, row_spacing=10, valign=Gtk.Align.START)
        self.grid.add_css_class("sm-theme-grid")
        box.append(self.grid)
        self.more = button(_("Next"), self.next_batch)
        self.more.set_halign(Gtk.Align.CENTER)
        self.more.set_visible(False)
        box.append(self.more)
        guard_text_fields(box, self.app)
        drop = Gtk.DropTargetAsync.new(None, Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        drop.connect("accept", lambda _t, d: bool(self.theme and not self.web and drop_source_kind(d)))
        drop.connect("drag-enter", self.drag_motion)
        drop.connect("drag-motion", self.drag_motion)
        drop.connect("drag-leave", lambda *_: self.add.remove_css_class("active"))
        drop.connect("drop", self.dropped)
        self.view.add_controller(drop)
        self.controls(False)

    def _mapped(self, *_):
        # Other pages and Omarchy's own picker can change the active theme.
        if self.theme and not self.busy:
            self.reload()

    def _leave(self, *_):
        self.stop_preview()
        self.cancel_search()
        if self.theme and self.theme.current:
            self.slug = ""

    def reload(self):
        self.refresh("wallpaper")

    def controls(self, on):
        on = on and not self.busy
        for widget in (self.add, self.paste, self.hidden, self.online, self.filter, self.options, self.grid):
            widget.set_sensitive(on)
        for widget in (self.previous, self.next):
            widget.set_sensitive(bool(on and self.theme and self.theme.current))
        self.picker.set_sensitive(on)

    def _pick(self, field, _param):
        index = field.get_selected()
        if not self.filling and index < len(self.data["choices"]):
            self.slug = self.data["choices"][index].slug
            self.filter.set_text("")
            self.reload()

    def load(self, key, gen):
        self.stop_preview()
        self.cancel_search()
        self.online.set_active(False)
        self.controls(False)
        slug = self.slug

        def done(data):
            if not self.current(key, gen):
                return
            self.data = data
            self.theme = data.get("theme")
            choices = data.get("choices", [])
            self.filling = True
            try:
                names = [t.name + ("  ✓" if t.current else "") for t in choices]
                self.picker.set_model(Gtk.StringList.new(names))
                if self.theme:
                    self.picker.set_selected(choices.index(self.theme))
                    self.slug = self.theme.slug
                    self.fill_options()
                    self.fill_search()
            finally:
                self.filling = False
            if not self.theme:
                self.grid.remove_all()
                self.hint.set_text(data.get("error") or _("No themes found in ~/.config/omarchy/themes or /usr/share/omarchy/themes."))
                return
            self.controls(True)
            self.render_local()

        run_async(self.app, lambda: lib.load(slug), done)

    def fill_options(self):
        for row in getattr(self, "rows", []):
            self.options.remove(row)
        self.rows = []
        settings = self.data["settings"]
        labels = [_("Never"), _("Every 5 minutes"), _("Every 10 minutes"), _("Every 15 minutes"),
                  _("Every 30 minutes"), _("Every hour"), _("Every 2 hours")]
        minutes = settings.get("slideshow_minutes", 0)
        index = auto.SLIDESHOW_CHOICES.index(minutes) if minutes in auto.SLIDESHOW_CHOICES else 0
        self.options.set_subtitle(labels[index] if self.data["running"] else
                                  _("Add Theme Manager to the bar for automatic changes."))
        interval = Adw.ComboRow(title=_("Change the wallpaper"), model=Gtk.StringList.new(labels), selected=index)
        interval.set_name("sm-slideshow")
        interval.connect("notify::selected", lambda w, _p: self.save(slideshow_minutes=auto.SLIDESHOW_CHOICES[w.get_selected()]))
        self.rows.append(interval)
        for title, key in ((_("A wallpaper for each workspace"), "workspace_wallpapers"),
                           (_("A theme for each workspace"), "workspace_themes")):
            row = Adw.SwitchRow(title=title, active=settings.get(key) is True)
            row.connect("notify::active", lambda w, _p, k=key: self.save(**{k: w.get_active()}))
            self.rows.append(row)
        assign = Adw.ActionRow(title=_("Use on workspace…"), subtitle=escape(self.theme.name), activatable=True)
        assign.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        assign.connect("activated", lambda *_: self.assign(None))
        self.rows.append(assign)
        enabled = settings.get("ask_ai") is True
        ask = Adw.SwitchRow(title=_("Ask AI"), active=enabled,
                            subtitle=_("Describe the wallpaper you want: Ask AI turns it into searches on wallhaven.cc"))
        ask.connect("notify::active", lambda w, _p: self.save(ask_ai=w.get_active()))
        self.rows.append(ask)
        if enabled:
            tools = Adw.SwitchRow(title=_("Search the web for wallpapers"),
                                  subtitle=_("A helper that can search the web (now Claude Code) also looks for wallpaper pictures beyond wallhaven.cc. It takes longer and uses more of your plan or tokens. The pictures are downloaded only from public https addresses and checked before they are shown."),
                                  active=settings.get("ask_ai_web") is not False)
            tools.connect("notify::active", lambda w, _p: self.save(ask_ai_web=w.get_active()))
            self.rows.append(tools)
        for row in self.rows:
            self.options.add_row(row)

    def save(self, **values):
        self.action(lambda: auto.update_settings(**values))

    def action(self, work, after=None, refresh=True):
        if self.busy:
            self.app.toast(_("Wait until the running task is done."))
            return
        self.stop_preview()
        self.busy = True
        self.controls(False)

        def done(result):
            self.busy = False
            self.controls(bool(self.theme))
            if isinstance(result, dict) and "error" in result:
                self.app.toast(result["error"])
            elif after:
                after(result)
            elif isinstance(result, str):
                self.app.toast(result)
            if refresh:
                self.app.loaded_pages.discard("theme")
                if self.app.current_page() == "theme":
                    self.app.theme_pages.refresh("theme")
                self.reload()

        run_async(self.app, work, done, busy_text=_("Wallpaper"))

    def step(self, direction):
        def work():
            with auto.locked():
                if not auto.step_background(direction):
                    raise ValueError(_("Could not set background"))
        self.action(work)

    def toggle_hidden(self, button):
        shown = button.get_active()
        set_symbol(button, "view-conceal-symbolic" if shown else "view-reveal-symbolic",
                   _("Hide hidden") if shown else _("Show hidden"))
        self.render_local()

    def render_local(self):
        if self.web or not self.theme:
            return
        self.grid.remove_all()
        query = self.filter.get_text().casefold().strip()
        walls = [w for w in self.data["files"] if (not w.hidden or self.hidden.get_active())
                 and query in w.name.casefold()]
        self.hint.set_text(_("No wallpaper matches “{0}”").format(query) if query and not walls else
                           _("Drop images here, paste with Ctrl+V or hold Space to preview."))
        current = self.data["current"]
        for item in walls:
            badges = []
            active = self.theme.current and current and item.name == current.name and not item.hidden
            if active:
                badges.append(_("In use"))
            if item.hidden:
                badges.append(_("Hidden"))
            ws = sorted(k for k, name in self.data["workspaces"].items() if name == item.name)
            if ws:
                badges.append("WS " + " · ".join(map(str, ws)))
            self.tile(item, item.name, badges, active)

    def tile(self, item, title, badges, active=False):
        tile = Gtk.MenuButton(tooltip_text=title, always_show_arrow=False, css_classes=["flat", "sm-theme-card"])
        if active:
            tile.add_css_class("sm-current")
        face = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        pic = _picture()
        overlay = Gtk.Overlay(child=pic, overflow=Gtk.Overflow.HIDDEN)
        overlay.add_css_class("sm-theme-pic")
        if badges:
            badge = label(" · ".join(badges), ("sm-theme-badge",))
            badge.set_halign(Gtk.Align.START)
            badge.set_valign(Gtk.Align.END)
            badge.set_margin_bottom(5)
            badge.set_margin_start(5)
            overlay.add_overlay(badge)
        face.append(RatioBin(overlay, min_width=140, natural_width=210))
        caption = Gtk.Box(spacing=4)
        caption.append(Gtk.Label(label=title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                 max_width_chars=16, css_classes=["caption"]))
        caption.append(Gtk.Image(icon_name="open-menu-symbolic"))
        face.append(caption)
        tile.set_child(face)
        tile.set_create_popup_func(lambda *_: self.menu(tile, item))
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _c, k, *_: self.tile_key(k, item))
        keys.connect("key-released", lambda _c, k, *_: self.stop_held(k))
        tile.add_controller(keys)
        self.grid.append(tile)

        def picture(path):
            if not path or isinstance(path, dict) or not tile.get_parent():
                return
            texture = self.thumbs.get(str(path), CARD_SIZE, pic.set_paintable)
            if texture:
                pic.set_paintable(texture)

        if isinstance(item, core.WallpaperInfo):
            picture(item.path)
        else:
            epoch = self.epoch

            def fetch():
                with self.web_slots:
                    if epoch == self.epoch:
                        return lib.web_path(item, thumb=True)
            run_async(self.app, fetch, picture)

    def menu(self, tile, item):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        popover.set_child(box)
        theme = self.theme

        def entry(text, callback, enabled=True, reason=None):
            btn = button(text, lambda: (popover.popdown(), callback()))
            btn.add_css_class("flat")
            btn.set_sensitive(enabled)
            if reason:
                btn.set_tooltip_text(reason)
            box.append(btn)
            return btn

        if isinstance(item, core.WallpaperInfo):
            if not item.hidden:
                entry(_("Set as background") if theme.current else _("Apply theme"),
                      lambda: self.action(lambda: lib.apply(theme, item)),
                      theme.current or item.path.suffix.lower() in lib.themes.IMAGE_EXTS,
                      _("Apply theme") + " · JPEG, PNG, WebP" if not theme.current else None)
                entry(_("Preview on desktop"), lambda: self.start_preview(item))
                entry(_("Show on workspace…"), lambda: self.assign(item))
                entry(_("New theme from this wallpaper…"), lambda: self.make_theme(theme, item))
            entry(_("Unhide") if item.hidden else _("Hide"), lambda: self.action(lambda: lib.change(theme, item)))
            if item.deletable:
                entry(_("Delete…"), lambda: self.delete(theme, item)).add_css_class("destructive-action")
            else:
                entry(_("Can't delete: hide instead"), None, False, item.locked_reason)
        else:
            source = lib.web_source(item)
            entry(_("Apply"), lambda: self.action(lambda: lib.download(theme, item, True)))
            entry(_("Add to {0}").format(theme.name), lambda: self.add_web(theme, item, tile),
                  not source.already_added(None, theme.slug, item))
            entry(_("Preview on desktop"), lambda: self.start_preview(item))
            entry(_("Open in browser"), lambda: run_async(self.app, lambda: source.open_page(item), lambda _r: None))
        tile.set_popover(popover)

    def delete(self, theme, item):
        self.app.confirm(_("Delete wallpaper"), _("Delete wallpaper “{0}” from “{1}”?").format(item.name, theme.name),
                         _("Delete wallpaper"), lambda: self.action(lambda: lib.change(theme, item, delete=True),
                                                                    self.offer_undo), destructive=True)

    def offer_undo(self, receipts):
        if not receipts:
            return
        receipt = self.undo = receipts[0]
        toast = Adw.Toast(title=escape(_("“{0}” moved to the trash").format(receipt.original.name)), timeout=10)
        toast.set_button_label(_("Undo"))
        toast.connect("button-clicked", lambda *_: self.restore(receipt))
        toast.connect("dismissed", lambda *_: self.dismiss(receipt))
        self.app.toasts.add_toast(toast)

    def dismiss(self, receipt):
        if self.undo is receipt:
            self.undo = None

    def restore(self, receipt):
        self.dismiss(receipt)
        self.action(lambda: core.restore_from_trash(receipt))

    def assign(self, item):
        theme = self.theme
        group = self.data["assignments"] if item is None else self.data["workspaces"]
        target = theme.slug if item is None else item.name
        original = {ws for ws in range(1, 11) if group.get(ws) == target}
        dialog = Adw.AlertDialog(heading=_("Use on workspace…") if item is None else _("Show on workspace…"),
                                 body=theme.name if item is None else item.name)
        grid = Gtk.Grid(column_spacing=4, row_spacing=4, column_homogeneous=True)
        checks = {}
        for i in range(10):
            ws = i + 1
            check = Gtk.ToggleButton(label=str(ws), active=ws in original, tooltip_text=group.get(ws))
            checks[ws] = check
            grid.attach(check, i % 5, i // 5, 1, 1)
        grid.attach(button(_("Clear all"), lambda: [c.set_active(False) for c in checks.values()]), 0, 2, 5, 1)
        dialog.set_extra_child(grid)

        def save():
            selected = {ws for ws, check in checks.items() if check.get_active()}
            self.action(lambda: lib.assign(theme, item, selected, original))
        self.present(dialog, save)

    def present(self, dialog, save):
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save"))
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: save() if r == "save" else None)
        guard_text_fields(dialog, self.app)
        dialog.present(self.app.window)

    def make_theme(self, theme, item):
        def prepare():
            palette = custom.palette_from_image(item.path)
            name = custom.unique_name(custom.name_from_file(item.name) or custom.DEFAULT_NAME)
            return palette, name, custom.list_fonts()

        def editor(data):
            palette, name, fonts = data
            dialog = Adw.AlertDialog(heading=_("New theme from this wallpaper…"))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            title = Gtk.Entry(text=name, max_length=custom.MAX_NAME, placeholder_text=_("Name"))
            box.append(title)
            font = Gtk.DropDown.new_from_strings([_("Theme default"), *fonts])
            box.append(font)
            copy = Gtk.CheckButton(label=_("Copy wallpapers"))
            box.append(copy)
            colors = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                 min_children_per_line=4, max_children_per_line=6)
            buttons = {}
            edited = set()

            def change(field, key):
                rgba = field.get_rgba()
                value = "#" + "".join(f"{round(c * 255):02x}" for c in (rgba.red, rgba.green, rgba.blue))
                if value == palette.get(key):
                    return
                edited.add(key)
                palette.set(key, value, edited)
                for other, btn in buttons.items():
                    if other not in edited:
                        color = Gdk.RGBA()
                        color.parse(palette.get(other))
                        btn.set_rgba(color)

            for key in (*custom.MAIN_KEYS, *custom.PALETTE_KEYS, *custom.SHADE_KEYS, *custom.BRIGHT_KEYS):
                color = Gdk.RGBA()
                color.parse(palette.get(key))
                field = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False, title=custom.label(key)),
                                              rgba=color, tooltip_text=custom.label(key))
                field.connect("notify::rgba", lambda b, _p, k=key: change(b, k))
                buttons[key] = field
                colors.append(field)
            box.append(colors)
            dialog.set_extra_child(box)

            def save():
                value = title.get_text()
                selected = font.get_selected()
                chosen = fonts[selected - 1] if selected else None
                others = copy.get_active()

                def created(path):
                    self.slug = path.name
                    self.app.toast(path.name)
                self.action(lambda: custom.create_theme(theme, value, palette, chosen, others,
                                                        extra_wallpapers=[item.path]), created)
            self.present(dialog, save)
        self.action(prepare, editor, refresh=False)

    def choose_files(self):
        slug = self.slug
        chooser = Gtk.FileDialog(title=_("Add wallpapers…"))
        folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        if folder:
            chooser.set_initial_folder(Gio.File.new_for_path(folder))
        images = Gtk.FileFilter(name=_("Wallpaper"))
        for ext in core.IMAGE_EXTS | core.HEIF_EXTS:
            images.add_suffix(ext[1:])
        chooser.set_default_filter(images)

        def picked(dialog, result):
            try:
                files = dialog.open_multiple_finish(result)
            except GLib.Error:
                return
            paths = [Path(f.get_path()) for f in files if f.get_path()]
            if paths:
                self.action(lambda: lib.add_files(slug, paths))
        chooser.open_multiple(self.app.window, None, picked)

    def paste_image(self):
        slug = self.slug
        self.action(lambda: lib.paste(slug))

    def drag_motion(self, *_):
        self.add.add_css_class("active")
        return Gdk.DragAction.COPY

    def dropped(self, _target, drop, _x, _y):
        self.add.remove_css_class("active")
        if not self.theme or self.web or self.busy:
            return False
        return read_drop(drop, self.slug, self.action, self.app.toast)

    def on_key(self, key, ctrl, typing):
        if self.busy:
            return False
        if ctrl and key in (Gdk.KEY_f, Gdk.KEY_F) and self.theme:
            self.online.set_active(True)
            self.query.grab_focus()
        elif key == Gdk.KEY_Escape and self.preview.token:
            self.stop_preview()
        elif key == Gdk.KEY_Escape and self.web and not typing:
            self.online.set_active(False)
        elif ctrl and not typing and key in (Gdk.KEY_v, Gdk.KEY_V) and not self.web and self.theme:
            self.paste_image()
        elif ctrl and not typing and key in (Gdk.KEY_z, Gdk.KEY_Z) and self.undo:
            self.restore(self.undo)
        else:
            return False
        return True

    def tile_key(self, key, item):
        if key != Gdk.KEY_space or getattr(item, "hidden", False):
            return False
        if not self.held:
            self.start_preview(item, held=True)
        return True

    def stop_held(self, key):
        if self.held and key == Gdk.KEY_space:
            self.stop_preview()

    def start_preview(self, item, held=False):
        self.stop_preview()
        self.held = held
        token = self.preview.token = object()

        def done(result):
            if self.preview.token is not token:
                return
            if result is not True:
                self.stop_preview()
                self.app.toast(_("Could not set background"))
            elif not held:
                self.timer = GLib.timeout_add(5000, self.end_timed)
        run_async(self.app, lambda: self.preview.show(token, item), done)

    def end_timed(self):
        self.timer = 0
        self.stop_preview()
        return False

    def stop_preview(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self.held = False
        if self.preview.token is not None:
            self.preview.token = None
            # Finish restoring even if this was the last window.
            threading.Thread(target=self.preview.restore, daemon=False).start()

    def build_search(self, box):
        self.search_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        row = Gtk.Box(spacing=6)
        self.query = Gtk.Entry(placeholder_text="wallhaven.cc", hexpand=True, max_length=100)
        self.query.connect("activate", lambda *_: self.search_web())
        row.append(self.query)
        row.append(button(_("Search the web"), self.search_web, "system-search-symbolic"))
        self.count = dropdown([str(n) for n in ai.WALLPAPER_COUNTS], 1, self.set_count)
        self.count.set_tooltip_text(_("Pictures per batch"))
        row.append(self.count)
        self.spinner = Gtk.Spinner()
        row.append(self.spinner)
        self.search_box.append(row)
        self.ask_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.helpers = Gtk.DropDown()
        self.helpers.connect("notify::selected", self.set_helper)
        self.ask_box.append(self.helpers)
        self.ask_note = label("", ("sm-dim", "caption"), wrap=True)
        self.ask_box.append(self.ask_note)
        line = Gtk.Box(spacing=6)
        self.prompt = Gtk.Entry(placeholder_text=_("Ask AI…"), hexpand=True, max_length=ai.MAX_REQUEST)
        self.prompt.connect("activate", lambda *_: self.ask())
        line.append(self.prompt)
        self.ask_btn = button(_("Ask"), self.ask)
        line.append(self.ask_btn)
        self.ask_box.append(line)
        self.chips = action_wrap(4, Gtk.Align.START)
        self.ask_box.append(self.chips)
        self.search_box.append(self.ask_box)
        box.append(self.search_box)

    def fill_search(self):
        settings = self.data["settings"]
        self.count.set_selected(ai.WALLPAPER_COUNTS.index(ai.wallpaper_count(settings)))
        helpers = self.data["helpers"]
        self.ask_box.set_visible(bool(helpers))
        self.helpers.set_model(Gtk.StringList.new([h["name"] for h in helpers]))
        if helpers:
            idx = next((i for i, h in enumerate(helpers) if h["id"] == settings.get("ask_ai_helper")), 0)
            self.helpers.set_selected(idx)
            self.helper_note(helpers[idx])

    def helper_note(self, helper):
        self.ask_note.set_text(_("Shared with Theme Manager") + " · " + (_("On this PC: no tokens, nothing leaves it. Enter asks.") if helper.get("local")
                               else _("Uses your {0} plan or tokens, only when you click Ask. Enter asks.").format(helper["name"])))
        self.ask_btn.set_tooltip_text(_("Ask {0} for search words: it gets your words and this theme's name and colors; the search itself uses no tokens").format(helper["name"]))

    def set_helper(self, field, _param):
        index = field.get_selected()
        if not self.filling and index < len(self.data["helpers"]):
            helper = self.data["helpers"][index]
            self.helper_note(helper)
            self.action(lambda: auto.update_settings(ask_ai_helper=helper["id"]), refresh=False)

    def set_count(self, index):
        if not self.filling and index < len(ai.WALLPAPER_COUNTS):
            self.action(lambda: auto.update_settings(wallpaper_count=ai.WALLPAPER_COUNTS[index]), refresh=False)

    def toggle_web(self, field):
        self.stop_preview()
        self.cancel_search()
        self.web = field.get_active()
        field.set_tooltip_text(_("Back to local wallpapers") + " · Esc" if self.web
                               else _("Search the web for wallpapers") + " · Ctrl+F")
        self.search_box.set_visible(self.web)
        for widget in (self.filter, self.add, self.paste, self.hidden):
            widget.set_visible(not self.web)
        if self.web:
            self.grid.remove_all()
            self.hint.set_text(_("Type what you are looking for and press Enter. Results come from {0}: safe for work, landscape, at least 1920×1080.").format("wallhaven.cc"))
            self.query.grab_focus()
        else:
            self.render_local()

    def cancel_search(self):
        self.epoch += 1
        self.stop_ask()
        self.batch = None
        self.ai_words = ""
        self.seen = []
        self.rejected = []
        self.more.set_visible(False)
        self.spinner.stop()
        clear(self.chips)

    def stop_ask(self):
        if getattr(self, "asking", False):
            ai.cancel()
        self.asking = False
        self.ask_btn.set_label(_("Ask"))
        self.prompt.set_sensitive(True)

    def ask(self, again=False):
        if self.asking:
            self.cancel_search()
            self.hint.set_text("")
            return
        words = self.ai_words if again else self.prompt.get_text().strip()
        if not words or not self.data["helpers"]:
            return
        theme = self.theme
        helper = self.data["helpers"][self.helpers.get_selected()]["id"]
        count = ai.WALLPAPER_COUNTS[self.count.get_selected()]
        if not again:
            self.cancel_search()
        self.epoch += 1
        epoch = self.epoch
        run_id = ai.new_run()
        self.ask_jobs += 1
        self.asking = True
        self.ask_btn.set_label(_("Stop"))
        self.prompt.set_sensitive(False)
        self.more.set_visible(False)
        self.spinner.start()
        self.hint.set_text(_("Ask AI…"))
        seen, rejected = self.seen[:], self.rejected[-20:]

        def done(result):
            self.ask_jobs -= 1
            if epoch != self.epoch:
                return
            self.stop_ask()
            self.spinner.stop()
            if isinstance(result, dict):
                self.hint.set_text(result["error"])
                return
            summary, queries, images = result
            clear(self.chips)
            if summary:
                self.chips.append(label(summary, ("caption",), wrap=True))
            for phrase in queries:
                self.chips.append(button(phrase, lambda q=phrase: self.search_web(q)))
            self.seen.extend(image["url"] for image in images)
            self.ai_words = words if images else ""
            self.rejected.extend(queries)
            self.search_web(queries[0] if queries else "", [web_images.picture(i) for i in images])
        run_async(self.app, lambda: lib.ask(theme, helper, words, count, seen, rejected, run_id=run_id), done)

    def search_web(self, phrase=None, images=()):
        if phrase is None:
            phrase = self.query.get_text().strip()
            if not phrase:
                return
            self.cancel_search()
        else:
            self.query.set_text(phrase)
        self.batch = lib.Search(phrase, images)
        self.next_batch(first=True)

    def next_batch(self, first=False):
        if not first and self.ai_words and not self.batch.pending:
            self.ask(again=True)
            return
        self.stop_preview()
        self.epoch += 1
        epoch = self.epoch
        batch = self.batch
        count = ai.WALLPAPER_COUNTS[self.count.get_selected()]
        self.more.set_visible(False)
        self.spinner.start()
        self.grid.remove_all()
        self.hint.set_text("wallhaven.cc …")

        def done(items):
            if epoch != self.epoch:
                return
            self.spinner.stop()
            if isinstance(items, dict):
                self.hint.set_text(items["error"])
                return
            self.hint.set_text(_("No results") if not items else "")
            for item in items:
                badges = ["Web"] if isinstance(item, web_images.WebPicture) else [item.resolution]
                if lib.web_source(item).already_added(None, self.slug, item):
                    badges.append("✓")
                self.tile(item, item.file_name, badges)
            more_ai = self.ai_words and not batch.pending
            self.more.set_label(_("Ask AI…") if more_ai else _("Next"))
            self.more.set_tooltip_text(_("Asks once; uses your plan or tokens only now.") if more_ai else _("Next"))
            self.more.set_visible(bool(batch.more or self.ai_words))
        run_async(self.app, lambda: batch.take(count), done)

    def add_web(self, theme, item, tile):
        def added(name):
            self.app.toast(name)
            tile.set_popover(None)
            tile.add_css_class("sm-current")
            self.app.loaded_pages.discard("theme")
        self.action(lambda: lib.download(theme, item, False), added, refresh=False)
