"""Settings Manager: Overview & Quick Start home page for new and everyday Omarchy users."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

import hypr_core  # noqa: E402
import system_core  # noqa: E402
import theme_core  # noqa: E402
from i18n import N_, _  # noqa: E402
from page_registry import PAGE_MAP  # noqa: E402
from pages_base import PageGroup  # noqa: E402
from ui_helpers import (  # noqa: E402
    symbol_button,
    clear,
    escape,
    format_bytes,
    label,
    run_async,
)

# (step_id, target_page, icon_name, title, subtitle)
QUICKSTART_STEPS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "shortcuts",
        "shortcuts",
        "preferences-desktop-keyboard-shortcuts-symbolic",
        N_("Learn essential Omarchy shortcuts"),
        N_("Super+Space launcher, Super+Return terminal, Super+W close, Super+1–9 workspaces, Print screenshot."),
    ),
    (
        "theme",
        "theme",
        "applications-graphics-symbolic",
        N_("Pick your theme and wallpaper"),
        N_("Switch dark or light themes; every app and the bar follow automatically."),
    ),
    (
        "displays",
        "displays",
        "preferences-desktop-display-symbolic",
        N_("Check display scale and arrangement"),
        N_("Drag monitors into place and confirm with automatic 15-second rollback."),
    ),
    (
        "input",
        "input",
        "input-keyboard-symbolic",
        N_("Set keyboard layout and touchpad feel"),
        N_("Choose your keyboard layout, Caps Lock behavior, and natural scrolling."),
    ),
    (
        "applications",
        "applications",
        "preferences-desktop-apps-symbolic",
        N_("Choose default browser and autostart apps"),
        N_("Set your default browser, editor, file manager, and login apps."),
    ),
    (
        "power",
        "power",
        "system-shutdown-symbolic",
        N_("Configure screen lock and power profile"),
        N_("Adjust idle timers, screensaver, and Balanced / Performance mode."),
    ),
)

ESSENTIAL_KEYS_PREVIEW: tuple[tuple[str, str], ...] = (
    ("Super + Space", N_("App launcher")),
    ("Super + Return", N_("Terminal")),
    ("Super + W", N_("Close window")),
    ("Super + 1–9", N_("Workspaces")),
    ("Print", N_("Screenshot")),
    ("Super + Ctrl + L", N_("Lock screen")),
)


def collect_overview_snapshot() -> dict:
    """Fast, read-only system snapshot for the Overview page (runs on a background thread)."""
    out: dict = {
        "theme": "",
        "displays_count": 0,
        "primary_display": "",
        "power_profile": "",
        "disk_free": 0,
        "disk_total": 0,
        "disk_pct": 0.0,
    }
    try:
        out["theme"] = theme_core.current_slug() or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        mon_res = hypr_core.list_monitors()
        mons = mon_res.get("monitors", []) if isinstance(mon_res, dict) else (mon_res if isinstance(mon_res, list) else [])
        enabled = [m for m in mons if isinstance(m, dict) and m.get("enabled", True)]
        out["displays_count"] = len(enabled)
        if enabled:
            first = enabled[0]
            w = int(first.get("width") or 0)
            h = int(first.get("height") or 0)
            hz = float(first.get("refresh_rate") or first.get("refreshRate") or 0.0)
            name = str(first.get("name") or "")
            if w and h:
                hz_part = f" @ {hz:.0f} Hz" if hz > 0 else ""
                out["primary_display"] = f"{name} · {w}×{h}{hz_part}" if name else f"{w}×{h}{hz_part}"
            elif name:
                out["primary_display"] = name
    except Exception:  # noqa: BLE001
        pass
    try:
        pwr = system_core.read_power()
        if isinstance(pwr, dict):
            out["power_profile"] = str(pwr.get("active_profile") or pwr.get("profile") or "")
    except Exception:  # noqa: BLE001
        pass
    try:
        out["disk_total"], out["disk_free"], out["disk_pct"] = system_core.system_space()
    except OSError:
        pass
    return out


class HomePages(PageGroup):
    """Overview & Quick Start page."""

    PAGE_KEYS = ("home",)

    def __init__(self, app):
        super().__init__(app)
        self._snapshot: dict | None = None
        self.update_hint = ""
        self.update_row = None

    def description(self, key: str) -> str:
        return _("System snapshot, quick links, and a first-run guide for new Omarchy users.")

    def build(self, stack: Gtk.Stack, key: str) -> None:
        self.add_page(stack, key, None)

    def load(self, key: str, gen: int) -> None:
        body = self.content[key]
        if self._snapshot is None:
            self._render(body, {})

        def _done(res):
            if not self.current(key, gen):
                return
            snap = res if isinstance(res, dict) else {}
            self._snapshot = snap
            self._render(body, snap)

        run_async(self.app, collect_overview_snapshot, _done)

    def _done_steps(self) -> set[str]:
        raw = self.app.settings.get("quickstart_done")
        if not isinstance(raw, list):
            return set()
        valid = {s[0] for s in QUICKSTART_STEPS}
        return {x for x in raw if isinstance(x, str) and x in valid}

    def _toggle_step(self, step_id: str, checked: bool) -> None:
        done = self._done_steps()
        if checked:
            done.add(step_id)
        else:
            done.discard(step_id)
        self.app.set_setting("quickstart_done", sorted(done))
        if self._snapshot is not None:
            self._render(self.content["home"], self._snapshot)

    def _set_quickstart_dismissed(self, dismissed: bool) -> None:
        self.app.set_setting("quickstart_dismissed", bool(dismissed))
        self._render(self.content["home"], self._snapshot or {})

    def _open_step(self, page_key: str) -> None:
        if page_key == "shortcuts" and getattr(self.app, "shortcuts_pages", None) is not None:
            self.app.shortcuts_pages.set_filter_mode("essentials")
        self.app.show_page(page_key, return_to="home")

    def show_update_hint(self, hint):
        self.update_hint = hint
        if self.update_row is None:
            return
        self.update_row.set_title(escape(_("Updates available") if hint else _("Updates")))
        self.update_row.set_subtitle(escape(hint or " · ".join((_("Settings Manager"), _("Plugins"), _("Apps")))))
        self.review_button.set_visible(bool(hint))
        self.next_icon.set_visible(not hint)

    def _render(self, body: Gtk.Box, snap: dict) -> None:
        clear(body)

        status = Adw.PreferencesGroup(title=_("At a glance"))
        refresh = symbol_button("view-refresh-symbolic", _("Refresh"), flat=True)
        refresh.connect("clicked", lambda *_: self.refresh("home"))
        status.set_header_suffix(refresh)
        tiles = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12, row_homogeneous=True)
        status.add(tiles)
        body.append(status)

        def tile(index: int, icon: str, title: str, subtitle: str, page_key: str, warn: bool = False):
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
            head = Gtk.Box(spacing=8)
            head.append(Gtk.Image(icon_name=icon, pixel_size=19, css_classes=["sm-tile-icon"]))
            name = label(title, ("heading",), wrap=True)
            name.set_hexpand(True)
            head.append(name)
            content.append(head)
            content.append(label(subtitle, ("sm-dim",), wrap=True))
            if warn:
                content.append(label(_("Low space"), ("sm-warn",)))
            button = Gtk.Button(child=content, css_classes=["sm-tile"], hexpand=True)
            if page_key == "storage":
                button.connect("clicked", lambda *_: self.app.focus_setting("storage", "space", return_to="home"))
            else:
                button.connect("clicked", lambda *_: self.app.show_page(page_key, return_to="home"))
            tiles.attach(button, index % 2, index // 2, 1, 1)

        theme_name = snap.get("theme") or _("Current theme")
        tile(0, "applications-graphics-symbolic", _("Theme"), theme_name, "theme")

        dcount = int(snap.get("displays_count") or 0)
        dsub = snap.get("primary_display") or (_("{0} connected").format(dcount) if dcount else _("Configure monitors"))
        tile(1, "preferences-desktop-display-symbolic", _("Displays"), dsub, "displays")

        pwr = snap.get("power_profile") or _("Power profiles and idle timers")
        tile(2, "system-shutdown-symbolic", _("Power"), pwr, "power")

        disk_total = int(snap.get("disk_total") or 0)
        disk_free = int(snap.get("disk_free") or 0)
        disk_pct = float(snap.get("disk_pct") or 0.0)
        if disk_total > 0:
            disk_sub = _("{0} free of {1} ({2}% used)").format(
                format_bytes(disk_free), format_bytes(disk_total), round(disk_pct)
            )
        else:
            disk_sub = _("Drives, partitions, and memory")
        tile(3, "drive-harddisk-symbolic", _("System filesystem"), disk_sub, "storage", warn=disk_pct >= 90.0)

        updates = Adw.PreferencesGroup()
        self.update_row = row = Adw.ActionRow(activatable=True)
        row.add_prefix(Gtk.Image(icon_name="software-update-available-symbolic"))
        self.next_icon = Gtk.Image(icon_name="go-next-symbolic")
        row.add_suffix(self.next_icon)
        self.review_button = Gtk.Button(label=_("Review updates"), valign=Gtk.Align.CENTER,
                                        css_classes=["suggested-action"])
        row.add_suffix(self.review_button)
        self.review_button.connect("clicked", lambda *_: row.emit("activated"))
        row.connect("activated", lambda *_: self.app.focus_setting("settings", "updates", return_to="home"))
        self.show_update_hint(self.update_hint)
        updates.add(row)
        body.append(updates)

        # 1. Quick Start checklist (collapsible via Gtk.Revealer, non-blocking)
        dismissed = bool(self.app.settings.get("quickstart_dismissed", False))
        done = self._done_steps()
        total = len(QUICKSTART_STEPS)
        if not dismissed:
            qs_group = Adw.PreferencesGroup(
                title=_("New to Omarchy? Quick Start"),
                description=_("Admin actions only run when you click Apply or Update."),
            )
            hdr_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            progress = label(f"{len(done)} / {total}", ("sm-pill-dim",))
            hdr_box.append(progress)
            hide_btn = symbol_button("view-conceal-symbolic", _("Hide Quick Start"), flat=True)
            hide_btn.connect("clicked", lambda *_: self._set_quickstart_dismissed(True))
            hdr_box.append(hide_btn)
            qs_group.set_header_suffix(hdr_box)

            for step_id, page_key, _icon, title_en, sub_en in QUICKSTART_STEPS:
                row = Adw.ActionRow(
                    title=escape(_(title_en)),
                    subtitle=escape(_(sub_en)),
                    activatable=True,
                )
                row.set_subtitle_lines(2)
                chk = Gtk.CheckButton(active=(step_id in done), valign=Gtk.Align.CENTER)
                chk.connect("toggled", lambda btn, sid=step_id: self._toggle_step(sid, btn.get_active()))
                row.add_prefix(chk)

                # The row itself already opens the page. Avoid a second keyboard stop.
                row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["sm-dim"],
                                         tooltip_text=_("Open {0}").format(_(PAGE_MAP[page_key][1]))))
                row.connect("activated", lambda *_a, pk=page_key: self._open_step(pk))
                qs_group.add(row)

            body.append(qs_group)

            # Compact essential shortcuts keycap strip right under Quick Start
            keys_group = Adw.PreferencesGroup(title=_("Essential shortcuts"))
            wrap = Adw.WrapBox(child_spacing=8, line_spacing=8)
            wrap.set_margin_top(6)
            wrap.set_margin_bottom(6)
            wrap.set_margin_start(6)
            wrap.set_margin_end(6)
            for combo, desc_en in ESSENTIAL_KEYS_PREVIEW:
                chip = Gtk.Box(spacing=6, css_classes=["sm-bar-chip"])
                chip.append(label(combo, ("sm-group-name",)))
                chip.append(label(_(desc_en), ("sm-dim",)))
                wrap.append(chip)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["card"])
            card.append(wrap)
            keys_group.add(card)
            body.append(keys_group)

        if dismissed:
            restore_group = Adw.PreferencesGroup()
            restore_row = Adw.ActionRow(
                title=escape(_("New to Omarchy? Quick Start")),
                subtitle=escape(_("Show the first-run checklist and essential shortcuts again.")),
                activatable=True,
            )
            show_btn = Gtk.Button(label=_("Show"), valign=Gtk.Align.CENTER)
            show_btn.connect("clicked", lambda *_: self._set_quickstart_dismissed(False))
            restore_row.add_suffix(show_btn)
            restore_row.connect("activated", lambda *_: self._set_quickstart_dismissed(False))
            restore_group.add(restore_row)
            body.append(restore_group)
