"""Settings Manager: the sidebar, as Maprisma Settings' (flutter_app/lib/home.dart, `Sidebar`).

The pages sit in group cards. A group with a name has a heading (its symbol in a small tinted
square, the name, a count when folded or empty, the fold arrow, a ⋮ menu); one without a name a
thin grab bar. Groups are dragged by their heading into another order, pages into another place or
group (a line shows where it lands) or onto a heading (to that group's end). "New group" at the
bottom: a click asks a name (may stay empty), a page dropped on it starts a group with it. A
folded group still shows the page that is open. Right-click: group, page and background menus.

The right edge is dragged to make the sidebar wider or narrower (saved; double-click: default),
and the list scrolls sideways when the sidebar is narrower than its longest name, so no name is
ever cut. The group logic itself is in sidebar_core (no GTK)."""

from __future__ import annotations

from gi.repository import Adw, Gdk, GLib, Gtk

import sidebar_core as sc
from i18n import _
from ui_helpers import clear, guard_text_fields, label

PAGE_DRAG = "sbpage:"
GROUP_DRAG = "sbgroup:"
SIDE_EXTRA = 8 + 8 + 2      # the pane's left margin, the resize edge, a little room


class SidebarView:
    def __init__(self, app, page_map: dict):
        self.app = app
        self.page_map = page_map      # key → (key, title, icon)
        self.popover: Gtk.Popover | None = None
        self.rows: dict[str, Gtk.ListBoxRow] = {}
        self.lists: list[Gtk.ListBox] = []
        self.current = ""
        self._drag_start = 0
        self._rebuild_pending = False

    # --- the pane ---------------------------------------------------------------------------

    def build(self) -> Gtk.Widget:
        app = self.app
        header = Gtk.Box(spacing=6)
        header.set_margin_top(8)
        header.set_margin_bottom(2)
        header.set_margin_start(14)
        header.set_margin_end(8)
        title = label(_("Pages"), ("sm-dim", "caption"))
        title.set_hexpand(True)
        title.set_valign(Gtk.Align.CENTER)
        header.append(title)
        quick = Gtk.Button(icon_name="system-search-symbolic", tooltip_text=_("Quick search (Ctrl+K)"),
                           css_classes=["flat"], valign=Gtk.Align.CENTER)
        quick.connect("clicked", lambda *_: app.open_quick_search())
        header.append(quick)

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["sm-sidebar"])
        # Sideways only when a name is longer than the sidebar is wide (labels are never cut).
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC, vexpand=True)
        self.scroll.set_child(self.box)
        # The sideways scrollbar stays visible while there is something to scroll to (as Maprisma's).
        self.scroll.get_hadjustment().connect("changed", self._sideways_changed)
        background = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        background.connect("pressed", self._background_pressed)
        self.scroll.add_controller(background)

        pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, css_classes=["sm-sidebar-scroll"])
        pane.append(header)
        pane.append(self.scroll)

        self.resizer = Gtk.Box(css_classes=["sm-resizer"], width_request=8,
                               tooltip_text=_("Drag to make the sidebar wider or narrower · double-click: default width"))
        self.resizer.set_cursor(Gdk.Cursor.new_from_name("col-resize"))
        reset = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        reset.connect("pressed", lambda _g, n, _x, _y: self.reset_width() if n == 2 else None)
        self.resizer.add_controller(reset)

        outer = Gtk.Box(css_classes=["sm-sidebar-pane"])
        outer.append(pane)
        outer.append(self.resizer)
        # The drag is measured on the pane (its left edge doesn't move), not on the moving edge.
        drag = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        drag.connect("drag-begin", self._resize_begin)
        drag.connect("drag-update", self._resize_update)
        drag.connect("drag-end", self._resize_end)
        outer.add_controller(drag)
        self.outer = outer
        self.rebuild()
        # measured once the window has its style (font, text size)
        outer.connect("map", lambda *_: self.apply_width())
        return outer

    def _sideways_changed(self, adj) -> None:
        wider = adj.get_upper() - adj.get_page_size() > 1
        if self.scroll.get_overlay_scrolling() == wider:
            self.scroll.set_overlay_scrolling(not wider)

    # --- width ------------------------------------------------------------------------------

    def wanted_width(self) -> int:
        """The width the user dragged, else one wide enough that every name fits."""
        saved = self.app.settings.get("sidebar_width")
        if saved is not None:
            return sc.clamp_width(saved)
        # the list's own width plus what is around it (the card's margin, the resize edge)
        need = self.box.measure(Gtk.Orientation.HORIZONTAL, -1)[0] + SIDE_EXTRA
        return sc.fitting_width(need)

    def apply_width(self) -> None:
        split = getattr(self.app, "split_view", None)
        if split is None:
            return
        window = self.app.window
        win_w = window.get_width() if window is not None else 0
        if win_w <= 0 and window is not None:
            win_w = window.get_default_size()[0]
        width = sc.effective_width(self.wanted_width(), win_w)
        if split.get_min_sidebar_width() != width or split.get_max_sidebar_width() != width:
            split.set_min_sidebar_width(width)
            split.set_max_sidebar_width(width)

    def _resize_begin(self, gesture, x, _y):
        if x < self.outer.get_width() - self.resizer.get_width() - 2:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._drag_start = self.app.split_view.get_max_sidebar_width()

    def _resize_update(self, gesture, dx, _dy):
        if not self._drag_start:
            return
        if abs(dx) > 2:       # claimed only once it moves: a double-click still resets the width
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.app.settings["sidebar_width"] = sc.clamp_width(self._drag_start + dx)
        self.apply_width()

    def _resize_end(self, _gesture, dx, _dy):
        if self._drag_start and abs(dx) > 2:
            self.app.set_setting("sidebar_width", sc.clamp_width(self._drag_start + dx))
        self._drag_start = 0

    def reset_width(self) -> None:
        self._drag_start = 0          # the double-click's own drag must not save the old width again
        self.app.remove_settings("sidebar_width")
        self.apply_width()

    # --- groups -----------------------------------------------------------------------------

    def groups(self) -> list[sc.Group]:
        """The groups as shown (hidden pages and hidden groups left out unless Show Hidden is on)."""
        show_all = getattr(self.app, "_show_hidden_sidebar", False)
        return sc.visible(self.app.settings["sidebar_groups"], self.app.page_hidden,
                          include_hidden_groups=show_all)

    def change(self, shown: list[sc.Group]) -> None:
        self.app.set_groups(sc.with_hidden(shown, self.app.settings["sidebar_groups"], self.app.page_hidden))

    def act(self, gid, fn, page: str | None = None) -> None:
        """`fn(groups, gi)` on the groups as they are now, the group found by its id (nothing when
        it is gone, or `page` is no longer in it). Menus and drops run after a click or a drag; the
        sidebar may have changed in between, so they never use an index from when it was drawn."""
        groups = self.groups()
        gi = sc.index_of(groups, gid)
        if gi is None or (page is not None and page not in groups[gi].pages):
            return
        self.change(fn(groups, gi))

    def _dragged_group(self, text: str, groups: list[sc.Group]) -> int | None:
        """The index now of the group a GROUP_DRAG value names (None: not one of ours)."""
        gid = _group_id(text[len(GROUP_DRAG):])
        return None if gid is None else sc.index_of(groups, gid)

    def rebuild_later(self) -> None:
        if not self._rebuild_pending:
            self._rebuild_pending = True
            GLib.idle_add(self._rebuild_idle)

    def _rebuild_idle(self):
        self._rebuild_pending = False
        self.rebuild()
        return False

    def rebuild(self) -> None:
        self._close_popover()
        clear(self.box)
        self.rows = {}
        self.lists = []
        self.app.updates_pill = None
        stack = getattr(self.app, "stack", None)
        self.current = self.app.current_page() if stack is not None else ""
        groups = self.groups()
        pinned = [p for p in self.app.settings.get("sidebar_pinned", [])
                  if p in self.page_map and not self.app.page_hidden(p)]
        if pinned:
            self.box.append(self._pinned_card(pinned))
        shown_cards = 0
        for gi in range(len(groups)):
            g = groups[gi]
            # Hide a group automatically if all its pages were user-hidden (unless Show Hidden is on or it contains settings).
            if not g.pages and "settings" not in g.pages:
                full_g = next((fg for fg in self.app.settings["sidebar_groups"] if fg.id == g.id), None)
                if full_g and any(not self.app.system_page_hidden(p) for p in full_g.pages) and not getattr(self.app, "_show_hidden_sidebar", False):
                    continue
            self.box.append(self._card(groups, gi))
            shown_cards += 1
        if shown_cards == 0 and not pinned:
            self.box.append(self._all_hidden_card())
        self.box.append(self._new_group_button())
        hidden_count = self.app.user_hidden_count()
        if hidden_count > 0 or getattr(self.app, "_show_hidden_sidebar", False):
            self.box.append(self._hidden_footer(hidden_count))
        self.select(self.current)
        self.apply_width()

    def _pinned_card(self, pinned: list[str]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sm-group"])
        hdr = Gtk.Box(spacing=6)
        hdr.set_margin_top(6)
        hdr.set_margin_bottom(2)
        hdr.set_margin_start(8)
        hdr.set_margin_end(8)
        hdr.append(Gtk.Image(icon_name="view-pin-symbolic", pixel_size=14, css_classes=["sm-dim"]))
        title = label(_("Pinned"), ("sm-dim", "caption"))
        title.set_hexpand(True)
        hdr.append(title)
        card.append(hdr)
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["sm-sidebar-list"])
        box.connect("row-activated", self.app.on_sidebar)
        for key in pinned:
            _key, name, icon = self.page_map[key]
            row = Gtk.ListBoxRow()
            row.page = key
            rbox = Gtk.Box(spacing=8)
            rbox.append(Gtk.Image(icon_name=icon, pixel_size=16))
            rbox.append(label(_(name)))
            row.set_child(rbox)
            click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
            click.connect("pressed", lambda _g, _n, x, y, r=row, k=key: self._menu(
                r, x, y, [(_("Unpin"), lambda p=k: self.app.toggle_page_pinned(p), True)]
            ))
            row.add_controller(click)
            box.append(row)
        self.lists.append(box)
        card.append(box)
        return card

    def _all_hidden_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["sm-group"])
        card.set_margin_top(6)
        card.set_margin_bottom(6)
        lbl = label(_("All categories are hidden."), ("sm-dim", "caption"))
        lbl.set_halign(Gtk.Align.CENTER)
        lbl.set_margin_top(10)
        btn = Gtk.Button(label=_("Restore all"), halign=Gtk.Align.CENTER, margin_bottom=10)
        btn.connect("clicked", lambda *_: self.app.restore_hidden_sidebar())
        card.append(lbl)
        card.append(btn)
        return card

    def _hidden_footer(self, hidden_count: int) -> Gtk.Widget:
        show_all = getattr(self.app, "_show_hidden_sidebar", False)
        row = Gtk.Box(spacing=4)
        row.set_margin_start(4)
        row.set_margin_end(4)
        row.set_margin_bottom(4)
        toggle_lbl = _("Hide hidden") if show_all else _("{0} hidden").format(hidden_count)
        toggle_btn = Gtk.Button(label=toggle_lbl, css_classes=["flat", "caption"], hexpand=True)
        toggle_btn.get_child().set_xalign(0)
        toggle_btn.connect("clicked", lambda *_: self.app.toggle_show_hidden_sidebar())
        restore_btn = Gtk.Button(label=_("Restore"), css_classes=["flat", "caption"])
        restore_btn.connect("clicked", lambda *_: self.app.restore_hidden_sidebar())
        row.append(toggle_btn)
        row.append(restore_btn)
        return row

    def select(self, key: str) -> None:
        """Mark the open page; a folded group shows the open page, so it is drawn again."""
        if key != self.current and key and any(g.collapsed for g in self.groups()):
            self.current = key
            self.rebuild_later()
            return
        self.current = key
        row = self.rows.get(key)
        for box in self.lists:
            if row is not None and row.get_parent() is box:
                if box.get_selected_row() is not row:
                    box.select_row(row)
            else:
                box.unselect_all()

    def _card(self, groups: list[sc.Group], gi: int) -> Gtk.Widget:
        g = groups[gi]
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sm-group"])
        card.append(self._heading(groups, gi))
        shown = [p for p in g.pages if not g.collapsed or p == self.current]
        if shown:
            box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["sm-sidebar-list"])
            # Navigation on activation (click, Enter), not selection: GTK selects the focused row
            # again when the window gets the focus, which would jump back from any other page.
            box.connect("row-activated", self.app.on_sidebar)
            for page in shown:
                box.append(self._page_row(groups, gi, page))
            self.lists.append(box)
            card.append(box)
        if not g.pages and not g.collapsed:
            card.append(self._empty_zone(g.id))
        return card

    def _page_row(self, groups: list[sc.Group], gi: int, key: str) -> Gtk.ListBoxRow:
        gid = groups[gi].id
        _key, name, icon = self.page_map[key]
        row = Gtk.ListBoxRow()
        row.page = key
        box = Gtk.Box(spacing=8)
        box.append(Gtk.Image(icon_name=icon, pixel_size=16))
        box.append(label(_(name)))
        if key == "plugins":
            pending = self.app._pending_updates
            pill = label(str(pending) if pending else "", ("sm-pill",))
            pill.set_visible(pending > 0)
            pill.set_hexpand(True)
            pill.set_halign(Gtk.Align.END)
            box.append(pill)
            self.app.updates_pill = pill
        row.set_child(box)
        self.rows[key] = row

        self._drag_source(row, PAGE_DRAG + key)
        target = self._drop_target(row)

        def where(current: list[sc.Group], i: int, y: float) -> int:
            index = current[i].pages.index(key)
            return index if y < row.get_height() / 2 else index + 1

        def motion(_t, _x, y):
            before = y < row.get_height() / 2
            row.remove_css_class("sm-drop-after" if before else "sm-drop-before")
            row.add_css_class("sm-drop-before" if before else "sm-drop-after")
            return Gdk.DragAction.MOVE

        def leave(*_):
            row.remove_css_class("sm-drop-before")
            row.remove_css_class("sm-drop-after")

        def dropped(_t, value, _x, y):
            leave()
            text = str(value)
            current = self.groups()
            if text.startswith(PAGE_DRAG):
                page = text[len(PAGE_DRAG):]
                if page in sc.flat_pages(current):
                    self.act(gid, lambda gs, i: sc.moved_page(gs, page, i, where(gs, i, y)), page=key)
                    return True
            elif text.startswith(GROUP_DRAG):
                src = self._dragged_group(text, current)
                if src is not None:
                    self.act(gid, lambda gs, i: sc.moved_group(gs, src, i), page=key)
                    return True
            return False

        target.connect("motion", motion)
        target.connect("enter", motion)
        target.connect("leave", leave)
        target.connect("drop", dropped)
        self._right_click(row, lambda x, y: self._page_menu(row, x, y, gid, key))
        return row

    def _heading(self, groups: list[sc.Group], gi: int) -> Gtk.Widget:
        g = groups[gi]
        gid = g.id
        named = bool(g.shown)
        if named:
            head = Gtk.Box(spacing=10, css_classes=["sm-group-head"])
            square = Gtk.Box(css_classes=["sm-group-icon"], valign=Gtk.Align.CENTER, halign=Gtk.Align.START,
                             width_request=24, height_request=24)
            square.append(Gtk.Image(icon_name=sc.group_icon(g), pixel_size=15, width_request=24,
                                    halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER))
            head.append(square)
            name = label(g.shown, ("sm-group-name",))
            name.set_hexpand(True)
            name.set_valign(Gtk.Align.CENTER)
            head.append(name)
            tail = Gtk.Box(spacing=2, valign=Gtk.Align.CENTER)
            if g.collapsed or not g.pages:
                tail.append(label(str(len(g.pages)), ("sm-group-count",)))
            tail.append(Gtk.Image(icon_name="pan-end-symbolic" if g.collapsed else "pan-down-symbolic",
                                  pixel_size=16, css_classes=["sm-dim"]))
            more = Gtk.Button(icon_name="view-more-symbolic", css_classes=["flat", "sm-group-menu"],
                              tooltip_text=_("Group actions"), valign=Gtk.Align.CENTER)
            more.connect("clicked", lambda b: self._group_menu(b, b.get_width() / 2, b.get_height(), gid))
            tail.append(more)
            head.append(tail)
            head.set_tooltip_text(_("Click to fold · drag to move the group · right-click for its menu"))
            click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
            click.connect("released", lambda _g, n, _x, _y: self.act(gid, sc.toggled) if n == 1 else None)
            head.add_controller(click)
        else:
            head = Gtk.Box(css_classes=["sm-group-grab"], height_request=12)
            head.append(Gtk.Box(css_classes=["sm-grab-bar"], hexpand=True, halign=Gtk.Align.CENTER,
                                valign=Gtk.Align.CENTER, width_request=28, height_request=3))
            head.set_tooltip_text(_("Drag to move the group · right-click for its menu"))
        head.set_cursor(Gdk.Cursor.new_from_name("grab"))
        self._drag_source(head, GROUP_DRAG + str(gid))
        target = self._drop_target(head)
        target.connect("enter", lambda *_: (head.add_css_class("sm-drop-into"), Gdk.DragAction.MOVE)[1])
        target.connect("leave", lambda *_: head.remove_css_class("sm-drop-into"))

        def dropped(_t, value, _x, _y):
            head.remove_css_class("sm-drop-into")
            text = str(value)
            current = self.groups()
            if text.startswith(PAGE_DRAG):
                page = text[len(PAGE_DRAG):]
                if page in sc.flat_pages(current):
                    self.act(gid, lambda gs, i: sc.moved_page(gs, page, i, len(gs[i].pages)))
                    return True
            elif text.startswith(GROUP_DRAG):
                src = self._dragged_group(text, current)
                if src is not None:
                    self.act(gid, lambda gs, i: sc.moved_group(gs, src, i) if src != i else gs)
                    return True
            return False

        target.connect("drop", dropped)
        self._right_click(head, lambda x, y: self._group_menu(head, x, y, gid))
        return head

    def _empty_zone(self, gid) -> Gtk.Widget:
        zone = label(_("Drag pages here"), ("sm-group-empty", "sm-dim", "caption"), xalign=0.5)
        target = self._drop_target(zone)
        target.connect("enter", lambda *_: (zone.add_css_class("sm-drop-into"), Gdk.DragAction.MOVE)[1])
        target.connect("leave", lambda *_: zone.remove_css_class("sm-drop-into"))

        def dropped(_t, value, _x, _y):
            zone.remove_css_class("sm-drop-into")
            text = str(value)
            page = text[len(PAGE_DRAG):]
            if text.startswith(PAGE_DRAG) and page in sc.flat_pages(self.groups()):
                self.act(gid, lambda gs, i: sc.moved_page(gs, page, i, 0))
                return True
            return False

        target.connect("drop", dropped)
        return zone

    def _new_group_button(self) -> Gtk.Widget:
        button = Gtk.Button(css_classes=["flat", "sm-new-group"],
                            tooltip_text=_("New group (or drop a page here to start one with it)"))
        inner = Gtk.Box(spacing=8)
        inner.append(Gtk.Image(icon_name=sc.NEW_GROUP_ICON, pixel_size=16))
        inner.append(label(_("New group")))
        button.set_child(inner)
        button.connect("clicked", lambda *_: self.new_group())
        button.set_sensitive(sc.can_add(self.app.settings["sidebar_groups"]))
        target = self._drop_target(button)
        target.connect("enter", lambda *_: (button.add_css_class("sm-drop-into"), Gdk.DragAction.MOVE)[1])
        target.connect("leave", lambda *_: button.remove_css_class("sm-drop-into"))

        def dropped(_t, value, _x, _y):
            button.remove_css_class("sm-drop-into")
            text = str(value)
            if text.startswith(PAGE_DRAG) and text[len(PAGE_DRAG):] in sc.flat_pages(self.groups()):
                page = text[len(PAGE_DRAG):]
                GLib.idle_add(lambda: (self.new_group(page), False)[1])
                return True
            return False

        target.connect("drop", dropped)
        return button

    # --- drag and drop helpers --------------------------------------------------------------

    def _drag_source(self, widget: Gtk.Widget, value: str) -> None:
        source = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        source.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(value))

        def begin(src, _drag):
            src.set_icon(Gtk.WidgetPaintable.new(widget), 20, 12)
            widget.add_css_class("sm-dragging")

        source.connect("drag-begin", begin)
        source.connect("drag-end", lambda *_: widget.remove_css_class("sm-dragging"))
        widget.add_controller(source)

    def _drop_target(self, widget: Gtk.Widget) -> Gtk.DropTarget:
        target = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
        # Only our own rows: text dragged in from another app is refused.
        target.connect("accept", lambda _t, drop: drop.get_drag() is not None)
        widget.add_controller(target)
        return target

    # --- menus ------------------------------------------------------------------------------

    def _right_click(self, widget: Gtk.Widget, show) -> None:
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)

        def pressed(gesture, _n, x, y):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            show(x, y)

        click.connect("pressed", pressed)
        widget.add_controller(click)

    def _background_pressed(self, gesture, _n, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._menu(self.scroll, x, y, [
            (_("New group…"), lambda: self.new_group(), sc.can_add(self.app.settings["sidebar_groups"])),
            (_("Everyday sidebar"), lambda: self.app.apply_sidebar_preset("everyday"), True),
            (_("Power User sidebar"), lambda: self.app.apply_sidebar_preset("power"), True),
            (_("Default groups by topic"), self.app.reset_sidebar, True),
        ])

    def _group_menu(self, parent, x, y, gid) -> None:
        groups = self.groups()
        gi = sc.index_of(groups, gid)
        if gi is None:
            return
        g = groups[gi]
        named = bool(g.shown)
        full_groups = self.app.settings["sidebar_groups"]
        can_add_group = sc.can_add(full_groups)
        items = [(_("Rename…") if named else _("Name this group…"), lambda: self.rename(gid), True)]
        if named:
            items.append((_("Unfold") if g.collapsed else _("Fold"), lambda: self.act(gid, sc.toggled), True))
        items += [
            (_("Show group") if g.hidden else _("Hide group"), lambda: self.app.toggle_group_hidden(gid), "settings" not in g.pages),
            (_("Move up"), lambda: self.act(gid, lambda gs, i: sc.moved_group(gs, i, i - 1) if i > 0 else gs), gi > 0),
            (_("Move down"), lambda: self.act(gid, lambda gs, i: sc.moved_group(gs, i, i + 1)), gi < len(groups) - 1),
            (_("Delete group"), lambda: self.delete(gid), len(full_groups) > 1),
            None,
            (_("New group…"), lambda: self.new_group(), can_add_group),
            (_("Default groups by topic"), self.app.reset_sidebar, True),
        ]
        self._menu(parent, x, y, items)

    def _page_menu(self, parent, x, y, gid, page: str) -> None:
        groups = self.groups()
        gi = sc.index_of(groups, gid)
        if gi is None or page not in groups[gi].pages:
            return
        pinned = page in self.app.settings.get("sidebar_pinned", [])
        is_hidden = page in self.app.settings.get("hidden_pages", [])
        items = [
            (_("Unpin") if pinned else _("Pin to top"), lambda: self.app.toggle_page_pinned(page), True),
            (_("Show page") if is_hidden else _("Hide page"), lambda: self.app.toggle_page_hidden(page), page != "settings"),
            None,
        ]
        for i, other in enumerate(groups):
            if i != gi:
                items.append((_("Move to “{0}”").format(sc.label(groups, i)),
                              lambda tid=other.id: self.move_page_to(page, tid), True))
        index = groups[gi].pages.index(page)
        can_add_group = sc.can_add(self.app.settings["sidebar_groups"])
        items += [
            (_("Start a new group below"),
             lambda: self.act(gid, lambda gs, i: sc.split(gs, i, gs[i].pages.index(page)), page=page),
             index < len(groups[gi].pages) - 1 and can_add_group),
            (_("New group with this page…"), lambda: self.new_group(page), can_add_group),
            None,
            (_("Default groups by topic"), self.app.reset_sidebar, True),
        ]
        self._menu(parent, x, y, items)

    def move_page_to(self, page: str, gid) -> None:
        """`page` to the end of the group with id `gid` (as it is now)."""
        if page in sc.flat_pages(self.groups()):
            self.act(gid, lambda gs, i: sc.moved_page(gs, page, i, len(gs[i].pages)))

    def _close_popover(self) -> None:
        if self.popover is not None:
            if self.popover.get_parent() is not None:
                self.popover.unparent()
            self.popover = None

    def _menu(self, parent: Gtk.Widget, x: float, y: float, items) -> None:
        self._close_popover()
        popover = Gtk.Popover(has_arrow=False)
        popover.set_parent(parent)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        fired = [False]

        def choose(cb) -> None:
            """A menu runs at most one of its items once (a double click runs nothing twice)."""
            if fired[0]:
                return
            fired[0] = True
            popover.popdown()
            GLib.idle_add(lambda: (cb(), False)[1])

        for item in items:
            if item is None:
                box.append(Gtk.Separator(margin_top=2, margin_bottom=2))
                continue
            text, callback, sensitive = item
            btn = Gtk.Button(label=text, css_classes=["flat"], sensitive=sensitive)
            btn.get_child().set_xalign(0)
            btn.connect("clicked", lambda _b, cb=callback: choose(cb))
            box.append(btn)
        popover.set_child(box)
        self.popover = popover

        def cleanup(p):
            if p.get_parent() is not None:
                p.unparent()
            if self.popover is p:
                self.popover = None
            return False

        popover.connect("closed", lambda p: GLib.idle_add(cleanup, p))
        popover.popup()

    # --- actions ----------------------------------------------------------------------------

    def ask_name(self, title: str, initial: str, done) -> None:
        dialog = Adw.AlertDialog(heading=title)
        entry = Gtk.Entry(text=initial, max_length=sc.NAME_LIMIT, activates_default=True,
                          placeholder_text=_("Name (may stay empty)"), width_chars=28)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("ok", _("OK"))
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")
        guard_text_fields(dialog, self.app)
        dialog.connect("response", lambda _d, r: done(entry.get_text().strip()) if r == "ok" else None)
        dialog.present(self.app.window)
        entry.grab_focus()

    def new_group(self, page: str | None = None) -> None:
        if not sc.can_add(self.app.settings["sidebar_groups"]):
            return
        def done(name):
            if not sc.can_add(self.app.settings["sidebar_groups"]):
                return
            groups = self.groups()
            if page is None or page in sc.flat_pages(groups):
                self.change(sc.with_new_group(groups, name, page))
        self.ask_name(_("New group"), "", done)

    def rename(self, gid) -> None:
        groups = self.groups()
        gi = sc.index_of(groups, gid)
        if gi is None:
            return
        self.ask_name(_("Rename group"), groups[gi].shown,
                      lambda name: self.act(gid, lambda gs, i: sc.renamed(gs, i, name)))

    def delete(self, gid) -> None:
        full = self.app.settings["sidebar_groups"]
        full_gi = sc.index_of(full, gid)
        if full_gi is None or len(full) < 2:
            return
        if not full[full_gi].pages:
            self.app.set_groups(sc.deleted(full, full_gi))
            return
        body = _("Its pages move to the group below.") if full_gi == 0 else _("Its pages move to the group above.")

        def run():
            cur = self.app.settings["sidebar_groups"]
            ci = sc.index_of(cur, gid)
            if ci is not None and len(cur) > 1:
                self.app.set_groups(sc.deleted(cur, ci))

        self.app.confirm(_("Delete “{0}”?").format(sc.label(full, full_gi)), body, _("Delete"), run, destructive=True)


def _group_id(raw: str) -> int | None:
    """A group id from a drag value: ASCII digits only, short (no int() on other digit forms)."""
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 9):
        return None
    return int(raw)
