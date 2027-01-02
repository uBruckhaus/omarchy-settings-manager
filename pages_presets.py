"""Settings Manager: the Presets page (Workspace Presets & App Presets).

Manages Hyprland workspace window limits (1–4), 9 geometric layout presets with
themed Cairo miniature previews, split ratios, and saved App Presets (capture,
restore with conflict handling, autostart approval snapshots).

All dynamic strings are escaped via ``ui_helpers.escape()``, all Hyprland / disk
work runs off the GTK main thread via ``ui_helpers.run_async()``, and Cairo
diagrams automatically repaint when the Omarchy theme or corner rounding changes.
"""

from __future__ import annotations

import copy
from collections import deque

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

import corners  # noqa: E402
import presets_core  # noqa: E402
import theme  # noqa: E402
from i18n import N_, _, ngettext  # noqa: E402
from pages_base import PageGroup  # noqa: E402
from ui_helpers import clear, escape, guard_text_fields, label, make_header_row, run_async  # noqa: E402

PRESET_LABELS = {
    "side-by-side": N_("Side-by-Side"),
    "stacked": N_("Stacked"),
    "master-left": N_("Master Left"),
    "master-right": N_("Master Right"),
    "columns": N_("Columns"),
    "grid": N_("2×2 Grid"),
    "floating": N_("Floating"),
    "scrolling": N_("Scrolling"),
    "none": N_("Native"),
}

PRESET_REQUIREMENTS = {
    "side-by-side": N_("Available with a 2-window limit"),
    "stacked": N_("Available with a 2-window limit"),
    "master-left": N_("Available with a 3- or 4-window limit"),
    "master-right": N_("Available with a 3- or 4-window limit"),
    "columns": N_("Available with a 3- or 4-window limit"),
    "grid": N_("Available with a 4-window limit"),
}

SPLIT_DEBOUNCE_MS = 250


