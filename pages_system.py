"""Settings Manager: System pages (Displays, Sound, Bluetooth, Power, About).

All backend work runs off the GTK main thread via ``run_async``. Every dynamic string placed into
Adwaita row/group/dialog titles, subtitles, descriptions, or bodies passes through ``escape()`` for
Pango markup safety. Every text field (including spin rows) is guarded via ``guard_text_fields()``,
and clipboard writes use GTK's native ``copy_to_clipboard()``.
"""

from __future__ import annotations

import os
import re
import shutil

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

import hypr_core  # noqa: E402
import plugins_core as core
import system_core  # noqa: E402
import theme  # noqa: E402
from i18n import _  # noqa: E402
from ui_helpers import (  # noqa: E402
    symbol_button,
    clear,
    copy_to_clipboard,
    disclosure,
    escape,
    guard_text_fields,
    label,
    make_header_row,
    page_box,
    run_async,
    scrolled,
)

_MODE_FMT_RE = re.compile(r"^(\d+)x(\d+)(?:@(\d+(?:\.\d+)?))?$")
_VOLUME_DEBOUNCE_MS = 150
_DISPLAY_REVERT_SECONDS = 15


def _unpack_result(result: object) -> tuple[bool, str]:
    if isinstance(result, tuple) and len(result) >= 2:
        return bool(result[0]), str(result[1] or "")
    if isinstance(result, dict):
        return bool(result.get("ok")), str(result.get("error") or result.get("msg") or "")
    return False, _("Operation failed.")


def _format_mode_label(mode: str) -> str:
    match = _MODE_FMT_RE.match(mode)
    if not match:
        return mode
    width, height, rate = match.group(1), match.group(2), match.group(3)
    if not rate:
        return f"{width} × {height}"
    try:
        hz = float(rate)
        hz_text = f"{int(round(hz))}" if abs(hz - round(hz)) < 0.05 else f"{hz:.2f}".rstrip("0").rstrip(".")
    except ValueError:
        hz_text = rate
    return f"{width} × {height} @ {hz_text} Hz"


def _combo_row(
    title: str,
    labels: list[str],
    selected: int = 0,
    subtitle: str = "",
    *,
    use_subtitle: bool = False,
) -> Adw.ComboRow:
    row = Adw.ComboRow(title=title, use_subtitle=use_subtitle)
    row.set_use_markup(False)
    row.set_title_lines(2)
    row.set_subtitle_lines(2)
    if subtitle and not use_subtitle:
        row.set_subtitle(subtitle)
    row.set_model(Gtk.StringList.new(labels))
    if labels:
        row.set_selected(max(0, min(selected, len(labels) - 1)))
    return row


def _loading_group(message: str) -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(title=escape(message))
    spinner = Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER)
    row.add_prefix(spinner)
    group.add(row)
    return group


def _note_group(title: str, row_title: str, row_subtitle: str = "") -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup(title=escape(title)) if title else Adw.PreferencesGroup()
    row = Adw.ActionRow(title=row_title)
    row.set_use_markup(False)
    if row_subtitle:
        row.set_subtitle(row_subtitle)
    row.add_css_class("sm-dim")
    group.add(row)
    return group


def _describe_idle_seconds(seconds: int) -> str:
    """"Off" for 0, else the time in minutes and seconds (e.g. "2 min 30 s")."""
    if seconds <= 0:
        return _("Off")
    mins, secs = divmod(seconds, 60)
    if mins and secs:
        return _("{0} min {1} s").format(mins, secs)
    if mins:
        return _("{0} min").format(mins)
    return _("{0} s").format(secs)


