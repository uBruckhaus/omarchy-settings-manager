"""Settings Manager: the Shortcuts category page and App Manager-style shortcut overlay.

Organizes live Hyprland, Omarchy default, App Manager, user, and Settings Manager
shortcuts into collapsible subcategory group cards (Custom, Apps, Navigation,
Windows & Tiling, Menus & System, Capture & Media, Clipboard & Input, Other
Originals, Disabled). Supports searching, filtering, defining new shortcuts
(command, installed app, or built-in Hyprland/Omarchy action), changing existing
shortcuts, disabling/restoring originals, removing custom shortcuts, and undo.

The Shortcut Overlay Dialog mirrors App Manager's shortcut workflow: modifier
toggles, optional two-step sequences, live key capture via an isolated Hyprland
submap (`settings-manager-capture`), conflict verdicts, a color-coded A–Z key
availability map, and clickable special keys.
"""

from __future__ import annotations

import copy
import os
import shlex
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

import corners  # noqa: E402
import screenshot  # noqa: E402
import shortcuts_core as sc  # noqa: E402
import theme  # noqa: E402
from i18n import N_, _, ngettext  # noqa: E402
from pages_base import PageGroup  # noqa: E402
from ui_helpers import (  # noqa: E402
    clear,
    copy_to_clipboard,
    escape,
    guard_text_fields,
    label,
    make_header_row,
    run_async,
)

# Subcategory metadata: (title, description, icon_name)
CATEGORY_META: dict[str, tuple[str, str, str]] = {
    "custom": (
        N_("Custom & User"),
        N_("Shortcuts you defined in Settings Manager or personal Hyprland config."),
        "starred-symbolic",
    ),
    "apps": (
        N_("Apps"),
        N_("Launch applications, terminals, browsers, and web apps."),
        "view-grid-symbolic",
    ),
    "navigation": (
        N_("Navigation & Workspaces"),
        N_("Switch workspaces, focus windows and monitors, scratchpad, and window groups."),
        "go-jump-symbolic",
    ),
    "windows": (
        N_("Windows & Tiling"),
        N_("Close, fullscreen, float, split, swap, resize, and arrange windows."),
        "window-new-symbolic",
    ),
    "system": (
        N_("Menus & System"),
        N_("Omarchy menus, bar panels, notifications, lock screen, and system toggles."),
        "preferences-system-symbolic",
    ),
    "media": (
        N_("Capture & Media"),
        N_("Screenshots, screen recording, volume, brightness, and media playback."),
        "audio-volume-high-symbolic",
    ),
    "clipboard": (
        N_("Clipboard & Input"),
        N_("Universal copy/paste, clipboard history, emojis, dictation, and keyboard layouts."),
        "edit-copy-symbolic",
    ),
    "originals": (
        N_("Other Originals"),
        N_("Additional built-in Omarchy and compositor shortcuts."),
        "preferences-desktop-keyboard-shortcuts-symbolic",
    ),
    "disabled": (
        N_("Disabled"),
        N_("Original or external shortcuts turned off here. Restore them any time."),
        "view-restore-symbolic",
    ),
}

FILTER_PILLS: tuple[tuple[str, str], ...] = (
    ("all", N_("All")),
    ("essentials", N_("Essentials")),
    ("conflicts", N_("Conflicts")),
    ("custom_all", N_("Custom")),
    ("apps", N_("Apps")),
    ("navigation", N_("Navigation")),
    ("windows", N_("Windows")),
    ("system", N_("System")),
    ("media", N_("Media")),
    ("clipboard", N_("Clipboard")),
    ("originals_all", N_("Originals")),
    ("disabled", N_("Disabled")),
)

_ESSENTIAL_TERMS: tuple[str, ...] = (
    "launcher", "terminal", "close", "kill", "workspace", "screenshot",
    "lock", "notification", "dictation", "floating", "fullscreen",
)


def _is_essential_shortcut(item: dict) -> bool:
    if item.get("entry_type") == "disabled":
        return False
    desc = str(item.get("description") or "").casefold()
    action = str(item.get("action_value") or item.get("action") or "").casefold()
    hay = f"{desc} {action}"
    return any(term in hay for term in _ESSENTIAL_TERMS)