def _rgba(hex_color: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    color = Gdk.RGBA()
    if not color.parse(hex_color or "#888888"):
        color.parse("#888888")
    return color.red, color.green, color.blue, alpha


class LayoutDiagram(Gtk.DrawingArea):
    """Cairo miniature monitor showing a layout preset or saved App Preset."""

    def __init__(
        self,
        width: int,
        height: int,
        colors: dict,
        rects: list[tuple[float, float, float, float]],
        *,
        dashed: bool = False,
        deck: bool = False,
        radius: int = 8,
    ) -> None:
        super().__init__()
        self.set_content_width(width)
        self.set_content_height(height)
        self.colors = dict(colors)
        self.rects = list(rects)
        self.dashed = dashed
        self.deck = deck
        self.radius = max(0, int(radius))
        self.set_draw_func(self._draw)

    def update_style(self, colors: dict, radius: int) -> None:
        self.colors = dict(colors)
        self.radius = max(0, int(radius))
        self.queue_draw()

    def update_rects(self, rects: list[tuple[float, float, float, float]]) -> None:
        self.rects = list(rects)
        self.queue_draw()

    def _corner(self, size: float) -> float:
        return min(float(self.radius), size)

    def _draw(self, _area, cr, width: int, height: int) -> None:
        fg = self.colors.get("foreground", "#cdd6f4")
        accent = self.colors.get("accent", "#89b4fa")
        w_f, h_f = float(width), float(height)
        cr.save()
        if self.deck:
            off = max(2.5, h_f * 0.08)
            for step, alpha in ((2, 0.30), (1, 0.55)):
                corners.rounded_path(
                    cr,
                    0.5 + step * off,
                    0.5 + (2 - step) * off * 0.5,
                    w_f - 1.0 - 2.0 * off,
                    h_f - 1.0 - 2.0 * off,
                    self._corner(5),
                )
                cr.set_source_rgba(*_rgba(accent, 0.12 * alpha))
                cr.fill_preserve()
                cr.set_source_rgba(*_rgba(accent, alpha))
                cr.set_line_width(1.0)
                cr.stroke()
            cr.translate(0.0, 2.0 * off)
            w_f = max(4.0, w_f - 2.0 * off)
            h_f = max(4.0, h_f - 2.0 * off)

        corners.rounded_path(cr, 0.5, 0.5, w_f - 1.0, h_f - 1.0, self._corner(5))
        cr.set_source_rgba(*_rgba(fg, 0.07))
        cr.fill_preserve()
        cr.set_source_rgba(*_rgba(fg, 0.28))
        cr.set_line_width(1.0)
        cr.stroke()

        cr.save()
        corners.rounded_path(cr, 1.0, 1.0, max(1.0, w_f - 2.0), max(1.0, h_f - 2.0), self._corner(4))
        cr.clip()
        for rx, ry, rw, rh in self.rects:
            corners.rounded_path(cr, rx * w_f, ry * h_f, rw * w_f, rh * h_f, self._corner(3))
            if self.dashed:
                cr.set_source_rgba(*_rgba(fg, 0.50))
                cr.set_dash([3.0, 2.0])
                cr.set_line_width(1.0)
                cr.stroke()
                cr.set_dash([])
            else:
                cr.set_source_rgba(*_rgba(accent, 0.42))
                cr.fill_preserve()
                cr.set_source_rgba(*_rgba(accent, 0.92))
                cr.set_line_width(1.0)
                cr.stroke()
        cr.restore()
        cr.restore()


class PresetsPages(PageGroup):
    PAGE_KEYS = ("presets",)

    def __init__(self, app) -> None:
        super().__init__(app)
        self.store: dict = {}
        self.live: dict = {"ok": False, "omarchy_modes": {}, "window_counts": {}, "active_ws": None}
        self.plugins_info: dict = {"wp_installed": False, "wp_on_bar": False, "tm_installed": False}
        self.snapshots: dict = {}
        self.selected_ws: int = 0          # 0 = All Workspaces (Default), 1..10 = workspace
        self.ws_group: int = 0             # 0 = 1..5, 1 = 6..10
        self.undo = presets_core.UndoBuffer()
        self.colors: dict = theme.read_colors()
        self.diagrams: list[LayoutDiagram] = []
        self._ws_card_diagrams: dict[int, LayoutDiagram] = {}
        self._preset_diagrams: dict[str, LayoutDiagram] = {}
        self._even_split_btn: Gtk.Button | None = None
        self._css_provider: Gtk.CssProvider | None = None
        self._split_timer: int = 0
        self._mutating: bool = False
        self._rebuilding: bool = False
        self._pending_commits = deque()

    def description(self, key: str) -> str:
        return _("Set how many tiled windows fit per workspace, pick automatic layouts, or save reusable app suites.")

    def _corner_radius(self) -> int:
        try:
            return int(corners.radius(self.app.settings["corners"], self.app.window_rounding))
        except Exception:  # noqa: BLE001
            return 8

    def _install_css(self) -> None:
        radius = self._corner_radius()
        inner = min(radius, 10)
        css = (
            ".sm-preset-card { padding: 8px 6px; background: var(--card-bg-color); "
            "border: 1px solid color-mix(in srgb, var(--window-fg-color) 14%, transparent); "
            f"border-radius: {radius}px; }}\n"
            ".sm-preset-card:hover { border-color: color-mix(in srgb, var(--accent-color) 65%, transparent); }\n"
            ".sm-preset-card.sm-preset-selected { border: 2px solid var(--accent-color); padding: 7px 5px; "
            "background: color-mix(in srgb, var(--accent-color) 14%, var(--card-bg-color)); }\n"
            ".sm-preset-btn { padding: 8px 6px; background: var(--card-bg-color); "
            "border: 1px solid color-mix(in srgb, var(--window-fg-color) 14%, transparent); "
            f"border-radius: {inner}px; }}\n"
            ".sm-preset-btn:hover { border-color: color-mix(in srgb, var(--accent-color) 65%, transparent); }\n"
            ".sm-preset-btn.sm-preset-active { border: 2px solid var(--accent-color); padding: 7px 5px; "
            "background: color-mix(in srgb, var(--accent-color) 16%, var(--card-bg-color)); }\n"
            ".sm-preset-dim { opacity: 0.42; }\n"
            ".sm-preset-section-label { font-size: 0.85em; font-weight: 600; color: var(--window-fg-color); "
            "opacity: 0.72; margin-top: 4px; }\n"
        )
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        if self._css_provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self._css_provider)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
        self._css_provider = provider

    def on_theme_changed(self) -> None:
        self.colors = theme.read_colors()
        self._install_css()
        radius = self._corner_radius()
        for diag in list(self.diagrams):
            diag.update_style(self.colors, radius)

    # --- Building --------------------------------------------------------------------------------

    def build(self, stack: Gtk.Stack, key: str) -> None:
        self._install_css()
        self.undo_btn = Gtk.Button(
            icon_name="edit-undo-symbolic",
            tooltip_text=_("Undo last change"),
            valign=Gtk.Align.CENTER,
            sensitive=False,
        )
        self.undo_btn.connect("clicked", lambda *_: self._do_undo())

        self.wp_btn = Gtk.Button(
            label=_("Open Workspace Presets"),
            valign=Gtk.Align.CENTER,
            visible=False,
            css_classes=["flat"],
        )
        self.wp_btn.connect("clicked", lambda *_: self._open_wp())

        self.tm_btn = Gtk.Button(
            label=_("Open Theme Manager"),
            valign=Gtk.Align.CENTER,
            visible=False,
            css_classes=["flat"],
        )
        self.tm_btn.connect("clicked", lambda *_: self._open_tm())

        header = make_header_row(
            self.description(key),
            lambda k=key: self.refresh(k),
            (self.wp_btn, self.tm_btn, self.undo_btn),
        )
        self.add_page(stack, key, header)

    # --- Loading ---------------------------------------------------------------------------------

    def load(self, key: str, gen: int) -> None:
        box = self.content[key]
        if not self.store and box.get_first_child() is None:
            grp = Adw.PreferencesGroup()
            row = Adw.ActionRow(title=escape(_("Loading workspace presets…")))
            row.add_prefix(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
            grp.add(row)
            box.append(grp)
        self._install_css()

        def worker():
            plugins = presets_core.detect_plugins()
            store = presets_core.load_store()
            live = presets_core.read_live_state()
            snapshots = presets_core.load_autostart_snapshots()
            return {"plugins": plugins, "store": store, "live": live, "snapshots": snapshots}

        def done(result):
            if not self.current(key, gen):
                return
            if not isinstance(result, dict) or "store" not in result:
                self._show_error(box, _("Could not load workspace presets."))
                return
            self.plugins_info = result["plugins"]
            self.store = result["store"]
            self.live = result["live"]
            self.snapshots = result["snapshots"]
            self.colors = theme.read_colors()
            self._update_header_buttons()
            self._render(box)

        run_async(self.app, worker, done)

    def _show_error(self, box: Gtk.Box, message: str) -> None:
        clear(box)
        self.diagrams = []
        grp = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=escape(message))
        row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        retry = Gtk.Button(label=_("Try again"), valign=Gtk.Align.CENTER)
        retry.connect("clicked", lambda *_: self.refresh("presets"))
        row.add_suffix(retry)
        grp.add(row)
        box.append(grp)

    def _update_header_buttons(self) -> None:
        self.wp_btn.set_visible(bool(self.plugins_info.get("wp_installed")))
        self.tm_btn.set_visible(bool(self.plugins_info.get("tm_installed")))
        self.undo_btn.set_sensitive(self.undo.available)
        if self.undo.available and self.undo.label:
            self.undo_btn.set_tooltip_text(_("Undo: {0}").format(self.undo.label))
        else:
            self.undo_btn.set_tooltip_text(_("Undo last change"))

    # --- Rendering -------------------------------------------------------------------------------

    def _render(self, box: Gtk.Box) -> None:
        self._rebuilding = True
        try:
            clear(box)
            self.diagrams = []
            self._ws_card_diagrams = {}
            self._preset_diagrams = {}
            self._even_split_btn = None
            self._update_header_buttons()

            # 1. Contextual status banners
            if self.plugins_info.get("wp_on_bar"):
                box.append(self._info_note(
                    _("Workspace Presets is active on your bar — changes stay synchronized with it."),
                    icon="dialog-information-symbolic",
                ))
            if not self.live.get("ok"):
                box.append(self._info_note(
                    _("Hyprland is not responding — presets can be configured and saved, but live window actions need Hyprland."),
                    icon="dialog-warning-symbolic",
                    css="sm-warn",
                ))

            # 2. Master tiling & global restore group
            box.append(self._build_master_group())

            # 3. Workspace selector grid (All Workspaces + 1–5 / 6–10)
            box.append(self._build_workspace_selector())

            # 4. Selected workspace controls (window limit, 9 layout presets, split slider)
            box.append(self._build_controls_group())

            # 5. App Presets card (for selected workspace or overview for All Workspaces)
            box.append(self._build_app_presets_group())

            # 6. Bulk actions
            box.append(self._build_bulk_group())

            guard_text_fields(box, self.app)
        finally:
            self._rebuilding = False

    def _info_note(self, text: str, *, icon: str, css: str = "sm-dim") -> Adw.PreferencesGroup:
        grp = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=escape(text))
        row.set_title_lines(3)
        row.add_prefix(Gtk.Image(icon_name=icon))
        row.add_css_class(css)
        grp.add(row)
        return grp

    def _build_master_group(self) -> Adw.PreferencesGroup:
        grp = Adw.PreferencesGroup(title=_("Tiling"))
        active_row = Adw.SwitchRow(
            title=escape(_("Tiling active")),
            subtitle=escape(_("Enforce workspace window limits and automatic layout presets.")),
            active=presets_core.is_active(self.store),
        )
        active_row.connect("notify::active", self._on_toggle_active)
        grp.add(active_row)

        move_row = Adw.SwitchRow(
            title=escape(_("Auto-move conflicting windows on restore")),
            subtitle=escape(_("Move extra windows to the next free workspace instead of asking.")),
            active=presets_core.auto_move_on_restore(self.store),
        )
        move_row.connect("notify::active", self._on_toggle_auto_move)
        grp.add(move_row)
        return grp

    def _build_workspace_selector(self) -> Adw.PreferencesGroup:
        grp = Adw.PreferencesGroup(
            title=_("Workspaces"),
            description=_("Select All Workspaces for defaults, or pick a workspace to customize."),
        )
        range_box = Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["linked"])
        b1 = Gtk.ToggleButton(label=_("1–5"), active=(self.ws_group == 0))
        b2 = Gtk.ToggleButton(label=_("6–10"), group=b1, active=(self.ws_group == 1))
        b1.connect("toggled", lambda btn: btn.get_active() and self._set_ws_group(0))
        b2.connect("toggled", lambda btn: btn.get_active() and self._set_ws_group(1))
        range_box.append(b1)
        range_box.append(b2)
        grp.set_header_suffix(range_box)

        # A flow box: 6 cards side by side when there is room, wrapped onto two lines otherwise.
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, min_children_per_line=3,
                           max_children_per_line=6, column_spacing=8, row_spacing=8)
        # Keyboard focus goes straight to each card's button (no extra stop on the flow box child).
        grid.append(Gtk.FlowBoxChild(child=self._workspace_card(0), focusable=False))
        start = 1 if self.ws_group == 0 else 6
        for ws in range(start, start + 5):
            grid.append(Gtk.FlowBoxChild(child=self._workspace_card(ws), focusable=False))
        grp.add(grid)
        return grp

    def _workspace_card(self, ws: int) -> Gtk.Button:
        modes = self.live.get("omarchy_modes") or {}
        radius = self._corner_radius()
        is_all = ws == 0
        manual = (not is_all) and presets_core.is_manual(self.store, ws)
        cap = presets_core.effective_cap(self.store, ws)
        preset = presets_core.preset_for(self.store, ws, modes)
        split = presets_core.split_for(self.store, ws)

        if manual:
            rects = presets_core.window_rects(presets_core.saved_windows(self.store, ws))
            if not rects:
                rects = presets_core.preset_rects("none", cap, None)
            dashed = False
            sub_text = _("App Preset")
        else:
            rects = presets_core.preset_rects(preset, cap, split)
            dashed = preset == "none"
            sub_text = _(PRESET_LABELS.get(preset, preset))

        diag = LayoutDiagram(84, 48, self.colors, rects, dashed=dashed, deck=is_all, radius=radius)
        diag.set_halign(Gtk.Align.CENTER)
        self.diagrams.append(diag)
        self._ws_card_diagrams[ws] = diag

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        vbox.append(diag)

        title_text = _("All") if is_all else _("WS {0}").format(ws)
        count = (self.live.get("window_counts") or {}).get(ws, 0) if not is_all else 0
        if count > 0:
            title_text = f"{title_text} ({count})"
        title_lbl = label(title_text, ("heading",), xalign=0.5)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        vbox.append(title_lbl)

        sub_lbl = label(sub_text, ("caption", "sm-dim"), xalign=0.5)
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        vbox.append(sub_lbl)

        btn = Gtk.Button(child=vbox)
        btn.add_css_class("sm-preset-card")
        if self.selected_ws == ws:
            btn.add_css_class("sm-preset-selected")
        if is_all:
            btn.set_tooltip_text(_("Default settings for all workspaces"))
        else:
            tip = _("Workspace {0} · Limit {1} · {2}").format(ws, cap, sub_text)
            if self.live.get("active_ws") == ws:
                tip += " (" + _("Active") + ")"
            btn.set_tooltip_text(tip)
        btn.connect("clicked", lambda _b, target=ws: self._select_ws(target))
        return btn

    def _build_controls_group(self) -> Adw.PreferencesGroup:
        ws = self.selected_ws
        modes = self.live.get("omarchy_modes") or {}
        is_all = ws == 0
        manual = (not is_all) and presets_core.is_manual(self.store, ws)
        cap = presets_core.effective_cap(self.store, ws)
        preset = presets_core.preset_for(self.store, ws, modes)
        split = presets_core.split_for(self.store, ws)
        radius = self._corner_radius()

        if is_all:
            title = _("All Workspaces (Default)")
            desc = _("Default window limit, layout preset, and split ratio for workspaces without custom overrides.")
        else:
            title = _("Workspace {0}").format(ws)
            if manual:
                desc = _("Using a saved App Preset. Choosing a limit or layout switches back to tiling.")
            elif presets_core.has_custom_cap(self.store, ws) or presets_core.has_custom_preset(self.store, ws):
                desc = _("Using custom overrides for this workspace.")
            else:
                desc = _("Following the All Workspaces default.")

        counts = self.live.get("window_counts") or {}
        affected = [w for w in counts if (w == ws if ws else not presets_core.is_manual(self.store, w)
                    and not presets_core.has_custom_cap(self.store, w)
                    and not presets_core.has_custom_preset(self.store, w))]
        if self.live.get("ok") and affected:
            preview = " · ".join(_("Workspace {0}").format(w) + " · " +
                                ngettext("{0} window", "{0} windows", counts[w]).format(counts[w])
                                for w in sorted(affected) if counts[w])
            if preview:
                desc += "\n" + preview
        grp = Adw.PreferencesGroup(title=title, description=escape(desc))

        # Window limit 1-4 row
        cap_row = Adw.ActionRow(
            title=escape(_("Window limit")),
            subtitle=escape(
                _("Default maximum tiled windows per workspace")
                if is_all
                else _("Maximum tiled windows before overflow")
            ),
        )
        cap_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        linked = Gtk.Box(css_classes=["linked"])
        for n in range(presets_core.MIN_CAP, presets_core.MAX_CAP + 1):
            btn = Gtk.Button(label=str(n))
            if n == cap and not manual:
                btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda _b, limit=n: self._on_set_cap(ws, limit))
            linked.append(btn)
        cap_box.append(linked)

        if not is_all:
            has_override = (
                presets_core.has_custom_cap(self.store, ws)
                or presets_core.has_custom_preset(self.store, ws)
                or (self.store.get("workspaceSplits") or {}).get(str(ws)) is not None
                or manual
            )
            reset_btn = Gtk.Button(
                label=_("Reset to Default"),
                valign=Gtk.Align.CENTER,
                sensitive=has_override,
            )
            reset_btn.connect("clicked", lambda *_: self._on_reset_workspace(ws))
            cap_box.append(reset_btn)

        cap_row.add_suffix(cap_box)
        grp.add(cap_row)

        # 9 geometric layout presets card
        presets_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(presets_box, f"set_margin_{side}")(12)

        presets_box.append(label(_("Tiling layouts"), ("sm-preset-section-label",)))
        tiling_flow = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
            min_children_per_line=4,
            max_children_per_line=7,
            column_spacing=8,
            row_spacing=8,
        )
        for p in presets_core.TILING_PRESETS:
            tiling_flow.append(self._preset_button(ws, p, cap, preset, split, manual, radius))
        presets_box.append(tiling_flow)

        presets_box.append(label(_("Free modes (no window limit)"), ("sm-preset-section-label",)))
        free_box = Gtk.Box(spacing=8, homogeneous=True)
        for p in presets_core.FREE_PRESETS:
            free_box.append(self._preset_button(ws, p, cap, preset, split, manual, radius))
        presets_box.append(free_box)

        presets_card = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        presets_row = Gtk.ListBoxRow(activatable=False, selectable=False)
        presets_row.set_child(presets_box)
        presets_card.append(presets_row)
        grp.add(presets_card)

        # Split ratio slider row
        can_split = (not manual) and presets_core.has_divider(preset, cap)
        low, high = presets_core.split_range(preset)
        default_val = 0.33 if (preset == "columns" and cap == 3) else 0.50
        display_val = split if (split is not None and low <= split <= high) else default_val
        pct = round(display_val * 100)

        split_sub = (
            (_("{0}%").format(pct) if split is not None else _("Even ({0}%)").format(pct))
            if can_split
            else _("Not available for this layout")
        )
        split_row = Adw.ActionRow(
            title=escape(_("Split ratio")),
            subtitle=escape(split_sub),
        )
        split_ctrl = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        adj = Gtk.Adjustment(
            value=pct,
            lower=round(low * 100),
            upper=round(high * 100),
            step_increment=1,
            page_increment=5,
        )
        scale = Gtk.Scale(
            orientation=Gtk.Orientation.HORIZONTAL,
            adjustment=adj,
            digits=0,
            draw_value=False,
            width_request=180,
            sensitive=can_split,
        )
        scale.connect("value-changed", lambda s, r=split_row, w=ws: self._on_split_changed(w, s, r))
        split_ctrl.append(scale)

        even_btn = Gtk.Button(
            label=_("Even split"),
            valign=Gtk.Align.CENTER,
            sensitive=can_split and split is not None,
        )
        even_btn.connect("clicked", lambda *_: self._on_reset_split(ws))
        self._even_split_btn = even_btn
        split_ctrl.append(even_btn)

        split_row.add_suffix(split_ctrl)
        grp.add(split_row)
        return grp

    def _preset_button(
        self,
        ws: int,
        preset_key: str,
        cap: int,
        active_preset: str,
        split: float | None,
        manual: bool,
        radius: int,
    ) -> Gtk.Button:
        compatible = presets_core.preset_compatible(preset_key, cap)
        selected = (not manual) and (active_preset == preset_key)
        # Show the preset's canonical shape using a compatible cap for its miniature
        preview_cap = cap if compatible else (
            2 if preset_key in ("side-by-side", "stacked")
            else 4 if preset_key == "grid"
            else 3
        )
        preview_split = split if (selected and presets_core.has_divider(preset_key, preview_cap)) else None
        rects = presets_core.preset_rects(preset_key, preview_cap, preview_split)
        diag = LayoutDiagram(64, 38, self.colors, rects, dashed=(preset_key == "none"), radius=radius)
        diag.set_halign(Gtk.Align.CENTER)
        self.diagrams.append(diag)
        self._preset_diagrams[preset_key] = diag

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        vbox.append(diag)
        name = _(PRESET_LABELS.get(preset_key, preset_key))
        lbl = label(name, ("caption",), xalign=0.5)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        vbox.append(lbl)

        btn = Gtk.Button(child=vbox, sensitive=compatible)
        btn.add_css_class("sm-preset-btn")
        if selected:
            btn.add_css_class("sm-preset-active")
        if not compatible:
            btn.add_css_class("sm-preset-dim")
            req = PRESET_REQUIREMENTS.get(preset_key)
            if req:
                btn.set_tooltip_text(_(req))
        else:
            btn.set_tooltip_text(name)
        btn.connect("clicked", lambda _b, pk=preset_key: self._on_select_preset(ws, pk))
        return btn

    def _build_app_presets_group(self) -> Adw.PreferencesGroup:
        ws = self.selected_ws
        if ws == 0:
            saved_list = presets_core.list_app_presets(self.store, self.snapshots)
            grp = Adw.PreferencesGroup(
                title=_("App Presets"),
                description=_("Select a workspace (1–10) to save, restore, or manage its App Preset."),
            )
            if not saved_list:
                grp.add(Adw.ActionRow(title=escape(_("No App Presets saved yet."))))
            else:
                for item in saved_list:
                    w_id = item["workspace"]
                    apps_names = ", ".join(a.get("name") or a.get("class") or _("App") for a in item["apps"])
                    sub = apps_names or ngettext("{0} window", "{0} windows", item["count"]).format(item["count"])
                    if item["autostart"]:
                        sub += " · " + _("Autostart")
                    row = Adw.ActionRow(
                        title=escape(_("Workspace {0}").format(w_id)),
                        subtitle=escape(sub),
                        activatable=True,
                    )
                    if item["active"]:
                        row.add_suffix(label(_("Active"), ("sm-pill",)))
                    row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                    row.connect("activated", lambda _r, target=w_id: self._select_ws(target))
                    grp.add(row)
            return grp

        layout = presets_core.layout_for(self.store, ws)
        displayed_snapshot = presets_core.snapshot_of(layout)
        apps = presets_core.saved_apps(self.store, ws)
        has_saved = presets_core.has_saved_layout(self.store, ws)
        manual = presets_core.is_manual(self.store, ws)
        auto_on = presets_core.autostart_approved(self.store, ws, self.snapshots)

        grp = Adw.PreferencesGroup(
            title=_("App Preset · Workspace {0}").format(ws),
            description=_("Save open applications on this workspace and restore them later via their installed launchers."),
        )

        # Action bar row
        actions_row = Adw.ActionRow(
            title=escape(_("Workspace {0} applications").format(ws)),
            subtitle=escape(
                ngettext("{0} saved application", "{0} saved applications", len(apps)).format(len(apps))
                if apps
                else _("No App Preset saved for this workspace.")
            ),
        )
        btn_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)

        save_btn = Gtk.Button(
            label=_("Save App Preset"),
            css_classes=["suggested-action"] if not has_saved else [],
            sensitive=bool(self.live.get("ok")),
            tooltip_text=_("Capture the currently open windows on this workspace"),
        )
        save_btn.connect("clicked", lambda *_: self._on_save_app_preset(ws))
        btn_box.append(save_btn)

        restore_btn = Gtk.Button(
            label=_("Restore"),
            sensitive=has_saved and bool(self.live.get("ok")),
            tooltip_text=_("Restore saved applications on this workspace"),
        )
        restore_btn.connect("clicked", lambda *_: self._on_restore_app_preset(ws))
        btn_box.append(restore_btn)

        if has_saved and not manual:
            use_btn = Gtk.Button(
                label=_("Use Preset"),
                tooltip_text=_("Switch this workspace back to its saved App Preset"),
            )
            use_btn.connect("clicked", lambda *_: self._on_use_app_preset(ws))
            btn_box.append(use_btn)

        remove_btn = Gtk.Button(
            icon_name="user-trash-symbolic",
            css_classes=["destructive-action"] if has_saved else ["flat"],
            sensitive=has_saved,
            tooltip_text=_("Remove App Preset"),
        )
        remove_btn.connect(
            "clicked",
            lambda *_args, snap=displayed_snapshot: self._on_remove_app_preset(ws, expected_snapshot=snap),
        )
        btn_box.append(remove_btn)

        actions_row.add_suffix(btn_box)
        grp.add(actions_row)

        # Saved app rows
        for idx, app_item in enumerate(apps):
            name = app_item.get("name") or app_item.get("class") or _("Application")
            desktop_id = app_item.get("desktop_id") or ""
            cls = app_item.get("class") or ""
            if desktop_id:
                sub = f"{cls} · {desktop_id}" if (cls and cls.casefold() != desktop_id.casefold()) else desktop_id
            else:
                sub = (f"{cls} · " if cls else "") + _("No installed launcher")
            row = Adw.ActionRow(title=escape(name), subtitle=escape(sub))
            if not desktop_id:
                row.add_suffix(label(_("Layout only"), ("sm-pill-dim",)))
            rm = Gtk.Button(
                icon_name="edit-delete-symbolic",
                css_classes=["flat"],
                valign=Gtk.Align.CENTER,
                tooltip_text=_("Remove app"),
            )
            rm.connect(
                "clicked",
                lambda _b, i=idx, a=copy.deepcopy(app_item), snap=displayed_snapshot: self._on_remove_app(
                    ws, i, expected_app=a, expected_snapshot=snap
                ),
            )
            row.add_suffix(rm)
            grp.add(row)

        # Autostart switch
        can_autostart = bool(apps) and displayed_snapshot is not None
        autostart_row = Adw.SwitchRow(
            title=escape(_("Autostart at login")),
            subtitle=escape(_("Automatically launch this workspace's saved apps on login (stores a private approval snapshot).")),
            active=auto_on and has_saved,
            sensitive=can_autostart or auto_on,
        )
        autostart_row.connect(
            "notify::active",
            lambda r, _p, snap=displayed_snapshot: self._on_toggle_autostart(
                ws, r.get_active(), expected_snapshot=snap
            ),
        )
        grp.add(autostart_row)
        return grp

    def _build_bulk_group(self) -> Adw.PreferencesGroup:
        grp = Adw.PreferencesGroup(title=_("Bulk actions"))

        reset_row = Adw.ActionRow(
            title=escape(_("Reset all to default")),
            subtitle=escape(_("Clear per-workspace limits, presets, and splits while keeping saved App Presets.")),
        )
        reset_btn = Gtk.Button(label=_("Reset all"), valign=Gtk.Align.CENTER)
        reset_btn.connect("clicked", lambda *_: self._confirm_reset_all())
        reset_row.add_suffix(reset_btn)
        grp.add(reset_row)

        native_row = Adw.ActionRow(
            title=escape(_("Remove all presets (Native)")),
            subtitle=escape(_("Set every workspace to native Hyprland tiling.")),
        )
        native_btn = Gtk.Button(label=_("Set all Native"), valign=Gtk.Align.CENTER)
        native_btn.connect("clicked", lambda *_: self._confirm_remove_all_presets())
        native_row.add_suffix(native_btn)
        grp.add(native_row)

        clear_row = Adw.ActionRow(
            title=escape(_("Clear all presets & App Presets")),
            subtitle=escape(_("Reset every layout preset and delete all saved App Presets.")),
        )
        clear_btn = Gtk.Button(label=_("Clear all"), css_classes=["destructive-action"], valign=Gtk.Align.CENTER)
        clear_btn.connect("clicked", lambda *_: self._confirm_clear_everything())
        clear_row.add_suffix(clear_btn)
        grp.add(clear_row)
        return grp

    # --- Navigation & UI state -------------------------------------------------------------------

    def _set_ws_group(self, group_idx: int) -> None:
        if group_idx != self.ws_group:
            self.ws_group = group_idx
            self._render(self.content["presets"])

    def _select_ws(self, ws: int) -> None:
        self.selected_ws = ws
        if 1 <= ws <= 5:
            self.ws_group = 0
        elif 6 <= ws <= 10:
            self.ws_group = 1
        self._render(self.content["presets"])

    # --- Mutations & async desktop apply ---------------------------------------------------------

    def _replay_pending(self) -> None:
        if self._pending_commits:
            args, kwargs = self._pending_commits.popleft()
            self._commit(*args, **kwargs)

    def _update_split_diagrams(self, ws: int, ratio: float | None) -> None:
        """Redraw affected Cairo layout previews in place without destroying the split slider."""
        modes = self.live.get("omarchy_modes") or {}
        if ws == 0:
            cap = presets_core.global_cap(self.store)
            preset = presets_core.preset_for(self.store, 0, modes)
            if 0 in self._ws_card_diagrams:
                self._ws_card_diagrams[0].update_rects(presets_core.preset_rects(preset, cap, ratio))
            if preset in self._preset_diagrams and presets_core.has_divider(preset, cap):
                self._preset_diagrams[preset].update_rects(presets_core.preset_rects(preset, cap, ratio))
            # Also update any visible workspace card inheriting the global split
            for card_ws, diag in self._ws_card_diagrams.items():
                if card_ws > 0 and not presets_core.is_manual(self.store, card_ws):
                    if (self.store.get("workspaceSplits") or {}).get(str(card_ws)) is None:
                        c_cap = presets_core.effective_cap(self.store, card_ws)
                        c_preset = presets_core.preset_for(self.store, card_ws, modes)
                        diag.update_rects(presets_core.preset_rects(c_preset, c_cap, ratio))
        else:
            cap = presets_core.effective_cap(self.store, ws)
            preset = presets_core.preset_for(self.store, ws, modes)
            if ws in self._ws_card_diagrams and not presets_core.is_manual(self.store, ws):
                self._ws_card_diagrams[ws].update_rects(presets_core.preset_rects(preset, cap, ratio))
            if preset in self._preset_diagrams and presets_core.has_divider(preset, cap):
                self._preset_diagrams[preset].update_rects(presets_core.preset_rects(preset, cap, ratio))
        if self._even_split_btn is not None:
            self._even_split_btn.set_sensitive(ratio is not None)

    def _commit(
        self,
        label_text: str,
        mutator,
        *,
        after_toast: str = "",
        error_toast: str = "",
        clear_all_autostart: bool = False,
        verify=None,
        post_save=None,
        rerender: bool = True,
        optimistic_update: bool = True,
        busy_text: str | None = None,
        coalesce: tuple | None = None,
    ) -> None:
        if self._rebuilding:
            return
        if self._mutating:
            # Consecutive slider/cap changes for the same workspace only need
            # their last value. Keep distinct edits and relative toggles in order.
            if coalesce and self._pending_commits and self._pending_commits[-1][1]["coalesce"] == coalesce:
                self._pending_commits.pop()
            self._pending_commits.append((
                (label_text, mutator),
                {
                    "after_toast": after_toast,
                    "error_toast": error_toast,
                    "clear_all_autostart": clear_all_autostart,
                    "verify": verify,
                    "post_save": post_save,
                    "rerender": rerender,
                    "optimistic_update": optimistic_update,
                    "busy_text": busy_text,
                    "coalesce": coalesce,
                },
            ))
            return

        if optimistic_update:
            optimistic = copy.deepcopy(self.store)
            mutator(optimistic)
            self.store = presets_core.clean_store(optimistic)
        self._mutating = True
        if rerender and optimistic_update:
            self._render(self.content["presets"])

        def worker():
            try:
                with presets_core.runtime_lock():
                    fresh = presets_core.load_store()
                    before = copy.deepcopy(fresh)
                    if verify is not None:
                        verify(fresh)
                    action = mutator(fresh)
                    saved = presets_core.save_store(fresh)
                    if clear_all_autostart:
                        presets_core.save_autostart_snapshots({})
                    if post_save is not None:
                        post_save(saved)
                    snapshots = presets_core.load_autostart_snapshots()
            except presets_core.StaleLayoutError as exc:
                return {"ok": False, "stale": True, "error": str(exc)}
            except (OSError, ValueError, RuntimeError) as exc:
                return {"ok": False, "error": str(exc)}
            apply_err = ""
            if action:
                apply_err = self._run_desktop_action(saved, action)
            live = presets_core.read_live_state()
            return {
                "ok": True,
                "before": before,
                "store": saved,
                "live": live,
                "snapshots": snapshots,
                "apply_error": apply_err,
            }

        def done(result):
            self._mutating = False
            if not isinstance(result, dict) or not result.get("ok"):
                self._pending_commits.clear()
                err = (result.get("error") if isinstance(result, dict) else "") or _("unknown error")
                if isinstance(result, dict) and result.get("stale"):
                    self.app.toast(err)
                else:
                    fmt = error_toast or _("Could not save presets: {0}")
                    self.app.toast(fmt.format(err))
                self.refresh("presets")
                return
            self.undo.record(result["before"], label_text, after_store=result["store"])
            self.store = result["store"]
            self.live = result["live"]
            if "snapshots" in result:
                self.snapshots = result["snapshots"]
            if result.get("apply_error") and self.live.get("ok"):
                self.app.toast(_("Saved, but Hyprland reported: {0}").format(result["apply_error"]))
            elif after_toast:
                self.app.toast(after_toast)
            if rerender:
                self._render(self.content["presets"])
            else:
                self._update_header_buttons()
                self._update_split_diagrams(self.selected_ws, presets_core.split_for(self.store, self.selected_ws))
            self._replay_pending()

        run_async(self.app, worker, done, busy_text=busy_text)

    def _run_desktop_action(self, saved: dict, action: tuple) -> str:
        kind = action[0]
        if kind == "apply":
            ws, preset = action[1], action[2]
            cap = presets_core.effective_cap(saved, ws)
            split = presets_core.split_for(saved, ws)
            res = presets_core.apply_preset(ws, preset, cap, split)
            return "" if res.get("ok") else res.get("error", "")
        if kind == "apply_all":
            res = presets_core.apply_all(saved)
            return "" if res.get("ok") else res.get("error", "")
        if kind == "remove_all":
            errors = []
            for ws in presets_core.SHOWN_WORKSPACES:
                res = presets_core.apply_preset(ws, "none", presets_core.effective_cap(saved, ws), None)
                if not res.get("ok") and res.get("error"):
                    errors.append(res["error"])
            return "; ".join(errors[:2])
        if kind == "apply_many":
            errors = []
            for ws, preset in action[1]:
                res = presets_core.apply_preset(ws, preset, presets_core.effective_cap(saved, ws), presets_core.split_for(saved, ws))
                if not res.get("ok") and res.get("error"):
                    errors.append(res["error"])
            return "; ".join(errors[:2])
        return ""

    def _on_toggle_active(self, row: Adw.SwitchRow, _param) -> None:
        if self._rebuilding:
            return
        val = row.get_active()
        self._commit(_("Toggle tiling"), lambda s: presets_core.set_active(s, val))

    def _on_toggle_auto_move(self, row: Adw.SwitchRow, _param) -> None:
        if self._rebuilding:
            return
        val = row.get_active()
        self._commit(_("Toggle auto-move on restore"), lambda s: presets_core.set_auto_move_on_restore(s, val))

    def _on_set_cap(self, ws: int, cap: int) -> None:
        modes = self.live.get("omarchy_modes") or {}
        self._commit(
            _("Change window limit"),
            lambda s: presets_core.set_cap(s, ws, cap, modes), coalesce=("cap", ws),
        )

    def _on_select_preset(self, ws: int, preset: str) -> None:
        modes = self.live.get("omarchy_modes") or {}
        self._commit(
            _("Change layout preset"),
            lambda s: presets_core.toggle_preset(s, ws, preset, modes),
        )

    def _on_reset_workspace(self, ws: int) -> None:
        self._commit(
            _("Reset workspace {0}").format(ws),
            lambda s: presets_core.reset_workspace(s, ws),
            after_toast=_("Workspace {0} reset to default.").format(ws),
        )

    def _on_split_changed(self, ws: int, scale: Gtk.Scale, row: Adw.ActionRow) -> None:
        if self._rebuilding:
            return
        pct = round(scale.get_value())
        ratio = pct / 100.0
        row.set_subtitle(escape(_("{0}%").format(pct)))
        self._update_split_diagrams(ws, ratio)
        if self._split_timer:
            GLib.source_remove(self._split_timer)
        self._split_timer = GLib.timeout_add(SPLIT_DEBOUNCE_MS, self._commit_split, ws, ratio)

    def _commit_split(self, ws: int, ratio: float) -> bool:
        self._split_timer = 0
        self._commit(_("Adjust split ratio"), lambda s: presets_core.set_split(s, ws, ratio),
                     rerender=False, coalesce=("split", ws))
        return False

    def _on_reset_split(self, ws: int) -> None:
        if self._split_timer:
            GLib.source_remove(self._split_timer)
            self._split_timer = 0
        self._commit(_("Reset split ratio"), lambda s: presets_core.set_split(s, ws, None))

    def _on_save_app_preset(self, ws: int) -> None:
        if self._rebuilding or self._mutating:
            return
        self._mutating = True

        def worker():
            cap_res = presets_core.capture_workspace(ws)
            if not cap_res.get("ok"):
                return cap_res
            try:
                with presets_core.runtime_lock():
                    fresh = presets_core.load_store()
                    before = copy.deepcopy(fresh)
                    presets_core.save_capture(fresh, ws, cap_res)
                    saved = presets_core.save_store(fresh)
                    presets_core.approve_autostart(ws, False)
                    snapshots = presets_core.load_autostart_snapshots()
            except (OSError, ValueError, RuntimeError) as exc:
                return {"ok": False, "error": str(exc)}
            live = presets_core.read_live_state()
            return {
                "ok": True,
                "before": before,
                "store": saved,
                "live": live,
                "snapshots": snapshots,
                "count": cap_res.get("count", 0),
            }

        def done(result):
            self._mutating = False
            if not isinstance(result, dict) or not result.get("ok"):
                self._pending_commits.clear()
                err = (result.get("error") if isinstance(result, dict) else "") or _("Could not capture workspace.")
                self.app.toast(err)
                self._render(self.content["presets"])
                return
            self.undo.record(result["before"], _("Save App Preset"), after_store=result["store"])
            self.store = result["store"]
            self.live = result["live"]
            if "snapshots" in result:
                self.snapshots = result["snapshots"]
            count = result.get("count", 0)
            self.app.toast(
                ngettext(
                    "Saved App Preset for Workspace {0} ({1} window).",
                    "Saved App Preset for Workspace {0} ({1} windows).",
                    count,
                ).format(ws, count)
            )
            self._render(self.content["presets"])
            self._replay_pending()

        run_async(self.app, worker, done, busy_text=_("Capturing Workspace {0}…").format(ws))

    def _on_use_app_preset(self, ws: int) -> None:
        self._commit(_("Use App Preset"), lambda s: presets_core.use_app_preset(s, ws))

    def _on_remove_app(
        self,
        ws: int,
        index: int,
        *,
        expected_app: dict | None = None,
        expected_snapshot: dict | None = None,
    ) -> None:
        was_approved = presets_core.autostart_approved(self.store, ws, self.snapshots)
        stale_msg = _("Saved apps for Workspace {0} changed. Review them again before removing.").format(ws)
        snap = (
            presets_core.snapshot_of(expected_snapshot)
            if expected_snapshot is not None
            else presets_core.snapshot_of(presets_core.layout_for(self.store, ws))
        )

        def verify(fresh):
            try:
                presets_core.verify_app_at(
                    fresh, ws, index, expected_app=expected_app, expected_snapshot=snap
                )
            except presets_core.StaleLayoutError as exc:
                raise presets_core.StaleLayoutError(stale_msg) from exc

        self._commit(
            _("Remove app from preset"),
            lambda s: presets_core.remove_app(
                s, ws, index, expected_app=expected_app, expected_snapshot=snap
            ),
            verify=verify,
            optimistic_update=False,
            after_toast=(
                _("App removed. Re-enable Autostart at login to approve the updated preset.")
                if was_approved
                else ""
            ),
            post_save=lambda _s: presets_core.approve_autostart(ws, False),
        )

    def _on_remove_app_preset(self, ws: int, *, expected_snapshot: dict | None = None) -> None:
        stale_msg = _("Saved apps for Workspace {0} changed. Review them again before removing.").format(ws)
        snap = (
            presets_core.snapshot_of(expected_snapshot)
            if expected_snapshot is not None
            else presets_core.snapshot_of(presets_core.layout_for(self.store, ws))
        )

        def verify(fresh):
            if snap is None:
                return
            try:
                presets_core.verify_layout_snapshot(fresh, ws, snap)
            except presets_core.StaleLayoutError as exc:
                raise presets_core.StaleLayoutError(stale_msg) from exc

        def go():
            self._commit(
                _("Remove App Preset"),
                lambda s: presets_core.remove_app_preset(s, ws),
                verify=verify,
                optimistic_update=False,
                after_toast=_("Removed App Preset for Workspace {0}.").format(ws),
                post_save=lambda _s: presets_core.approve_autostart(ws, False),
            )

        self.app.confirm(
            _("Remove App Preset?"),
            _("Delete the saved applications for Workspace {0}?").format(ws),
            _("Remove"),
            go,
            destructive=True,
        )

    def _on_toggle_autostart(
        self,
        ws: int,
        enabled: bool,
        expected_snapshot: dict | None = None,
    ) -> None:
        if self._rebuilding:
            return
        stale_msg = _("Saved apps for Workspace {0} changed. Review them again before enabling autostart.").format(ws)
        if enabled:
            expected = (
                presets_core.snapshot_of(expected_snapshot)
                if expected_snapshot is not None
                else presets_core.snapshot_of(presets_core.layout_for(self.store, ws))
            )
            if expected is None or expected.get("saveApps") is False or not expected.get("apps"):
                self.app.toast(stale_msg)
                self.refresh("presets")
                return
        else:
            expected = None

        def verify(fresh):
            if enabled:
                try:
                    presets_core.verify_autostart_snapshot(fresh, ws, expected)
                except presets_core.StaleLayoutError as exc:
                    raise presets_core.StaleLayoutError(stale_msg) from exc

        def mutate(s):
            presets_core.set_autostart(s, ws, enabled)
            return None

        def post_save(saved):
            if enabled:
                try:
                    verified = presets_core.verify_autostart_snapshot(saved, ws, expected)
                except presets_core.StaleLayoutError as exc:
                    raise presets_core.StaleLayoutError(stale_msg) from exc
                if not presets_core.autostart_on(saved, ws):
                    raise presets_core.StaleLayoutError(stale_msg)
                presets_core.approve_autostart(ws, True, verified)
            else:
                presets_core.approve_autostart(ws, False)

        self._commit(
            _("Toggle autostart"),
            mutate,
            verify=verify,
            error_toast=_("Could not update autostart: {0}"),
            post_save=post_save,
            optimistic_update=not enabled,
        )

    def _on_restore_app_preset(
        self,
        ws: int,
        conflict_action: str | None = None,
        *,
        confirmed_windows: list[str] | None = None,
        confirmed_move_target: int | None = None,
    ) -> None:
        def worker():
            return presets_core.restore_workspace(
                ws,
                self.store,
                conflict_action=conflict_action,
                confirmed_windows=confirmed_windows,
                confirmed_move_target=confirmed_move_target,
            )

        def done(result):
            if not isinstance(result, dict):
                self.app.toast(_("Could not restore App Preset."))
                return
            status = result.get("status")
            if status == "conflict":
                self._show_conflict_dialog(ws, result)
                return
            launched = result.get("launched") or []
            running = result.get("already_running") or []
            failed = result.get("failed") or []
            if status == "ok":
                total = len(launched) + len(running)
                self.app.toast(
                    ngettext(
                        "Restored Workspace {0} ({1} app).",
                        "Restored Workspace {0} ({1} apps).",
                        total,
                    ).format(ws, total)
                )
            elif status == "partial":
                self.app.toast(
                    _("Partially restored Workspace {0} ({1} failed).").format(ws, len(failed))
                )
            else:
                err = result.get("error") or _("No saved apps could be launched.")
                self.app.toast(_("Restore failed: {0}").format(err))
            self.refresh("presets")

        run_async(self.app, worker, done, busy_text=_("Restoring Workspace {0}…").format(ws))

    def _show_conflict_dialog(self, ws: int, info: dict) -> None:
        conflicts = info.get("conflicts") or []
        next_ws = info.get("next_free_workspace")
        can_move = presets_core.valid_ws(next_ws) and next_ws != ws
        confirmed_ids: list[str] = []
        lines: list[str] = []
        for c in conflicts:
            ident = c.get("identity")
            if isinstance(ident, str) and ident:
                confirmed_ids.append(ident)
            title = c.get("title") or c.get("class") or _("Window")
            cls = c.get("class") or ""
            lines.append(f"• {title} ({cls})" if cls and cls not in title else f"• {title}")
        header = _("Workspace {0} currently has other open windows:").format(ws)
        if info.get("stale_conflicts"):
            header = _("Open windows or target workspace changed. Review them again:") + "\n\n" + header
        if len(lines) <= 8:
            body = header + "\n\n" + "\n".join(lines)
            extra_child = None
        else:
            body = header
            list_lbl = Gtk.Label(label="\n".join(lines), xalign=0.0, wrap=True)
            list_lbl.set_selectable(False)
            scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                propagate_natural_height=True,
                max_content_height=240,
            )
            scroll.set_child(list_lbl)
            extra_child = scroll
        dialog = Adw.AlertDialog(
            heading=_("Other windows on Workspace {0}").format(ws),
            body=body,
        )
        if extra_child is not None:
            dialog.set_extra_child(extra_child)
        dialog.add_response("cancel", _("Cancel"))
        if can_move:
            dialog.add_response("move", _("Move to Workspace {0}").format(next_ws))
            dialog.set_response_appearance("move", Adw.ResponseAppearance.SUGGESTED)
        dialog.add_response("keep", _("Keep floating"))
        dialog.set_default_response("move" if can_move else "keep")
        dialog.set_close_response("cancel")

        def on_resp(_d, resp):
            if resp in ("move", "keep"):
                self._on_restore_app_preset(
                    ws,
                    conflict_action=resp,
                    confirmed_windows=list(confirmed_ids),
                    confirmed_move_target=next_ws if resp == "move" else None,
                )

        dialog.connect("response", on_resp)
        dialog.present(self.app.window)

    def _confirm_reset_all(self) -> None:
        self.app.confirm(
            _("Reset all workspaces to default?"),
            _("Per-workspace window limits, layout presets, and split ratios will be cleared. Saved App Presets are kept."),
            _("Reset all"),
            lambda: self._commit(
                _("Reset all to default"),
                presets_core.reset_all,
                after_toast=_("All workspaces reset to default."),
            ),
        )

    def _confirm_remove_all_presets(self) -> None:
        self.app.confirm(
            _("Set all workspaces to Native?"),
            _("Every workspace will use native Hyprland tiling without layout presets."),
            _("Set all Native"),
            lambda: self._commit(
                _("Remove all presets"),
                presets_core.remove_all_presets,
                after_toast=_("All workspaces switched to Native."),
            ),
        )

    def _confirm_clear_everything(self) -> None:
        self.app.confirm(
            _("Clear all presets & App Presets?"),
            _("This resets every workspace preset and permanently deletes all saved App Presets."),
            _("Clear all"),
            lambda: self._commit(
                _("Clear all presets"),
                presets_core.clear_everything,
                after_toast=_("Cleared all workspace presets and App Presets."),
                clear_all_autostart=True,
            ),
            destructive=True,
        )

    def _do_undo(self) -> None:
        if self._mutating or not self.undo.available:
            return
        entry = self.undo.pop_entry()
        if entry is None:
            return
        previous, after, _label = entry
        stale_msg = _("Presets changed externally; cannot safely undo.")
        self._mutating = True

        def worker():
            try:
                with presets_core.runtime_lock():
                    fresh = presets_core.load_store()
                    if after is None:
                        raise presets_core.StaleLayoutError(stale_msg)
                    merged = presets_core.apply_scoped_undo(fresh, previous, after)
                    snapshots = presets_core.load_autostart_snapshots()
                    reconciled = presets_core.reconcile_autostart_flags(merged, snapshots)
                    saved = presets_core.save_store(reconciled)
                    # Live layout follows the same scope as the saved Undo, and is
                    # applied while the lock is held, so no newer save can be
                    # overwritten by an older store.
                    touched = presets_core.undo_live_workspaces(previous, after)
                    if touched:
                        presets_core.apply_all(saved, workspaces=touched)
                live = presets_core.read_live_state()
                return {"ok": True, "store": saved, "live": live, "snapshots": snapshots}
            except presets_core.StaleLayoutError:
                return {"ok": False, "stale": True, "error": stale_msg}
            except (OSError, ValueError, RuntimeError) as exc:
                return {"ok": False, "error": str(exc)}

        def done(result):
            self._mutating = False
            if isinstance(result, dict) and result.get("ok"):
                self.store = result["store"]
                self.live = result["live"]
                if "snapshots" in result:
                    self.snapshots = result["snapshots"]
                self.app.toast(_("Undid last change."))
                self._render(self.content["presets"])
                self._replay_pending()
            else:
                self._pending_commits.clear()
                if isinstance(result, dict) and result.get("stale"):
                    self.app.toast(result.get("error") or stale_msg)
                    self.refresh("presets")
                else:
                    self.app.toast(_("Could not undo last change."))
                    self._render(self.content["presets"])

        run_async(self.app, worker, done)

    def _open_wp(self) -> None:
        def done(result):
            if not (isinstance(result, dict) and result.get("ok")):
                err = (result.get("error") if isinstance(result, dict) else "") or _("unknown error")
                self.app.toast(_("Could not open Workspace Presets: {0}").format(err))

        run_async(self.app, presets_core.open_workspace_presets, done, busy_text=_("Opening Workspace Presets…"))

    def _open_tm(self) -> None:
        def done(result):
            if not (isinstance(result, dict) and result.get("ok")):
                err = (result.get("error") if isinstance(result, dict) else "") or _("unknown error")
                self.app.toast(_("Could not open Theme Manager: {0}").format(err))

        run_async(self.app, presets_core.open_theme_manager, done, busy_text=_("Opening Theme Manager…"))