class SystemPages:
    """Builds and manages the Displays, Sound, Bluetooth, Power, and About pages."""

    PAGE_KEYS = ("displays", "sound", "bluetooth", "power", "storage", "about")

    def __init__(self, app):
        self.app = app
        self._content: dict[str, Gtk.Box] = {}
        self._gen: dict[str, int] = {key: 0 for key in self.PAGE_KEYS}

        # Sound state
        self._sound_timers: dict[str, int] = {}
        self._sound_amplification: bool = False

        # Bluetooth state
        self._bt_scan_btn: Gtk.Button | None = None
        self._bt_scan_spinner: Gtk.Spinner | None = None
        self._bt_scan_label: Gtk.Label | None = None
        self._bt_scanning: bool = False
        self._bt_powered: bool = False
        self._bt_nearby: list[dict] = []
        self._bt_scanned_once: bool = False
        self._bt_nearby_box: Gtk.Box | None = None

        # About state
        self._about_rows: list[tuple[str, str]] = []
        self._displays_canvas: Gtk.DrawingArea | None = None
        self._display_applying: bool = False
        self._pending_display_revert = None
        self._display_watchdog = None
        self._close_after_display_revert: bool = False

    def on_theme_changed(self) -> None:
        if self._displays_canvas is not None and self._displays_canvas.get_root() is not None:
            self._displays_canvas.queue_draw()

    def handle_close_during_display_change(self) -> bool:
        """If a display apply or revert confirmation is active, revert before closing the window."""
        if self._pending_display_revert is not None:
            self._close_after_display_revert = True
            cb = self._pending_display_revert
            self._pending_display_revert = None
            cb()
            return True
        if self._display_applying:
            self._close_after_display_revert = True
            return True
        return False

    def _finish_deferred_close(self) -> None:
        if self._close_after_display_revert:
            self._close_after_display_revert = False
            if self.app.window is not None:
                GLib.idle_add(lambda: (self.app.window.close(), False)[1])

    def build_all(self, stack: Gtk.Stack) -> None:
        self._build_displays_page(stack)
        self._build_sound_page(stack)
        self._build_bluetooth_page(stack)
        self._build_power_page(stack)
        self._build_storage_page(stack)
        self._build_about_page(stack)

    def refresh(self, page_key: str) -> None:
        if page_key not in self._content:
            return
        self._gen[page_key] += 1
        gen = self._gen[page_key]
        if page_key == "displays":
            self._load_displays(gen)
        elif page_key == "sound":
            self._load_sound(gen)
        elif page_key == "bluetooth":
            self._load_bluetooth(gen)
        elif page_key == "power":
            self._load_power(gen)
        elif page_key == "storage":
            self._load_storage(gen)
        elif page_key == "about":
            self._load_about(gen)

    def _add_page(self, stack: Gtk.Stack, key: str, header: Gtk.Widget) -> Gtk.Box:
        outer = page_box()
        outer.append(header)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        outer.append(content)
        self._content[key] = content
        stack.add_named(scrolled(outer), key)
        return content

    def _cancel_sound_timers(self) -> None:
        for source_id in list(self._sound_timers.values()):
            try:
                GLib.source_remove(source_id)
            except Exception:  # noqa: BLE001
                pass
        self._sound_timers.clear()

    def _schedule_volume(self, key: str, worker) -> None:
        old_id = self._sound_timers.pop(key, None)
        if old_id is not None:
            try:
                GLib.source_remove(old_id)
            except Exception:  # noqa: BLE001
                pass

        def _fire() -> bool:
            self._sound_timers.pop(key, None)

            def _done(res):
                ok, err = _unpack_result(res)
                if not ok:
                    self.app.toast(err or _("Could not change volume."))

            run_async(self.app, worker, _done)
            return False

        self._sound_timers[key] = GLib.timeout_add(_VOLUME_DEBOUNCE_MS, _fire)

    # --- 1. Displays -----------------------------------------------------------------------------

    def _build_displays_page(self, stack: Gtk.Stack) -> None:
        reset_btn = Gtk.Button(label=_("Reset displays"), valign=Gtk.Align.CENTER)
        reset_btn.connect("clicked", lambda *_: self._confirm_reset_displays())
        header = make_header_row(
            _("Configure connected monitors, resolution, scaling, and orientation."),
            lambda: self.refresh("displays"),
            extra_widgets=(reset_btn,),
        )
        self._add_page(stack, "displays", header)

    def _confirm_reset_displays(self) -> None:
        if self._display_applying:
            return
        dialog = Adw.AlertDialog(
            heading=_("Reset display settings?"),
            body=_("All display overrides saved by Settings Manager will be cleared and Hyprland will reload."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("reset", _("Reset"))
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def _on_response(_dlg, response: str) -> None:
            if response != "reset" or self._display_applying:
                return
            self._display_applying = True

            def _done(res):
                self._display_applying = False
                ok, msg = _unpack_result(res)
                if ok:
                    self.app.toast(_("Display settings reset."))
                else:
                    self.app.toast(msg or _("Could not reset displays."))
                self.refresh("displays")
                self._finish_deferred_close()

            run_async(self.app, hypr_core.reset_monitors, _done, busy_text=_("Resetting displays…"))

        dialog.connect("response", _on_response)
        dialog.present(self.app.window)

    def _load_displays(self, gen: int) -> None:
        box = self._content["displays"]
        clear(box)
        box.append(_loading_group(_("Loading displays…")))

        def _done(data):
            if gen != self._gen["displays"]:
                return
            clear(box)
            if not isinstance(data, dict) or not data.get("ok"):
                err = data.get("error") if isinstance(data, dict) else ""
                box.append(_note_group(
                    "",
                    _("Could not load displays"),
                    str(err or _("Hyprland did not respond.")),
                ))
                return
            monitors = data.get("monitors") or []
            if not monitors:
                box.append(_note_group("", _("No displays found.")))
                return
            all_names = [m["name"] for m in monitors if isinstance(m, dict) and m.get("name")]
            box.append(self._build_displays_canvas(monitors))
            for mon in monitors:
                box.append(self._build_monitor_group(mon, all_names))

        run_async(self.app, hypr_core.list_monitors, _done)

    def _build_displays_canvas(self, monitors: list[dict]) -> Adw.PreferencesGroup:
        """Interactive arrangement canvas: shows monitor geometry and lets users drag to place Left/Right/Above/Below."""
        group = Adw.PreferencesGroup(
            title=_("Display arrangement"),
            description=_("Drag a display to place it Left, Right, Above, or Below the others."),
        )
        area = Gtk.DrawingArea(height_request=180, hexpand=True)
        area.set_margin_start(12)
        area.set_margin_end(12)
        area.set_margin_top(8)
        area.set_margin_bottom(8)
        self._displays_canvas = area

        # Compute logical rectangles for each monitor
        def _logical_rect(mon: dict) -> tuple[float, float, float, float]:
            w = float(mon.get("width") or 1920)
            h = float(mon.get("height") or 1080)
            scale = float(mon.get("scale") or 1.0)
            if scale <= 0:
                scale = 1.0
            lw, lh = w / scale, h / scale
            if int(mon.get("transform") or 0) in (1, 3):
                lw, lh = lh, lw
            return float(mon.get("x") or 0), float(mon.get("y") or 0), max(320.0, lw), max(200.0, lh)

        state = {
            "base_rects": {},  # name -> (sx, sy, sw, sh) without drag delta
            "rects": {},       # name -> (sx, sy, sw, sh) rendered
            "drag_name": None,
            "dx": 0.0,
            "dy": 0.0,
            "selected": str(monitors[0].get("name") or "") if monitors else "",
        }

        def _proposed_pos(name: str, dx: float, dy: float) -> str | None:
            if (abs(dx) < 12 and abs(dy) < 12) or len(state["base_rects"]) < 2:
                return None
            sx, sy, sw, sh = state["base_rects"].get(name, (0.0, 0.0, 0.0, 0.0))
            cx = sx + sw / 2.0 + dx
            cy = sy + sh / 2.0 + dy
            others = [r for k, r in state["base_rects"].items() if k != name]
            if not others:
                return None
            ox_c = sum(r[0] + r[2] / 2.0 for r in others) / len(others)
            oy_c = sum(r[1] + r[3] / 2.0 for r in others) / len(others)
            vx, vy = cx - ox_c, cy - oy_c
            if abs(vx) >= abs(vy):
                return "auto-right" if vx >= 0 else "auto-left"
            return "auto-down" if vy >= 0 else "auto-up"

        _POS_BADGES = {
            "auto-left": "← " + _("Left"),
            "auto-right": "→ " + _("Right"),
            "auto-up": "↑ " + _("Above"),
            "auto-down": "↓ " + _("Below"),
        }

        def draw(_area, cr, width, height):
            if width <= 20 or height <= 20:
                return
            palette = getattr(self.app, "theme_colors", None) or theme.effective_colors(theme.read_colors())
            fg_rgb = theme._hex_to_rgb(palette.get("foreground", "")) or (0.80, 0.84, 0.96)
            accent_rgb = theme._hex_to_rgb(palette.get("accent", "")) or (0.24, 0.58, 0.92)
            muted_rgb = theme._hex_to_rgb(palette.get("muted", "")) or (0.53, 0.53, 0.58)
            # Subtle theme-aware canvas background
            cr.set_source_rgba(*fg_rgb, 0.06)
            cr.rectangle(0, 0, width, height)
            cr.fill()

            logical = {str(m.get("name") or ""): _logical_rect(m) for m in monitors if m.get("name")}
            if not logical:
                return
            min_x = min(r[0] for r in logical.values())
            min_y = min(r[1] for r in logical.values())
            max_x = max(r[0] + r[2] for r in logical.values())
            max_y = max(r[1] + r[3] for r in logical.values())
            span_w = max(max_x - min_x, 1.0)
            span_h = max(max_y - min_y, 1.0)
            pad = 20.0
            scale_f = min((width - 2 * pad) / span_w, (height - 2 * pad) / span_h)
            ox = (width - span_w * scale_f) / 2.0 - min_x * scale_f
            oy = (height - span_h * scale_f) / 2.0 - min_y * scale_f

            state["base_rects"] = {}
            state["rects"] = {}
            for m in monitors:
                name = str(m.get("name") or "")
                if not name or name not in logical:
                    continue
                lx, ly, lw, lh = logical[name]
                sx = ox + lx * scale_f
                sy = oy + ly * scale_f
                sw = max(36.0, lw * scale_f)
                sh = max(24.0, lh * scale_f)
                state["base_rects"][name] = (sx, sy, sw, sh)
                if state["drag_name"] == name:
                    sx += state["dx"]
                    sy += state["dy"]
                state["rects"][name] = (sx, sy, sw, sh)

                enabled = bool(m.get("enabled", True))
                selected = (state["selected"] == name)
                if not enabled:
                    cr.set_source_rgba(*muted_rgb, 0.20)
                elif selected:
                    cr.set_source_rgba(*accent_rgb, 0.30)
                else:
                    cr.set_source_rgba(*accent_rgb, 0.14)
                cr.rectangle(sx, sy, sw, sh)
                cr.fill()

                cr.set_line_width(2.0 if selected else 1.2)
                if selected:
                    cr.set_source_rgba(*accent_rgb, 0.95)
                else:
                    cr.set_source_rgba(*muted_rgb, 0.55)
                cr.rectangle(sx + 0.5, sy + 0.5, sw - 1.0, sh - 1.0)
                cr.stroke()

                # Label
                cr.set_source_rgba(*fg_rgb, 0.95 if enabled else 0.50)
                cr.select_font_face("Sans", 0, 1)
                cr.set_font_size(11.5)
                ext = cr.text_extents(name)
                cr.move_to(sx + max(4.0, (sw - ext.width) / 2.0), sy + sh / 2.0 + 2.0)
                cr.show_text(name)

            # Live drag snap-preview badge & dashed outline
            if state["drag_name"]:
                prop = _proposed_pos(state["drag_name"], state["dx"], state["dy"])
                if prop and state["drag_name"] in state["rects"]:
                    sx, sy, sw, sh = state["rects"][state["drag_name"]]
                    cr.save()
                    cr.set_dash([5.0, 4.0])
                    cr.set_line_width(1.8)
                    cr.set_source_rgba(*accent_rgb, 0.95)
                    cr.rectangle(sx - 2.0, sy - 2.0, sw + 4.0, sh + 4.0)
                    cr.stroke()
                    cr.restore()
                    badge = _POS_BADGES.get(prop, prop)
                    cr.select_font_face("Sans", 0, 1)
                    cr.set_font_size(11.0)
                    ext = cr.text_extents(badge)
                    bw = ext.width + 14.0
                    bh = 20.0
                    bx = max(6.0, min(width - bw - 6.0, sx + (sw - bw) / 2.0))
                    by = max(6.0, sy - bh - 6.0 if sy > bh + 10.0 else sy + sh + 6.0)
                    cr.set_source_rgba(*accent_rgb, 0.92)
                    cr.rectangle(bx, by, bw, bh)
                    cr.fill()
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
                    cr.move_to(bx + 7.0, by + 14.0)
                    cr.show_text(badge)

        area.set_draw_func(draw)

        def _apply_placement(name: str, pos: str) -> None:
            if not name or self._display_applying:
                return
            self._display_applying = True

            def _worker():
                ok, msg, revert = hypr_core.apply_monitor_position_revertible(name, pos)
                return {"ok": ok, "msg": msg, "revert": revert}

            def _done(res):
                if not isinstance(res, dict) or not res.get("ok"):
                    self._display_applying = False
                    err = res.get("msg") if isinstance(res, dict) else ""
                    self.app.toast(err or _("Could not apply display settings."))
                    self._finish_deferred_close()
                    return
                self._confirm_display_settings(res["revert"])

            run_async(self.app, _worker, _done, busy_text=_("Applying display settings…"))

        drag = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)

        def _begin(_g, x, y):
            if self._display_applying:
                return
            for name, (sx, sy, sw, sh) in reversed(list(state["base_rects"].items())):
                if sx <= x <= sx + sw and sy <= y <= sy + sh:
                    state["drag_name"] = name
                    state["selected"] = name
                    state["dx"] = 0.0
                    state["dy"] = 0.0
                    area.queue_draw()
                    return

        def _update(_g, dx, dy):
            if state["drag_name"]:
                state["dx"] = dx
                state["dy"] = dy
                area.queue_draw()

        def _end(_g, dx, dy):
            name = state["drag_name"]
            state["drag_name"] = None
            state["dx"] = 0.0
            state["dy"] = 0.0
            if not name or self._display_applying:
                area.queue_draw()
                return
            pos = _proposed_pos(name, dx, dy)
            area.queue_draw()
            if not pos:
                return
            _apply_placement(name, pos)

        drag.connect("drag-begin", _begin)
        drag.connect("drag-update", _update)
        drag.connect("drag-end", _end)
        area.add_controller(drag)

        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        wrap.append(area)
        if len(monitors) >= 2:
            bar = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
            bar.set_margin_bottom(8)
            bar.set_margin_start(12)
            bar.set_margin_end(12)
            for pos_key, pos_label in (
                ("auto-left", _("Left")),
                ("auto-right", _("Right")),
                ("auto-up", _("Above")),
                ("auto-down", _("Below")),
            ):
                btn = Gtk.Button(label=pos_label, css_classes=["flat"])
                btn.connect("clicked", lambda *_a, pk=pos_key: _apply_placement(state["selected"], pk))
                bar.append(btn)
            wrap.append(bar)
        row = Gtk.ListBoxRow(activatable=False, selectable=False)
        row.set_child(wrap)
        group.add(row)
        return group

    def _build_monitor_group(self, mon: dict, all_names: list[str]) -> Adw.PreferencesGroup:
        output = str(mon.get("name") or "")
        desc = str(mon.get("description") or "")
        group = Adw.PreferencesGroup(title=escape(output))
        if desc:
            group.set_description(escape(desc))

        enabled_row = Adw.SwitchRow(title=_("Enabled"), active=bool(mon.get("enabled", True)))
        group.add(enabled_row)

        # Resolution & refresh rate
        modes = list(mon.get("available_modes") or [])
        saved = mon.get("saved") if isinstance(mon.get("saved"), dict) else {}
        current_mode = str(saved.get("mode") or mon.get("mode") or "")
        if current_mode and current_mode not in modes and hypr_core.valid_mode(current_mode):
            modes.insert(0, current_mode)
        if not modes:
            mode_values = ["preferred"]
            mode_labels = [_("Automatic")]
            mode_idx = 0
        else:
            mode_values = modes
            mode_labels = [_format_mode_label(m) for m in modes]
            mode_idx = mode_values.index(current_mode) if current_mode in mode_values else 0
        mode_row = _combo_row(_("Resolution & refresh rate"), mode_labels, mode_idx, use_subtitle=True)
        group.add(mode_row)

        # Scale
        scale_values = list(hypr_core.SCALES)
        scale_labels = ["100%", "125%", "150%", "175%", "200%", "250%", "300%"]
        cur_scale = float(mon.get("scale") or 1.0)
        scale_idx = min(range(len(scale_values)), key=lambda i: abs(scale_values[i] - cur_scale))
        scale_row = _combo_row(_("Scale"), scale_labels, scale_idx)
        group.add(scale_row)

        # Orientation
        orient_choices = [
            (0, _("Normal (0°)")),
            (1, _("90°")),
            (2, _("180°")),
            (3, _("270°")),
        ]
        orient_values = [v for v, _ in orient_choices]
        orient_labels = [lbl for _, lbl in orient_choices]
        cur_transform = int(mon.get("transform") or 0)
        orient_idx = orient_values.index(cur_transform) if cur_transform in orient_values else 0
        orient_row = _combo_row(_("Orientation"), orient_labels, orient_idx)
        group.add(orient_row)

        # Position
        pos_choices = [
            ("auto", _("Automatic")),
            ("auto-left", _("Left")),
            ("auto-right", _("Right")),
            ("auto-up", _("Above")),
            ("auto-down", _("Below")),
            ("auto-center-up", _("Centred above")),
            ("auto-center-down", _("Centred below")),
        ]
        pos_values = [v for v, _ in pos_choices]
        pos_labels = [lbl for _, lbl in pos_choices]
        cur_pos = str(saved.get("position") or mon.get("position") or "auto")
        pos_idx = pos_values.index(cur_pos) if cur_pos in pos_values else 0
        pos_row = _combo_row(_("Position"), pos_labels, pos_idx)
        group.add(pos_row)

        # Variable refresh rate (VRR)
        vrr_choices = [
            (-1, _("Default")),
            (0, _("Off")),
            (1, _("On")),
            (2, _("Always")),
            (3, _("Fullscreen only")),
        ]
        vrr_values = [v for v, _ in vrr_choices]
        vrr_labels = [lbl for _, lbl in vrr_choices]
        cur_vrr = mon.get("vrr")
        vrr_idx = vrr_values.index(cur_vrr) if cur_vrr in vrr_values else 0
        vrr_row = _combo_row(_("Variable refresh rate (VRR)"), vrr_labels, vrr_idx)
        group.add(vrr_row)

        # Mirror
        other_names = [n for n in all_names if n != output]
        mirror_values = [""] + other_names
        mirror_labels = [_("None")] + other_names
        cur_mirror = str(mon.get("mirror") or "")
        mirror_idx = mirror_values.index(cur_mirror) if cur_mirror in mirror_values else 0
        mirror_row = _combo_row(_("Mirror"), mirror_labels, mirror_idx, use_subtitle=True)
        group.add(mirror_row)

        # HDR
        hdr_row = Adw.SwitchRow(title=_("HDR"), active=bool(mon.get("hdr", False)))
        hdr_row.add_css_class("sm-hdr")
        for field, row in (("enabled", enabled_row), ("mode", mode_row), ("scale", scale_row),
                           ("transform", orient_row), ("position", pos_row), ("vrr", vrr_row),
                           ("mirror", mirror_row), ("hdr", hdr_row)):
            row.set_name(f"sm-{output}-{field}")
        group.add(hdr_row)

        dependent_rows = (mode_row, scale_row, orient_row, pos_row, vrr_row, mirror_row, hdr_row)

        def _sync_enabled(*_args) -> None:
            active = enabled_row.get_active()
            for r in dependent_rows:
                r.set_sensitive(active)

        _sync_enabled()
        enabled_row.connect("notify::active", _sync_enabled)

        # Apply row
        apply_row = Adw.ActionRow(
            title=_("Apply changes"),
            subtitle=_("Changes revert automatically after 15 seconds unless confirmed."),
        )
        apply_btn = Gtk.Button(label=_("Apply"), css_classes=["suggested-action"], valign=Gtk.Align.CENTER)
        apply_row.add_suffix(apply_btn)
        group.add(apply_row)

        def _on_apply(*_args) -> None:
            if self._display_applying:
                return
            is_enabled = bool(enabled_row.get_active())
            cfg: dict = {"enabled": is_enabled}
            if is_enabled:
                m_idx = mode_row.get_selected()
                if 0 <= m_idx < len(mode_values):
                    cfg["mode"] = mode_values[m_idx]
                s_idx = scale_row.get_selected()
                if 0 <= s_idx < len(scale_values):
                    cfg["scale"] = scale_values[s_idx]
                o_idx = orient_row.get_selected()
                if 0 <= o_idx < len(orient_values):
                    cfg["transform"] = orient_values[o_idx]
                p_idx = pos_row.get_selected()
                if 0 <= p_idx < len(pos_values):
                    cfg["position"] = pos_values[p_idx]
                v_idx = vrr_row.get_selected()
                if 0 <= v_idx < len(vrr_values):
                    cfg["vrr"] = vrr_values[v_idx]
                mir_idx = mirror_row.get_selected()
                if 0 <= mir_idx < len(mirror_values) and mirror_values[mir_idx]:
                    cfg["mirror"] = mirror_values[mir_idx]
                cfg["hdr"] = bool(hdr_row.get_active())

            apply_btn.set_sensitive(False)
            self._display_applying = True

            def _worker():
                # The revert data (this output's entry before the change) is captured inside the
                # same locked read-modify-write as the change itself.
                ok, msg, revert = hypr_core.apply_monitor_revertible(output, cfg)
                return {"ok": ok, "msg": msg, "revert": revert}

            def _done(res):
                apply_btn.set_sensitive(True)
                if not isinstance(res, dict) or not res.get("ok"):
                    self._display_applying = False
                    err = res.get("msg") or res.get("error") if isinstance(res, dict) else ""
                    self.app.toast(err or _("Could not apply display settings."))
                    self._finish_deferred_close()
                    return
                self._confirm_display_settings(res["revert"])

            run_async(self.app, _worker, _done, busy_text=_("Applying display settings…"))

        apply_btn.connect("clicked", _on_apply)
        return group

    def _confirm_display_settings(self, revert: dict) -> None:
        remaining = [_DISPLAY_REVERT_SECONDS]
        resolved = [False]
        timer_id = [0]
        hypr_core.cancel_revert_watchdog(self._display_watchdog)
        self._display_watchdog = hypr_core.schedule_revert_watchdog(revert, _DISPLAY_REVERT_SECONDS + 3)
        if self._display_watchdog is None:
            def _revert_done(res):
                self._display_applying = False
                ok, msg = _unpack_result(res)
                self.app.toast(
                    _("Display settings reverted.") if ok else (msg or _("Could not revert display settings."))
                )
                self.refresh("displays")
                self._finish_deferred_close()

            run_async(
                self.app,
                lambda: hypr_core.revert_monitor(revert),
                _revert_done,
                busy_text=_("Reverting display settings…"),
            )
            return

        dialog = Adw.AlertDialog(
            heading=_("Keep these display settings?"),
            body=escape(_("Reverting in {0} seconds if not confirmed.").format(remaining[0])),
        )
        dialog.add_response("revert", _("Revert"))
        dialog.add_response("keep", _("Keep"))
        dialog.set_response_appearance("keep", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("revert")
        dialog.set_close_response("revert")

        def _stop_watchdog() -> None:
            proc, self._display_watchdog = self._display_watchdog, None
            hypr_core.cancel_revert_watchdog(proc)

        def _stop_timer() -> None:
            if timer_id[0]:
                try:
                    GLib.source_remove(timer_id[0])
                except Exception:  # noqa: BLE001
                    pass
                timer_id[0] = 0

        def _do_revert() -> None:
            self._pending_display_revert = None

            def _done(res):
                _stop_watchdog()
                self._display_applying = False
                ok, msg = _unpack_result(res)
                if ok:
                    self.app.toast(_("Display settings reverted."))
                else:
                    self.app.toast(msg or _("Could not revert display settings."))
                self.refresh("displays")
                self._finish_deferred_close()

            run_async(
                self.app,
                lambda: hypr_core.revert_monitor(revert),
                _done,
                busy_text=_("Reverting display settings…"),
            )

        if self._close_after_display_revert:
            _do_revert()
            return

        def _on_response(_dlg, response: str) -> None:
            if resolved[0]:
                return
            resolved[0] = True
            self._pending_display_revert = None
            _stop_timer()
            if response == "keep" and not self._close_after_display_revert:
                _stop_watchdog()
                self._display_applying = False
                self.app.toast(_("Display settings kept."))
                self.refresh("displays")
            else:
                _do_revert()

        def _force_revert() -> None:
            if resolved[0]:
                return
            resolved[0] = True
            self._pending_display_revert = None
            _stop_timer()
            dialog.force_close()
            _do_revert()

        def _on_tick() -> bool:
            if resolved[0]:
                timer_id[0] = 0
                return False
            remaining[0] -= 1
            if remaining[0] <= 0:
                resolved[0] = True
                self._pending_display_revert = None
                timer_id[0] = 0
                dialog.force_close()
                _do_revert()
                return False
            dialog.set_body(escape(_("Reverting in {0} seconds if not confirmed.").format(remaining[0])))
            return True

        self._pending_display_revert = _force_revert
        dialog.connect("response", _on_response)
        timer_id[0] = GLib.timeout_add_seconds(1, _on_tick)
        dialog.present(self.app.window)

    # --- 2. Sound --------------------------------------------------------------------------------

    def _build_sound_page(self, stack: Gtk.Stack) -> None:
        header = make_header_row(
            _("Manage audio output, input, application volumes, and hardware profiles."),
            lambda: self.refresh("sound"),
        )
        self._add_page(stack, "sound", header)

    def _make_volume_controls(
        self,
        *,
        volume: int,
        muted: bool,
        max_volume: int,
        icon_on: str,
        icon_off: str,
        on_volume,
        on_mute,
    ) -> tuple[Gtk.Box, Gtk.Scale, Gtk.Adjustment]:
        controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)

        mute_btn = Gtk.ToggleButton(
            icon_name=icon_off if muted else icon_on,
            active=muted,
            css_classes=["flat"],
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Unmute") if muted else _("Mute"),
        )

        adj = Gtk.Adjustment(
            value=max(0, min(max_volume, int(volume))),
            lower=0,
            upper=max_volume,
            step_increment=1,
            page_increment=5,
        )
        scale = Gtk.Scale(
            orientation=Gtk.Orientation.HORIZONTAL,
            adjustment=adj,
            draw_value=False,
            valign=Gtk.Align.CENTER,
            width_request=200,
        )
        if max_volume > 100:
            scale.add_mark(100, Gtk.PositionType.BOTTOM, None)

        pct_label = label(f"{int(round(adj.get_value()))}%", ("sm-dim",), xalign=1.0)
        pct_label.set_width_chars(5)
        pct_label.set_valign(Gtk.Align.CENTER)

        def _on_mute_toggled(btn: Gtk.ToggleButton) -> None:
            is_muted = btn.get_active()
            btn.set_icon_name(icon_off if is_muted else icon_on)
            btn.set_tooltip_text(_("Unmute") if is_muted else _("Mute"))
            on_mute(is_muted)

        def _on_value_changed(sc: Gtk.Scale) -> None:
            pct = int(round(sc.get_value()))
            pct_label.set_text(f"{pct}%")
            on_volume(pct)

        mute_btn.connect("toggled", _on_mute_toggled)
        scale.connect("value-changed", _on_value_changed)

        controls.append(mute_btn)
        controls.append(scale)
        controls.append(pct_label)
        return controls, scale, adj

    def _load_sound(self, gen: int) -> None:
        self._cancel_sound_timers()
        box = self._content["sound"]
        clear(box)
        box.append(_loading_group(_("Loading audio settings…")))

        def _done(data):
            if gen != self._gen["sound"]:
                return
            clear(box)
            if not isinstance(data, dict) or not data.get("ok"):
                err = data.get("error") if isinstance(data, dict) else ""
                box.append(_note_group(
                    "",
                    _("Could not load audio settings"),
                    str(err or _("Audio service did not respond.")),
                ))
                return

            box.append(self._build_sound_output_group(data))
            box.append(self._build_sound_input_group(data))
            box.append(self._build_sound_streams_group(data))
            box.append(self._build_sound_cards_group(data))

        run_async(self.app, system_core.read_sound, _done)

    def _build_sound_output_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Output"))
        sinks = sorted(data.get("sinks") or [], key=lambda d: not d.get("active"))
        if not sinks:
            row = Adw.ActionRow(title=_("No output devices found."))
            row.add_css_class("sm-dim")
            group.add(row)
            return group

        active_idx = next((i for i, s in enumerate(sinks) if s.get("active")), 0)
        active_sink = sinks[active_idx]
        sink_name = active_sink["name"]

        dev_row = _combo_row(
            _("Output device"),
            [str(s.get("description") or s.get("name") or "") for s in sinks],
            active_idx,
            use_subtitle=True,
        )

        dev_row.set_name("sm-output")
        sample = "/usr/share/sounds/freedesktop/stereo/audio-test-signal.oga"
        if shutil.which("pw-play") and os.path.isfile(sample):
            test = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text=_("Test speakers"))

            def play(*_args):
                test.set_sensitive(False)

                def done(result):
                    test.set_sensitive(True)
                    if not getattr(result, "ok", False):
                        self.app.toast(_("Unavailable"))
                run_async(self.app, lambda: core.run(["pw-play", "--target", sink_name, sample], timeout=8), done)
            test.connect("clicked", play)
            group.set_header_suffix(test)

        def _on_sink_selected(row: Adw.ComboRow, _pspec) -> None:
            idx = row.get_selected()
            if not (0 <= idx < len(sinks)):
                return
            chosen = sinks[idx]["name"]
            if chosen == sink_name:
                return

            def _after(res):
                ok, err = _unpack_result(res)
                if not ok:
                    self.app.toast(err or _("Could not switch output device."))
                self.refresh("sound")

            run_async(self.app, lambda: system_core.set_default_sink(chosen), _after)

        dev_row.connect("notify::selected", _on_sink_selected)
        group.add(dev_row)

        amp_active = self._sound_amplification or int(active_sink.get("volume") or 0) > 100
        self._sound_amplification = amp_active
        max_vol = 150 if amp_active else 100

        vol_row = Adw.ActionRow(title=_("Volume"))
        controls, scale, adj = self._make_volume_controls(
            volume=int(active_sink.get("volume") or 0),
            muted=bool(active_sink.get("muted")),
            max_volume=max_vol,
            icon_on="audio-volume-high-symbolic",
            icon_off="audio-volume-muted-symbolic",
            on_volume=lambda pct, n=sink_name: self._schedule_volume(
                f"sink:{n}", lambda: system_core.set_sink_volume(n, pct)
            ),
            on_mute=lambda m, n=sink_name: run_async(
                self.app,
                lambda: system_core.set_sink_mute(n, m),
                lambda r: self.app.toast(_unpack_result(r)[1] or _("Could not change mute state."))
                if not _unpack_result(r)[0] else None,
            ),
        )
        vol_row.add_suffix(controls)
        group.add(vol_row)

        amp_row = Adw.SwitchRow(
            title=_("Amplification"),
            subtitle=_("Allow output volume above 100% (up to 150%)"),
            active=amp_active,
        )

        def _on_amp_changed(row: Adw.SwitchRow, _pspec) -> None:
            enabled = row.get_active()
            self._sound_amplification = enabled
            if enabled:
                adj.set_upper(150)
                scale.clear_marks()
                scale.add_mark(100, Gtk.PositionType.BOTTOM, None)
            else:
                scale.clear_marks()
                if adj.get_value() > 100:
                    scale.set_value(100)
                adj.set_upper(100)

        amp_row.connect("notify::active", _on_amp_changed)
        group.add(amp_row)
        return group

    def _build_sound_input_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Input"))
        sources = sorted(data.get("sources") or [], key=lambda d: not d.get("active"))
        if not sources:
            row = Adw.ActionRow(title=_("No input devices found."))
            row.add_css_class("sm-dim")
            group.add(row)
            return group

        active_idx = next((i for i, s in enumerate(sources) if s.get("active")), 0)
        active_source = sources[active_idx]
        src_name = active_source["name"]

        dev_row = _combo_row(
            _("Input device"),
            [str(s.get("description") or s.get("name") or "") for s in sources],
            active_idx,
            use_subtitle=True,
        )

        def _on_source_selected(row: Adw.ComboRow, _pspec) -> None:
            idx = row.get_selected()
            if not (0 <= idx < len(sources)):
                return
            chosen = sources[idx]["name"]
            if chosen == src_name:
                return

            def _after(res):
                ok, err = _unpack_result(res)
                if not ok:
                    self.app.toast(err or _("Could not switch input device."))
                self.refresh("sound")

            run_async(self.app, lambda: system_core.set_default_source(chosen), _after)

        dev_row.connect("notify::selected", _on_source_selected)
        group.add(dev_row)

        vol_row = Adw.ActionRow(title=_("Volume"))
        controls, _scale, _adj = self._make_volume_controls(
            volume=int(active_source.get("volume") or 0),
            muted=bool(active_source.get("muted")),
            max_volume=150,
            icon_on="audio-input-microphone-symbolic",
            icon_off="microphone-sensitivity-muted-symbolic",
            on_volume=lambda pct, n=src_name: self._schedule_volume(
                f"source:{n}", lambda: system_core.set_source_volume(n, pct)
            ),
            on_mute=lambda m, n=src_name: run_async(
                self.app,
                lambda: system_core.set_source_mute(n, m),
                lambda r: self.app.toast(_unpack_result(r)[1] or _("Could not change mute state."))
                if not _unpack_result(r)[0] else None,
            ),
        )
        vol_row.add_suffix(controls)
        group.add(vol_row)
        return group

    def _build_sound_streams_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Applications"))
        streams = data.get("streams") or []
        if not streams:
            row = Adw.ActionRow(title=_("No apps are playing audio."))
            row.add_css_class("sm-dim")
            group.add(row)
            return group

        for stream in streams:
            stream_id = int(stream["id"])
            app_name = str(stream.get("app") or "")
            media_name = str(stream.get("name") or "")
            row = Adw.ActionRow(title=escape(app_name or media_name))
            if media_name and media_name != app_name:
                row.set_subtitle(escape(media_name))
            controls, _scale, _adj = self._make_volume_controls(
                volume=int(stream.get("volume") or 0),
                muted=bool(stream.get("muted")),
                max_volume=150,
                icon_on="audio-volume-high-symbolic",
                icon_off="audio-volume-muted-symbolic",
                on_volume=lambda pct, sid=stream_id: self._schedule_volume(
                    f"stream:{sid}", lambda: system_core.set_stream_volume(sid, pct)
                ),
                on_mute=lambda m, sid=stream_id: run_async(
                    self.app,
                    lambda: system_core.set_stream_mute(sid, m),
                    lambda r: self.app.toast(_unpack_result(r)[1] or _("Could not change mute state."))
                    if not _unpack_result(r)[0] else None,
                ),
            )
            row.add_suffix(controls)
            group.add(row)
        return group

    def _build_sound_cards_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Hardware profiles"))
        cards = [c for c in (data.get("cards") or []) if c.get("profiles")]
        if not cards:
            row = Adw.ActionRow(title=_("No audio hardware profiles available."))
            row.add_css_class("sm-dim")
            group.add(row)
            return group

        for card in cards:
            card_name = str(card["name"])
            profiles = card["profiles"]
            active_prof = str(card.get("active_profile") or "")
            sel_idx = next((i for i, p in enumerate(profiles) if p["name"] == active_prof), 0)
            row = _combo_row(
                str(card.get("description") or card_name),
                [str(p.get("description") or p.get("name") or "") for p in profiles],
                sel_idx,
                use_subtitle=True,
            )

            def _on_profile_selected(
                combo: Adw.ComboRow,
                _pspec,
                cname=card_name,
                profs=profiles,
                cur=active_prof,
            ) -> None:
                idx = combo.get_selected()
                if not (0 <= idx < len(profs)):
                    return
                chosen = profs[idx]["name"]
                if chosen == cur:
                    return

                def _after(res):
                    ok, err = _unpack_result(res)
                    if not ok:
                        self.app.toast(err or _("Could not switch audio profile."))
                    self.refresh("sound")

                run_async(
                    self.app,
                    lambda: system_core.set_card_profile(cname, chosen),
                    _after,
                    busy_text=_("Switching audio profile…"),
                )

            row.connect("notify::selected", _on_profile_selected)
            group.add(row)
        return group

    # --- 3. Bluetooth ----------------------------------------------------------------------------

    def _build_bluetooth_page(self, stack: Gtk.Stack) -> None:
        scan_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self._bt_scan_spinner = Gtk.Spinner(visible=False, valign=Gtk.Align.CENTER)
        self._bt_scan_label = Gtk.Label(label=_("Scan for devices"))
        scan_box.append(self._bt_scan_spinner)
        scan_box.append(self._bt_scan_label)

        self._bt_scan_btn = Gtk.Button(child=scan_box, valign=Gtk.Align.CENTER, sensitive=False)
        self._bt_scan_btn.set_name("sm-bt-scan")
        self._bt_scan_btn.connect("clicked", lambda *_: self._start_bt_scan())

        header = make_header_row(
            _("Pair, connect, and manage Bluetooth devices."),
            lambda: self.refresh("bluetooth"),
            extra_widgets=(self._bt_scan_btn,),
        )
        self._add_page(stack, "bluetooth", header)

    def _sync_bt_scan_button(self) -> None:
        if self._bt_scan_btn is None or self._bt_scan_spinner is None or self._bt_scan_label is None:
            return
        if self._bt_scanning:
            self._bt_scan_spinner.set_visible(True)
            self._bt_scan_spinner.start()
            self._bt_scan_label.set_text(_("Scanning…"))
            self._bt_scan_btn.set_sensitive(False)
        else:
            self._bt_scan_spinner.stop()
            self._bt_scan_spinner.set_visible(False)
            self._bt_scan_label.set_text(_("Scan for devices"))
            self._bt_scan_btn.set_sensitive(self._bt_powered)

    def _start_bt_scan(self) -> None:
        if self._bt_scanning or not self._bt_powered:
            return
        return_focus = self._bt_scan_btn.has_focus()
        self._bt_scanning = True
        self._sync_bt_scan_button()
        self._render_bt_nearby()

        def _done(res):
            self._bt_scanning = False
            self._bt_scanned_once = True
            self._sync_bt_scan_button()
            if return_focus and self.app.current_page() == "bluetooth" and not self.app.window.get_focus():
                self._bt_scan_btn.grab_focus()
            if not isinstance(res, dict) or not res.get("ok"):
                err = res.get("error") if isinstance(res, dict) else ""
                self.app.toast(err or _("Bluetooth scan failed."))
            else:
                self._bt_nearby = list(res.get("devices") or [])
                if not self._bt_nearby:
                    self.app.toast(_("No nearby devices found."))
            self._render_bt_nearby()

        run_async(self.app, lambda: system_core.bt_scan(6), _done)

    def _load_bluetooth(self, gen: int) -> None:
        box = self._content["bluetooth"]
        clear(box)
        self._bt_nearby_box = None
        box.append(_loading_group(_("Loading Bluetooth…")))

        def _done(data):
            if gen != self._gen["bluetooth"]:
                return
            clear(box)
            if not isinstance(data, dict) or not data.get("ok"):
                self._bt_powered = False
                self._sync_bt_scan_button()
                err = data.get("error") if isinstance(data, dict) else ""
                box.append(_note_group(
                    "",
                    _("Could not load Bluetooth"),
                    str(err or _("Bluetooth service did not respond.")),
                ))
                return

            available = bool(data.get("available"))
            powered = bool(data.get("powered")) if available else False
            self._bt_powered = powered
            if not powered:
                self._bt_nearby = []
                self._bt_scanned_once = False
            self._sync_bt_scan_button()

            # Adapter group
            adapter_group = Adw.PreferencesGroup(title=_("Adapter"))
            if not available:
                row = Adw.ActionRow(title=_("No Bluetooth adapter found."))
                row.add_css_class("sm-dim")
                adapter_group.add(row)
                box.append(adapter_group)
                return

            adapter_name = str(data.get("adapter") or "")
            power_row = Adw.SwitchRow(title=_("Bluetooth"), active=powered)
            if adapter_name:
                power_row.set_subtitle(escape(adapter_name))

            def _on_power_toggled(row: Adw.SwitchRow, _pspec) -> None:
                want_on = row.get_active()
                row.set_sensitive(False)

                def _after(res):
                    ok, err = _unpack_result(res)
                    if not ok:
                        self.app.toast(err or _("Could not change Bluetooth power."))
                    self.refresh("bluetooth")

                run_async(
                    self.app,
                    lambda: system_core.bt_power(want_on),
                    _after,
                    busy_text=_("Updating Bluetooth…"),
                )

            power_row.connect("notify::active", _on_power_toggled)
            adapter_group.add(power_row)
            box.append(adapter_group)

            # Paired devices group
            paired_group = Adw.PreferencesGroup(title=_("Paired devices"))
            paired = sorted(data.get("paired") or [], key=lambda d: not d.get("connected"))
            if not paired:
                row = Adw.ActionRow(title=_("No paired devices."))
                row.add_css_class("sm-dim")
                paired_group.add(row)
            else:
                for dev in paired:
                    paired_group.add(self._build_bt_paired_row(dev, powered))
            box.append(paired_group)

            # Nearby devices container
            nearby_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self._bt_nearby_box = nearby_box
            box.append(nearby_box)
            self._render_bt_nearby()

        run_async(self.app, system_core.read_bluetooth, _done)

    def _build_bt_paired_row(self, dev: dict, powered: bool) -> Adw.ActionRow:
        mac = str(dev.get("mac") or "")
        name = str(dev.get("name") or mac)
        connected = bool(dev.get("connected"))
        battery = dev.get("battery")

        status = _("Connected") if connected else _("Disconnected")
        if battery is not None:
            subtitle = f"{status} · {_('Battery {0}%').format(battery)}"
        else:
            subtitle = status

        row = Adw.ActionRow(title=escape(name), subtitle=escape(subtitle))

        toggle_btn = Gtk.Button(
            label=_("Disconnect") if connected else _("Connect"),
            valign=Gtk.Align.CENTER,
            sensitive=powered,
        )
        if not connected:
            toggle_btn.add_css_class("suggested-action")

        def _on_toggle(*_args) -> None:
            toggle_btn.set_sensitive(False)
            if connected:
                worker = lambda: system_core.bt_disconnect(mac)  # noqa: E731
                busy = _("Disconnecting {0}…").format(name)
                ok_msg = _("Disconnected {0}.").format(name)
                fail_msg = _("Could not disconnect {0}.").format(name)
            else:
                worker = lambda: system_core.bt_connect(mac)  # noqa: E731
                busy = _("Connecting {0}…").format(name)
                ok_msg = _("Connected {0}.").format(name)
                fail_msg = _("Could not connect {0}.").format(name)

            def _after(res):
                ok, err = _unpack_result(res)
                self.app.toast(ok_msg if ok else (err or fail_msg))
                self.refresh("bluetooth")

            run_async(self.app, worker, _after, busy_text=busy)

        toggle_btn.connect("clicked", _on_toggle)
        row.add_suffix(toggle_btn)

        menu = Gtk.MenuButton(icon_name="view-more-symbolic", tooltip_text=_("Actions"),
                              css_classes=["flat"], valign=Gtk.Align.CENTER)
        popover = Gtk.Popover()
        forget = Gtk.Button(label=_("Forget device"), css_classes=["flat"])
        forget.connect("clicked", lambda *_: (popover.popdown(), self._confirm_bt_forget(mac, name)))
        popover.set_child(forget)
        menu.set_popover(popover)
        row.add_suffix(menu)
        return row

    def _confirm_bt_forget(self, mac: str, name: str) -> None:
        dialog = Adw.AlertDialog(
            heading=escape(_("Forget {0}?").format(name)),
            body=escape(_("You will need to pair {0} again to reconnect.").format(name)),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("forget", _("Forget"))
        dialog.set_response_appearance("forget", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def _on_response(_dlg, response: str) -> None:
            if response != "forget":
                return

            def _after(res):
                ok, err = _unpack_result(res)
                if ok:
                    self.app.toast(_("Forgot {0}.").format(name))
                else:
                    self.app.toast(err or _("Could not forget {0}.").format(name))
                self.refresh("bluetooth")

            run_async(
                self.app,
                lambda: system_core.bt_forget(mac),
                _after,
                busy_text=_("Forgetting {0}…").format(name),
            )

        dialog.connect("response", _on_response)
        dialog.present(self.app.window)

    def _render_bt_nearby(self) -> None:
        container = self._bt_nearby_box
        if container is None:
            return
        clear(container)
        if not self._bt_powered:
            return

        group = Adw.PreferencesGroup(title=_("Nearby devices"))
        if self._bt_scanning:
            row = Adw.ActionRow(title=_("Scanning for nearby devices…"))
            row.add_prefix(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
            group.add(row)
        elif not self._bt_nearby:
            msg = _("No nearby devices found.") if self._bt_scanned_once else _("Click Scan for devices to search nearby.")
            row = Adw.ActionRow(title=msg)
            row.add_css_class("sm-dim")
            group.add(row)
        else:
            for dev in self._bt_nearby:
                mac = str(dev.get("mac") or "")
                name = str(dev.get("name") or mac)
                row = Adw.ActionRow(title=escape(name), subtitle=escape(mac))
                pair_btn = Gtk.Button(
                    label=_("Pair"),
                    css_classes=["suggested-action"],
                    valign=Gtk.Align.CENTER,
                )

                def _on_pair(_btn, m=mac, n=name) -> None:
                    _btn.set_sensitive(False)

                    def _after(res):
                        ok, err = _unpack_result(res)
                        if ok:
                            self._bt_nearby = [d for d in self._bt_nearby if d.get("mac") != m]
                            self.app.toast(_("Paired {0}.").format(n))
                            self.refresh("bluetooth")
                        else:
                            _btn.set_sensitive(True)
                            self.app.toast(err or _("Could not pair {0}.").format(n))

                    run_async(
                        self.app,
                        lambda: system_core.bt_pair(m),
                        _after,
                        busy_text=_("Pairing {0}…").format(n),
                    )

                pair_btn.connect("clicked", _on_pair)
                row.add_suffix(pair_btn)
                group.add(row)

        container.append(group)

    # --- 4. Power --------------------------------------------------------------------------------

    def _build_power_page(self, stack: Gtk.Stack) -> None:
        header = make_header_row(
            _("Choose a power mode and set when the screensaver starts and the screen locks."),
            lambda: self.refresh("power"),
        )
        self._add_page(stack, "power", header)

    def _load_power(self, gen: int) -> None:
        box = self._content["power"]
        clear(box)
        box.append(_loading_group(_("Loading power settings…")))

        def _done(data):
            if gen != self._gen["power"]:
                return
            clear(box)
            if not isinstance(data, dict):
                box.append(_note_group("", _("Could not load power settings.")))
                return

            batteries = data.get("batteries", [])
            for index, battery in enumerate(batteries, 1):
                title = _("Battery") if len(batteries) == 1 else f"{_('Battery')} {index}"
                group = Adw.PreferencesGroup(title=title)
                for key, label in (("charge", _("Current charge")), ("health", _("Battery health")),
                                   ("cycles", _("Charge cycles"))):
                    if key in battery:
                        row = Adw.ActionRow(title=label)
                        if key == "health":
                            row.set_subtitle(_("Full capacity compared with a new battery"))
                        unit = "" if key == "cycles" else "%"
                        row.add_suffix(Gtk.Label(label=f"{battery[key]}{unit}"))
                        group.add(row)
                box.append(group)
            box.append(self._build_power_mode_group(data))
            box.append(self._build_idle_timers_group(data))

        run_async(self.app, system_core.read_power, _done)

    def _build_power_mode_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Power mode"))
        profiles = list(data.get("profiles") or [])
        active = str(data.get("active_profile") or "")

        if not data.get("profiles_available") or not profiles:
            row = Adw.ActionRow(
                title=_("Power profiles unavailable"),
                subtitle=_("Install or start power-profiles-daemon to switch power modes."),
            )
            row.add_css_class("sm-dim")
            group.add(row)
            return group

        profile_meta = [
            ("power-saver", _("Power saver"), _("Reduces performance to extend battery life.")),
            ("balanced", _("Balanced"), _("Standard performance and power usage.")),
            ("performance", _("Performance"), _("Higher performance and power usage.")),
        ]
        first_radio: Gtk.CheckButton | None = None
        current_active = [active]

        for key, title, subtitle in profile_meta:
            if key not in profiles:
                continue
            radio = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            if first_radio is None:
                first_radio = radio
            else:
                radio.set_group(first_radio)
            radio.set_active(key == active)

            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
            row.add_prefix(radio)
            row.set_activatable_widget(radio)

            def _on_toggled(btn: Gtk.CheckButton, pkey=key, ptitle=title) -> None:
                if not btn.get_active() or pkey == current_active[0]:
                    return

                def _after(res):
                    ok, err = _unpack_result(res)
                    if ok:
                        current_active[0] = pkey
                        self.app.toast(_("Power mode set to {0}.").format(ptitle))
                    else:
                        self.app.toast(err or _("Could not switch power mode."))
                        self.refresh("power")

                run_async(
                    self.app,
                    lambda: system_core.set_power_profile(pkey),
                    _after,
                    busy_text=_("Switching power mode…"),
                )

            radio.connect("toggled", _on_toggled)
            if key == active:
                row.set_name("sm-power-profile")
            group.add(row)

        return group

    def _build_idle_timers_group(self, data: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=escape(_("Idle & screen timers")))
        idle_path = str(data.get("idle_path") or "~/.config/omarchy/shell.json")
        if not data.get("idle_available"):
            row = Adw.ActionRow(
                title=_("Idle configuration not found"),
                subtitle=escape(idle_path),
            )
            row.add_css_class("sm-dim")
            group.add(row)
            return group

        group.set_description(escape(idle_path))
        idle = data.get("idle") if isinstance(data.get("idle"), dict) else {}

        awake_row = Adw.SwitchRow(
            title=_("Stay awake"),
            subtitle=_("No screensaver and no lock while this is on, like the idle toggle in the bar."),
            active=bool(data.get("stay_awake")),
        )
        awake_busy = [False]

        def _on_awake(row: Adw.SwitchRow, _pspec) -> None:
            if awake_busy[0]:
                return
            want = row.get_active()

            def _after(res):
                ok, err = _unpack_result(res)
                if not ok:
                    self.app.toast(err or _("Could not switch Stay awake."))
                    awake_busy[0] = True
                    row.set_active(not want)
                    awake_busy[0] = False

            run_async(self.app, lambda: system_core.set_stay_awake(want), _after)

        awake_row.connect("notify::active", _on_awake)
        awake_row.set_name("sm-idle")
        group.add(awake_row)

        def _make_spin(title: str, seconds) -> Adw.SpinRow:
            value = seconds if isinstance(seconds, int) and not isinstance(seconds, bool) else 0
            adj = Gtk.Adjustment(
                value=max(0, min(value, system_core.MAX_IDLE_SECONDS)),
                lower=0,
                upper=system_core.MAX_IDLE_SECONDS,
                step_increment=30,
                page_increment=60,
            )
            row = Adw.SpinRow(title=title, adjustment=adj, digits=0, numeric=True)

            def _describe(*_args) -> None:
                row.set_subtitle(_describe_idle_seconds(int(round(row.get_value()))))

            row.connect("notify::value", _describe)
            _describe()
            guard_text_fields(row, self.app)
            return row

        screensaver_row = _make_spin(_("Screensaver after (seconds)"), idle.get("screensaver"))
        lock_row = _make_spin(_("Lock screen after (seconds)"), idle.get("lock"))
        group.add(screensaver_row)
        group.add(lock_row)

        def next_action(*args):
            events = [(int(r.get_value()), title) for r, title in
                      ((screensaver_row, _("Screensaver")), (lock_row, _("Lock screen"))) if r.get_value()]
            if awake_row.get_active() or not events:
                group.set_description(escape(_("Stay awake") if awake_row.get_active() else _("Disabled")))
            else:
                delay, action = min(events)
                group.set_description(escape(f"{action} · {_describe_idle_seconds(delay)}"))
        for row in (screensaver_row, lock_row):
            row.connect("notify::value", next_action)
        awake_row.connect("notify::active", next_action)
        next_action()

        apply_row = Adw.ActionRow(
            title=_("Save idle timers"),
            subtitle=_("Writes both timers to shell.json; the shell uses them right away."),
        )
        apply_btn = Gtk.Button(
            label=_("Apply"),
            css_classes=["suggested-action"],
            valign=Gtk.Align.CENTER,
        )
        apply_row.add_suffix(apply_btn)
        group.add(apply_row)

        def _on_apply(*_args) -> None:
            screensaver_s = int(round(screensaver_row.get_value()))
            lock_s = int(round(lock_row.get_value()))
            apply_btn.set_sensitive(False)

            def _after(res):
                apply_btn.set_sensitive(True)
                ok, err = _unpack_result(res)
                if ok:
                    self.app.toast(_("Idle timers saved."))
                    self.refresh("power")
                else:
                    self.app.toast(err or _("Could not save idle timers."))

            run_async(
                self.app,
                lambda: system_core.save_idle_timeouts(screensaver_s, lock_s),
                _after,
                busy_text=_("Saving idle timers…"),
            )

        apply_btn.connect("clicked", _on_apply)
        return group

    # --- 5. About --------------------------------------------------------------------------------

    def _build_about_page(self, stack: Gtk.Stack) -> None:
        copy_btn = symbol_button("edit-copy-symbolic", _("Copy details…"))
        copy_btn.connect("clicked", lambda *_: self._copy_all_about())
        header = make_header_row(
            _("Hardware and software details for this machine. Click any row to copy its value."),
            lambda: self.refresh("about"),
            extra_widgets=(copy_btn,),
        )
        self._add_page(stack, "about", header)

    def _copy_all_about(self) -> None:
        if not self._about_rows:
            self.app.toast(_("Nothing to copy."))
            return
        text = "\n".join(f"{lbl}: {val}" for lbl, val in self._about_rows if lbl != _("Hostname"))

        def copy():
            self.app.toast(_("Copied system details.") if copy_to_clipboard(text)
                           else _("Could not access clipboard."))
        self.app.confirm(_("System details without hostname"), text, _("Copy"), copy)

    def _about_label_map(self) -> dict[str, str]:
        return {
            "hostname": _("Hostname"),
            "model": _("Hardware model"),
            "cpu": _("Processor"),
            "memory": _("Memory"),
            "graphics": _("Graphics"),
            "disk": _("System filesystem"),
            "os": _("Operating system"),
            "omarchy": _("Omarchy"),
            "hyprland": _("Hyprland"),
            "kernel": _("Kernel"),
            "arch": _("Architecture"),
            "desktop": _("Desktop"),
            "session": _("Session"),
        }

    def _load_about(self, gen: int) -> None:
        box = self._content["about"]
        clear(box)
        self._about_rows = []
        box.append(_loading_group(_("Loading system information…")))

        def _done(data):
            if gen != self._gen["about"]:
                return
            clear(box)
            rows = data.get("rows") if isinstance(data, dict) else []
            group = Adw.PreferencesGroup(title=_("System"))
            if not rows:
                row = Adw.ActionRow(title=_("No system information available."))
                row.add_css_class("sm-dim")
                group.add(row)
                box.append(group)
                return

            label_map = self._about_label_map()
            collected: list[tuple[str, str]] = []
            for item in rows:
                key = str(item.get("key") or "")
                lbl = label_map.get(key, str(item.get("label") or key))
                val = str(item.get("value") or "")
                collected.append((lbl, val))

                row = Adw.ActionRow(
                    title=escape(lbl),
                    subtitle=escape(val),
                    activatable=True,
                )
                icon = Gtk.Image.new_from_icon_name("edit-copy-symbolic")
                icon.add_css_class("sm-dim")
                icon.set_valign(Gtk.Align.CENTER)
                row.add_suffix(icon)

                def _on_activated(_r, label_text=lbl, value_text=val) -> None:
                    if copy_to_clipboard(value_text):
                        self.app.toast(_("Copied {0}").format(label_text))
                    else:
                        self.app.toast(_("Could not access clipboard."))

                row.connect("activated", _on_activated)
                group.add(row)

            self._about_rows = collected
            box.append(group)

        run_async(self.app, system_core.read_about, _done)

    # ------------------------------------------------------------------ Storage & System overview

    _SEGMENT_PALETTE = (
        (0.24, 0.58, 0.92),  # Blue #3D94EB
        (0.22, 0.70, 0.58),  # Teal #38B294
        (0.56, 0.45, 0.88),  # Purple #8F73E0
        (0.35, 0.65, 0.82),  # Sky #59A6D1
        (0.88, 0.54, 0.31),  # Coral #E08A4F
    )

    _STORAGE_CSS = """
    .partition-overview {
        background-color: alpha(@card_fg_color, 0.045);
        border: 1px solid alpha(@borders, 0.7);
        border-radius: 10px;
        padding: 10px 12px;
        margin: 0 12px 10px 12px;
    }
    .partition-badge {
        background-color: alpha(@card_fg_color, 0.09);
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 0.82em;
        font-weight: 600;
    }
    .partition-mount-chip {
        background-color: alpha(@card_fg_color, 0.06);
        border: 1px solid transparent;
        border-radius: 5px;
        padding: 1px 7px;
        min-height: 0;
        min-width: 0;
        font-size: 0.82em;
    }
    .partition-mount-chip.active {
        background-color: alpha(@accent_bg_color, 0.22);
        border-color: alpha(@accent_bg_color, 0.7);
        font-weight: 600;
    }
    .partition-row-selected {
        background-color: alpha(@accent_bg_color, 0.13);
    }
    .sm-drive, .sm-pool { padding: 14px 16px; }
    .sm-drive:checked { background-color: alpha(@accent_bg_color, 0.06); }
    """

    def _ensure_storage_css(self) -> None:
        if getattr(self, "_storage_css_loaded", False):
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(self._STORAGE_CSS)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._storage_css_provider = provider
        self._storage_css_loaded = True

    _fmt_bytes = staticmethod(system_core._format_disk_size)

    @classmethod
    def _segment_color(cls, seg: dict, idx: int) -> tuple[float, float, float]:
        if seg.get("kind") == "unallocated":
            return (0.52, 0.54, 0.58)
        return cls._SEGMENT_PALETTE[idx % len(cls._SEGMENT_PALETTE)]

    @staticmethod
    def _segment_mountpoints(seg: dict) -> list[str]:
        raw = seg.get("mountpoints")
        if isinstance(raw, list):
            return [m for m in raw if isinstance(m, str) and m]
        single = str(seg.get("mountpoint") or "").strip()
        return [single] if single else []

    @staticmethod
    def _clean_mount_display(path: str) -> str:
        return system_core._clean_text(path, 160)

    @classmethod
    def _segment_display_name(cls, seg: dict) -> str:
        if seg.get("kind") == "unallocated":
            return _("Unallocated")
        for key in ("label", "partlabel"):
            val = str(seg.get(key) or "").strip()
            if val:
                return val
        mps = cls._segment_mountpoints(seg)
        if mps:
            return cls._clean_mount_display(mps[0])
        name = str(seg.get("name") or "").strip()
        return f"/dev/{name}" if name else _("Unmounted")

    @classmethod
    def _segment_short_label(cls, seg: dict) -> str:
        if seg.get("kind") == "unallocated":
            return _("Unallocated")
        for key in ("label", "partlabel"):
            val = str(seg.get(key) or "").strip()
            if val:
                return val
        mps = cls._segment_mountpoints(seg)
        if mps:
            return cls._clean_mount_display(mps[0])
        if seg.get("locked"):
            return "LUKS"
        fstype = str(seg.get("fstype") or "").strip()
        if fstype:
            return fstype
        return str(seg.get("name") or "")

    @staticmethod
    def _compute_segment_rects(total_width: float, drive_size: int, segments: list[dict]) -> list[tuple[int, float, float]]:
        """Return [(seg_index, left, width), ...] with minimum width redistribution."""
        if total_width <= 4 or not segments:
            return []
        valid = [(i, int(s.get("size_bytes") or 0)) for i, s in enumerate(segments) if int(s.get("size_bytes") or 0) > 0]
        if not valid:
            return []
        sum_parts = sum(sz for _, sz in valid)
        total = max(drive_size, sum_parts, 1)
        min_w = min(14.0, total_width / len(valid))
        widths = [(sz / total) * total_width for _, sz in valid]

        deficit = 0.0
        surplus = 0.0
        for i, w in enumerate(widths):
            if w < min_w:
                deficit += min_w - w
                widths[i] = min_w
            else:
                surplus += w - min_w
        if deficit > 0.0 and surplus > 0.0:
            ratio = min(1.0, deficit / surplus)
            for i, w in enumerate(widths):
                if w > min_w:
                    widths[i] = w - (w - min_w) * ratio

        rects: list[tuple[int, float, float]] = []
        x = 0.0
        for (idx, _sz), w in zip(valid, widths):
            clamped = min(w, max(0.0, total_width - x))
            rects.append((idx, x, clamped))
            x += clamped
        return rects

    @staticmethod
    def _hit_test_segment(click_x: float, rects: list[tuple[int, float, float]]) -> int | None:
        if not rects:
            return None
        for idx, left, w in rects:
            if left <= click_x <= left + w:
                return idx
        best_idx = rects[0][0]
        best_dist = abs(click_x - (rects[0][1] + rects[0][2] / 2.0))
        for idx, left, w in rects[1:]:
            d = abs(click_x - (left + w / 2.0))
            if d < best_dist:
                best_idx = idx
                best_dist = d
        return best_idx

    @classmethod
    def _effective_segments(cls, drv: dict) -> list[dict]:
        raw_segs = [s for s in (drv.get("segments") or ()) if isinstance(s, dict)]
        parts = [p for p in (drv.get("partitions") or ()) if isinstance(p, dict)]
        if raw_segs:
            out: list[dict] = []
            for i, s in enumerate(raw_segs):
                seg_id = str(s.get("id") or s.get("name") or f"seg-{i}")
                kind = str(s.get("kind") or "partition")
                if kind == "unallocated" or "fstype" in s:
                    out.append({**s, "id": seg_id, "kind": kind})
                else:
                    matching = [p for p in parts if str(p.get("segment_id") or p.get("part_name") or p.get("name") or "") == seg_id]
                    first = matching[0] if matching else {}
                    mps = [str(p.get("mountpoint") or "").strip() for p in matching if str(p.get("mountpoint") or "").strip()]
                    pct = s.get("use_pct") if s.get("use_pct") is not None else first.get("use_pct")
                    fstype = str(first.get("fstype") or "").strip()
                    enc = any(p.get("encrypted") for p in matching) or fstype == "crypto_LUKS"
                    out.append({
                        **s,
                        "id": seg_id,
                        "kind": kind,
                        "label": str(first.get("label") or ""),
                        "partlabel": str(first.get("partlabel") or ""),
                        "fstype": fstype,
                        "used_bytes": int(first.get("used_bytes") or 0) if isinstance(pct, int) else None,
                        "avail_bytes": int(first.get("avail_bytes") or 0) if isinstance(pct, int) else None,
                        "use_pct": pct,
                        "mountpoints": mps,
                        "encrypted": enc,
                        "locked": enc and fstype == "crypto_LUKS" and not mps,
                        "compress": str(first.get("compress") or ""),
                        "compressed": bool(first.get("compressed")),
                        "readonly": bool(matching) and all(p.get("readonly") for p in matching),
                        "fstab": any(p.get("fstab") for p in matching),
                    })
            return out

        # Fallback when only `partitions` is present.
        by_id: dict[str, dict] = {}
        order: list[str] = []
        for i, p in enumerate(parts):
            seg_id = str(p.get("segment_id") or p.get("part_name") or p.get("name") or f"part-{i}")
            mp = str(p.get("mountpoint") or "").strip()
            if seg_id not in by_id:
                order.append(seg_id)
                pct = p.get("use_pct")
                fstype = str(p.get("fstype") or "").strip()
                enc = bool(p.get("encrypted")) or fstype == "crypto_LUKS"
                by_id[seg_id] = {
                    "id": seg_id,
                    "kind": "partition",
                    "name": str(p.get("part_name") or p.get("name") or ""),
                    "label": str(p.get("label") or ""),
                    "partlabel": str(p.get("partlabel") or ""),
                    "fstype": fstype,
                    "size_bytes": int(p.get("size_bytes") or 0),
                    "used_bytes": int(p.get("used_bytes") or 0) if isinstance(pct, int) else None,
                    "avail_bytes": int(p.get("avail_bytes") or 0) if isinstance(pct, int) else None,
                    "use_pct": pct,
                    "mountpoints": [mp] if mp else [],
                    "encrypted": enc,
                    "locked": enc and fstype == "crypto_LUKS" and not mp,
                    "compress": str(p.get("compress") or ""),
                    "compressed": bool(p.get("compressed")),
                    "readonly": bool(p.get("readonly")),
                    "fstab": bool(p.get("fstab")),
                }
            else:
                if mp and mp not in by_id[seg_id]["mountpoints"]:
                    by_id[seg_id]["mountpoints"].append(mp)
                if p.get("fstab"):
                    by_id[seg_id]["fstab"] = True
        return [by_id[sid] for sid in order]

    def _default_segment_id(self, drive_key: object, segments: list[dict]) -> str:
        if not segments:
            return ""
        sel_map = getattr(self, "_storage_selected_segments", {})
        existing = sel_map.get(drive_key)
        if existing and any(str(s.get("id")) == existing for s in segments):
            return existing
        for s in segments:
            if "/" in self._segment_mountpoints(s):
                return str(s.get("id") or "")
        for s in segments:
            if self._segment_mountpoints(s):
                return str(s.get("id") or "")
        return str(segments[0].get("id") or "")

    @staticmethod
    def _color_swatch(rgb: tuple[float, float, float], size: int = 10, rounded: bool = True, unallocated: bool = False) -> Gtk.DrawingArea:
        dot = Gtk.DrawingArea(content_width=size, content_height=size, valign=Gtk.Align.CENTER)

        def _draw(_a, cr, w, h):
            r = (w / 2.0) if not rounded else 3.0
            if not rounded:
                cr.arc(w / 2.0, h / 2.0, min(w, h) / 2.0, 0, 6.2832)
            else:
                cr.new_sub_path()
                cr.arc(w - r, r, r, -1.5708, 0)
                cr.arc(w - r, h - r, r, 0, 1.5708)
                cr.arc(r, h - r, r, 1.5708, 3.1416)
                cr.arc(r, r, r, 3.1416, 4.7124)
                cr.close_path()
            if unallocated:
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.35)
                cr.fill_preserve()
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.85)
                cr.set_line_width(1.2)
                cr.stroke()
            else:
                cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.95)
                cr.fill()

        dot.set_draw_func(_draw)
        return dot

    def _build_storage_page(self, stack: Gtk.Stack) -> None:
        self._storage_selected_segments: dict[object, str] = {}
        self._storage_selected_mounts: dict[object, str] = {}
        header = make_header_row(
            _("Hardware and software overview with graphical drive partitions, configuration, and free space."),
            lambda: self.refresh("storage"),
        )
        self._add_page(stack, "storage", header)

    def _partition_bar(
        self,
        drive_size: int,
        segments: list[dict],
        get_selected_index,
        on_select,
    ) -> Gtk.DrawingArea:
        area = Gtk.DrawingArea(height_request=46, hexpand=True, focusable=True)
        area.set_margin_start(12)
        area.set_margin_end(12)
        area.set_margin_top(8)
        area.set_margin_bottom(2)
        cursor = Gdk.Cursor.new_from_name("pointer", None)
        if cursor is not None:
            area.set_cursor(cursor)

        bar_h = 36.0
        last_rects: list[tuple[int, float, float]] = []

        def _rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
            rr = min(r, w / 2.0, h / 2.0)
            cr.new_sub_path()
            cr.arc(x + w - rr, y + rr, rr, -1.5708, 0)
            cr.arc(x + w - rr, y + h - rr, rr, 0, 1.5708)
            cr.arc(x + rr, y + h - rr, rr, 1.5708, 3.1416)
            cr.arc(x + rr, y + rr, rr, 3.1416, 4.7124)
            cr.close_path()

        def draw(_area, cr, width, height):
            if width <= 4 or height <= 4:
                return
            rects = self._compute_segment_rects(float(width), drive_size, segments)
            last_rects.clear()
            last_rects.extend(rects)
            sel_idx = get_selected_index()

            cr.save()
            _rounded_rect(cr, 0.0, 0.0, float(width), bar_h, 8.0)
            cr.set_source_rgba(0.5, 0.5, 0.55, 0.16)
            cr.fill_preserve()
            cr.clip()

            selected_rect = None
            for idx, left, seg_w in rects:
                seg = segments[idx]
                is_sel = idx == sel_idx
                if is_sel:
                    selected_rect = (left, seg_w)
                draw_w = max(0.0, seg_w - 1.5)
                if draw_w <= 0:
                    continue
                is_unalloc = seg.get("kind") == "unallocated"
                if is_unalloc:
                    cr.set_source_rgba(0.5, 0.52, 0.56, 0.14)
                    cr.rectangle(left, 0.0, draw_w, bar_h)
                    cr.fill()
                    cr.save()
                    cr.rectangle(left, 0.0, draw_w, bar_h)
                    cr.clip()
                    cr.set_source_rgba(0.75, 0.77, 0.82, 0.22)
                    cr.set_line_width(1.2)
                    dx = -bar_h
                    while dx < draw_w + bar_h:
                        cr.move_to(left + dx, bar_h)
                        cr.line_to(left + dx + bar_h, 0.0)
                        dx += 7.0
                    cr.stroke()
                    cr.restore()
                else:
                    base = self._segment_color(seg, idx)
                    pct = seg.get("use_pct")
                    if not isinstance(pct, int):
                        cr.set_source_rgba(base[0], base[1], base[2], 0.36)
                        cr.rectangle(left, 0.0, draw_w, bar_h)
                        cr.fill()
                    else:
                        cr.set_source_rgba(base[0], base[1], base[2], 0.25)
                        cr.rectangle(left, 0.0, draw_w, bar_h)
                        cr.fill()
                        if pct > 0:
                            used_w = min(draw_w, max(2.0, draw_w * (pct / 100.0)))
                            cr.set_source_rgba(base[0], base[1], base[2], 0.86)
                            cr.rectangle(left, 0.0, used_w, bar_h)
                            cr.fill()

                # Inline short label when segment is wide enough
                if draw_w >= 54.0:
                    text = self._segment_short_label(seg)
                    cr.save()
                    cr.rectangle(left + 5.0, 0.0, max(0.0, draw_w - 10.0), bar_h)
                    cr.clip()
                    cr.select_font_face("Sans", 0, 1 if is_sel else 0)
                    cr.set_font_size(11.0)
                    ext = cr.text_extents(text)
                    ty = (bar_h + ext.height) / 2.0 - 1.0
                    if not is_unalloc:
                        cr.set_source_rgba(0.0, 0.0, 0.0, 0.45)
                        cr.move_to(left + 7.0, ty + 1.0)
                        cr.show_text(text)
                        cr.set_source_rgba(0.98, 0.98, 0.99, 0.95)
                    else:
                        cr.set_source_rgba(0.82, 0.84, 0.88, 0.85)
                    cr.move_to(left + 6.0, ty)
                    cr.show_text(text)
                    cr.restore()

            cr.restore()

            # Outer border
            _rounded_rect(cr, 0.5, 0.5, float(width) - 1.0, bar_h - 1.0, 8.0)
            if area.has_focus():
                cr.set_source_rgba(0.35, 0.68, 0.98, 0.9)
                cr.set_line_width(1.8)
            else:
                cr.set_source_rgba(0.6, 0.62, 0.68, 0.35)
                cr.set_line_width(1.0)
            cr.stroke()

            # High-contrast selection outline + pointer triangle
            if selected_rect is not None:
                s_left, s_w = selected_rect
                sel_w = max(2.0, s_w - 1.5)
                _rounded_rect(cr, s_left + 1.0, 1.0, max(1.0, sel_w - 2.0), bar_h - 2.0, 6.0)
                cr.set_source_rgba(0.98, 0.98, 1.0, 0.95)
                cr.set_line_width(2.2)
                cr.stroke()

                cx = max(10.0, min(float(width) - 10.0, s_left + sel_w / 2.0))
                cr.move_to(cx - 5.5, bar_h + 8.0)
                cr.line_to(cx, bar_h + 2.0)
                cr.line_to(cx + 5.5, bar_h + 8.0)
                cr.close_path()
                cr.set_source_rgba(0.95, 0.96, 0.98, 0.85)
                cr.fill()

        area.set_draw_func(draw)

        click = Gtk.GestureClick()

        def _on_released(_gesture, _n_press, x, _y):
            area.grab_focus()
            hit = self._hit_test_segment(x, last_rects)
            if hit is not None:
                on_select(hit)

        click.connect("released", _on_released)
        area.add_controller(click)

        key_ctrl = Gtk.EventControllerKey()

        def _on_key(_ctrl, keyval, _keycode, _state):
            if not segments:
                return False
            cur = get_selected_index()
            last = len(segments) - 1
            if keyval == Gdk.KEY_Left:
                on_select(max(0, cur - 1))
                return True
            if keyval == Gdk.KEY_Right:
                on_select(min(last, cur + 1))
                return True
            if keyval == Gdk.KEY_Home:
                on_select(0)
                return True
            if keyval == Gdk.KEY_End:
                on_select(last)
                return True
            return False

        key_ctrl.connect("key-pressed", _on_key)
        area.add_controller(key_ctrl)

        return area

    def _populate_selected_overview(
        self,
        container: Gtk.Box,
        seg: dict,
        seg_index: int,
        active_mount: str,
        parts: list[dict],
        on_pick_mount,
    ) -> None:
        clear(container)
        is_unalloc = seg.get("kind") == "unallocated"
        rgb = self._segment_color(seg, seg_index)
        display_name = self._segment_display_name(seg)
        dev_name = str(seg.get("name") or "").strip()
        seg_id = str(seg.get("id") or "")
        sz = int(seg.get("size_bytes") or 0)
        used = seg.get("used_bytes")
        avail = seg.get("avail_bytes")
        pct = seg.get("use_pct")
        locked = bool(seg.get("locked"))
        mps = self._segment_mountpoints(seg)
        current_mp = active_mount if (active_mount and active_mount in mps) else (mps[0] if mps else "")

        active_vol = None
        if not is_unalloc:
            for p in parts:
                pid = str(p.get("segment_id") or p.get("part_name") or p.get("name") or "")
                if pid != seg_id:
                    continue
                pmp = str(p.get("mountpoint") or "").strip()
                if current_mp and pmp == current_mp:
                    active_vol = p
                    break
                if active_vol is None:
                    active_vol = p
        meta_src = active_vol if active_vol is not None else seg
        fstype = str(meta_src.get("fstype") or seg.get("fstype") or "").strip()

        badges: list[str] = []
        if active_vol and active_vol.get("measured") and current_mp:
            used = active_vol["used_bytes"]
            avail = active_vol["avail_bytes"]
            pct = active_vol["use_pct"]
        if meta_src.get("shared"):
            badges.append(_("Shared pool"))
            pct = None
        if fstype:
            badges.append(fstype)
        if meta_src.get("encrypted"):
            badges.append("LUKS")
        if locked:
            badges.append(_("Locked"))
        if meta_src.get("compress"):
            badges.append(str(meta_src["compress"]))
        elif meta_src.get("compressed"):
            badges.append(_("Compressed"))
        if meta_src.get("fstab"):
            badges.append("fstab")
        if meta_src.get("readonly"):
            badges.append("RO")

        # Row 1: Identity
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.append(self._color_swatch(rgb, size=12, rounded=True, unallocated=is_unalloc))
        name_lbl = Gtk.Label(label=display_name, xalign=0, css_classes=["heading"], ellipsize=3)
        top.append(name_lbl)
        if dev_name and display_name != f"/dev/{dev_name}":
            dev_lbl = Gtk.Label(label=f"/dev/{dev_name}", xalign=0, ellipsize=3, css_classes=["dim-label", "caption"])
            top.append(dev_lbl)
        spacer = Gtk.Box(hexpand=True)
        top.append(spacer)
        cap_lbl = Gtk.Label(label=self._fmt_bytes(sz), xalign=1, css_classes=["heading"])
        top.append(cap_lbl)
        container.append(top)

        # Row 2: Used / Free Space
        if is_unalloc:
            usage_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            usage_row.append(Gtk.Label(label=_("No filesystem"), xalign=0, css_classes=["dim-label", "caption"], hexpand=True))
            usage_row.append(Gtk.Label(label=f"{self._fmt_bytes(sz)} {_('free')}", xalign=1, css_classes=["dim-label", "caption"]))
            container.append(usage_row)
        elif isinstance(pct, int) and used is not None and avail is not None:
            usage_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            usage_row.append(Gtk.Label(label=f"{self._fmt_bytes(int(used))} {_('used')} ({pct}%)", xalign=0, css_classes=["caption"], hexpand=True))
            usage_row.append(Gtk.Label(label=f"{self._fmt_bytes(int(avail))} {_('free')}", xalign=1, css_classes=["dim-label", "caption"]))
            container.append(usage_row)
            pbar = Gtk.ProgressBar(fraction=max(0.0, min(1.0, pct / 100.0)), hexpand=True)
            if pct >= 90:
                pbar.add_css_class("error")
            elif pct >= 80:
                pbar.add_css_class("warning")
            container.append(pbar)
        else:
            usage_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            if locked:
                usage_row.append(Gtk.Image.new_from_icon_name("channel-secure-symbolic"))
                status_text = f"LUKS · {_('Locked')}"
            elif current_mp:
                status_text = self._clean_mount_display(current_mp)
            else:
                status_text = _("Unmounted")
            usage_row.append(Gtk.Label(label=status_text, xalign=0, ellipsize=3, tooltip_text=status_text, css_classes=["dim-label", "caption"], hexpand=True))
            usage_row.append(Gtk.Label(label=_("Usage unavailable"), xalign=1, css_classes=["dim-label", "caption"]))
            container.append(usage_row)

        # Row 3: Format badges + mountpoints + Open folder
        if badges or mps:
            meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            flow = Gtk.FlowBox(
                selection_mode=Gtk.SelectionMode.NONE,
                row_spacing=4,
                column_spacing=6,
                hexpand=True,
                max_children_per_line=12,
                homogeneous=False,
            )
            if badges:
                flow.append(Gtk.Label(label=_("Format"), css_classes=["dim-label", "caption"]))
                for b in badges:
                    flow.append(Gtk.Label(label=b, css_classes=["partition-badge"]))
            if len(mps) > 1:
                for mp in mps:
                    chip = Gtk.Button(label=self._clean_mount_display(mp), css_classes=["partition-mount-chip"])
                    chip.set_tooltip_text(self._clean_mount_display(mp))
                    chip.get_child().set_ellipsize(2)
                    chip.get_child().set_max_width_chars(20)
                    if mp == current_mp:
                        chip.add_css_class("active")
                    chip.connect("clicked", lambda _b, path=mp: on_pick_mount(path))
                    flow.append(chip)
            elif len(mps) == 1 and self._clean_mount_display(mps[0]) != display_name:
                flow.append(Gtk.Label(label=self._clean_mount_display(mps[0]), css_classes=["dim-label", "caption"]))
            meta_row.append(flow)

            if current_mp.startswith("/"):
                mount_devs = seg.get("mount_devs") if isinstance(seg.get("mount_devs"), dict) else {}
                expected_dev = (
                    active_vol.get("mount_dev")
                    if active_vol is not None and active_vol.get("mount_dev") is not None
                    else mount_devs.get(current_mp)
                )
                open_btn = Gtk.Button(
                    icon_name="folder-open-symbolic",
                    tooltip_text=_("Open folder"),
                    valign=Gtk.Align.CENTER,
                    css_classes=["flat"],
                )

                record = active_vol.get("record") if active_vol else None

                def _open_selected(_b, path=current_mp, dev=expected_dev):
                    if system_core.verify_mount_path(path, dev, record):
                        self.app.open_folder(path)
                    else:
                        self.refresh("storage")

                open_btn.connect("clicked", _open_selected)
                analyzer = shutil.which("baobab") or shutil.which("filelight")
                if analyzer:
                    analyze = Gtk.Button(icon_name="system-search-symbolic", tooltip_text=_("Analyze folder"),
                                         valign=Gtk.Align.CENTER, css_classes=["flat"])

                    def analyze_mount(_btn):
                        if system_core.verify_mount_path(current_mp, expected_dev, record):
                            run_async(self.app, lambda: core.launch([analyzer, current_mp]),
                                      lambda r: None if isinstance(r, tuple) and r[0] else self.app.toast(_("Usage unavailable")))
                        else:
                            self.refresh("storage")
                    analyze.connect("clicked", analyze_mount)
                    meta_row.append(analyze)
                meta_row.append(open_btn)
            container.append(meta_row)

    def _load_storage(self, gen: int) -> None:
        self._ensure_storage_css()
        root = self._content["storage"]
        if not hasattr(self, "_drive_box"):
            self._drive_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self._details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self._scan_status = Adw.Banner()
            self._scan_status.connect("button-clicked", lambda *_: self.refresh("storage"))
            root.append(self._scan_status)
            root.append(self._drive_box)
            root.append(self._details_box)
            self._drive_headers = {}
            self._expanded = {}
        box = self._drive_box
        status = self._scan_status
        status.set_title(escape(_("Scanning hardware, software, and partitions…")))
        status.set_button_label(None)
        status.set_revealed(True)

        def scanned(drives):
            if gen != self._gen["storage"]:
                return
            if not isinstance(drives, list):
                box.set_sensitive(False)
                status.set_title(escape(_("Refresh failed. Previous readings may be outdated.")))
                status.set_button_label(_("Retry"))
                return
            status.set_revealed(False)
            scroll = box.get_ancestor(Gtk.ScrolledWindow)
            adjustment = scroll.get_vadjustment()
            offset = adjustment.get_value()
            focus = self.app.window.get_focus()
            focused = next((key for key, btn in self._drive_headers.items()
                            if focus and (focus == btn or focus.is_ancestor(btn.get_parent()))), None)
            box.set_sensitive(True)
            clear(box)
            self._drive_headers = {}
            for mapping in (self._expanded, self._storage_selected_segments, self._storage_selected_mounts):
                for key in list(mapping):
                    if not any(d["identity"] == key for d in drives):
                        del mapping[key]
            if not drives:
                box.append(_note_group(_("Drives & Partitions"), _("No physical drives reported.")))
                return

            pools = {}
            for drv in drives:
                for pool in drv["pools"]:
                    if pool["key"] not in pools:
                        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                                        focusable=True, css_classes=["card", "sm-pool"])
                        title = _("Shared pool") + " · " + ", ".join(pool["names"])
                        panel.append(Gtk.Label(label=title, xalign=0, wrap=True, css_classes=["heading"]))
                        self._usage_meter(panel, pool)
                        pools[pool["key"]] = panel
            low = next((d for d in drives if d["usage"]["low"]), None)
            low_pool = next((pool for drv in drives for pool in drv["pools"] if pool["low"]), None)
            if not low and low_pool:
                pools[low_pool["key"]].add_css_class("sm-low-target")
            elif not low:
                low = drives[0]
            for drv in drives:
                card, header = self._drive_card(drv, len(drives) <= 2 and drv["system"], pools)
                if drv is drives[0]:
                    header.set_name("sm-space")
                if drv is low:
                    header.add_css_class("sm-low-target")
                box.append(card)
            for panel in pools.values():
                box.append(panel)

            def restore(*_args):
                if gen == self._gen["storage"] and self.app.current_page() == "storage":
                    if focused in self._drive_headers:
                        focus_box = self._drive_headers[focused]
                        focus_box.grab_focus()
                        if isinstance(focus, Gtk.DrawingArea):
                            body = focus_box.get_parent().get_last_child().get_child()
                            area = getattr(body.get_first_child(), "partition_bar", None)
                            if area:
                                area.grab_focus()
                    if offset:
                        adjustment.set_value(offset)
                return False
            box.add_tick_callback(restore)

        def details(data):
            if gen != self._gen["storage"]:
                return
            box = self._details_box
            clear(box)
            if not isinstance(data, dict) or "hardware" not in data:
                box.append(_note_group(_("Hardware & Memory"), _("No storage information available.")))
                return
            hw = data.get("hardware") if isinstance(data.get("hardware"), dict) else {}
            sw = data.get("software") if isinstance(data.get("software"), dict) else {}

            # Hardware and memory
            hw_group = Adw.PreferencesGroup(title=escape(_("Hardware & Memory")))
            for title, val in (
                (_("Hardware model"), hw.get("model")),
                (_("Processor"), hw.get("cpu")),
                (_("Graphics"), hw.get("graphics")),
            ):
                if val:
                    hw_group.add(Adw.ActionRow(title=escape(title), subtitle=escape(str(val))))

            mem_group = Adw.PreferencesGroup()
            mem = hw.get("memory") if isinstance(hw.get("memory"), dict) else {}
            if mem.get("total_bytes"):
                used_s = self._fmt_bytes(int(mem.get("used_bytes") or 0))
                total_s = self._fmt_bytes(int(mem["total_bytes"]))
                pct = int(mem.get("use_pct") or 0)
                row = Adw.ActionRow(title=_("Memory (RAM)"), subtitle=f"{used_s} / {total_s} ({pct}%)")
                bar = Gtk.ProgressBar(fraction=max(0.0, min(1.0, pct / 100.0)), valign=Gtk.Align.CENTER, width_request=85)
                row.add_suffix(bar)
                mem_group.add(row)
            if mem.get("swap_total_bytes"):
                s_used = self._fmt_bytes(int(mem.get("swap_used_bytes") or 0))
                s_total = self._fmt_bytes(int(mem["swap_total_bytes"]))
                s_pct = int(mem.get("swap_pct") or 0)
                srow = Adw.ActionRow(title=_("Swap"), subtitle=f"{s_used} / {s_total} ({s_pct}%)")
                sbar = Gtk.ProgressBar(fraction=max(0.0, min(1.0, s_pct / 100.0)), valign=Gtk.Align.CENTER, width_request=85)
                srow.add_suffix(sbar)
                mem_group.add(srow)


            box.append(mem_group)
            sw_group = Adw.PreferencesGroup(title=_("Software Configuration"))
            sw_items = [
                (_("Operating system"), sw.get("os")),
                (_("Omarchy"), sw.get("omarchy")),
                (_("Hyprland"), sw.get("hyprland")),
                (_("Kernel"), f"{sw.get('kernel', '')} ({sw.get('arch', '')})".strip(" ()")),
                (_("Desktop & Session"), " · ".join(x for x in (sw.get("desktop"), sw.get("session")) if x)),
                (_("Installed packages"), sw.get("packages")),
                (_("Audio stack"), sw.get("audio")),
                (_("Network stack"), sw.get("network")),
            ]
            for title, val in sw_items:
                if val:
                    sw_group.add(Adw.ActionRow(title=escape(title), subtitle=escape(str(val))))
            info = Adw.PreferencesGroup()
            fold = Adw.ExpanderRow(title=escape(_("Hardware & Memory") + " · " + _("Software Configuration")))
            fold.set_expanded(getattr(self, "_details_open", False))
            fold.connect("notify::expanded", lambda row, *_: setattr(self, "_details_open", row.get_expanded()))
            fold.add_row(hw_group)
            fold.add_row(sw_group)
            info.add(fold)
            about = Adw.ActionRow(title=_("About"), activatable=True)
            about.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            about.connect("activated", lambda *_: self.app.show_page("about", return_to="storage"))
            info.add(about)
            box.append(info)

        run_async(self.app, system_core.read_drives, scanned)
        run_async(self.app, system_core.read_system_details, details)

    def _usage_meter(self, column, usage):
        pct = usage["percent"]
        if pct is None:
            column.append(Gtk.Label(label=_("Usage unavailable"), xalign=0, wrap=True, css_classes=["dim-label"]))
            return
        meter = Gtk.Box(spacing=10)
        bar = Gtk.ProgressBar(hexpand=True, fraction=pct / 100, valign=Gtk.Align.CENTER)
        bar.update_property([Gtk.AccessibleProperty.LABEL], [_("Mounted space")])
        if pct >= 90:
            bar.add_css_class("error")
        meter.append(bar)
        meter.append(Gtk.Label(label=f"{pct}%", css_classes=["heading"]))
        column.append(meter)
        summary = (f"{_('Mounted space')} · {self._fmt_bytes(usage['used'])} {_('used')} · "
                   f"{self._fmt_bytes(usage['available'])} {_('free')}")
        column.append(Gtk.Label(label=summary, xalign=0, wrap=True, css_classes=["caption"]))
        if usage["low"]:
            text = _("Low space") + " · " + ", ".join(self._clean_mount_display(p) for p in usage["low"])
            column.append(Gtk.Label(label=text, xalign=0, ellipsize=3, tooltip_text=text,
                                    css_classes=["warning", "heading"]))

    def _drive_card(self, drv, initially_open, pools):
        key = drv["identity"] or object()
        expanded = self._expanded.setdefault(key, initially_open)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["card"])
        header = Gtk.ToggleButton(active=expanded, css_classes=["flat", "sm-drive"])
        self._drive_headers[key] = header
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        title = Gtk.Box(spacing=8)
        arrow = Gtk.Image()
        title.append(arrow)
        model = drv["model"] or "/dev/" + drv["name"]
        title.append(Gtk.Label(label=model, tooltip_text=model, xalign=0, hexpand=True,
                               ellipsize=3, css_classes=["heading"]))
        title.append(Gtk.Label(label=self._fmt_bytes(drv["size_bytes"]), css_classes=["numeric"]))
        column.append(title)
        tags = ["/dev/" + drv["name"], drv["transport"].upper()]
        if drv["system"]:
            tags.append(_("System filesystem"))
        if drv["removable"]:
            tags.append(_("Removable"))
        column.append(Gtk.Label(label=" · ".join(filter(None, tags)), xalign=0, wrap=True,
                                css_classes=["caption", "dim-label"]))
        if drv["usage"]["percent"] is not None or not drv["pools"]:
            self._usage_meter(column, drv["usage"])
        notes = []
        if drv["partial"] and drv["usage"]["percent"] is not None:
            notes.append(_("Partial"))
        for seg in drv["segments"]:
            if seg["locked"] or seg["kind"] == "unallocated":
                notes.append(self._fmt_bytes(seg["size_bytes"]) + " " +
                             (_("Locked") if seg["locked"] else _("Unallocated")))
        if notes:
            column.append(Gtk.Label(label=" · ".join(notes), xalign=0, wrap=True,
                                    css_classes=["caption", "dim-label"]))
        header.set_child(column)
        card.append(header)
        for pool in drv["pools"]:
            link = Gtk.Button(label=_("Shared pool") + " · " + ", ".join(pool["names"]),
                              css_classes=["flat", "link"])
            link.get_child().set_ellipsize(3)
            link.connect("clicked", lambda _, panel=pools[pool["key"]]: panel.grab_focus())
            card.append(link)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        reveal = disclosure(self.app, inner, expanded)
        card.append(reveal)

        def toggle(btn):
            active = btn.get_active()
            self._expanded[key] = active
            if active and not inner.get_first_child():
                inner.append(self._drive_body(drv, key))
            arrow.set_from_icon_name("pan-down-symbolic" if active else "pan-end-symbolic")
            btn.update_state([Gtk.AccessibleState.EXPANDED], [int(active)])
            reveal.set_reveal_child(active)
        toggle(header)
        header.connect("toggled", toggle)
        return card, header

    def _drive_body(self, drv, key):
        d_size_int = drv["size_bytes"]
        d_group = Adw.PreferencesGroup()
        sel_segments = self._storage_selected_segments
        sel_mounts = self._storage_selected_mounts
        parts = drv.get("partitions") if isinstance(drv.get("partitions"), list) else []
        segments = self._effective_segments(drv)
        seg_index_by_id = {str(s.get("id") or ""): i for i, s in enumerate(segments)}

        state = {
            "seg_id": self._default_segment_id(key, segments),
            "mount": sel_mounts.get(key, ""),
        }
        row_refs = []
        overview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["partition-overview"])

        def get_sel_idx():
            return seg_index_by_id.get(state["seg_id"], 0)

        def sync_ui():
            idx = get_sel_idx()
            seg = segments[idx]
            mounts = self._segment_mountpoints(seg)
            if state["mount"] not in mounts:
                state["mount"] = mounts[0] if mounts else ""
            sel_mounts[key] = state["mount"]
            self._populate_selected_overview(overview_box, seg, idx, state["mount"], parts,
                                             lambda path: select_seg(idx, path))
            for row, segment_id, paths in row_refs:
                active = segment_id == state["seg_id"] and (not state["mount"] or state["mount"] in paths)
                if active:
                    row.add_css_class("partition-row-selected")
                else:
                    row.remove_css_class("partition-row-selected")
            bar_area.queue_draw()

        def select_seg(idx, mountpoint=None):
            if 0 <= idx < len(segments):
                state["seg_id"] = sel_segments[key] = segments[idx]["id"]
                if mountpoint:
                    state["mount"] = mountpoint
                sync_ui()

        if segments:
            bar_row = Gtk.ListBoxRow(activatable=False, selectable=False)
            bar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            bar_area = self._partition_bar(d_size_int, segments, get_sel_idx, select_seg)
            d_group.partition_bar = bar_area
            bar_area.update_property([Gtk.AccessibleProperty.LABEL], [_("Drives & Partitions")])
            bar_box.append(bar_area)
            bar_box.append(overview_box)
            bar_row.set_child(bar_box)
            d_group.add(bar_row)

        seen = set()
        for part in sorted(parts, key=lambda p: p.get("mountpoint") != "/"):
            if part["fs_key"] in seen:
                continue
            seen.add(part["fs_key"])
            pname = str(part.get("name") or "")
            seg_id = str(part.get("segment_id") or part.get("part_name") or pname)
            seg_idx = seg_index_by_id.get(seg_id, 0)
            mp = str(part.get("mountpoint") or "")
            lbl = str(part.get("label") or "")
            fstype = str(part.get("fstype") or "unknown")
            sz_s = self._fmt_bytes(int(part.get("size_bytes") or 0))
            pct = part.get("use_pct") if part["measured"] and not part["shared"] else None
            flags = [fstype]
            if part["shared"]:
                flags.append(_("Shared pool"))
            if part.get("encrypted"):
                flags.append("LUKS")
            if part.get("compress"):
                flags.append(str(part["compress"]))
            elif part.get("compressed"):
                flags.append(_("Compressed"))
            if part.get("fstab"):
                flags.append("fstab")
            if part.get("readonly"):
                flags.append("RO")

            title_str = self._clean_mount_display(mp) if mp else _("Unmounted")
            if segments and segments[seg_idx].get("locked"):
                title_str = _("Locked")
            if lbl:
                title_str = f"{title_str} ({lbl})"
            if isinstance(pct, int):
                used_s = self._fmt_bytes(int(part.get("used_bytes") or 0))
                avail_s = self._fmt_bytes(int(part.get("avail_bytes") or 0))
                sub_str = f"/dev/{pname} · {used_s} / {sz_s} ({pct}%, {avail_s} {_('free')}) · {' · '.join(flags)}"
            else:
                sub_str = f"/dev/{pname} · {sz_s} · {' · '.join(flags)}"

            prow = Adw.ActionRow(title=escape(title_str), subtitle=escape(sub_str), activatable=True)
            rgb = self._segment_color(segments[seg_idx], seg_idx) if seg_idx < len(segments) else self._SEGMENT_PALETTE[seg_idx % len(self._SEGMENT_PALETTE)]
            prow.add_prefix(self._color_swatch(rgb, size=10, rounded=False))
            prow.connect("activated", lambda _r, idx=seg_idx, path=mp, fn=select_seg: fn(idx, mountpoint=path or None))
            paths = {v["mountpoint"] for v in parts if v["fs_key"] == part["fs_key"]}
            row_refs.append((prow, seg_id, paths))

            if mp and mp.startswith("/"):
                expected_dev = part.get("mount_dev")
                open_btn = Gtk.Button(
                    icon_name="folder-open-symbolic",
                    tooltip_text=_("Open folder"),
                    valign=Gtk.Align.CENTER,
                    css_classes=["flat"],
                )

                def _open_mount(_b, path=mp, dev=expected_dev, record=part.get("record")):
                    if system_core.verify_mount_path(path, dev, record):
                        self.app.open_folder(path)
                    else:
                        self.refresh("storage")

                open_btn.connect("clicked", _open_mount)
                prow.add_suffix(open_btn)
            d_group.add(prow)

        if segments:
            sync_ui()
        return d_group