KEY_ROWS: tuple[tuple[str, ...], ...] = (
    ("1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "minus", "equal"),
    ("Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", "bracketleft", "bracketright"),
    ("A", "S", "D", "F", "G", "H", "J", "K", "L", "semicolon", "apostrophe", "backslash"),
    ("grave", "Z", "X", "C", "V", "B", "N", "M", "comma", "period", "slash"),
    ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12"),
    ("Return", "space", "Tab", "BackSpace", "Delete", "Home", "End", "Page_Up", "Page_Down", "Insert", "Print", "Left", "Right", "Up", "Down"),
)

TWO_STEP_WINDOW_US = 3_000_000

KEY_STYLES = {
    sc.FREE: "sm-sc-free-key",
    sc.SAME: "sm-sc-own-key",
    sc.MANAGED: "sm-sc-yours-key",
    sc.CUSTOM: "sm-sc-yours-key",
    sc.OMARCHY: "sm-sc-omarchy-key",
}

MODIFIER_KEYVALS = frozenset({
    Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
    Gdk.KEY_Control_L, Gdk.KEY_Control_R,
    Gdk.KEY_Alt_L, Gdk.KEY_Alt_R,
    Gdk.KEY_Super_L, Gdk.KEY_Super_R,
    Gdk.KEY_Meta_L, Gdk.KEY_Meta_R,
    Gdk.KEY_Hyper_L, Gdk.KEY_Hyper_R,
    Gdk.KEY_ISO_Level3_Shift, Gdk.KEY_Caps_Lock, Gdk.KEY_Num_Lock,
})

# Default expanded subcategories when browsing "All" with no search query.
DEFAULT_EXPANDED = {"custom", "apps", "disabled"}


def keycaps_widget(
    combo: dict | None,
    keycode_map: dict[str, str] | None = None,
    *,
    large: bool = False,
    dim: bool = False,
) -> Gtk.Box:
    """Render a combo as tactile keycap chips: [Super] [Shift] [F]."""
    caps = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
    if not combo:
        return caps
    for part in sc.combo_parts(combo, keycode_map):
        if part is None:
            sep = Gtk.Label(label=_("then"), css_classes=["sm-dim", "sm-sc-note"], valign=Gtk.Align.CENTER)
            caps.append(sep)
            continue
        cap = Gtk.Label(label=part, valign=Gtk.Align.CENTER)
        cap.add_css_class("sm-sc-cap")
        if large:
            cap.add_css_class("sm-sc-cap-lg")
        if dim:
            cap.add_css_class("sm-sc-cap-dim")
        caps.append(cap)
    return caps


class ShortcutDialog(Adw.Window):
    """App Manager-style resizable shortcut capture & editing dialog window."""

    def __init__(
        self,
        parent_page: ShortcutsPages,
        snapshot: sc.ShortcutSnapshot,
        *,
        item: dict | None = None,
        initial_app: dict | None = None,
        initial_action_id: str = "",
        on_saved: Callable[[dict, str, str], None] | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            transient_for=parent_page.app.window,
            modal=True,
            resizable=True,
            destroy_with_parent=True,
        )
        self.parent_page = parent_page
        self.app = parent_page.app
        self.snapshot = snapshot
        self.item = copy.deepcopy(item) if item is not None else None
        self._initial_app = dict(initial_app) if initial_app is not None else None
        self._initial_action_id = str(initial_action_id or "")
        self.on_saved = on_saved
        self.on_closed = on_closed

        self.is_new = self.item is None
        self.is_custom_edit = (self.item is not None and self.item.get("entry_type") == "custom")
        self.has_target_editor = self.is_new or self.is_custom_edit

        self._capturing = False
        self._closed = False
        self._syncing = False
        self._save_size_timer = 0
        self._last_saved_size: tuple[int, int] | None = sc.normalize_dialog_size(
            self.app.settings.get("shortcut_dialog_size")
        )

        self._key: str | None = None
        self._keycode: int | None = None
        self._then: str | None = None
        self._pressed_at: int = 0
        self._target_mode: str = "command"  # "command" | "app" | "action"
        self._desktop_apps: list[dict] = []
        self._filtered_apps: list[dict] = []
        self._selected_app: dict | None = None
        self._app_actions: list[dict] = []
        self._toggles: dict[str, Gtk.ToggleButton] = {}
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}

        self.set_name("settingsmanager-window")
        if self.is_new:
            self.set_title(_("New shortcut"))
        else:
            self.set_title(_("Change shortcut"))
        self._initial_size: tuple[int, int] = (
            self._last_saved_size
            if self._last_saved_size is not None
            else (600, 660 if self.has_target_editor else 560)
        )
        self.set_size_request(*sc.DIALOG_MIN_SIZE)
        self.set_default_size(*self._initial_size)

        self.connect("realize", self._on_realize)
        self.connect("notify::is-active", self._on_window_active)
        self.connect("close-request", self._on_close_request)

        self._build_ui()
        if self.is_new and self._initial_app is not None and "app" in self._mode_buttons:
            self._mode_buttons["app"].set_active(True)
        if self.get_content() is not None:
            guard_text_fields(self.get_content(), self.app)

        # Capture-phase key handler (mirrors App Manager's on_shortcut_key)
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self._init_values()
        if self.has_target_editor:
            self._load_apps_async()

    # --- UI construction -----------------------------------------------------------------------

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(16)
        scroll.set_child(box)
        toolbar.set_content(scroll)
        self.set_content(toolbar)

        # 1. Existing shortcut summary card (when changing an existing shortcut)
        if not self.is_new and self.item is not None:
            cur_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["sm-sc-current"])
            top_line = Gtk.Box(spacing=8)
            title_lbl = label(self.item["description"], ("heading",), wrap=True)
            title_lbl.set_hexpand(True)
            top_line.append(title_lbl)
            src_pill = label(self.item.get("source_label") or "", ("sm-pill-dim",))
            top_line.append(src_pill)
            cur_box.append(top_line)

            caps_line = Gtk.Box(spacing=8)
            caps_line.append(label(_("Current:"), ("sm-dim",)))
            caps_line.append(keycaps_widget(self.item["combo"], self.snapshot.keycode_map))
            if self.item.get("orig_combo"):
                orig_txt = _("Original: {0}").format(sc.combo_label(self.item["orig_combo"], self.snapshot.keycode_map))
                orig_lbl = label(orig_txt, ("sm-dim", "caption"))
                orig_lbl.set_hexpand(True)
                orig_lbl.set_halign(Gtk.Align.END)
                caps_line.append(orig_lbl)
            cur_box.append(caps_line)

            if self.item.get("summary"):
                sum_lbl = label(self.item["summary"], ("sm-dim", "caption"), wrap=True)
                cur_box.append(sum_lbl)
            box.append(cur_box)

        # 2. Target editor (for New shortcut or editing a Settings Manager custom shortcut)
        if self.has_target_editor:
            box.append(label(_("Action"), ("sm-sc-section",)))

            mode_box = Gtk.Box(spacing=6, homogeneous=True)
            for mode_id, mode_label in (
                ("command", _("Command")),
                ("app", _("Application")),
                ("action", _("Built-in action")),
            ):
                btn = Gtk.ToggleButton(label=mode_label)
                btn.connect("toggled", self._on_mode_toggled, mode_id)
                mode_box.append(btn)
                self._mode_buttons[mode_id] = btn
            box.append(mode_box)

            # Command fields
            self._cmd_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self._desc_entry = Gtk.Entry(placeholder_text=_("Name (e.g. Toggle HDR)"))
            self._desc_entry.connect("changed", lambda *_: self._update_status())
            self._watch_entry_focus(self._desc_entry)
            self._cmd_section.append(self._desc_entry)

            self._cmd_entry = Gtk.Entry(placeholder_text=_("Command (e.g. omarchy-toggle-hdr)"))
            self._cmd_entry.connect("changed", lambda *_: self._update_status())
            self._watch_entry_focus(self._cmd_entry)
            self._cmd_section.append(self._cmd_entry)
            box.append(self._cmd_section)

            # Application & plugin picker
            self._app_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
            self._app_search = Gtk.SearchEntry(placeholder_text=_("Filter apps & Omarchy plugins (e.g. Settings Manager)…"))
            self._app_search.connect("search-changed", lambda *_: self._render_app_list())
            self._watch_entry_focus(self._app_search)
            self._app_section.append(self._app_search)

            app_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=130, max_content_height=170)
            self._app_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["boxed-list"])
            self._app_list.connect("row-selected", self._on_app_selected)
            app_scroll.set_child(self._app_list)
            self._app_section.append(app_scroll)

            self._app_action_row = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER, visible=False)
            self._app_action_row.append(label(_("Opens"), ("sm-dim",)))
            self._app_action_dropdown = Gtk.DropDown.new_from_strings([""])
            self._app_action_dropdown.set_hexpand(True)
            self._app_action_dropdown.connect("notify::selected", lambda *_: self._on_app_action_changed())
            self._app_action_row.append(self._app_action_dropdown)
            self._app_section.append(self._app_action_row)
            box.append(self._app_section)

            # Built-in Hyprland / Omarchy action dropdown
            self._action_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
            action_names = [_(a["label"]) for a in sc.BUILTIN_ACTIONS]
            self._action_dropdown = Gtk.DropDown.new_from_strings(action_names)
            self._action_dropdown.connect("notify::selected", lambda *_: self._on_builtin_selected())
            self._action_section.append(self._action_dropdown)
            box.append(self._action_section)

            # Subcategory selector
            cat_row = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
            cat_row.append(label(_("Category"), ("sm-dim",)))
            cat_labels = [_(CATEGORY_META[c][0]) for c in sc.EDITABLE_CATEGORIES]
            self._cat_dropdown = Gtk.DropDown.new_from_strings(cat_labels)
            self._cat_dropdown.set_hexpand(True)
            cat_row.append(self._cat_dropdown)
            box.append(cat_row)

            box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        # 3. Shortcut Key Picker (App Manager layout)
        key_hdr = Gtk.Box(spacing=8)
        key_title = label(_("Shortcut keys"), ("sm-sc-section",))
        key_title.set_hexpand(True)
        key_hdr.append(key_title)
        self._capture_btn = Gtk.ToggleButton(
            label=_("Record key"),
            tooltip_text=_("Capture any key combination directly, even keys normally handled by Hyprland"),
            css_classes=["sm-sc-small"],
        )
        self._capture_btn.connect("toggled", self._on_capture_toggled)
        key_hdr.append(self._capture_btn)
        box.append(key_hdr)

        # Modifier toggles
        mods_row = Gtk.Box(spacing=6, homogeneous=True)
        for mod in sc.MOD_ORDER:
            toggle = Gtk.ToggleButton(label=sc.MOD_LABELS[mod], css_classes=["sm-sc-mod"])
            toggle.connect("toggled", self._on_mod_toggled)
            mods_row.append(toggle)
            self._toggles[mod] = toggle
        box.append(mods_row)

        # Two-step option
        self._two_step = Gtk.CheckButton(
            label=_("Two steps — then press another key (e.g. Super + Alt + Space, N)"),
            tooltip_text=_(
                "Press the first combo, let go, then a single key. Several shortcuts can share the first combo, each with its own second key."
            ),
            css_classes=["sm-sc-default"],
        )
        self._two_step.connect("toggled", self._on_two_step_toggled)
        box.append(self._two_step)

        # Key display box + primary Assign button beside it (exact App Manager pattern)
        key_row = Gtk.Box(spacing=8)
        self._key_box = Gtk.Box(spacing=6, hexpand=True, css_classes=["sm-sc-key"])
        self._key_box.set_focusable(True)
        self._key_box.set_tooltip_text(_("Click here and press a key combination, or pick a key below."))
        click_key = Gtk.GestureClick()
        click_key.connect("pressed", lambda *_: self._activate_capture())
        self._key_box.add_controller(click_key)
        key_row.append(self._key_box)

        self._test_btn = Gtk.Button(
            label=_("Test"),
            tooltip_text=_("Run this shortcut's action right now to test it"),
            valign=Gtk.Align.CENTER,
            sensitive=False,
        )
        self._test_btn.connect("clicked", lambda *_: self._run_test())
        key_row.append(self._test_btn)

        self._apply_btn = Gtk.Button(
            label=_("Assign"),
            valign=Gtk.Align.CENTER,
            css_classes=["suggested-action", "sm-sc-primary"],
        )
        self._apply_btn.connect("clicked", lambda *_: self._apply())
        key_row.append(self._apply_btn)
        box.append(key_row)

        # Conflict / status verdict
        self._status = Gtk.Label(xalign=0, wrap=True, css_classes=["sm-sc-status"])
        box.append(self._status)

        # Free keys A-Z grid + legend
        self._suggest_title = label(_("Free keys"), ("sm-sc-section",))
        box.append(self._suggest_title)

        legend = Gtk.Box(spacing=12)
        for text, css in (
            ("● " + _("free"), "sm-sc-legend-free"),
            ("● " + _("yours"), "sm-sc-legend-yours"),
            ("● " + _("Omarchy default"), "sm-sc-legend-omarchy"),
        ):
            item_lbl = Gtk.Label(label=text, css_classes=["sm-sc-legend", css])
            legend.append(item_lbl)
        box.append(legend)

        self._suggest_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.append(self._suggest_rows)

    def _watch_entry_focus(self, widget: Gtk.Widget) -> None:
        focus_ctrl = Gtk.EventControllerFocus()
        focus_ctrl.connect("enter", lambda *_: self._set_capture(False))
        widget.add_controller(focus_ctrl)

    # --- Initialization ------------------------------------------------------------------------

    def _init_values(self) -> None:
        self._syncing = True
        if self.has_target_editor:
            if self.is_custom_edit and self.item is not None:
                kind = self.item.get("action_kind", "command")
                val = self.item.get("action_value", "")
                self._desc_entry.set_text(self.item.get("description", ""))
                if kind == "launch":
                    self._target_mode = "app"
                    self._selected_app = {
                        "name": self.item.get("description", ""),
                        "desktop_path": val.split(":", 1)[0],
                        "action_kind": "launch",
                        "action_value": val,
                        "actions": [],
                    }
                elif kind == "omarchy_expr" and any(a["value"] == val for a in sc.BUILTIN_ACTIONS):
                    self._target_mode = "action"
                    idx = next(i for i, a in enumerate(sc.BUILTIN_ACTIONS) if a["value"] == val)
                    self._action_dropdown.set_selected(idx)
                else:
                    self._target_mode = "command"
                    self._cmd_entry.set_text(val)
                cat = self.item.get("category", "custom")
                if cat in sc.EDITABLE_CATEGORIES:
                    self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index(cat))
            else:
                self._target_mode = "app" if self._initial_app is not None else "command"
                self._cat_dropdown.set_selected(
                    sc.EDITABLE_CATEGORIES.index("apps")
                    if self._initial_app is not None and "apps" in sc.EDITABLE_CATEGORIES
                    else 0
                )
            for mid, btn in self._mode_buttons.items():
                btn.set_active(mid == self._target_mode)
            self._sync_target_visibility()

        if self.item is not None:
            combo = self.item["combo"]
            mods = list(combo.get("mods", [])) or ["SUPER", "SHIFT"]
            for mod, toggle in self._toggles.items():
                toggle.set_active(mod in mods)
            if self.is_custom_edit:
                self._key = combo.get("key")
                self._then = combo.get("then")
                self._two_step.set_active(bool(self._then))
            else:
                # Rebinding an existing shortcut: keep its modifiers preselected, key open to press
                self._key = None
                self._then = None
                self._two_step.set_active(False)
        else:
            for mod, toggle in self._toggles.items():
                toggle.set_active(mod in ("SUPER", "SHIFT"))
            self._key = None
            self._then = None
            self._two_step.set_active(False)
        self._syncing = False

        self._update_status()
        if not self.has_target_editor or self._initial_app is not None:
            GLib.idle_add(self._activate_capture)
        else:
            GLib.idle_add(self._focus_initial_editor)

    def _focus_initial_editor(self) -> bool:
        if self._closed:
            return False
        if self._target_mode == "command":
            self._desc_entry.grab_focus()
        elif self._target_mode == "app":
            self._app_search.grab_focus()
        return False

    def _load_apps_async(self) -> None:
        def worker():
            return sc.list_app_targets()

        def done(apps):
            if self._closed or not isinstance(apps, list):
                return
            self._desktop_apps = apps
            self._apply_initial_app()
            self._render_app_list()

        run_async(self.app, worker, done)

    def _apply_initial_app(self) -> None:
        if self._initial_app is None:
            return
        want = self._initial_app
        want_id = str(want.get("id") or want.get("desktop_id") or "")
        want_path = str(want.get("path") or want.get("desktop") or "")
        want_name = str(want.get("name") or "")
        match = None
        for info in self._desktop_apps:
            if want_path and info.get("desktop_path") == want_path:
                match = info
                break
            if want_id and info.get("desktop_id") == want_id:
                match = info
                break
        if match is None and want_name:
            lower = want_name.casefold()
            for info in self._desktop_apps:
                if info.get("name", "").casefold() == lower:
                    match = info
                    break
        if match is None:
            # Synthesize an app target for AppImages / launchers without a standard .desktop discovery match.
            target_path = want_path or str(want.get("file") or want.get("program") or "")
            if not target_path:
                return
            kind = "launch" if want_path else "command"
            match = {
                "name": want_name or want_id or os.path.basename(target_path),
                "desktop_id": want_id or os.path.basename(target_path),
                "desktop_path": want_path,
                "exec": str(want.get("exec") or target_path),
                "action_kind": kind,
                # a bare program path becomes a shell command: quote it (file names are data)
                "action_value": target_path if kind == "launch" else shlex.quote(target_path),
                "subtitle": want_id or os.path.basename(target_path),
                "actions": [
                    {
                        "id": a["id"],
                        "name": a["name"],
                        "action_kind": "launch",
                        "action_value": f"{want_path}:{a['id']}",
                    }
                    for a in (want.get("actions") or [])
                    if want_path and isinstance(a, dict) and a.get("id") and a.get("name")
                ],
            }
            self._desktop_apps = [match, *self._desktop_apps]
        self._selected_app = match
        actions = list(match.get("actions") or [])
        self._app_actions = actions
        self._syncing = True
        if actions:
            labels = [match["name"]] + [_(a["name"]) for a in actions]
            self._app_action_dropdown.set_model(Gtk.StringList.new(labels))
            sel_idx = 0
            if self._initial_action_id:
                for i, act in enumerate(actions):
                    if act.get("id") == self._initial_action_id:
                        sel_idx = i + 1
                        break
            self._app_action_dropdown.set_selected(sel_idx)
            self._app_action_row.set_visible(True)
        else:
            self._app_action_row.set_visible(False)
        self._syncing = False
        if match.get("desktop_id") == "ubruckhaus.settings-manager" and "system" in sc.EDITABLE_CATEGORIES:
            self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index("system"))
        elif "apps" in sc.EDITABLE_CATEGORIES:
            self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index("apps"))
        self._update_status()

    def _render_app_list(self) -> None:
        clear(self._app_list)
        q = self._app_search.get_text().strip().casefold()
        self._filtered_apps = [
            a for a in self._desktop_apps
            if not q
            or q in a["name"].casefold()
            or q in a["desktop_id"].casefold()
            or q in a.get("subtitle", "").casefold()
            or any(q in act["name"].casefold() for act in a.get("actions", []))
        ][:80]
        sel_val = self._selected_app.get("action_value", "") if self._selected_app else ""
        sel_path = self._selected_app.get("desktop_path", "") if self._selected_app else ""
        selected_row = None
        for app_info in self._filtered_apps:
            row = Adw.ActionRow(
                title=escape(app_info["name"]),
                subtitle=escape(app_info.get("subtitle") or app_info["desktop_id"]),
            )
            row._app_info = app_info
            self._app_list.append(row)
            if (sel_val and app_info.get("action_value") == sel_val) or (
                sel_path and app_info.get("desktop_path") and app_info["desktop_path"] == sel_path
            ):
                selected_row = row
        if not self._filtered_apps:
            msg = _("Loading applications…") if not self._desktop_apps and not q else _("No matching applications.")
            self._app_list.append(Adw.ActionRow(title=msg, sensitive=False))
        elif selected_row is not None:
            self._app_list.select_row(selected_row)

    def _on_app_selected(self, _lb, row) -> None:
        info = getattr(row, "_app_info", None) if row is not None else None
        if info is None:
            return
        self._selected_app = info
        actions = list(info.get("actions") or [])
        self._app_actions = actions
        self._syncing = True
        if actions:
            labels = [info["name"]] + [_(a["name"]) for a in actions]
            self._app_action_dropdown.set_model(Gtk.StringList.new(labels))
            self._app_action_dropdown.set_selected(0)
            self._app_action_row.set_visible(True)
        else:
            self._app_action_row.set_visible(False)
        self._syncing = False
        if info.get("desktop_id") == "ubruckhaus.settings-manager" and "system" in sc.EDITABLE_CATEGORIES:
            self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index("system"))
        elif "apps" in sc.EDITABLE_CATEGORIES:
            self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index("apps"))
        self._update_status()

    def _on_app_action_changed(self) -> None:
        if not self._syncing:
            self._update_status()

    def _on_builtin_selected(self) -> None:
        if self._syncing:
            return
        idx = self._action_dropdown.get_selected()
        if 0 <= idx < len(sc.BUILTIN_ACTIONS):
            cat = sc.BUILTIN_ACTIONS[idx]["category"]
            if cat in sc.EDITABLE_CATEGORIES:
                self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index(cat))
        self._update_status()

    def _on_mode_toggled(self, btn: Gtk.ToggleButton, mode_id: str) -> None:
        if self._syncing:
            return
        if not btn.get_active():
            if self._target_mode == mode_id:
                self._syncing = True
                btn.set_active(True)
                self._syncing = False
            return
        self._syncing = True
        self._target_mode = mode_id
        for mid, other in self._mode_buttons.items():
            if mid != mode_id:
                other.set_active(False)
        self._sync_target_visibility()
        if mode_id == "app" and "apps" in sc.EDITABLE_CATEGORIES:
            self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index("apps"))
        elif mode_id == "action":
            idx = self._action_dropdown.get_selected()
            if 0 <= idx < len(sc.BUILTIN_ACTIONS):
                cat = sc.BUILTIN_ACTIONS[idx]["category"]
                if cat in sc.EDITABLE_CATEGORIES:
                    self._cat_dropdown.set_selected(sc.EDITABLE_CATEGORIES.index(cat))
        self._syncing = False
        self._update_status()

    def _sync_target_visibility(self) -> None:
        self._cmd_section.set_visible(self._target_mode == "command")
        self._app_section.set_visible(self._target_mode == "app")
        self._action_section.set_visible(self._target_mode == "action")

    # --- Capture submap & key handling ---------------------------------------------------------

    def _activate_capture(self) -> bool:
        if self._closed:
            return False
        self._key_box.grab_focus()
        self._set_capture(True)
        return False

    def _on_capture_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._syncing:
            return
        if btn.get_active():
            self._key_box.grab_focus()
            self._set_capture(True)
        else:
            self._set_capture(False)

    def _set_capture(self, enabled: bool) -> None:
        if self._closed:
            enabled = False
        if enabled == self._capturing:
            return
        self._capturing = enabled
        self._syncing = True
        self._capture_btn.set_active(enabled)
        self._syncing = False
        if enabled:
            self._key_box.add_css_class("sm-sc-key-recording")
            sc.enter_capture()
        else:
            self._key_box.remove_css_class("sm-sc-key-recording")
            sc.leave_capture()
        try:
            surface = self.get_surface()
            if surface is not None:
                if enabled:
                    surface.inhibit_system_shortcuts(None)
                else:
                    surface.restore_system_shortcuts()
        except Exception:  # noqa: BLE001
            pass

    def _on_realize(self, *_args) -> None:
        surface = self.get_surface()
        if surface is not None:
            surface.connect("notify::width", lambda *_: self._schedule_save_size())
            surface.connect("notify::height", lambda *_: self._schedule_save_size())

    def _schedule_save_size(self) -> None:
        if self._closed:
            return
        if self._save_size_timer:
            GLib.source_remove(self._save_size_timer)
        self._save_size_timer = GLib.timeout_add(300, self._save_size_timeout)

    def _save_size_timeout(self) -> bool:
        self._save_size_timer = 0
        self._persist_size()
        return False

    def _persist_size(self) -> None:
        w, h = self.get_width(), self.get_height()
        if w <= 0 or h <= 0:
            return
        norm = sc.normalize_dialog_size((int(w), int(h)))
        if norm is None:
            return
        if self._last_saved_size is None and norm == self._initial_size:
            return
        if norm == self._last_saved_size:
            return
        self._last_saved_size = norm
        self.app.set_setting("shortcut_dialog_size", list(norm))

    def _on_window_active(self, window, _param) -> None:
        if not window.is_active():
            self._set_capture(False)

    def _on_close_request(self, *_args) -> bool:
        if self._save_size_timer:
            GLib.source_remove(self._save_size_timer)
            self._save_size_timer = 0
        self._persist_size()
        self._closed = True
        self._set_capture(False)
        if self.on_closed is not None:
            self.on_closed()
        return False

    def _typing_in_entry(self) -> bool:
        focus = self.get_focus()
        return isinstance(focus, (Gtk.Text, Gtk.Entry, Gtk.SearchEntry, Gtk.TextView))

    def _on_key_pressed(self, controller, keyval: int, keycode: int, state) -> bool:
        if self._closed:
            return False
        if not self._capturing and screenshot.handle_key(self.app, self, keyval, state):
            return True
        if self._typing_in_entry():
            return False

        if keyval == Gdk.KEY_Escape:
            self._set_capture(False)
            self.close()
            return True

        if not self._capturing:
            return False

        any_mod = (
            Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.SHIFT_MASK
            | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
        )
        # Plain Enter commits when ready; with modifiers it captures Return itself.
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter) and not (state & any_mod):
            if self._apply_btn.get_sensitive():
                self._apply()
            return True
        if keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab) and not (state & any_mod):
            return False
        if keyval in MODIFIER_KEYVALS:
            return True

        base = Gdk.keyval_to_lower(keyval)
        try:
            display = self.get_display() or Gdk.Display.get_default()
            if display is not None:
                ok, keys, keyvals = display.map_keycode(keycode)
                group = controller.get_group()
                if ok:
                    for entry, value in zip(keys, keyvals):
                        if entry.level == 0 and entry.group == group:
                            base = value
                            break
        except Exception:  # noqa: BLE001
            pass

        name = Gdk.keyval_name(base) or ""
        if sc.make_combo([], name) is None:
            self._key = None
            self._keycode = None
            self._show_keys(None)
            self._set_status(_("That key cannot be used for a shortcut."), "sm-sc-info")
            return True

        held = {
            "SUPER": Gdk.ModifierType.SUPER_MASK,
            "SHIFT": Gdk.ModifierType.SHIFT_MASK,
            "CTRL": Gdk.ModifierType.CONTROL_MASK,
            "ALT": Gdk.ModifierType.ALT_MASK,
        }
        mods = [mod for mod, mask in held.items() if state & mask]
        now = GLib.get_monotonic_time()
        if (
            not mods
            and self._key
            and not self._two_step.get_active()
            and now - self._pressed_at < TWO_STEP_WINDOW_US
        ):
            self._syncing = True
            self._two_step.set_active(True)
            self._syncing = False
        if mods:
            self._pressed_at = now
        if not mods and self._picking_then():
            self._then = sc.make_combo([], name)["key"]
            self._update_status()
            return True
        if not mods:
            mods = self._selected_mods()
        self._set_combo(mods, name, keycode)
        return True

    # --- Combo state & conflict classification -------------------------------------------------

    def _selected_mods(self) -> list[str]:
        return [mod for mod, toggle in self._toggles.items() if toggle.get_active()]

    def _picking_then(self) -> bool:
        return self._two_step.get_active() and bool(self._key)

    def _current_combo(self) -> dict | None:
        if not self._key:
            return None
        mods = self._selected_mods()
        if self._two_step.get_active():
            return sc.make_combo(mods, self._key, self._then) if self._then else None
        return sc.make_combo(mods, self._key)

    def _on_mod_toggled(self, _toggle) -> None:
        if not self._syncing:
            self._update_status()

    def _on_two_step_toggled(self, _check) -> None:
        if not self._syncing:
            self._then = None
            self._update_status()

    def _set_combo(self, mods: list[str], key: str | None, keycode: int | None) -> None:
        self._syncing = True
        for mod, toggle in self._toggles.items():
            toggle.set_active(mod in mods)
        self._syncing = False
        self._key = key
        self._keycode = keycode
        self._then = None
        self._update_status()

    def _pick_key(self, mods: list[str], key: str) -> None:
        combo = sc.make_combo(mods, key)
        current = self._current_combo()
        if combo and current and sc.combo_id(combo) == sc.combo_id(current):
            self._set_combo(mods, None, None)
        else:
            self._set_combo(mods, key, None)

    def _pick_then(self, key: str) -> None:
        same = self._then is not None and self._then.casefold() == str(key).casefold()
        self._then = None if same else key
        self._update_status()

    def _classify(self, combo: dict) -> tuple[str, str]:
        editing_id = self.item["id"] if self.item else None
        editing_combo = self.item["combo"] if (self.item and not self.is_custom_edit) else None
        return self.snapshot.classify(
            combo,
            editing_id=editing_id,
            editing_combo=editing_combo,
            keycode=self._keycode if self._key and combo["key"].casefold() == self._key.casefold() else None,
        )

    def _resolved_target(self) -> tuple[str, str, str, str]:
        """Return (description, action_kind, action_value, category) or ('', '', '', '') if incomplete."""
        if not self.has_target_editor and self.item is not None:
            return (
                self.item["description"],
                self.item["action_kind"],
                self.item["action_value"],
                self.item.get("category", "originals"),
            )
        cat_idx = self._cat_dropdown.get_selected()
        category = sc.EDITABLE_CATEGORIES[cat_idx] if 0 <= cat_idx < len(sc.EDITABLE_CATEGORIES) else "custom"
        if self._target_mode == "command":
            cmd = self._cmd_entry.get_text().strip()
            desc = self._desc_entry.get_text().strip() or sc.summarize_action("command", cmd)
            if not cmd:
                return "", "", "", category
            return desc, "command", cmd, category
        if self._target_mode == "app":
            if not self._selected_app:
                return "", "", "", category
            if self._app_actions and self._app_action_row.get_visible():
                sel_idx = self._app_action_dropdown.get_selected()
                if 1 <= sel_idx <= len(self._app_actions):
                    act = self._app_actions[sel_idx - 1]
                    desc = f"{self._selected_app['name']} — {act['name']}"
                    return desc, act["action_kind"], act["action_value"], category
            kind = self._selected_app.get("action_kind") or "launch"
            val = self._selected_app.get("action_value") or self._selected_app.get("desktop_path") or ""
            return self._selected_app["name"], kind, val, category
        idx = self._action_dropdown.get_selected()
        if 0 <= idx < len(sc.BUILTIN_ACTIONS):
            act = sc.BUILTIN_ACTIONS[idx]
            return act["label"], act["kind"], act["value"], category
        return "", "", "", category

    def _show_keys(self, combo: dict | None) -> None:
        clear(self._key_box)
        if combo:
            self._key_box.append(keycaps_widget(combo, self.snapshot.keycode_map, large=True))
            return
        mods = self._selected_mods()
        if self._picking_then():
            self._key_box.append(keycaps_widget({"mods": mods, "key": self._key}, self.snapshot.keycode_map, large=True))
            self._key_box.append(label(_("then"), ("sm-dim", "sm-sc-note")))
            ph = label(_("a second key"), ("sm-sc-placeholder",))
            ph.set_valign(Gtk.Align.CENTER)
            self._key_box.append(ph)
            return
        if mods:
            caps = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            for mod in mods:
                caps.append(Gtk.Label(label=sc.MOD_LABELS[mod], css_classes=["sm-sc-cap", "sm-sc-cap-lg"], valign=Gtk.Align.CENTER))
            self._key_box.append(caps)
        ph = label(_("press or pick a key"), ("sm-sc-placeholder",))
        ph.set_valign(Gtk.Align.CENTER)
        self._key_box.append(ph)

    def _render_suggestions(self) -> None:
        clear(self._suggest_rows)
        mods = self._selected_mods()
        if self._picking_then():
            first_lbl = sc.combo_label({"mods": mods, "key": self._key}, self.snapshot.keycode_map)
            self._suggest_title.set_label(_("Second key after {0}").format(first_lbl))
        elif mods:
            mod_lbl = " + ".join(sc.MOD_LABELS[m] for m in mods)
            self._suggest_title.set_label(_("Keys with {0}").format(mod_lbl))
        else:
            self._suggest_title.set_label(_("Free keys"))
            self._suggest_rows.append(label(_("Choose modifiers above to see every key."), ("sm-dim",)))
            return

        for row_keys in KEY_ROWS:
            row_box = Gtk.FlowBox(
                selection_mode=Gtk.SelectionMode.NONE,
                max_children_per_line=15,
                min_children_per_line=6,
                column_spacing=4,
                row_spacing=4,
                homogeneous=False,
            )
            for key_name in row_keys:
                combo = (
                    sc.make_combo(mods, self._key, key_name)
                    if self._picking_then()
                    else sc.make_combo(mods, key_name)
                )
                btn = Gtk.Button(
                    label=sc.key_label(key_name, self.snapshot.keycode_map),
                    css_classes=["sm-sc-letter" if len(key_name) == 1 else "sm-sc-other"],
                )
                self._style_chip(btn, combo)
                btn.connect(
                    "clicked",
                    lambda *_, k=key_name: (
                        self._pick_then(k) if self._picking_then()
                        else self._pick_key(self._selected_mods(), k)
                    ),
                )
                row_box.append(btn)
            self._suggest_rows.append(row_box)

    def _style_chip(self, chip: Gtk.Button, combo: dict) -> None:
        level, owner = self._classify(combo)
        chip.add_css_class("sm-sc-keychip")
        for css in KEY_STYLES.values():
            chip.remove_css_class(css)
        chip.add_css_class(KEY_STYLES.get(level, "sm-sc-free-key"))
        if combo.get("then"):
            picked = bool(self._then) and combo["then"].casefold() == self._then.casefold()
        else:
            picked = bool(self._key) and combo["key"].casefold() == self._key.casefold()
        (chip.add_css_class if picked else chip.remove_css_class)("sm-sc-key-picked")

        lbl = sc.combo_label(combo, self.snapshot.keycode_map)
        if level == sc.FREE:
            tip = _("{0} — free").format(lbl)
        elif level == sc.SAME:
            tip = _("{0} — current shortcut").format(lbl)
        elif level == sc.OMARCHY:
            tip = _("{0} — Omarchy default “{1}”; click to rebind").format(lbl, owner)
        else:
            tip = _("{0} — your binding “{1}”; click to rebind").format(lbl, owner)
        chip.set_tooltip_text(tip)

    def _set_status(
        self,
        text: str,
        level_css: str,
        button_label: str | None = None,
        button_style: str | None = None,
        enabled: bool = False,
    ) -> None:
        for css in ("sm-sc-free", "sm-sc-warn", "sm-sc-hint-omarchy", "sm-sc-danger", "sm-sc-info"):
            self._status.remove_css_class(css)
        self._status.add_css_class(level_css)
        self._status.set_label(text)
        for css in ("sm-sc-warn-btn", "sm-sc-omarchy-btn"):
            self._apply_btn.remove_css_class(css)
        if button_style:
            self._apply_btn.add_css_class(button_style)
        default_lbl = N_("Change") if not self.is_new else N_("Assign")
        self._apply_btn.set_label(_(button_label or default_lbl))
        self._apply_btn.set_sensitive(enabled)

    def _update_status(self) -> None:
        combo = self._current_combo()
        self._show_keys(combo)
        self._render_suggestions()

        desc, kind, val, _cat = self._resolved_target()
        can_test = bool(val) and kind in ("command", "launch", "omarchy_expr")
        self._test_btn.set_sensitive(can_test)
        if self.has_target_editor and not val:
            if self._target_mode == "command":
                self._set_status(_("Enter a command to run, then choose a key combination."), "sm-sc-info")
            elif self._target_mode == "app":
                self._set_status(_("Select an application, then choose a key combination."), "sm-sc-info")
            else:
                self._set_status(_("Choose an action, then choose a key combination."), "sm-sc-info")
            return

        if combo is None:
            if self._picking_then():
                self._set_status(_("Now press the second key on its own, or pick one below."), "sm-sc-info")
            elif self._two_step.get_active():
                self._set_status(_("Press the first combo (with modifiers), or pick a key below."), "sm-sc-info")
            else:
                self._set_status(_("Press a key, or pick a free key below."), "sm-sc-info")
            return

        if not combo["mods"]:
            self._set_status(_("Choose at least one modifier — Super is recommended."), "sm-sc-info")
            return

        level, owner = self._classify(combo)
        if level == sc.SAME and not self.is_custom_edit:
            self._set_status(_("That is the current key — press a different one."), "sm-sc-info")
            return

        if level in (sc.FREE, sc.SAME):
            tip = "" if "SUPER" in combo["mods"] else " " + _("Without Super, apps can no longer receive it.")
            btn_lbl = N_("Save") if self.is_custom_edit else (N_("Change") if not self.is_new else N_("Assign"))
            self._set_status(_("✓ Free.") + tip, "sm-sc-free", btn_lbl, None, True)
        elif level == sc.MANAGED:
            self._set_status(
                _("Already assigned to “{0}”. Assigning replaces it.").format(owner),
                "sm-sc-warn", N_("Replace"), "sm-sc-warn-btn", True,
            )
        elif level == sc.CUSTOM:
            self._set_status(
                _("Your binding “{0}”. Assigning turns it off while this shortcut exists; removing brings it back.").format(owner),
                "sm-sc-warn", N_("Rebind"), "sm-sc-warn-btn", True,
            )
        else:
            self._set_status(
                _("Omarchy default “{0}”. Assigning turns it off while this shortcut exists; removing brings it back.").format(owner),
                "sm-sc-hint-omarchy", N_("Rebind"), "sm-sc-omarchy-btn", True,
            )

    # --- Test & Commit -------------------------------------------------------------------------

    def _run_test(self) -> None:
        desc, kind, val, _cat = self._resolved_target()
        if not val:
            return
        self._set_capture(False)
        self._test_btn.set_sensitive(False)

        def worker():
            ok, msg = sc.test_action(kind, val)
            return {"ok": ok, "msg": msg}

        def done(res):
            if self._closed:
                return
            self._test_btn.set_sensitive(True)
            if isinstance(res, dict) and res.get("ok"):
                self._set_status(_("✓ Tested — ran “{0}”.").format(desc or val), "sm-sc-free",
                                 self._apply_btn.get_label(), None, self._apply_btn.get_sensitive())
            else:
                err = (res.get("msg") if isinstance(res, dict) else "") or _("unknown error")
                self._set_status(_("Could not test shortcut: {0}").format(err), "sm-sc-danger",
                                 self._apply_btn.get_label(), None, self._apply_btn.get_sensitive())

        run_async(self.app, worker, done)

    def _apply(self) -> None:
        combo = self._current_combo()
        desc, kind, val, cat = self._resolved_target()
        if combo is None or not combo["mods"] or not val:
            return
        level, owner = self._classify(combo)
        replaces = owner if level in (sc.CUSTOM, sc.OMARCHY) else ""

        state = self.snapshot.state
        if self.is_new:
            nxt, err = sc.add_custom(state, combo, desc, kind, val, cat, replaces=replaces)
            toast = _("Added shortcut {0} → {1}").format(sc.combo_label(combo, self.snapshot.keycode_map), desc)
            undo_lbl = _("Add shortcut")
        elif self.is_custom_edit and self.item is not None:
            nxt, err = sc.update_custom(state, self.item["id"], combo, desc, kind, val, cat, replaces=replaces)
            toast = _("Updated shortcut {0} → {1}").format(sc.combo_label(combo, self.snapshot.keycode_map), desc)
            undo_lbl = _("Update shortcut")
        elif self.item is not None:
            orig_combo = self.item.get("orig_combo") or self.item["combo"]
            override_id = self.item["id"] if self.item.get("entry_type") == "override" else None
            nxt, err = sc.rebind_shortcut(
                state,
                orig_combo=orig_combo,
                new_combo=combo,
                description=self.item["description"],
                action_kind=self.item["action_kind"],
                action_value=self.item["action_value"],
                category=self.item.get("category", "originals"),
                orig_source=self.item.get("source_label") or "Omarchy",
                replaces=replaces,
                override_id=override_id,
            )
            toast = _("Changed {0} to {1}").format(
                self.item["description"],
                sc.combo_label(combo, self.snapshot.keycode_map),
            )
            undo_lbl = _("Change shortcut")
        else:
            return

        if nxt is None:
            self._set_status(err or _("Invalid shortcut"), "sm-sc-danger")
            return

        self._persist_size()
        self._set_capture(False)
        self.close()
        if self.on_saved is not None:
            self.on_saved(nxt, undo_lbl, toast, (kind, val, desc))


