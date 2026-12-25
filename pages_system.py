"""Settings Manager: System pages (Displays, Sound, Bluetooth, Power, About).

All backend work runs off the GTK main thread via ``run_async``. Every dynamic string placed into
Adwaita row/group/dialog titles, subtitles, descriptions, or bodies passes through ``escape()`` for
Pango markup safety. Every text field (including spin rows) is guarded via ``guard_text_fields()``,
and clipboard writes use GTK's native ``copy_to_clipboard()``.
"""

from __future__ import annotations

import os
import re

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

import hypr_core  # noqa: E402
import system_core  # noqa: E402
import theme  # noqa: E402
from i18n import _  # noqa: E402
from ui_helpers import (  # noqa: E402
    clear,
    copy_to_clipboard,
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
        sinks = data.get("sinks") or []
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
        sources = data.get("sources") or []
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
        self._bt_scanning = True
        self._sync_bt_scan_button()
        self._render_bt_nearby()

        def _done(res):
            self._bt_scanning = False
            self._bt_scanned_once = True
            self._sync_bt_scan_button()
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
            paired = data.get("paired") or []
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

        forget_btn = Gtk.Button(
            icon_name="user-trash-symbolic",
            tooltip_text=_("Forget device"),
            css_classes=["flat"],
            valign=Gtk.Align.CENTER,
        )
        forget_btn.connect("clicked", lambda *_: self._confirm_bt_forget(mac, name))
        row.add_suffix(forget_btn)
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
        copy_btn = Gtk.Button(label=_("Copy all"), valign=Gtk.Align.CENTER)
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
        text = "\n".join(f"{lbl}: {val}" for lbl, val in self._about_rows)
        if copy_to_clipboard(text):
            self.app.toast(_("Copied system details."))
        else:
            self.app.toast(_("Could not access clipboard."))

    def _about_label_map(self) -> dict[str, str]:
        return {
            "hostname": _("Hostname"),
            "model": _("Hardware model"),
            "cpu": _("Processor"),
            "memory": _("Memory"),
            "graphics": _("Graphics"),
            "disk": _("Disk capacity"),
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

    @staticmethod
    def _fmt_bytes(num: int) -> str:
        val = float(max(0, num))
        for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
            if val < 1024.0 or unit == "TiB":
                return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
            val /= 1024.0
        return f"{val:.1f} TiB"

    def _build_storage_page(self, stack: Gtk.Stack) -> None:
        header = make_header_row(
            _("Hardware and software overview with graphical drive partitions, configuration, and free space."),
            lambda: self.refresh("storage"),
        )
        self._add_page(stack, "storage", header)

    def _partition_bar(self, drive_size: int, partitions: list[dict]) -> Gtk.DrawingArea:
        area = Gtk.DrawingArea(height_request=26, hexpand=True)
        area.set_margin_start(12)
        area.set_margin_end(12)
        area.set_margin_top(6)
        area.set_margin_bottom(6)

        def draw(_area, cr, width, height):
            if width <= 4 or height <= 4:
                return
            total = max(drive_size, sum(int(p.get("size_bytes") or 0) for p in partitions), 1)
            r = 6.0
            # Background track
            cr.new_sub_path()
            cr.arc(width - r, r, r, -1.5708, 0)
            cr.arc(width - r, height - r, r, 0, 1.5708)
            cr.arc(r, height - r, r, 1.5708, 3.1416)
            cr.arc(r, r, r, 3.1416, 4.7124)
            cr.close_path()
            cr.set_source_rgba(0.5, 0.5, 0.55, 0.16)
            cr.fill_preserve()
            cr.clip()

            x = 0.0
            for idx, part in enumerate(partitions):
                sz = int(part.get("size_bytes") or 0)
                if sz <= 0:
                    continue
                seg_w = max(6.0, (sz / total) * width)
                if x + seg_w > width:
                    seg_w = max(0.0, width - x)
                pct = part.get("use_pct")
                if isinstance(pct, int) and pct >= 90:
                    base = (0.88, 0.25, 0.25)
                elif isinstance(pct, int) and pct >= 80:
                    base = (0.90, 0.62, 0.18)
                else:
                    palette = (
                        (0.24, 0.58, 0.92),
                        (0.22, 0.70, 0.58),
                        (0.56, 0.45, 0.88),
                        (0.35, 0.65, 0.82),
                    )
                    base = palette[idx % len(palette)]
                # Free portion of segment
                cr.set_source_rgba(base[0], base[1], base[2], 0.28)
                cr.rectangle(x, 0, max(0.0, seg_w - 1.5), height)
                cr.fill()
                # Used portion of segment
                if isinstance(pct, int) and pct > 0:
                    used_w = max(2.0, (seg_w - 1.5) * (pct / 100.0))
                    cr.set_source_rgba(base[0], base[1], base[2], 0.88)
                    cr.rectangle(x, 0, used_w, height)
                    cr.fill()
                x += seg_w

        area.set_draw_func(draw)
        return area

    def _load_storage(self, gen: int) -> None:
        box = self._content["storage"]
        clear(box)
        box.append(_loading_group(_("Scanning hardware, software, and partitions…")))

        def _done(data):
            if gen != self._gen["storage"]:
                return
            clear(box)
            if not isinstance(data, dict):
                box.append(_note_group(_("Storage & System"), _("No storage information available.")))
                return

            hw = data.get("hardware") if isinstance(data.get("hardware"), dict) else {}
            sw = data.get("software") if isinstance(data.get("software"), dict) else {}
            drives = data.get("drives") if isinstance(data.get("drives"), list) else []

            # 1. Hardware & Memory
            hw_group = Adw.PreferencesGroup(title=escape(_("Hardware & Memory")))
            for title, val in (
                (_("Hardware model"), hw.get("model")),
                (_("Processor"), hw.get("cpu")),
                (_("Graphics"), hw.get("graphics")),
            ):
                if val:
                    hw_group.add(Adw.ActionRow(title=escape(title), subtitle=escape(str(val))))

            mem = hw.get("memory") if isinstance(hw.get("memory"), dict) else {}
            if mem.get("total_bytes"):
                used_s = self._fmt_bytes(int(mem.get("used_bytes") or 0))
                total_s = self._fmt_bytes(int(mem["total_bytes"]))
                pct = int(mem.get("use_pct") or 0)
                row = Adw.ActionRow(title=_("Memory (RAM)"), subtitle=f"{used_s} / {total_s} ({pct}%)")
                bar = Gtk.ProgressBar(fraction=max(0.0, min(1.0, pct / 100.0)), valign=Gtk.Align.CENTER, width_request=140)
                row.add_suffix(bar)
                hw_group.add(row)
            if mem.get("swap_total_bytes"):
                s_used = self._fmt_bytes(int(mem.get("swap_used_bytes") or 0))
                s_total = self._fmt_bytes(int(mem["swap_total_bytes"]))
                s_pct = int(mem.get("swap_pct") or 0)
                srow = Adw.ActionRow(title=_("Swap"), subtitle=f"{s_used} / {s_total} ({s_pct}%)")
                sbar = Gtk.ProgressBar(fraction=max(0.0, min(1.0, s_pct / 100.0)), valign=Gtk.Align.CENTER, width_request=140)
                srow.add_suffix(sbar)
                hw_group.add(srow)
            box.append(hw_group)

            # 2. Software Configuration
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
            box.append(sw_group)

            # 3. Drives & Partitions
            if not drives:
                box.append(_note_group(_("Drives & Partitions"), _("No physical drives reported.")))
                return

            for drv in drives:
                d_name = str(drv.get("name") or "disk")
                d_model = str(drv.get("model") or d_name)
                d_size = self._fmt_bytes(int(drv.get("size_bytes") or 0))
                d_tran = str(drv.get("transport") or "").upper()
                header_title = f"{d_model} (/dev/{d_name})" if d_model != d_name else f"/dev/{d_name}"
                desc = f"{d_size}" + (f" · {d_tran}" if d_tran else "") + (f" · {_('Removable')}" if drv.get("removable") else "")
                d_group = Adw.PreferencesGroup(title=escape(header_title), description=escape(desc))
                segments = drv.get("segments") if isinstance(drv.get("segments"), list) else []
                parts = drv.get("partitions") if isinstance(drv.get("partitions"), list) else []
                bar_items = segments or parts
                if bar_items:
                    bar_row = Gtk.ListBoxRow(activatable=False, selectable=False)
                    bar_row.set_child(self._partition_bar(int(drv.get("size_bytes") or 0), bar_items))
                    d_group.add(bar_row)
                for part in parts:
                    pname = str(part.get("name") or "")
                    mp = str(part.get("mountpoint") or "")
                    lbl = str(part.get("label") or "")
                    fstype = str(part.get("fstype") or "unknown")
                    sz_s = self._fmt_bytes(int(part.get("size_bytes") or 0))
                    pct = part.get("use_pct")
                    flags = [fstype]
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

                    title_str = mp or _("Unmounted")
                    if lbl:
                        title_str = f"{title_str} ({lbl})"
                    if isinstance(pct, int):
                        used_s = self._fmt_bytes(int(part.get("used_bytes") or 0))
                        avail_s = self._fmt_bytes(int(part.get("avail_bytes") or 0))
                        sub_str = f"/dev/{pname} · {used_s} / {sz_s} ({pct}%, {avail_s} {_('free')}) · {' · '.join(flags)}"
                    else:
                        sub_str = f"/dev/{pname} · {sz_s} · {' · '.join(flags)}"

                    prow = Adw.ActionRow(title=escape(title_str), subtitle=escape(sub_str))
                    if isinstance(pct, int):
                        pbar = Gtk.ProgressBar(
                            fraction=max(0.0, min(1.0, pct / 100.0)),
                            valign=Gtk.Align.CENTER,
                            width_request=96,
                        )
                        prow.add_suffix(pbar)
                    if mp and mp.startswith("/"):
                        open_btn = Gtk.Button(
                            icon_name="folder-open-symbolic",
                            tooltip_text=_("Open folder"),
                            valign=Gtk.Align.CENTER,
                            css_classes=["flat"],
                        )
                        def _open_mount(_b, path=mp):
                            if os.path.isdir(path) and os.path.ismount(path):
                                self.app.open_folder(path)
                            else:
                                self.refresh("storage")
                        open_btn.connect("clicked", _open_mount)
                        prow.add_suffix(open_btn)
                    d_group.add(prow)
                box.append(d_group)

        run_async(self.app, system_core.read_storage_overview, _done)