class ShortcutsPages(PageGroup):
    PAGE_KEYS = ("shortcuts",)

    def __init__(self, app) -> None:
        super().__init__(app)
        self.search: dict[str, Gtk.SearchEntry] = {}
        self.snapshot: sc.ShortcutSnapshot | None = None
        self.undo = sc.UndoBuffer()
        self._filter_mode: str = "all"
        self._expanded: set[str] = set(DEFAULT_EXPANDED)
        self._all_expanded: bool = False
        self._mutating: bool = False
        self._css_provider: Gtk.CssProvider | None = None
        self._pill_buttons: dict[str, Gtk.ToggleButton] = {}
        self._conflict_ids: set[str] = set()
        self._syncing_pills: bool = False
        self._cards_box: Gtk.Box | None = None
        self._filter_box: Gtk.FlowBox | None = None
        self._expand_btn: Gtk.Button | None = None
        self._copy_btn: Gtk.Button | None = None
        self._dialog: ShortcutDialog | None = None

    def description(self, key: str) -> str:
        return _("View, organize, change, remove, and define Hyprland keyboard shortcuts.")

    def _corner_radius(self) -> int:
        try:
            return int(corners.radius(self.app.settings["corners"], self.app.window_rounding))
        except Exception:  # noqa: BLE001
            return 8

    def _install_css(self) -> None:
        colors = theme.effective_colors(theme.read_colors())
        radius = self._corner_radius()
        small = min(radius, 6)
        control = min(radius, 8)
        fg = colors["foreground"]
        bg = colors["background"]
        accent = colors["accent"]
        green = colors["green"]
        yellow = colors["yellow"]
        red = colors["red"]
        muted = colors["muted"]
        accent_fg = theme._on_color(accent)
        yellow_fg = theme._on_color(yellow)
        card = f"color-mix(in srgb, {fg} 5%, {bg})"

        css = (
            f".sm-sc-cap {{ font-size: 12px; font-weight: 600; padding: 2px 7px; border-radius: {small}px; "
            f"border: 1px solid color-mix(in srgb, {fg} 32%, transparent); border-bottom-width: 2px; "
            f"background: color-mix(in srgb, {fg} 7%, transparent); }}\n"
            f".sm-sc-cap-lg {{ font-size: 15px; padding: 4px 10px; }}\n"
            ".sm-sc-cap-dim { opacity: 0.5; }\n"
            ".sm-sc-note { font-size: 11px; }\n"
            f".sm-sc-section {{ font-size: 0.85em; font-weight: 600; color: {muted}; margin-top: 2px; }}\n"
            f".sm-sc-current {{ background: {card}; border: 1px solid color-mix(in srgb, {fg} 14%, transparent); "
            f"border-radius: {radius}px; padding: 10px 12px; }}\n"
            f".sm-sc-key {{ min-height: 40px; padding: 6px 12px; border-radius: {control}px; "
            f"background: {card}; border: 1px solid color-mix(in srgb, {fg} 20%, transparent); }}\n"
            f".sm-sc-key.sm-sc-key-recording {{ border: 2px solid {accent}; padding: 5px 11px; "
            f"background: color-mix(in srgb, {accent} 10%, {card}); }}\n"
            f".sm-sc-placeholder {{ font-style: italic; font-size: 13px; color: {muted}; }}\n"
            f".sm-sc-mod:checked {{ background: {accent}; color: {accent_fg}; }}\n"
            f".sm-sc-mod:checked label {{ color: {accent_fg}; font-weight: 600; }}\n"
            f".sm-sc-small {{ font-size: 12px; padding: 2px 10px; min-height: 0; }}\n"
            f".sm-sc-default label {{ font-size: 12px; color: {muted}; }}\n"
            ".sm-sc-status { font-size: 12px; min-height: 18px; }\n"
            f".sm-sc-free {{ color: {green}; }}\n"
            f".sm-sc-warn {{ color: {yellow}; }}\n"
            f".sm-sc-hint-omarchy {{ color: {accent}; }}\n"
            f".sm-sc-danger {{ color: {red}; }}\n"
            f".sm-sc-info {{ color: {muted}; }}\n"
            f"button.sm-sc-primary.sm-sc-warn-btn {{ background: {yellow}; color: {yellow_fg}; }}\n"
            f"button.sm-sc-primary.sm-sc-omarchy-btn {{ background: {accent}; color: {accent_fg}; }}\n"
            f".sm-sc-letter {{ font-size: 11px; border-radius: {control}px; padding: 3px 0; "
            f"min-height: 0; min-width: 26px; background: transparent; border: 1px solid; }}\n"
            f".sm-sc-other {{ font-size: 11px; border-radius: {control}px; padding: 3px 8px; "
            f"min-height: 0; background: transparent; border: 1px solid color-mix(in srgb, {fg} 22%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-free-key, button.sm-sc-keychip.sm-sc-free-key label "
            f"{{ color: {green}; border-color: color-mix(in srgb, {green} 55%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-yours-key, button.sm-sc-keychip.sm-sc-yours-key label "
            f"{{ color: {yellow}; border-color: color-mix(in srgb, {yellow} 60%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-omarchy-key, button.sm-sc-keychip.sm-sc-omarchy-key label "
            f"{{ color: {accent}; border-color: color-mix(in srgb, {accent} 60%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-own-key, button.sm-sc-keychip.sm-sc-own-key label "
            f"{{ color: {fg}; border-color: {accent}; }}\n"
            f"button.sm-sc-keychip.sm-sc-free-key:hover {{ background: color-mix(in srgb, {green} 16%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-yours-key:hover {{ background: color-mix(in srgb, {yellow} 16%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-omarchy-key:hover {{ background: color-mix(in srgb, {accent} 16%, transparent); }}\n"
            f"button.sm-sc-keychip.sm-sc-key-picked {{ background: color-mix(in srgb, {fg} 18%, transparent); border-width: 2px; }}\n"
            ".sm-sc-legend { font-size: 11px; }\n"
            f".sm-sc-legend-free {{ color: {green}; }}\n"
            f".sm-sc-legend-yours {{ color: {yellow}; }}\n"
            f".sm-sc-legend-omarchy {{ color: {accent}; }}\n"
            f".sm-sc-pill {{ padding: 3px 10px; min-height: 0; font-size: 12px; border-radius: 999px; "
            f"background: {card}; border: 1px solid color-mix(in srgb, {fg} 14%, transparent); }}\n"
            f".sm-sc-pill:checked {{ background: {accent}; color: {accent_fg}; border-color: {accent}; }}\n"
            f".sm-sc-pill:checked label {{ color: {accent_fg}; font-weight: 600; }}\n"
            f".sm-sc-pill.sm-sc-pill-conflict {{ border-color: color-mix(in srgb, {yellow} 70%, transparent); color: {yellow}; }}\n"
            f".sm-sc-pill.sm-sc-pill-conflict:checked {{ background: {yellow}; color: {yellow_fg}; border-color: {yellow}; }}\n"
            f".sm-sc-pill.sm-sc-pill-conflict:checked label {{ color: {yellow_fg}; font-weight: 600; }}\n"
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
        self._install_css()

    # --- Building --------------------------------------------------------------------------------

    def build(self, stack: Gtk.Stack, key: str) -> None:
        self._install_css()

        self._new_btn = Gtk.Button(
            label=_("New shortcut"),
            valign=Gtk.Align.CENTER,
            css_classes=["suggested-action"],
        )
        self._new_btn.connect("clicked", lambda *_: self._open_dialog(None))

        self._copy_btn = Gtk.Button(
            label=_("Copy cheat sheet"),
            tooltip_text=_("Copy active shortcuts as a Markdown table"),
            valign=Gtk.Align.CENTER,
            sensitive=False,
        )
        self._copy_btn.connect("clicked", lambda *_: self._copy_cheatsheet())

        self._undo_btn = Gtk.Button(
            icon_name="edit-undo-symbolic",
            tooltip_text=_("Undo last change"),
            valign=Gtk.Align.CENTER,
            sensitive=False,
        )
        self._undo_btn.connect("clicked", lambda *_: self._do_undo())

        header = make_header_row(
            self.description(key),
            lambda k=key: self.refresh(k),
            (self._new_btn, self._copy_btn, self._undo_btn),
        )
        content = self.add_page(stack, key, header)

        # Search + Expand/Collapse controls
        tools = Gtk.Box(spacing=8)
        search = Gtk.SearchEntry(
            placeholder_text=_("Search shortcuts, keys, or commands…"),
            hexpand=True,
        )
        search.connect("search-changed", lambda *_: self._render_cards())
        self.search[key] = search
        tools.append(search)

        self._expand_btn = Gtk.Button(
            label=_("Expand all"),
            valign=Gtk.Align.CENTER,
            css_classes=["flat"],
        )
        self._expand_btn.connect("clicked", lambda *_: self._toggle_expand_all())
        tools.append(self._expand_btn)
        content.append(tools)

        # Subcategory filter pills
        self._filter_box = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            max_children_per_line=12,
            column_spacing=6,
            row_spacing=6,
            homogeneous=False,
        )
        for fid, flabel in FILTER_PILLS:
            btn = Gtk.ToggleButton(label=_(flabel), css_classes=["sm-sc-pill"])
            btn.set_active(fid == "all")
            btn.connect("toggled", self._on_filter_toggled, fid)
            self._filter_box.append(btn)
            self._pill_buttons[fid] = btn
        content.append(self._filter_box)

        self._cards_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.append(self._cards_box)

        guard_text_fields(content, self.app)

    # --- Loading & rendering ---------------------------------------------------------------------

    def load(self, key: str, gen: int) -> None:
        if self._cards_box is not None and self.snapshot is None:
            clear(self._cards_box)
            grp = Adw.PreferencesGroup()
            grp.add(Adw.ActionRow(title=_("Loading shortcuts…")))
            self._cards_box.append(grp)
        seq = getattr(self, "_snapshot_seq", 0)

        def worker():
            return sc.load_snapshot()

        def done(result):
            if not self.current(key, gen):
                return
            if self._mutating or getattr(self, "_snapshot_seq", 0) != seq:
                return
            if not isinstance(result, sc.ShortcutSnapshot):
                if self._cards_box is not None:
                    clear(self._cards_box)
                    grp = Adw.PreferencesGroup()
                    grp.add(Adw.ActionRow(title=_("Could not read Hyprland shortcuts.")))
                    self._cards_box.append(grp)
                return
            self._snapshot_seq = seq + 1
            self.snapshot = result
            self._update_header_buttons()
            self._update_pill_counts()
            self._render_cards()
            apps_pages = getattr(self.app, "apps_pages", None)
            if apps_pages is not None and hasattr(apps_pages, "on_shortcuts_changed"):
                apps_pages.on_shortcuts_changed()

        run_async(self.app, worker, done)

    def _update_header_buttons(self) -> None:
        self._undo_btn.set_sensitive(self.undo.can_undo() and not self._mutating)
        if self._copy_btn is not None:
            has_active = self.snapshot is not None and any(
                it.get("entry_type") != "disabled" for it in self.snapshot.items
            )
            self._copy_btn.set_sensitive(has_active)
        if self.undo.can_undo():
            self._undo_btn.set_tooltip_text(_("Undo: {0}").format(self.undo.peek_label()))
        else:
            self._undo_btn.set_tooltip_text(_("Undo last change"))

    def _copy_cheatsheet(self) -> None:
        if self.snapshot is None:
            return
        cat_titles = {cat: _(meta[0]) for cat, meta in CATEGORY_META.items()}
        md = sc.format_markdown_cheatsheet(
            self.snapshot,
            cat_titles,
            title=_("Hyprland & Omarchy Shortcuts"),
            headers=(_("Shortcut"), _("Action"), _("Source")),
        )
        if not md:
            self.app.toast(_("No active shortcuts to copy."))
            return
        active_cnt = sum(1 for it in self.snapshot.items if it.get("entry_type") != "disabled")
        if copy_to_clipboard(md):
            self.app.toast(ngettext(
                "Copied {0} shortcut as Markdown.",
                "Copied {0} shortcuts as Markdown.",
                active_cnt,
            ).format(active_cnt))
        else:
            self.app.toast(_("Could not copy to clipboard."))

    def _on_filter_toggled(self, btn: Gtk.ToggleButton, fid: str) -> None:
        if self._syncing_pills:
            return
        if not btn.get_active():
            if self._filter_mode == fid:
                self._syncing_pills = True
                btn.set_active(True)
                self._syncing_pills = False
            return
        self._syncing_pills = True
        self._filter_mode = fid
        for key_id, other in self._pill_buttons.items():
            if key_id != fid:
                other.set_active(False)
        self._syncing_pills = False
        self._render_cards()

    def _toggle_expand_all(self) -> None:
        self._all_expanded = not self._all_expanded
        if self._all_expanded:
            self._expanded = set(sc.CATEGORIES)
        else:
            self._expanded = set(DEFAULT_EXPANDED)
        if self._expand_btn is not None:
            self._expand_btn.set_label(_("Collapse all") if self._all_expanded else _("Expand all"))
        self._render_cards()

    def _toggle_group(self, cat: str) -> None:
        if cat in self._expanded:
            self._expanded.discard(cat)
        else:
            self._expanded.add(cat)
        self._render_cards()

    def _update_pill_counts(self) -> None:
        if self.snapshot is None:
            return
        grouped = self.snapshot.grouped()
        self._conflict_ids = self.snapshot.conflict_ids()
        custom_cnt = sum(1 for it in self.snapshot.items if it["entry_type"] != "disabled" and not it.get("is_original"))
        orig_cnt = sum(1 for it in self.snapshot.items if it["entry_type"] != "disabled" and it.get("is_original"))
        total_cnt = sum(1 for it in self.snapshot.items if it["entry_type"] != "disabled")
        ess_cnt = sum(1 for it in self.snapshot.items if _is_essential_shortcut(it))

        counts = {
            "all": total_cnt,
            "essentials": ess_cnt,
            "conflicts": len(self._conflict_ids),
            "custom_all": custom_cnt,
            "originals_all": orig_cnt,
        }
        for cat in sc.CATEGORIES:
            counts[cat] = len(grouped.get(cat, []))

        for fid, flabel in FILTER_PILLS:
            btn = self._pill_buttons.get(fid)
            if btn is None:
                continue
            cnt = counts.get(fid, 0)
            base = _(flabel)
            btn.set_label(f"{base} ({cnt})" if cnt > 0 else base)
            if fid == "conflicts":
                if cnt > 0:
                    btn.add_css_class("sm-sc-pill-conflict")
                else:
                    btn.remove_css_class("sm-sc-pill-conflict")

    def set_filter_mode(self, mode: str) -> None:
        self._filter_mode = mode
        btn = self._pill_buttons.get(mode)
        if btn is not None and not btn.get_active():
            btn.set_active(True)
        elif self.snapshot is not None:
            self._render_cards()

    def _matches_filter_and_search(self, item: dict, query: str) -> bool:
        mode = self._filter_mode
        if mode == "essentials":
            if not _is_essential_shortcut(item):
                return False
        elif mode == "conflicts":
            if item["id"] not in self._conflict_ids:
                return False
        elif mode == "custom_all":
            if item["entry_type"] == "disabled" or item.get("is_original"):
                return False
        elif mode == "originals_all":
            if item["entry_type"] == "disabled" or not item.get("is_original"):
                return False
        elif mode != "all":
            if item.get("category") != mode:
                return False

        if not query:
            return True
        kmap = self.snapshot.keycode_map if self.snapshot else None
        hay = " ".join((
            item.get("description", ""),
            sc.combo_label(item["combo"], kmap),
            sc.combo_string(item["combo"]),
            item.get("summary", ""),
            item.get("source_label", ""),
            item.get("action_value", ""),
        )).casefold()
        return all(tok in hay for tok in query.split())

    def _render_cards(self) -> None:
        if self._cards_box is None:
            return
        clear(self._cards_box)
        if self.snapshot is None:
            return

        if not self.snapshot.live_ok:
            warn_grp = Adw.PreferencesGroup()
            warn_grp.add(Adw.ActionRow(
                title=_("Hyprland is not reachable"),
                subtitle=escape(_("Showing shortcuts parsed from configuration files.")),
            ))
            self._cards_box.append(warn_grp)

        query = self.search["shortcuts"].get_text().strip().casefold() if "shortcuts" in self.search else ""
        grouped = self.snapshot.grouped()
        force_expand = bool(query) or self._filter_mode not in ("all", "originals_all")

        shown_groups = 0
        for cat in sc.CATEGORIES:
            raw_items = grouped.get(cat, [])
            items = [it for it in raw_items if self._matches_filter_and_search(it, query)]
            if not items:
                continue
            shown_groups += 1
            self._cards_box.append(self._build_group_card(cat, items, expanded=(force_expand or cat in self._expanded)))

        if shown_groups == 0:
            empty = Adw.PreferencesGroup()
            if query:
                msg = _("No shortcuts match “{0}”.").format(query)
            elif self._filter_mode == "conflicts":
                msg = _("No shortcut conflicts found.")
            elif self._filter_mode == "disabled":
                msg = _("No disabled shortcuts.")
            else:
                msg = _("No shortcuts in this category yet.")
            empty.add(Adw.ActionRow(title=escape(msg)))
            self._cards_box.append(empty)

    def _build_group_card(self, cat: str, items: list[dict], *, expanded: bool) -> Adw.PreferencesGroup:
        title_key, desc_key, icon_name = CATEGORY_META.get(cat, (cat, "", "preferences-desktop-keyboard-shortcuts-symbolic"))
        group = Adw.PreferencesGroup(
            title=escape(_(title_key)),
            description=escape(_(desc_key)),
        )

        # Header suffix: count pill + expand/collapse button
        hdr_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        hdr_box.append(label(str(len(items)), ("sm-pill-dim",)))
        toggle_btn = Gtk.Button(
            icon_name="pan-down-symbolic" if expanded else "pan-end-symbolic",
            tooltip_text=_("Collapse group") if expanded else _("Expand group"),
            css_classes=["flat"],
            valign=Gtk.Align.CENTER,
        )
        toggle_btn.connect("clicked", lambda *_, c=cat: self._toggle_group(c))
        hdr_box.append(toggle_btn)
        group.set_header_suffix(hdr_box)

        if not expanded:
            count_text = ngettext("{0} shortcut — click to expand", "{0} shortcuts — click to expand", len(items)).format(len(items))
            summary_row = Adw.ActionRow(
                title=escape(count_text),
                activatable=True,
            )
            summary_row.add_prefix(Gtk.Image(icon_name=icon_name, pixel_size=16, css_classes=["sm-dim"]))
            summary_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", pixel_size=16, css_classes=["sm-dim"]))
            summary_row.connect("activated", lambda *_, c=cat: self._toggle_group(c))
            group.add(summary_row)
            return group

        kmap = self.snapshot.keycode_map if self.snapshot else None
        for item in items:
            row = self._build_shortcut_row(item, kmap)
            group.add(row)
        return group

    def _build_shortcut_row(self, item: dict, kmap: dict[str, str] | None) -> Adw.ActionRow:
        etype = item["entry_type"]
        parts: list[str] = []
        src = item.get("source_label") or ""
        if src:
            parts.append(src)
        if etype == "override" and item.get("orig_combo"):
            parts.append(_("changed from {0}").format(sc.combo_label(item["orig_combo"], kmap)))
        elif etype == "custom" and item.get("replaces"):
            parts.append(_("replaces “{0}”").format(item["replaces"]))
        elif etype == "disabled":
            parts.append(_("disabled"))
        if item["id"] in self._conflict_ids:
            parts.append(_("conflict"))
        if item.get("summary"):
            parts.append(item["summary"])

        row = Adw.ActionRow(
            title=escape(item["description"]),
            subtitle=escape(" · ".join(parts)),
            subtitle_lines=2,
        )
        if etype == "disabled":
            row.add_css_class("sm-dim")

        suffix = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        suffix.append(keycaps_widget(item["combo"], kmap, dim=(etype == "disabled")))

        if etype == "disabled":
            restore_btn = Gtk.Button(
                label=_("Restore"),
                tooltip_text=_("Restore this original shortcut"),
                css_classes=["flat"],
                valign=Gtk.Align.CENTER,
            )
            restore_btn.connect("clicked", lambda *_, it=item: self._do_restore(it))
            suffix.append(restore_btn)
        else:
            # Test button
            can_test = (
                item.get("action_kind") in ("command", "launch", "omarchy_expr")
                and bool(item.get("action_value"))
                and not sc.is_mouse_combo(item["combo"])
            )
            if can_test:
                test_btn = Gtk.Button(
                    icon_name="media-playback-start-symbolic",
                    tooltip_text=_("Test shortcut"),
                    css_classes=["flat"],
                    valign=Gtk.Align.CENTER,
                )
                test_btn.connect(
                    "clicked",
                    lambda *_, it=item: self._run_test_action(
                        it["action_kind"], it["action_value"], it["description"]
                    ),
                )
                suffix.append(test_btn)

            # Change / Edit button
            can_edit = bool(item.get("can_rebind"))
            edit_btn = Gtk.Button(
                icon_name="document-edit-symbolic",
                tooltip_text=(
                    _("Change shortcut")
                    if can_edit
                    else _("Built-in Hyprland closure — can be disabled or replaced by a new shortcut")
                ),
                css_classes=["flat"],
                valign=Gtk.Align.CENTER,
                sensitive=can_edit,
            )
            if can_edit:
                edit_btn.connect("clicked", lambda *_, it=item: self._open_dialog(it))
            suffix.append(edit_btn)

            if etype == "override":
                reset_btn = Gtk.Button(
                    icon_name="view-restore-symbolic",
                    tooltip_text=_("Reset to original shortcut"),
                    css_classes=["flat"],
                    valign=Gtk.Align.CENTER,
                )
                reset_btn.connect("clicked", lambda *_, it=item: self._do_reset_override(it))
                suffix.append(reset_btn)

            if etype == "custom":
                del_btn = Gtk.Button(
                    icon_name="user-trash-symbolic",
                    tooltip_text=_("Remove shortcut"),
                    css_classes=["flat"],
                    valign=Gtk.Align.CENTER,
                )
                del_btn.connect("clicked", lambda *_, it=item: self._do_remove_custom(it))
                suffix.append(del_btn)
            else:
                dis_btn = Gtk.Button(
                    icon_name="edit-delete-symbolic",
                    tooltip_text=_("Disable shortcut"),
                    css_classes=["flat"],
                    valign=Gtk.Align.CENTER,
                )
                dis_btn.connect("clicked", lambda *_, it=item: self._do_disable(it))
                suffix.append(dis_btn)

        row.add_suffix(suffix)
        return row

    # --- Actions & mutations ---------------------------------------------------------------------

    def _open_dialog(
        self,
        item: dict | None,
        *,
        initial_app: dict | None = None,
        initial_action_id: str = "",
    ) -> None:
        if self.snapshot is None or self._mutating:
            return
        if self._dialog is not None:
            self._dialog.close()
            self._dialog = None

        def on_closed():
            self._dialog = None

        dlg = ShortcutDialog(
            self,
            self.snapshot,
            item=item,
            initial_app=initial_app,
            initial_action_id=initial_action_id,
            on_saved=self._commit_state,
            on_closed=on_closed,
        )
        self._dialog = dlg
        dlg.present()

    def ensure_snapshot(self, on_ready: Callable[[], None] | None = None) -> None:
        """Load the shortcuts snapshot in the background if not already cached."""
        if self.snapshot is not None:
            if on_ready is not None:
                on_ready()
            return
        pending = getattr(self, "_snapshot_waiters", None)
        if pending is None:
            pending = []
            self._snapshot_waiters = pending
        if on_ready is not None:
            pending.append(on_ready)
        if getattr(self, "_snapshot_loading", False):
            return
        self._snapshot_loading = True
        seq = getattr(self, "_snapshot_seq", 0)

        def done(snap):
            self._snapshot_loading = False
            waiters = list(self._snapshot_waiters)
            self._snapshot_waiters.clear()
            if isinstance(snap, sc.ShortcutSnapshot) and not self._mutating and getattr(self, "_snapshot_seq", 0) == seq:
                self._snapshot_seq = seq + 1
                self.snapshot = snap
            if self.snapshot is not None:
                for cb in waiters:
                    cb()

        run_async(self.app, sc.load_snapshot, done)

    def open_add_for_app(self, app: dict, action_id: str = "") -> None:
        """Open the New Shortcut dialog pre-filled for an app (and optional desktop action)."""
        if self._mutating:
            return
        if self.snapshot is not None:
            self._open_dialog(None, initial_app=app, initial_action_id=action_id)
            return
        seq = getattr(self, "_snapshot_seq", 0)

        def done(snap):
            if self._mutating:
                return
            if isinstance(snap, sc.ShortcutSnapshot):
                if getattr(self, "_snapshot_seq", 0) == seq:
                    self._snapshot_seq = seq + 1
                    self.snapshot = snap
                self._open_dialog(None, initial_app=app, initial_action_id=action_id)
            else:
                self.app.toast(_("Could not load shortcuts."))

        run_async(self.app, sc.load_snapshot, done, busy_text=_("Loading shortcuts…"))

    def open_edit_item(self, item: dict) -> None:
        """Open the Change Shortcut dialog for an existing shortcut item (e.g. from an app row)."""
        if self._mutating:
            return
        if self.snapshot is not None:
            self._open_dialog(item)
            return
        seq = getattr(self, "_snapshot_seq", 0)

        def done(snap):
            if self._mutating:
                return
            if isinstance(snap, sc.ShortcutSnapshot):
                if getattr(self, "_snapshot_seq", 0) == seq:
                    self._snapshot_seq = seq + 1
                    self.snapshot = snap
                self._open_dialog(item)
            else:
                self.app.toast(_("Could not load shortcuts."))

        run_async(self.app, sc.load_snapshot, done, busy_text=_("Loading shortcuts…"))

    def reset_or_remove_item(self, item: dict) -> None:
        """Remove a custom shortcut, reset an override, or disable an original shortcut."""
        if self._mutating:
            return

        def apply_now():
            etype = str(item.get("entry_type") or "")
            if etype == "custom":
                self._do_remove_custom(item)
            elif etype == "override":
                self._do_reset_override(item)
            else:
                self._do_disable(item)

        if self.snapshot is not None:
            apply_now()
            return
        seq = getattr(self, "_snapshot_seq", 0)

        def done(snap):
            if self._mutating:
                return
            if isinstance(snap, sc.ShortcutSnapshot):
                if getattr(self, "_snapshot_seq", 0) == seq:
                    self._snapshot_seq = seq + 1
                    self.snapshot = snap
                apply_now()
            else:
                self.app.toast(_("Could not load shortcuts."))

        run_async(self.app, sc.load_snapshot, done, busy_text=_("Loading shortcuts…"))

    def _run_test_action(self, action_kind: str, action_value: str, description: str) -> None:
        def worker():
            ok, msg = sc.test_action(action_kind, action_value)
            return {"ok": ok, "msg": msg}

        def done(res):
            if isinstance(res, dict) and res.get("ok"):
                self.app.toast(_("Tested “{0}”.").format(description))
            else:
                err = (res.get("msg") if isinstance(res, dict) else "") or _("unknown error")
                self.app.toast(_("Could not test shortcut: {0}").format(err))

        run_async(self.app, worker, done)

    def _commit_state(
        self,
        new_state: dict,
        undo_label: str,
        toast_msg: str,
        test_payload: tuple[str, str, str] | None = None,
    ) -> None:
        if self._mutating or self.snapshot is None:
            return
        before = copy.deepcopy(self.snapshot.state)
        self._mutating = True
        self._snapshot_seq = getattr(self, "_snapshot_seq", 0) + 1
        self._update_header_buttons()

        def worker():
            ok, msg = sc.save_and_apply(new_state)
            if not ok:
                return {"ok": False, "error": msg}
            return {"ok": True, "snapshot": sc.load_snapshot()}

        def done(res):
            self._mutating = False
            if not isinstance(res, dict) or not res.get("ok"):
                err = (res.get("error") if isinstance(res, dict) else "") or _("unknown error")
                self.app.toast(_("Could not apply shortcuts: {0}").format(err))
                self._update_header_buttons()
                return
            if undo_label:
                self.undo.record(before, undo_label)
            self._snapshot_seq = getattr(self, "_snapshot_seq", 0) + 1
            self.snapshot = res["snapshot"]
            self._update_header_buttons()
            self._update_pill_counts()
            self._render_cards()
            apps_pages = getattr(self.app, "apps_pages", None)
            if apps_pages is not None and hasattr(apps_pages, "on_shortcuts_changed"):
                apps_pages.on_shortcuts_changed()
            if toast_msg:
                if test_payload is not None and getattr(self.app, "toasts", None) is not None:
                    toast = Adw.Toast(title=escape(toast_msg), timeout=6)
                    toast.set_button_label(_("Test"))
                    tk, tv, td = test_payload
                    toast.connect("button-clicked", lambda *_: self._run_test_action(tk, tv, td))
                    self.app.toasts.add_toast(toast)
                else:
                    self.app.toast(toast_msg)

        run_async(self.app, worker, done, busy_text=_("Applying shortcuts…"))

    def _do_remove_custom(self, item: dict) -> None:
        if self.snapshot is None:
            return
        nxt = sc.remove_custom(self.snapshot.state, item["id"])
        lbl = sc.combo_label(item["combo"], self.snapshot.keycode_map)
        restored = " " + _("“{0}” works again.").format(item["replaces"]) if item.get("replaces") else ""
        self._commit_state(nxt, _("Remove shortcut"), _("Removed {0}.").format(lbl) + restored)

    def _do_reset_override(self, item: dict) -> None:
        if self.snapshot is None:
            return
        nxt = sc.reset_override(self.snapshot.state, item["id"])
        self._commit_state(nxt, _("Reset shortcut"), _("Restored original shortcut for {0}.").format(item["description"]))

    def _do_disable(self, item: dict) -> None:
        if self.snapshot is None:
            return
        orig = item.get("orig_combo") or item["combo"]
        nxt, err = sc.disable_shortcut(
            self.snapshot.state,
            orig,
            item["description"],
            source=item.get("source_label") or "Omarchy",
            category=item.get("category", "originals"),
        )
        if nxt is None:
            self.app.toast(err or _("Could not disable shortcut"))
            return
        lbl = sc.combo_label(orig, self.snapshot.keycode_map)
        self._commit_state(nxt, _("Disable shortcut"), _("Disabled {0}. Restore it any time from Disabled.").format(lbl))

    def _do_restore(self, item: dict) -> None:
        if self.snapshot is None:
            return
        nxt = sc.restore_disabled(self.snapshot.state, item["combo"])
        lbl = sc.combo_label(item["combo"], self.snapshot.keycode_map)
        self._commit_state(nxt, _("Restore shortcut"), _("Restored {0}.").format(lbl))

    def _do_undo(self) -> None:
        if self._mutating or not self.undo.can_undo():
            return
        popped = self.undo.pop()
        if popped is None:
            return
        prev_state, lbl = popped
        self._commit_state(prev_state, "", _("Undone: {0}").format(lbl))
