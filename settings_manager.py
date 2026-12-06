#!/usr/bin/env python3
"""Settings Manager: manage Omarchy plugins and Hyprland/Omarchy desktop settings in one window.

Laid out like Maprisma Settings (a reorderable sidebar of pages left, the page right):

- Apps, Maprisma Apps: installed apps by source, updates, uninstall (pages_apps).
- Plugins, Bar: manage installed Omarchy plugins, git updates, and bar placement/order/icons
  via Omarchy's own commands (plugins_core, pages_bar).
- Network & Wireless, Bluetooth, Appearance, Theme, Displays, Sound, Notifications, AI, Voice,
  Power, Optimize, Input devices, Applications, Time & Language, About: desktop and system settings
  (pages_desktop, pages_system, pages_theme, pages_services, pages_tune). Admin steps only on a
  click: polkit (timedatectl, localectl, pkexec with constant scripts) or a visible terminal
  (packages, mirrors).
- Settings: language, update check on opening, Omarchy's own plugins, Maprisma and Plugins
  sidebar sections, corners, F12 screenshot key.

A normal app window: started again, it comes to the front; `--toggle` (the bar icon) closes it
when it is in front; `--page <key>` opens any page (PAGE_KEYS), `--plugin <id>` a plugin's details.
"""

from __future__ import annotations

import atexit
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

import corners  # noqa: E402
import i18n  # noqa: E402
import plugins_core as core  # noqa: E402
import presets_core  # noqa: E402
import screenshot  # noqa: E402
import shortcuts_core  # noqa: E402
import theme  # noqa: E402
from i18n import N_, _, ngettext  # noqa: E402
from pages_apps import AppsPages  # noqa: E402
from pages_bar import BarView  # noqa: E402
from pages_desktop import DesktopPages  # noqa: E402
from pages_presets import PresetsPages  # noqa: E402
from pages_services import ServicesPages  # noqa: E402
from pages_shortcuts import ShortcutsPages  # noqa: E402
from pages_system import SystemPages  # noqa: E402
from pages_theme import ThemePages  # noqa: E402
from pages_tune import TunePages  # noqa: E402

atexit.register(shortcuts_core.leave_capture)
from ui_helpers import (  # noqa: E402, F401
    clear,
    copy_to_clipboard,
    escape,
    guard_text,
    guard_text_fields,
    label,
    page_box,
    scrolled,
)

APP_ID = "org.omarchy.settingsmanager"


def _load_version() -> str:
    try:
        data = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
        ver = data.get("version")
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    except (OSError, ValueError):
        pass
    return "1.6.21"


VERSION = _load_version()
CONFIG_DIR = Path.home() / ".config/omarchy/settings-manager"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
i18n.SETTINGS_FILE = SETTINGS_FILE

PAGES = (
    ("system_apps", N_("Apps"), "view-app-grid-symbolic"),
    ("apps", N_("Maprisma Apps"), "application-x-addon-symbolic"),
    ("plugins", N_("Plugins"), "system-software-install-symbolic"),
    ("network", N_("Network & Wireless"), "network-wireless-symbolic"),
    ("bluetooth", N_("Bluetooth"), "bluetooth-active-symbolic"),
    ("appearance", N_("Appearance"), "preferences-desktop-appearance-symbolic"),
    ("theme", N_("Theme"), "applications-graphics-symbolic"),
    ("presets", N_("Presets"), "view-paged-symbolic"),
    ("bar", N_("Bar"), "view-dual-symbolic"),
    ("displays", N_("Displays"), "preferences-desktop-display-symbolic"),
    ("sound", N_("Sound"), "audio-speakers-symbolic"),
    ("notifications", N_("Notifications"), "preferences-system-notifications-symbolic"),
    ("ai", N_("AI"), "starred-symbolic"),
    ("voice", N_("Voice"), "audio-input-microphone-symbolic"),
    ("power", N_("Power"), "system-shutdown-symbolic"),
    ("optimize", N_("Optimize"), "emblem-system-symbolic"),
    ("input", N_("Input devices"), "input-keyboard-symbolic"),
    ("shortcuts", N_("Shortcuts"), "preferences-desktop-keyboard-shortcuts-symbolic"),
    ("applications", N_("Applications"), "view-grid-symbolic"),
    ("time", N_("Time & Language"), "preferences-desktop-locale-symbolic"),
    ("about", N_("About"), "dialog-information-symbolic"),
    ("settings", N_("Settings"), "preferences-system-symbolic"),
)
PAGE_MAP = {key: (key, title, icon) for key, title, icon in PAGES}
PAGE_KEYS = tuple(key for key, _title, _icon in PAGES)
PAGE_ALIASES = {
    "updates": "plugins",
    "system-apps": "system_apps",
    "installed-apps": "system_apps",
    "systemApps": "system_apps",
    "keybindings": "shortcuts",
    "hotkeys": "shortcuts",
    "keys": "shortcuts",
}
SEPARATOR = "---"
MAPRISMA_PAGES = ("apps", "ai")     # the optional Maprisma section (Settings › "Show the Maprisma pages")
PLUGINS_PAGES = ("plugins",)        # the optional Plugins page (Settings › "Show the Plugins page")


def maprisma_installed() -> bool:
    """A Maprisma app on this PC: a com.maprisma.* launcher or the shared Maprisma AI settings."""
    home = Path.home()
    folders = (home / ".local/share/applications", Path("/usr/share/applications"))
    try:
        if any(any(f.glob("com.maprisma.*.desktop")) for f in folders if f.is_dir()):
            return True
    except OSError:
        pass
    return (home / ".config/maprisma-ai").is_dir()


def other_plugins_installed() -> bool:
    """At least one Omarchy shell plugin besides Settings Manager itself is installed."""
    return any(pid != core.OWN_ID for pid in core.installed_folders())


DEFAULT_SIDEBAR_ORDER = [*(key for key, _t, _i in PAGES if key != "settings"), SEPARATOR, "settings"]

PAGE_SEARCH_META: dict[str, tuple[str, tuple[str, ...]]] = {
    "system_apps": (
        N_("Packages, AUR, Flatpak, AppImages, web apps, updates, uninstall"),
        ("pacman", "aur", "yay", "paru", "flatpak", "appimage", "webapp", "tui", "install", "remove"),
    ),
    "apps": (
        N_("Maprisma apps, releases, updates, install"),
        ("maprisma", "appimage", "github", "release"),
    ),
    "plugins": (
        N_("Omarchy shell plugins, bar widgets, services, updates"),
        ("plugin", "plugins", "widget", "marketplace", "git"),
    ),
    "network": (
        N_("Wi-Fi, Ethernet, VPN, LAN devices, traffic monitor"),
        ("wifi", "wi-fi", "wlan", "ethernet", "vpn", "lan", "ip", "sockets", "nmcli", "iwd"),
    ),
    "bluetooth": (
        N_("Bluetooth adapter, scan, pair, connect, headphones"),
        ("bt", "bluetooth", "pair", "headphones", "audio", "devices"),
    ),
    "appearance": (
        N_("Fonts, text size, text rendering, cursor, animations, theme"),
        ("animations", "popin", "slide", "fade", "look", "theme", "hyprland", "font", "fonts", "nerd",
         "monospace", "text", "size", "scaling", "antialiasing", "hinting", "subpixel", "cjk", "cursor",
         "pointer", "colour", "color"),
    ),
    "theme": (
        N_("Themes, wallpapers, dark & light mode, colors, favorites"),
        ("theme", "themes", "wallpaper", "wallpapers", "dark", "light", "colors", "favorites", "favourites"),
    ),
    "presets": (
        N_("Workspace presets, window limits, tiling layouts, app presets"),
        ("presets", "tile", "tiling", "layout", "workspace", "split", "autostart"),
    ),
    "bar": (
        N_("Top bar layout, tray, drag-and-drop widgets, icon picker"),
        ("bar", "tray", "clock", "icon", "icons", "svg", "iconify", "panel"),
    ),
    "displays": (
        N_("Monitors, resolution, refresh rate, HDR, VRR, scale, mirror"),
        ("display", "displays", "monitor", "monitors", "hdr", "vrr", "hz", "scale", "resolution", "orientation"),
    ),
    "sound": (
        N_("Audio output & input devices, volume, mute, microphone, apps"),
        ("sound", "audio", "pipewire", "pulseaudio", "volume", "mute", "mic", "microphone", "speakers", "amplification"),
    ),
    "notifications": (
        N_("Do not disturb, history, crash alerts, reminders"),
        ("notifications", "dnd", "silencing", "crash", "reminders", "history"),
    ),
    "ai": (
        N_("Maprisma AI helper, web search, model servers & coding agents"),
        ("ai", "llm", "agent", "agents", "claude", "codex", "gemini", "ollama", "llama", "lmstudio", "search"),
    ),
    "voice": (
        N_("Dictation, Superwhisper, Voxtype, speech to text, microphone"),
        ("voice", "dictation", "superwhisper", "voxtype", "speech", "stt", "whisper"),
    ),
    "power": (
        N_("Power profiles, screensaver, lock screen, stay awake, idle"),
        ("power", "battery", "performance", "balanced", "screensaver", "lock", "idle", "awake"),
    ),
    "optimize": (
        N_("DNS, TCP BBR, pacman mirrors, Wi-Fi power saving, BlueZ"),
        ("optimize", "dns", "bbr", "tcp", "cloudflare", "google", "dhcp", "mirrors", "pacman", "bluez", "latency"),
    ),
    "input": (
        N_("Keyboard layout, Caps Lock, Compose, mouse, touchpad, scroll"),
        ("input", "keyboard", "layout", "caps", "compose", "mouse", "touchpad", "scroll", "sensitivity", "tap"),
    ),
    "shortcuts": (
        N_("Keybindings, hotkeys, custom commands, conflicts, cheat sheet"),
        ("shortcuts", "keybindings", "hotkeys", "keys", "submap", "conflicts", "markdown"),
    ),
    "applications": (
        N_("Default browser, files, mail, media, text & autostart apps"),
        ("applications", "default", "browser", "files", "mail", "editor", "mime", "xdg", "autostart"),
    ),
    "time": (
        N_("Date & time, NTP, time zone, system language, regional formats"),
        ("time", "timezone", "ntp", "clock", "date", "locale", "language", "formats"),
    ),
    "about": (
        N_("Hardware, OS, kernel, Omarchy version, compositor, session"),
        ("about", "hardware", "cpu", "gpu", "ram", "memory", "kernel", "os", "version", "hyprland"),
    ),
    "settings": (
        N_("Interface language, corners, F12 screenshot, update checks"),
        ("settings", "language", "corners", "screenshot", "f12", "sidebar", "updates"),
    ),
}


def search_pages(query: str, visible_keys: list[str] | tuple[str, ...]) -> list[dict]:
    """Return matching pages ordered by relevance for the Ctrl+K quick-search palette."""
    tokens = [tok for tok in (query or "").strip().casefold().split() if tok]
    scored: list[tuple[int, int, dict]] = []
    for pos, key in enumerate(visible_keys):
        entry = PAGE_MAP.get(key)
        if entry is None:
            continue
        _k, title_en, icon = entry
        title_loc = _(title_en)
        desc_en, extra = PAGE_SEARCH_META.get(key, ("", ()))
        desc_loc = _(desc_en) if desc_en else ""
        title_cf = f"{title_loc} {title_en}".casefold()
        hay = " ".join((title_loc, title_en, key, desc_loc, desc_en, *extra)).casefold()
        if tokens and not all(tok in hay for tok in tokens):
            continue
        if not tokens:
            rank = 0
        elif title_loc.casefold().startswith(tokens[0]) or title_en.casefold().startswith(tokens[0]):
            rank = 0
        elif all(tok in title_cf for tok in tokens):
            rank = 1
        else:
            rank = 2
        scored.append((rank, pos, {
            "key": key,
            "title": title_loc,
            "subtitle": desc_loc,
            "icon": icon,
        }))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]


SECTION_NAMES = {"left": N_("Left"), "centerBegin": N_("Before the centre"), "center": N_("Centre (clock box)"),
                 "centerEnd": N_("After the centre"), "tray": N_("Tray"), "right": N_("Right")}
KIND_NAMES = {"bar": N_("Bar"), "bar-widget": N_("Bar widget"), "panel": N_("Panel"), "overlay": N_("Overlay"),
              "service": N_("Service"), "menu": N_("Menu"), "plugin": N_("Plugin")}
WINDOW_SIZE = (1080, 780)
def DIRTY_UPDATE_HINT() -> str:  # noqa: N802 (a translated constant)
    return _("Not updated: its folder has changes that aren't committed. Commit or discard them there, then update.")


COLLAPSE_BELOW_SP = 648           # window width (sp) below which the sidebar collapses into an overlay
WINDOW_MIN_SIZE = (540, 420)
WINDOW_MAX_SIZE = (3840, 2160)
FRONT_GRACE = 1.0
LISTING_URL = "https://plugins.omarchy.org/plugin.html?id={}"
FETCH_WORKERS = 4


def normalize_window_size(raw: object) -> tuple[int, int] | None:
    """Validate a persisted [width, height] pair for the main window."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    w, h = raw[0], raw[1]
    if isinstance(w, bool) or isinstance(h, bool) or not isinstance(w, int) or not isinstance(h, int):
        return None
    return (
        max(WINDOW_MIN_SIZE[0], min(WINDOW_MAX_SIZE[0], w)),
        max(WINDOW_MIN_SIZE[1], min(WINDOW_MAX_SIZE[1], h)),
    )


# --- settings file -------------------------------------------------------------------------------

def normalize_sidebar_order(raw) -> list[str]:
    """Validate a saved sidebar order: keep each valid page key once, drop removed keys, insert
    missing known page keys after their predecessor in PAGE_KEYS, keep valid '---' separators,
    and strip leading, trailing, or consecutive separators."""
    if not isinstance(raw, list) or not raw:
        return list(DEFAULT_SIDEBAR_ORDER)
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        if item == SEPARATOR:
            if result and result[-1] != SEPARATOR:
                result.append(SEPARATOR)
        elif item in PAGE_MAP and item not in seen:
            seen.add(item)
            result.append(item)
    if not seen:
        return list(DEFAULT_SIDEBAR_ORDER)
    while result and result[-1] == SEPARATOR:
        result.pop()
    for i, key in enumerate(PAGE_KEYS):
        if key in seen:
            continue
        seen.add(key)
        before = -1 if i == 0 else result.index(PAGE_KEYS[i - 1])
        result.insert(before + 1, key)
    cleaned: list[str] = []
    for item in result:
        if item == SEPARATOR and (not cleaned or cleaned[-1] == SEPARATOR):
            continue
        cleaned.append(item)
    while cleaned and cleaned[-1] == SEPARATOR:
        cleaned.pop()
    return cleaned


def load_settings() -> dict:
    data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
    data = data if isinstance(data, dict) else {}
    return {"check_updates": data.get("check_updates", True) is not False,
            "show_builtin": data.get("show_builtin") is True,
            "corners": corners.choice(data.get("corners")),
            "screenshot_key": data.get("screenshot_key", True) is not False,
            "show_maprisma": data.get("show_maprisma", True) is not False,
            "show_plugins": data.get("show_plugins", True) is not False,
            "sidebar_order": normalize_sidebar_order(data.get("sidebar_order")),
            "shortcut_dialog_size": shortcuts_core.normalize_dialog_size(data.get("shortcut_dialog_size")),
            "window_size": normalize_window_size(data.get("window_size"))}


def save_setting(key: str, value) -> None:
    data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
    data = data if isinstance(data, dict) else {}
    data[key] = value
    core.write_private_json(SETTINGS_FILE, data)


def parse_args(argv: list) -> dict:
    wanted = {"toggle": "--toggle" in argv, "page": "", "plugin": "", "check_updates_now": False}
    for i, word in enumerate(argv):
        for key in ("page", "plugin"):
            if word == f"--{key}" and i + 1 < len(argv):
                wanted[key] = argv[i + 1]
            elif word.startswith(f"--{key}="):
                wanted[key] = word.split("=", 1)[1]
    if not core.valid_id(wanted["plugin"]):
        wanted["plugin"] = ""
    if wanted["page"] == "updates":
        wanted["check_updates_now"] = True
    wanted["page"] = PAGE_ALIASES.get(wanted["page"], wanted["page"])
    if wanted["page"] not in PAGE_MAP:
        wanted["page"] = ""
    return wanted


def day(stamp: int) -> str:
    """A commit time as a date; "" for an unknown or impossible one."""
    try:
        return time.strftime("%Y-%m-%d", time.localtime(stamp)) if stamp else ""
    except (OverflowError, ValueError, OSError):
        return ""


def where_text(plugin: dict) -> str:
    if plugin["places"]:
        return ", ".join(_(SECTION_NAMES[s]) for s, _i in plugin["places"])
    if plugin["enabled"]:
        return _("on")
    return _("off")


# --- the app -------------------------------------------------------------------------------------

class SettingsManager(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None
        self.settings = load_settings()
        self.data = {"plugins": [], "layout": {}, "shell": True}
        self.behind: dict = {}             # id → new commits upstream (None: couldn't check)
        self.incoming: dict = {}           # id → commit subjects an update brings
        self.checking = False
        self._check_updates_now = False
        self.discovered_plugins: list[dict] = []
        self.plugins_discovered_once = False
        self.discovering_plugins = False
        self.plugins_discovery_failed = False
        self.busy = False
        self._busy_count = 0
        self._shell_restarting = False
        self._shell_restart_again = False
        self._pending_updates = 0
        self._sidebar_popover = None
        self.loaded_pages: set[str] = set()
        self.detail_id = ""
        self.bar_selected = ""             # Bar page: the chip/row picked last
        self.left_front = 0.0
        self.provider = None
        self.reload_pending = False
        self._theme_reload_pending = False
        self._save_window_size_timer = 0
        self._last_saved_window_size = self.settings.get("window_size")
        self._quick_search_dialog = None
        self.window_rounding = None        # Hyprland's decoration:rounding, read once at start

    # --- start ---------------------------------------------------------------------------------

    def do_command_line(self, command_line):
        wanted = parse_args(command_line.get_arguments()[1:])
        if wanted["toggle"] and self.in_front():
            self.window.close()
            return 0
        if self.window is None:
            self.build_window()
            self.reload(first=True)
        if wanted["page"]:
            self.show_page(wanted["page"])
        if wanted["check_updates_now"]:
            if self.data["plugins"]:
                self.check_updates(fetch=True)
            else:
                self._check_updates_now = True
        if wanted["plugin"]:
            self.wanted_plugin = wanted["plugin"]
            if self.data["plugins"]:
                self.open_wanted_plugin()
        self.window.present()
        self.focus_window()
        return 0

    def in_front(self) -> bool:
        window = self.window
        if window is None or not window.get_visible():
            return False
        return window.is_active() or time.monotonic() - self.left_front < FRONT_GRACE

    def focus_window(self):
        """present() alone doesn't switch workspaces under Hyprland: ask it to focus the window."""
        selector = "class:^(" + APP_ID.replace(".", "[.]") + ")$"
        threading.Thread(target=core.run, args=(["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "{selector}" }})'],),
                         kwargs={"timeout": 3}, daemon=True).start()

    # --- the window ----------------------------------------------------------------------------

    def build_window(self):
        window = Adw.ApplicationWindow(application=self)
        window.set_name("settingsmanager-window")
        window.set_title(_("Settings Manager"))
        saved_size = self.settings.get("window_size") or WINDOW_SIZE
        window.set_default_size(*saved_size)
        window.connect("notify::is-active", self.on_active)
        window.connect("notify::default-width", lambda *_: self._schedule_save_window_size())
        window.connect("notify::default-height", lambda *_: self._schedule_save_window_size())
        window.connect("close-request", self._on_window_close)
        self.window = window
        result = core.run(["hyprctl", "getoption", "decoration:rounding", "-j"], timeout=2)
        self.window_rounding = corners.parse_rounding(result.out) if result.ok else None
        self.apply_theme()
        self.watch_files()

        # Not homogeneous: the page that is shown sets the width it needs, so one wide page can't make
        # every other page wider than the window (it would be cut off on the right).
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE, hexpand=True, vexpand=True,
                               hhomogeneous=False, vhomogeneous=False)
        self.page_title = Gtk.Label(css_classes=["title"])
        header = Adw.HeaderBar()
        header.set_title_widget(self.page_title)
        self.sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic",
                                               tooltip_text=_("Toggle sidebar"), visible=False)
        header.pack_start(self.sidebar_toggle)
        self.back_button = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Back (Backspace)"), visible=False)
        self.back_button.connect("clicked", lambda *_: self.go_back())
        header.pack_start(self.back_button)
        self.spinner = Gtk.Spinner(visible=False)
        self.job_label = label("", ("sm-dim",))
        header.pack_end(self.spinner)
        header.pack_end(self.job_label)
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.stack)
        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(self.toasts)

        self.sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, vexpand=True, css_classes=["sm-sidebar"])
        self.sidebar_rows = {}
        self.updates_pill = None
        # Navigation on activation (click, Enter), not selection: GTK selects the focused row again
        # when the window gets the focus, which would jump back from any other page.
        self.sidebar.connect("row-activated", self.on_sidebar)
        self._attach_sidebar_bg_menu()
        self.rebuild_sidebar()

        sidebar_header = Gtk.Box(spacing=6)
        sidebar_header.set_margin_top(8)
        sidebar_header.set_margin_bottom(2)
        sidebar_header.set_margin_start(14)
        sidebar_header.set_margin_end(8)
        sidebar_title = label(_("Pages"), ("sm-dim", "caption"))
        sidebar_title.set_hexpand(True)
        sidebar_title.set_valign(Gtk.Align.CENTER)
        sidebar_header.append(sidebar_title)
        quick_btn = Gtk.Button(
            icon_name="system-search-symbolic",
            tooltip_text=_("Quick search (Ctrl+K)"),
            css_classes=["flat"],
            valign=Gtk.Align.CENTER,
        )
        quick_btn.connect("clicked", lambda *_: self.open_quick_search())
        sidebar_header.append(quick_btn)

        sidebar_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        sidebar_scroll.set_child(self.sidebar)

        sidebar_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sm-sidebar-scroll"])
        sidebar_pane.append(sidebar_header)
        sidebar_pane.append(sidebar_scroll)

        self.split_view = Adw.OverlaySplitView(
            sidebar_position=Gtk.PackType.START,
            min_sidebar_width=240,
            max_sidebar_width=240,
            show_sidebar=True,
        )
        self.split_view.set_sidebar(sidebar_pane)
        self.split_view.set_content(view)
        self.split_view.bind_property(
            "show-sidebar", self.sidebar_toggle, "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )

        # Below this width the page list becomes an overlay (Toggle sidebar button in the header), so a
        # page always keeps at least ~408 sp next to the 240 sp sidebar (tests/test_layout_width.py).
        cond = Adw.BreakpointCondition.parse(f"max-width: {COLLAPSE_BELOW_SP}sp")
        bp = Adw.Breakpoint.new(cond)
        bp.add_setter(self.split_view, "collapsed", True)
        bp.add_setter(self.sidebar_toggle, "visible", True)
        window.add_breakpoint(bp)

        window.set_content(self.split_view)

        self.build_plugins_page()
        self.build_detail_page()
        self.bar_view = BarView(self)
        self.stack.add_named(self.bar_view.build(), "bar")
        self.system_pages = SystemPages(self)
        self.desktop_pages = DesktopPages(self)
        self.presets_pages = PresetsPages(self)
        self.shortcuts_pages = ShortcutsPages(self)
        self.page_groups = [self.system_pages, self.desktop_pages, ThemePages(self), self.presets_pages,
                            self.shortcuts_pages, AppsPages(self), ServicesPages(self), TunePages(self)]
        for group in self.page_groups:
            group.build_all(self.stack)
        self.build_settings_page()

        Gtk.Settings.get_default().set_property("gtk-enable-primary-paste", False)
        guard_text_fields(window, self)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        window.add_controller(keys)
        self.show_page("system_apps")

    # --- sidebar -------------------------------------------------------------------------------

    def page_hidden(self, key: str) -> bool:
        """Maprisma pages show while show_maprisma is on and a Maprisma app is installed;
        the Plugins page shows while show_plugins is on and another Omarchy plugin is installed."""
        if key in MAPRISMA_PAGES:
            if not self.settings.get("show_maprisma", True):
                return True
            if getattr(self, "_maprisma_found", None) is None:
                self._maprisma_found = maprisma_installed()
            return not self._maprisma_found
        if key in PLUGINS_PAGES:
            if not self.settings.get("show_plugins", True):
                return True
            if getattr(self, "_plugins_found", None) is None:
                self._plugins_found = other_plugins_installed()
            return not self._plugins_found
        return False

    def sidebar_pages(self) -> list[str]:
        return [item for item in self.settings["sidebar_order"] if item in PAGE_MAP and not self.page_hidden(item)]

    def next_visible(self, order: list[str], index: int) -> str | None:
        """The next item after `index` that the sidebar shows (a page or a separator), or None."""
        for item in order[index + 1:]:
            if item == SEPARATOR or not self.page_hidden(item):
                return item
        return None

    def _last_sep_slot(self, order: list[str]) -> int | None:
        """Last visible page index after which a separator can be inserted without doubling or trailing."""
        for i in range(len(order) - 1, -1, -1):
            item = order[i]
            if item == SEPARATOR or self.page_hidden(item):
                continue
            nxt = self.next_visible(order, i)
            if nxt is not None and nxt != SEPARATOR:
                return i
        return None

    def rebuild_sidebar(self):
        if self._sidebar_popover is not None:
            if self._sidebar_popover.get_parent() is not None:
                self._sidebar_popover.unparent()
            self._sidebar_popover = None
        clear(self.sidebar)
        self.sidebar_rows = {}
        self.updates_pill = None
        order = self.settings["sidebar_order"]
        last_shown = SEPARATOR          # no separator first or twice in a row once pages are hidden
        for idx, item in enumerate(order):
            if item != SEPARATOR and self.page_hidden(item):
                continue
            if item == SEPARATOR and (last_shown == SEPARATOR or not any(
                    x != SEPARATOR and not self.page_hidden(x) for x in order[idx + 1:])):
                continue
            last_shown = item
            if item == SEPARATOR:
                row = Gtk.ListBoxRow(selectable=False, activatable=False, css_classes=["sm-sep"],
                                     tooltip_text=_("Drag to move · right-click to remove"))
                row.set_size_request(-1, 12)
                row.set_cursor(Gdk.Cursor.new_from_name("grab"))
                row.page = ""
                sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL, valign=Gtk.Align.CENTER)
                row.set_child(sep)
            else:
                key, name, icon = PAGE_MAP[item]
                row = Gtk.ListBoxRow()
                row.page = key
                box = Gtk.Box(spacing=8)
                box.append(Gtk.Image(icon_name=icon, pixel_size=16))
                box.append(label(_(name)))
                if key == "plugins":
                    self.updates_pill = label(str(self._pending_updates) if self._pending_updates else "", ("sm-pill",))
                    self.updates_pill.set_visible(self._pending_updates > 0)
                    self.updates_pill.set_hexpand(True)
                    self.updates_pill.set_halign(Gtk.Align.END)
                    box.append(self.updates_pill)
                row.set_child(box)
                self.sidebar_rows[key] = row
            self._attach_sidebar_dnd(row, idx)
            self._attach_sidebar_menu(row, idx, is_sep=(item == SEPARATOR))
            self.sidebar.append(row)
        current = self.current_page() if getattr(self, "stack", None) is not None else ""
        selected = self.sidebar_rows.get(current)
        if selected is not None:
            self.sidebar.select_row(selected)

    def _apply_sidebar_order(self, order: list[str]):
        normalized = normalize_sidebar_order(order)
        self.set_setting("sidebar_order", normalized)
        GLib.idle_add(self._rebuild_sidebar_idle)

    def _rebuild_sidebar_idle(self):
        self.rebuild_sidebar()
        return False

    def _add_sidebar_sep(self, index: int):
        order = list(self.settings["sidebar_order"])
        nxt = self.next_visible(order, index) if 0 <= index < len(order) else None
        if nxt is not None and nxt != SEPARATOR:
            order.insert(index + 1, SEPARATOR)
            self._apply_sidebar_order(order)

    def _remove_sidebar_sep(self, index: int):
        order = list(self.settings["sidebar_order"])
        if 0 <= index < len(order) and order[index] == SEPARATOR:
            # Remove this separator and any collapsed duplicate across hidden pages in the same gap.
            remove = {index}
            pos = index + 1
            while pos < len(order):
                if order[pos] == SEPARATOR:
                    remove.add(pos)
                elif not self.page_hidden(order[pos]):
                    break
                pos += 1
            order = [item for i, item in enumerate(order) if i not in remove]
            self._apply_sidebar_order(order)

    def _attach_sidebar_dnd(self, row: Gtk.ListBoxRow, index: int):
        source = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        source.connect("prepare", lambda _s, _x, _y, i=index: Gdk.ContentProvider.new_for_value(f"sidebar:{i}"))

        def begin(src, _drag):
            src.set_icon(Gtk.WidgetPaintable.new(row), 20, 12)
            row.add_css_class("sm-dragging")

        source.connect("drag-begin", begin)
        source.connect("drag-end", lambda *_: row.remove_css_class("sm-dragging"))
        row.add_controller(source)

        target = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
        # Only our own rows: text dragged in from another app is refused.
        target.connect("accept", lambda _t, drop: drop.get_drag() is not None)
        target.connect("enter", lambda *_: (row.add_css_class("sm-drop"), Gdk.DragAction.MOVE)[1])
        target.connect("leave", lambda *_: row.remove_css_class("sm-drop"))

        def dropped(_target, value, _x, _y, to_index=index):
            row.remove_css_class("sm-drop")
            text = str(value)
            if not text.startswith("sidebar:"):
                return False
            raw_idx = text[len("sidebar:"):]
            if not raw_idx.isdigit():
                return False
            from_index = int(raw_idx)
            order = list(self.settings["sidebar_order"])
            if from_index < 0 or from_index >= len(order) or to_index < 0 or to_index >= len(order):
                return False
            if from_index == to_index:
                return True
            moved = order.pop(from_index)
            order.insert(to_index, moved)
            self._apply_sidebar_order(order)
            return True

        target.connect("drop", dropped)
        row.add_controller(target)

    def _show_sidebar_popover(self, parent: Gtk.Widget, x: float, y: float, index: int | None, is_sep: bool = False):
        if self._sidebar_popover is not None and self._sidebar_popover.get_parent() is not None:
            self._sidebar_popover.unparent()
        popover = Gtk.Popover(has_arrow=False)
        popover.set_parent(parent)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        def item(text, callback, sensitive=True):
            btn = Gtk.Button(label=text, css_classes=["flat"], sensitive=sensitive)
            btn.get_child().set_xalign(0)
            btn.connect("clicked", lambda *_: (popover.popdown(), callback()))
            box.append(btn)

        order = list(self.settings["sidebar_order"])
        if index is None:
            slot = self._last_sep_slot(order)
            item(_("Add a separator"), lambda: self._add_sidebar_sep(slot) if slot is not None else None,
                 sensitive=slot is not None)
        elif is_sep:
            item(_("Remove this separator"), lambda: self._remove_sidebar_sep(index))
        else:
            nxt = self.next_visible(order, index)
            can_add = nxt is not None and nxt != SEPARATOR
            item(_("Add a separator below"), lambda: self._add_sidebar_sep(index), sensitive=can_add)
        item(_("Default order"), lambda: self._apply_sidebar_order(list(DEFAULT_SIDEBAR_ORDER)))
        popover.set_child(box)
        self._sidebar_popover = popover

        def cleanup(p):
            if p.get_parent() is not None:
                p.unparent()
            if self._sidebar_popover is p:
                self._sidebar_popover = None
            return False

        popover.connect("closed", lambda p: GLib.idle_add(cleanup, p))
        popover.popup()

    def _attach_sidebar_menu(self, row: Gtk.ListBoxRow, index: int, is_sep: bool):
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)

        def pressed(gesture, _n_press, x, y):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._show_sidebar_popover(row, x, y, index, is_sep=is_sep)

        click.connect("pressed", pressed)
        row.add_controller(click)

    def _attach_sidebar_bg_menu(self):
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)

        def pressed(gesture, _n_press, x, y):
            if self.sidebar.get_row_at_y(int(y)) is not None:
                return
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._show_sidebar_popover(self.sidebar, x, y, None)

        click.connect("pressed", pressed)
        self.sidebar.add_controller(click)

    def on_active(self, window, _param):
        if not window.is_active():
            self.left_front = time.monotonic()

    def _schedule_save_window_size(self) -> None:
        if self._save_window_size_timer:
            GLib.source_remove(self._save_window_size_timer)
        self._save_window_size_timer = GLib.timeout_add(500, self._save_window_size_later)

    def _save_window_size_later(self) -> bool:
        self._save_window_size_timer = 0
        self._persist_window_size()
        return False

    def _persist_window_size(self) -> None:
        if self._save_window_size_timer:
            GLib.source_remove(self._save_window_size_timer)
            self._save_window_size_timer = 0
        window = self.window
        if window is None or window.is_maximized() or window.is_fullscreen():
            return
        w, h = window.get_width(), window.get_height()
        if w <= 0 or h <= 0:
            w, h = window.get_default_size()
        norm = normalize_window_size([w, h])
        if norm is not None and norm != self._last_saved_window_size:
            self._last_saved_window_size = norm
            self.set_setting("window_size", list(norm))

    def _on_window_close(self, *_args) -> bool:
        self._persist_window_size()
        shortcuts_core.leave_capture()
        return False

    def open_quick_search(self) -> None:
        """Open a lightweight Ctrl+K quick-jump palette indexing all visible pages and keywords."""
        if self.window is None or self.window.get_visible_dialog() is not None:
            return
        dialog = Adw.Dialog(title=_("Quick search"), content_width=460, content_height=420)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(12)

        entry = Gtk.SearchEntry(placeholder_text=_("Search pages or settings (e.g. DNS, HDR, Shortcuts)…"))
        box.append(entry)

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["boxed-list"])
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroll.set_child(listbox)
        box.append(scroll)

        empty_lbl = label(_("No matching pages."), ("sm-dim",), xalign=0.5, wrap=True)
        empty_lbl.set_margin_top(24)
        empty_lbl.set_visible(False)
        box.append(empty_lbl)

        toolbar.set_content(box)
        dialog.set_child(toolbar)
        guard_text_fields(box, self)

        visible_keys = self.sidebar_pages()

        def _jump(row: Gtk.ListBoxRow | None) -> None:
            key = getattr(row, "page_key", "") if row is not None else ""
            if not key:
                return
            dialog.close()
            self.show_page(key)

        def _populate() -> None:
            clear(listbox)
            hits = search_pages(entry.get_text(), visible_keys)
            empty_lbl.set_visible(not hits)
            scroll.set_visible(bool(hits))
            first_row = None
            for hit in hits:
                row = Adw.ActionRow(title=hit["title"], subtitle=hit["subtitle"], activatable=True)
                row.set_use_markup(False)
                row.set_subtitle_lines(1)
                row.add_prefix(Gtk.Image(icon_name=hit["icon"], pixel_size=16))
                row.page_key = hit["key"]
                listbox.append(row)
                if first_row is None:
                    first_row = row
            if first_row is not None:
                listbox.select_row(first_row)

        def _move_selection(delta: int) -> bool:
            sel = listbox.get_selected_row()
            idx = sel.get_index() if sel is not None else -1
            nxt = listbox.get_row_at_index(max(0, idx + delta))
            if nxt is not None:
                listbox.select_row(nxt)
            return True

        def _on_entry_key(_ctrl, keyval, _code, _state):
            if keyval == Gdk.KEY_Down:
                return _move_selection(1)
            if keyval == Gdk.KEY_Up:
                return _move_selection(-1)
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                sel = listbox.get_selected_row() or listbox.get_row_at_index(0)
                if sel is not None:
                    _jump(sel)
                    return True
            if keyval == Gdk.KEY_Escape:
                dialog.close()
                return True
            return False

        entry_keys = Gtk.EventControllerKey()
        entry_keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        entry_keys.connect("key-pressed", _on_entry_key)
        entry.add_controller(entry_keys)

        entry.connect("search-changed", lambda *_: _populate())
        listbox.connect("row-activated", lambda _lb, row: _jump(row))
        _populate()

        self._quick_search_dialog = dialog
        dialog.connect("closed", lambda *_: setattr(self, "_quick_search_dialog", None))
        dialog.present(self.window)
        entry.grab_focus()

    def on_key(self, _ctrl, keyval, _code, state):
        if self.window.get_visible_dialog() is not None:
            return False                           # a confirm or output dialog handles its own keys
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        focus = self.window.get_focus()
        typing = isinstance(focus, (Gtk.Text, Gtk.Entry, Gtk.TextView, Gtk.SearchEntry, Gtk.Editable))
        if keyval == Gdk.KEY_Escape:
            if typing:
                if isinstance(focus, Gtk.Text) and isinstance(focus.get_parent(), Gtk.SearchEntry) and focus.get_text():
                    return False                   # the search entry clears itself first
                self.window.set_focus(None)
                return True
            if self.split_view.get_collapsed() and self.split_view.get_show_sidebar():
                self.split_view.set_show_sidebar(False)
                return True
            if self.current_page() == "detail":
                self.go_back()
            elif self.current_page() != "system_apps":
                self.show_page("system_apps")
            else:
                self.window.close()
            return True
        if ctrl and keyval in (Gdk.KEY_k, Gdk.KEY_K):
            self.open_quick_search()
            return True
        if keyval == Gdk.KEY_F12 and not state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            if self.settings["screenshot_key"]:
                screenshot.take(self)
                return True
            return False
        if keyval == Gdk.KEY_BackSpace and not typing and self.current_page() == "detail":
            self.go_back()
            return True
        if ctrl and Gdk.KEY_1 <= keyval <= Gdk.KEY_9:
            pages = self.sidebar_pages()
            idx = keyval - Gdk.KEY_1
            if idx < len(pages):
                self.show_page(pages[idx])
            return True
        if ctrl and keyval in (Gdk.KEY_b, Gdk.KEY_B):
            self.show_page("system_apps" if self.current_page() == "bar" else "bar")
            return True
        if ctrl and keyval == Gdk.KEY_comma:
            self.show_page("settings")
            return True
        if ctrl and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            current = self.current_page()      # a page with its own filter field keeps Ctrl+F
            if current == "plugins":
                self.plugin_search.grab_focus()
                return True
            group = self.page_group(current)
            finder = getattr(group, "search_entry", None)
            field = finder(current) if callable(finder) else getattr(group, "search", {}).get(current)
            if field is not None:
                field.grab_focus()
                return True
            self.show_page("system_apps")
            apps_group = self.page_group("system_apps")
            apps_finder = getattr(apps_group, "search_entry", None)
            apps_field = apps_finder("system_apps") if callable(apps_finder) else getattr(apps_group, "search", {}).get("system_apps")
            if apps_field is not None:
                apps_field.grab_focus()
            return True
        if ctrl and keyval in (Gdk.KEY_r, Gdk.KEY_R) or keyval == Gdk.KEY_F5:
            current = self.current_page()
            group = self.page_group(current)
            if group is not None:
                self.loaded_pages.add(current)
                group.refresh(current)
            elif current == "plugins":
                self.refresh_plugins_page()
            else:
                self.reload()
            return True
        return False

    def current_page(self) -> str:
        return self.stack.get_visible_child_name() or "system_apps"

    def show_page(self, key: str):
        if key != "detail" and key not in PAGE_MAP:
            return
        if self.page_hidden(key):
            key = "system_apps"
        self.stack.set_visible_child_name(key)
        self.back_button.set_visible(key == "detail")
        if key == "detail":
            plugin = self.plugin(self.detail_id)
            self.page_title.set_text(plugin["name"] if plugin else _("Plugin"))
        else:
            self.page_title.set_text(_(PAGE_MAP[key][1]))
            row = self.sidebar_rows.get(key)
            if row is not None and self.sidebar.get_selected_row() is not row:
                self.sidebar.select_row(row)
        if getattr(self, "split_view", None) is not None and self.split_view.get_collapsed():
            self.split_view.set_show_sidebar(False)
        if key not in self.loaded_pages:
            group = self.page_group(key)
            if group is not None:
                self.loaded_pages.add(key)
                group.refresh(key)

    def page_group(self, key: str):
        """The page group (SystemPages, DesktopPages, pages_base.PageGroup, …) that owns a page."""
        for group in getattr(self, "page_groups", ()):
            if key in group.PAGE_KEYS:
                return group
        return None

    def on_sidebar(self, _box, row):
        page = getattr(row, "page", "") if row is not None else ""
        if not page:
            return
        if page != self.current_page():
            self.show_page(page)
        elif self.split_view.get_collapsed():
            self.split_view.set_show_sidebar(False)

    def go_back(self):
        self.show_page(getattr(self, "detail_from", "system_apps"))

    # --- theme ---------------------------------------------------------------------------------

    def apply_theme(self):
        colors = theme.read_colors()
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.FORCE_LIGHT if theme.is_light(colors["background"]) else Adw.ColorScheme.FORCE_DARK)
        provider = Gtk.CssProvider()
        radius = corners.radius(self.settings["corners"], self.window_rounding)
        provider.load_from_string(theme.css(colors, radius))
        display = Gdk.Display.get_default()
        if self.provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self.provider)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.provider = provider
        if getattr(self, "bar_view", None) is not None:
            self.bar_view.on_theme_changed()
        if getattr(self, "presets_pages", None) is not None:
            self.presets_pages.on_theme_changed()
        if getattr(self, "shortcuts_pages", None) is not None:
            self.shortcuts_pages.on_theme_changed()

    def watch_files(self):
        self.monitors = []
        self._presets_reload_pending = False
        self._theme_reload_pending = False
        self._tm_monitor = None
        theme_parent = Gio.File.new_for_path(str(theme.THEME_DIR.parent))
        monitor = theme_parent.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        monitor.connect("changed", self._on_theme_dir_changed)
        self.monitors.append(monitor)
        # shell.json changes (another tool, the bar's own menu) and theme-manager/ creation:
        config = Gio.File.new_for_path(str(core.SHELL_JSON.parent))
        monitor = config.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        monitor.connect("changed", self._config_changed)
        self.monitors.append(monitor)
        plugins = Gio.File.new_for_path(str(core.PLUGINS_DIR))
        monitor = plugins.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        monitor.connect("changed", self._config_changed)
        self.monitors.append(monitor)
        self._watch_presets_dir()

    def _watch_presets_dir(self):
        if self._tm_monitor is not None or not presets_core.STORE_DIR.is_dir():
            return
        try:
            tm_dir = Gio.File.new_for_path(str(presets_core.STORE_DIR))
            tm_mon = tm_dir.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            tm_mon.connect("changed", self._presets_file_changed)
            self._tm_monitor = tm_mon
            self.monitors.append(tm_mon)
        except GLib.Error:
            pass

    def _presets_file_changed(self, _monitor, file, other, _event):
        names = {f.get_basename() for f in (file, other) if f is not None}
        if "workspaces.json" not in names or self._presets_reload_pending:
            return
        if "presets" not in self.loaded_pages:
            return
        self._presets_reload_pending = True
        GLib.timeout_add(400, self._reload_presets_later)

    def _reload_presets_later(self):
        self._presets_reload_pending = False
        if getattr(self, "presets_pages", None) is not None and not self.presets_pages._mutating:
            self.presets_pages.refresh("presets")
        return False

    def _on_theme_dir_changed(self, *_args):
        if not self._theme_reload_pending:
            self._theme_reload_pending = True
            GLib.timeout_add(400, self._theme_changed)

    def _theme_changed(self):
        self._theme_reload_pending = False
        self.apply_theme()
        return False

    def _config_changed(self, _monitor, file, _other, _event):
        name = file.get_basename() or ""
        if file.get_parent() and file.get_parent().get_path() == str(core.SHELL_JSON.parent):
            if name == presets_core.STORE_DIR.name:
                self._watch_presets_dir()
                if "presets" in self.loaded_pages and not self._presets_reload_pending:
                    self._presets_reload_pending = True
                    GLib.timeout_add(400, self._reload_presets_later)
                return
            if name != "shell.json":
                return
        if not self.reload_pending:
            self.reload_pending = True
            GLib.timeout_add(500, self._reload_later)

    def _reload_later(self):
        self.reload_pending = False
        if not self.busy:
            self.reload()
        return False

    # --- data ----------------------------------------------------------------------------------

    def reload(self, first: bool = False):
        def work():
            data = core.collect()
            GLib.idle_add(self.loaded, data, first)
        threading.Thread(target=work, daemon=True).start()

    def open_wanted_plugin(self):
        pid, self.wanted_plugin = getattr(self, "wanted_plugin", ""), ""
        if pid and self.plugin(pid):
            self.open_detail(pid)

    def loaded(self, data: dict, first: bool):
        self.data = data
        was_hidden = self.page_hidden("plugins")
        self._plugins_found = any(
            p.get("installed") and p.get("id") != core.OWN_ID for p in data.get("plugins", ())
        )
        if self.page_hidden("plugins") != was_hidden:
            self.rebuild_sidebar()
            if self.page_hidden(self.current_page()):
                self.show_page("system_apps")
        self.refresh_all()
        self.open_wanted_plugin()
        if self._check_updates_now or (first and self.settings["check_updates"]):
            self._check_updates_now = False
            self.check_updates(fetch=True)
        return False

    def shown(self, sections) -> dict:
        """The given bar sections as the window shows them (what a change is checked against)."""
        return {name: self.data["layout"].get(name, []) for name in sections}

    def plugin(self, pid: str) -> dict | None:
        return next((p for p in self.data["plugins"] if p["id"] == pid), None)

    def listed(self) -> list:
        """The plugins the Plugins page shows: installed ones, built-ins too when asked."""
        show_builtin = self.settings["show_builtin"]
        return [p for p in self.data["plugins"] if p["installed"] or (show_builtin and p["firstParty"])]

    def refresh_all(self):
        self.fill_plugins()
        self.bar_view.refresh()
        if self.current_page() == "detail":
            self.fill_detail()

    def guard(self, widget: Gtk.Widget):
        guard_text_fields(widget, self)

    def toast(self, text: str):
        toast = Adw.Toast(title=escape(text), timeout=4)
        self.toasts.add_toast(toast)

    def offer_shell_restart(self, text: str):
        """After an update: a bar widget's new code only loads with a fresh shell."""
        toast = Adw.Toast(title=escape(text), timeout=10, button_label=_("Restart the shell"))
        toast.connect("button-clicked", lambda *_: self.restart_shell())
        self.toasts.add_toast(toast)

    # omarchy-restart-shell itself waits up to 30 s for the old shell and 60 s for the new one:
    # never end it halfway (that could leave no bar).
    SHELL_RESTART_TIMEOUT = 180

    def restart_shell(self):
        """`omarchy restart shell` in the background (Omarchy 4.5 and 4.6). This window runs in a
        scope of its own (uwsm app), so it stays open. One restart at a time: one asked for while
        another runs follows it once."""
        if self._shell_restarting:
            self._shell_restart_again = True
            return
        self._shell_restarting = True

        def finished(result):
            self._shell_restarting = False
            if not result.ok:
                why = result.text().splitlines()[-1][:200] if result.text() else ""
                self.toast(_("The shell did not restart: {0}").format(why or _("no answer")))
            if self._shell_restart_again:
                self._shell_restart_again = False
                self.restart_shell()
            return GLib.SOURCE_REMOVE

        def work():
            try:
                result = core.run(["omarchy", "restart", "shell"], timeout=self.SHELL_RESTART_TIMEOUT)
            except Exception as exc:          # never leave "restarting" set for good
                result = core.Result(None, "", f"{type(exc).__name__}: {exc}")
            GLib.idle_add(finished, result)

        threading.Thread(target=work, daemon=True).start()

    # --- jobs ----------------------------------------------------------------------------------

    def set_busy(self, busy: bool, text: str = ""):
        """Show/hide header spinner for background page tasks (used by ui_helpers.run_async)."""
        if busy:
            self._busy_count += 1
            self.spinner.set_visible(True)
            self.spinner.start()
            if text:
                self.job_label.set_text(text)
        else:
            self._busy_count = max(0, self._busy_count - 1)
            if self._busy_count == 0 and not self.busy:
                self.spinner.stop()
                self.spinner.set_visible(False)
                self.job_label.set_text("")

    def job(self, text: str, work, done_text: str = "", after=None):
        """Run work() (returns a core.Result) off the GTK loop, one at a time; then reload."""
        if self.busy:
            self.toast(_("Wait until the running task is done."))
            return
        self.busy = True
        self.spinner.set_visible(True)
        self.spinner.start()
        self.job_label.set_text(text)

        def thread():
            try:
                result = work()
            except Exception as exc:          # a bug must not leave the window busy forever
                result = core.Result(None, "", f"{type(exc).__name__}: {exc}")
            GLib.idle_add(finish, result)

        def finish(result):
            self.busy = False
            if self._busy_count == 0:
                self.spinner.stop()
                self.spinner.set_visible(False)
                self.job_label.set_text("")
            if result.ok:
                if done_text:
                    self.toast(done_text)
            else:
                self.show_output(text, result.text() or _("It failed without a message."))
            if after is not None:
                after(result)
            self.reload()
            return False

        threading.Thread(target=thread, daemon=True).start()

    def show_output(self, heading: str, text: str):
        dialog = Adw.AlertDialog(heading=heading, body=_("It didn't work. Omarchy said:"))
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR, css_classes=["sm-log"])
        view.get_buffer().set_text(text[-20000:])
        box = Gtk.ScrolledWindow(min_content_height=180, max_content_height=360, propagate_natural_height=True)
        box.set_child(view)
        dialog.set_extra_child(box)
        dialog.add_response("close", _("Close"))
        dialog.present(self.window)

    def confirm(self, heading: str, body: str, action: str, run, destructive: bool = False):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("go", action)
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                       else Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: run() if response == "go" else None)
        dialog.present(self.window)

    # --- actions on a plugin -------------------------------------------------------------------

    def act_put(self, plugin: dict, section: str = ""):
        where = _(SECTION_NAMES[section]) if section else _("its usual place")
        if "bar-widget" in plugin["kinds"]:
            done = _("{0} is in the bar: {1}.").format(plugin["name"], where)
        else:
            done = _("{0} is on.").format(plugin["name"])
        self.job(_("Switching on {0}…").format(plugin["name"]), lambda: core.put_in_bar(plugin["id"], section), done)

    def act_take_out(self, plugin: dict):
        done = _("{0} is out of the bar.").format(plugin["name"]) if "bar-widget" in plugin["kinds"] \
            else _("{0} is off.").format(plugin["name"])
        self.job(_("Switching off {0}…").format(plugin["name"]), lambda: core.take_out(plugin["id"]), done)

    def act_update(self, plugin: dict):
        def after(result):
            if result.ok:
                self.behind[plugin["id"]] = 0
                self.incoming.pop(plugin["id"], None)
                self.offer_shell_restart(_("{0} is updated. Its bar widget changes after a shell restart.").format(plugin["name"]))
        self.job(_("Updating {0}…").format(plugin["name"]), lambda: core.update(plugin["folderName"]), "", after)

    def act_update_all(self):
        targets = [p for p in self.listed() if p["installed"] and self.behind.get(p["id"])]
        if not targets:
            return

        def work():
            failed = []
            for p in targets:
                result = core.update(p["folderName"])
                if result.ok:
                    self.behind[p["id"]] = 0
                    self.incoming.pop(p["id"], None)
                else:
                    failed.append(f"{p['name']}:\n{result.text()}")
            return core.Result(1, "", "\n\n".join(failed)) if failed else core.Result(0)
        self.job(_("Updating {0} plugins…").format(len(targets)), work, "",
                 lambda r: self.offer_shell_restart(_("All plugins are updated. Their bar widgets change after a shell restart."))
                 if r.ok else None)

    def act_remove(self, plugin: dict):
        if plugin["id"] == core.OWN_ID:
            return
        if plugin["link"]:
            what = _("The link to {0} is removed; the folder it points to stays.").format(plugin["folder"])
        elif plugin.get("git"):
            what = _("Its folder {0} is deleted (a git checkout: it can be added again).").format(plugin["folder"])
        else:
            what = _("Its folder is moved to a backup beside it.")
        body = what + "\n" + _("Data it keeps elsewhere (settings, caches) stays.")
        if plugin.get("dirty"):
            body += "\n\n" + _("Careful: the folder has changes that aren't committed.")
        self.confirm(_("Remove {0}?").format(plugin["name"]), body, _("Remove"),
                     lambda: self.job(_("Removing {0}…").format(plugin["name"]),
                                      lambda: core.remove(plugin["id"], plugin["folderName"], plugin["enabled"]),
                                      _("{0} is removed.").format(plugin["name"]),
                                      after=lambda r: self.show_page("plugins") if r.ok and self.current_page() == "detail" else None),
                     destructive=True)

    def open_uri(self, uri: str):
        if uri:
            Gtk.UriLauncher.new(uri).launch(self.window, None, None, None)

    def open_folder(self, folder: str):
        if folder:
            Gtk.FileLauncher.new(Gio.File.new_for_path(folder)).launch(self.window, None, None, None)

    def plugin_menu(self, plugin: dict) -> Gtk.MenuButton:
        """The ⋮ menu of a plugin row."""
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        def item(text, callback, css=()):
            button = Gtk.Button(label=text, css_classes=["flat", *css])
            button.get_child().set_xalign(0)
            button.connect("clicked", lambda *_: (popover.popdown(), callback()))
            box.append(button)

        is_bar_option = "bar" in plugin["kinds"]
        if "bar-widget" in plugin["kinds"]:
            for section in core.PUT_SECTIONS:
                if plugin["inBar"] and not plugin["allowMultiple"]:
                    break
                item(_("Put in the bar: {0}").format(_(SECTION_NAMES[section])), lambda s=section: self.act_put(plugin, s))
            if plugin["inBar"]:
                item(_("Take out of the bar"), lambda: self.act_take_out(plugin))
        elif is_bar_option:
            if not plugin["enabled"]:
                item(_("Use as the bar"), lambda: self.act_put(plugin))
        elif plugin["canDisable"]:
            if plugin["enabled"]:
                item(_("Switch off"), lambda: self.act_take_out(plugin))
            else:
                item(_("Switch on"), lambda: self.act_put(plugin))
        if "panel" in plugin["kinds"] and plugin["enabled"]:
            item(_("Open its panel"), lambda: self.job(_("Opening…"), lambda: core.open_plugin(plugin["id"])))
        if plugin["installed"] and plugin.get("git"):
            if self.behind.get(plugin["id"]):
                item(_("Update"), lambda: self.act_update(plugin))
        item(_("Details"), lambda: self.open_detail(plugin["id"]))
        if plugin["installed"]:
            item(_("Open its folder"), lambda: self.open_folder(plugin["folder"]))
        if plugin.get("repoUrl"):
            item(_("GitHub page"), lambda: self.open_uri(plugin["repoUrl"]))
            item(_("Marketplace page"), lambda: self.open_uri(LISTING_URL.format(plugin["id"])))
        if plugin["installed"] and plugin["id"] != core.OWN_ID:
            item(_("Remove…"), lambda: self.act_remove(plugin), ("error",))
        popover.set_child(box)
        return Gtk.MenuButton(icon_name="view-more-symbolic", popover=popover, valign=Gtk.Align.CENTER,
                              css_classes=["flat"], tooltip_text=_("Actions"))

    # --- Plugins page --------------------------------------------------------------------------

    def build_plugins_page(self):
        box = page_box()
        top = Gtk.Box(spacing=8)
        self.plugin_search = Gtk.SearchEntry(placeholder_text=_("Filter plugins (Ctrl+F)"), hexpand=True)
        self.plugin_search.connect("search-changed", lambda *_: self.fill_plugins())
        top.append(self.plugin_search)
        self.check_button = Gtk.Button(label=_("Check for updates"))
        self.check_button.connect("clicked", lambda *_: self.check_updates(fetch=True))
        top.append(self.check_button)
        self.plugins_refresh_button = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Refresh"))
        self.plugins_refresh_button.connect("clicked", lambda *_: self.refresh_plugins_page())
        top.append(self.plugins_refresh_button)
        self.update_all = Gtk.Button(label=_("Update all"), css_classes=["suggested-action"], visible=False)
        self.update_all.connect("clicked", lambda *_: self.act_update_all())
        top.append(self.update_all)
        box.append(top)
        self.updates_status = label("", ("sm-dim",), wrap=True)
        self.updates_status.set_visible(False)
        box.append(self.updates_status)
        self.no_shell = label(_("The Omarchy shell doesn't answer: only the plugin folders are listed, "
                                "changes need the shell running."), ("sm-warn",), wrap=True)
        self.no_shell.set_visible(False)
        box.append(self.no_shell)
        self.plugin_groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.append(self.plugin_groups)
        self.stack.add_named(scrolled(box), "plugins")

    def refresh_plugins_page(self):
        """Reload the installed plugins (local only). Asking the Marketplace and GitHub for new
        plugins happens only from the Refresh buttons of the "New Omarchy Plugins" group."""
        self.reload()

    def discover_new_plugins(self, force: bool = False):
        if self.discovering_plugins:
            return
        self.discovering_plugins = True
        if getattr(self, "plugins_refresh_button", None) is not None:
            self.plugins_refresh_button.set_sensitive(False)
        self.set_busy(True, _("Checking for new plugins…"))
        self.fill_plugins()

        def work():
            try:
                result = core.discover_author_plugins(force=force)
            except Exception:
                result = None
            GLib.idle_add(done, result)

        def done(result):
            self.discovering_plugins = False
            if getattr(self, "plugins_refresh_button", None) is not None:
                self.plugins_refresh_button.set_sensitive(True)
            self.set_busy(False)
            self.plugins_discovered_once = True
            if isinstance(result, list):
                self.discovered_plugins = result
                self.plugins_discovery_failed = False
            else:
                self.plugins_discovery_failed = True
            self.fill_plugins()
            return False

        threading.Thread(target=work, daemon=True).start()

    def copy_plugin_install_command(self, plugin: dict):
        cmd = core.plugin_install_command(plugin.get("repoName", ""))
        if not cmd:
            return
        if copy_to_clipboard(cmd):
            self.toast(_("Copied install command to clipboard."))
        else:
            self.toast(_("Could not copy to clipboard."))

    def discovered_plugin_menu(self, plugin: dict) -> Gtk.MenuButton:
        """Safe actions for a discovered uBruckhaus plugin (never auto-installs)."""
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        def item(text, callback):
            button = Gtk.Button(label=text, css_classes=["flat"])
            button.get_child().set_xalign(0)
            button.connect("clicked", lambda *_: (popover.popdown(), callback()))
            box.append(button)

        marketplace_url = plugin.get("marketplaceUrl") or ""
        if plugin.get("onMarketplace") and core.valid_marketplace_url(marketplace_url):
            item(_("Open on Marketplace"), lambda u=marketplace_url: self.open_uri(u))
        github_url = plugin.get("githubUrl") or ""
        if core.valid_author_github_url(github_url):
            item(_("Open on GitHub"), lambda u=github_url: self.open_uri(u))
        if core.plugin_install_command(plugin.get("repoName", "")):
            item(_("Copy install command"), lambda p=plugin: self.copy_plugin_install_command(p))

        popover.set_child(box)
        return Gtk.MenuButton(icon_name="view-more-symbolic", popover=popover, valign=Gtk.Align.CENTER,
                              css_classes=["flat"], tooltip_text=_("Actions"))

    def discovered_plugin_row(self, plugin: dict) -> Adw.ActionRow:
        parts = [p for p in (plugin.get("category"), plugin.get("description")) if p]
        if not parts:
            parts = [plugin.get("repo") or ""]
        row = Adw.ActionRow(title=escape(plugin["name"]),
                            subtitle=escape(" · ".join(p for p in parts if p)))
        row.set_title_lines(1)
        row.set_subtitle_lines(2)
        badge = _("Marketplace") if plugin.get("onMarketplace") else _("On GitHub")
        row.add_suffix(label(badge, ("sm-pill-dim",)))
        row.add_suffix(self.discovered_plugin_menu(plugin))
        return row

    def fill_plugins(self):
        clear(self.plugin_groups)
        self.no_shell.set_visible(not self.data["shell"])
        git = [p for p in self.data["plugins"] if p["installed"] and p.get("git")]
        pending = [p for p in git if self.behind.get(p["id"])]
        self._pending_updates = len(pending)
        self.update_all.set_visible(len(pending) > 0)
        if self.updates_pill is not None:
            self.updates_pill.set_text(str(len(pending)))
            self.updates_pill.set_visible(len(pending) > 0)
        if not self.checking:
            if not self.behind:
                self.updates_status.set_text("")
                self.updates_status.set_visible(False)
            elif pending:
                self.updates_status.set_text(
                    ngettext("{0} plugin has an update.", "{0} plugins have updates.", len(pending)).format(len(pending))
                )
                self.updates_status.set_visible(True)
            else:
                self.updates_status.set_text(_("All plugins are up to date."))
                self.updates_status.set_visible(True)

        query = self.plugin_search.get_text().strip().casefold()

        def matches(p: dict) -> bool:
            return not query or all(
                w in " ".join((p["name"], p["id"], p["author"], p["description"])).casefold()
                for w in query.split()
            )

        def matches_discovered(p: dict) -> bool:
            return not query or all(
                w in " ".join((
                    p.get("name", ""), p.get("id", ""), p.get("repo", ""),
                    p.get("description", ""), p.get("category", ""),
                    " ".join(p.get("tags") or ()),
                )).casefold()
                for w in query.split()
            )

        pending_shown = [p for p in pending if matches(p)]
        if pending_shown:
            group = Adw.PreferencesGroup(title=_("Updates available"))
            for plugin in pending_shown:
                count = self.behind[plugin["id"]]
                row = Adw.ExpanderRow(
                    title=escape(plugin["name"]),
                    subtitle=escape(
                        ngettext("{0} new commit", "{0} new commits", count).format(count)
                        + (" · " + _("has local changes") if plugin.get("dirty") else "")
                    ),
                )
                button = Gtk.Button(label=_("Update"), valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
                button.set_sensitive(not plugin.get("dirty"))
                if plugin.get("dirty"):
                    # A greyed-out button alone left it unclear why the update never happens.
                    row.set_subtitle(row.get_subtitle() + "\n" + escape(DIRTY_UPDATE_HINT()))
                button.connect("clicked", lambda _b, p=plugin: self.act_update(p))
                row.add_suffix(button)
                log = self.incoming.get(plugin["id"]) or ""
                inner = label(log or _("(no list of changes)"), ("sm-log",), wrap=True, selectable=True)
                for side in ("top", "bottom", "start", "end"):
                    getattr(inner, f"set_margin_{side}")(10)
                row.add_row(inner)
                group.add(row)
            self.plugin_groups.append(group)

        shown = [p for p in self.listed() if matches(p)]
        discovered_all = core.filter_discovered_plugins(self.discovered_plugins, self.data.get("plugins", []))
        discovered_shown = [p for p in discovered_all if matches_discovered(p)]

        if query and not shown and not pending_shown and not discovered_shown and not self.discovering_plugins:
            status = Adw.StatusPage(icon_name="application-x-addon-symbolic",
                                    title=_("No plugin matches"),
                                    description="")
            self.plugin_groups.append(status)
            return

        groups = (("bar", _("In the bar")), ("background", _("Running in the background")), ("off", _("Not in use")))
        if not shown and not query:
            status = Adw.StatusPage(icon_name="application-x-addon-symbolic",
                                    title=_("No plugins installed"),
                                    description="")
            self.plugin_groups.append(status)
        else:
            for key, title in groups:
                members = [p for p in shown if core.section_state(p) == key]
                if not members:
                    continue
                group = Adw.PreferencesGroup(title=title, description=ngettext("{0} plugin", "{0} plugins", len(members)).format(len(members)))
                for plugin in members:
                    group.add(self.plugin_row(plugin))
                self.plugin_groups.append(group)

        if not query or discovered_shown or self.discovering_plugins:
            self._append_new_plugins_group(discovered_all, discovered_shown, query)

    def _append_new_plugins_group(self, discovered_all: list[dict], discovered_shown: list[dict], query: str):
        if self.discovering_plugins:
            desc = _("Checking Omarchy Marketplace and GitHub…")
        elif not self.plugins_discovered_once:
            desc = _("Plugins by uBruckhaus not installed yet (click Refresh to check)")
        elif self.plugins_discovery_failed and not discovered_all:
            desc = _("Could not reach the Marketplace or GitHub (offline or rate limit). Click Refresh to try again.")
        elif discovered_shown:
            desc = _("Plugins by uBruckhaus not installed yet")
        else:
            desc = _("All published Omarchy plugins by uBruckhaus are already installed.")

        group = Adw.PreferencesGroup(title=escape(_("New Omarchy Plugins")), description=escape(desc))
        refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text=_("Refresh"),
            css_classes=["flat"],
            valign=Gtk.Align.CENTER,
            sensitive=not self.discovering_plugins,
        )
        refresh_btn.connect("clicked", lambda *_: self.discover_new_plugins(force=self.plugins_discovered_once))
        group.set_header_suffix(refresh_btn)

        if self.discovering_plugins:
            row = Adw.ActionRow(title=escape(_("Checking Omarchy Marketplace and GitHub…")))
            row.add_prefix(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
            group.add(row)
        elif not self.plugins_discovered_once:
            row = Adw.ActionRow(
                title=escape(_("Not checked yet")),
                subtitle=escape(_("Click Refresh to check for uninstalled Omarchy plugins by uBruckhaus.")),
            )
            btn = Gtk.Button(label=_("Refresh"), valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda *_: self.discover_new_plugins(force=False))
            row.add_suffix(btn)
            group.add(row)
        elif self.plugins_discovery_failed and not discovered_all:
            row = Adw.ActionRow(
                title=escape(_("Could not check for new plugins")),
                subtitle=escape(_("Check your internet connection and click Refresh to try again.")),
            )
            btn = Gtk.Button(label=_("Refresh"), valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda *_: self.discover_new_plugins(force=True))
            row.add_suffix(btn)
            group.add(row)
        elif discovered_shown:
            for plugin in discovered_shown:
                group.add(self.discovered_plugin_row(plugin))
        elif not query:
            row = Adw.ActionRow(
                title=escape(_("All caught up")),
                subtitle=escape(_("Every published Omarchy plugin by uBruckhaus is already installed.")),
            )
            group.add(row)
        self.plugin_groups.append(group)

    def plugin_row(self, plugin: dict) -> Adw.ActionRow:
        parts = [p for p in (plugin["version"], plugin["author"], _(KIND_NAMES.get(plugin["kind"], "Plugin"))) if p]
        if plugin["places"]:
            parts.append(where_text(plugin))
        row = Adw.ActionRow(title=escape(plugin["name"]),
                            subtitle=escape(" · ".join(parts)), activatable=True)
        row.set_subtitle_lines(1)
        if plugin["firstParty"]:
            row.add_suffix(label(_("Omarchy"), ("sm-pill-dim",)))
        if plugin["link"]:
            row.add_suffix(label(_("link"), ("sm-pill-dim",)))
        behind = self.behind.get(plugin["id"])
        if behind:
            pill = label(ngettext("{0} new commit", "{0} new commits", behind).format(behind), ("sm-pill",))
            pill.set_valign(Gtk.Align.CENTER)
            row.add_suffix(pill)
        if plugin.get("dirty"):
            row.add_suffix(label(_("changed"), ("sm-warn",)))
        row.add_suffix(self.plugin_menu(plugin))
        row.connect("activated", lambda *_: self.open_detail(plugin["id"]))
        return row

    # --- updates -------------------------------------------------------------------------------

    def check_updates(self, fetch: bool = True):
        if self.checking:
            return
        targets = [p for p in self.data["plugins"] if p["installed"] and p.get("git") and p.get("remote")]
        if not targets:
            return
        self.checking = True
        self.check_button.set_sensitive(False)
        self.updates_status.set_text(_("Checking {0} plugins…").format(len(targets)))
        self.updates_status.set_visible(True)

        def one(p):
            try:
                folder = Path(p["folder"])
                count = core.behind_count(folder, fetch=fetch)
                return p["id"], count, core.incoming_log(folder) if count else ""
            except Exception:
                return p["id"], None, ""

        def work():
            results = []
            try:
                with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
                    results = list(pool.map(one, targets))
            except Exception:
                results = []
            finally:
                GLib.idle_add(done, results)

        def done(results):
            self.checking = False
            self.check_button.set_sensitive(True)
            for pid, count, log in results:
                self.behind[pid] = count
                self.incoming[pid] = log
            self.last_check = time.time()
            self.refresh_all()
            return False

        threading.Thread(target=work, daemon=True).start()

    # --- details -------------------------------------------------------------------------------

    def build_detail_page(self):
        self.detail_box = page_box()
        self.stack.add_named(scrolled(self.detail_box), "detail")

    def open_detail(self, pid: str):
        self.detail_from = self.current_page() if self.current_page() != "detail" else getattr(self, "detail_from", "system_apps")
        self.detail_id = pid
        self.fill_detail()
        self.show_page("detail")

    def fill_detail(self):
        clear(self.detail_box)
        plugin = self.plugin(self.detail_id)
        if plugin is None:
            self.detail_box.append(Adw.StatusPage(icon_name="application-x-addon-symbolic", title=_("This plugin is gone")))
            return
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        head.append(label(plugin["name"], ("title-1",), wrap=True))
        sub = " · ".join(p for p in (plugin["version"] and _("version {0}").format(plugin["version"]), plugin["author"],
                                      _(KIND_NAMES.get(plugin["kind"], "Plugin"))) if p)
        head.append(label(sub, ("sm-dim",), wrap=True))
        if plugin["description"]:
            head.append(label(plugin["description"], wrap=True))
        self.detail_box.append(head)

        actions = Adw.WrapBox(child_spacing=6, line_spacing=6)

        def button(text, callback, css=()):
            b = Gtk.Button(label=text, css_classes=list(css))
            b.connect("clicked", lambda *_: callback())
            actions.append(b)

        if "bar-widget" in plugin["kinds"] and not plugin["inBar"]:
            button(_("Put in the bar"), lambda: self.act_put(plugin, plugin["defaultSection"] if plugin["defaultSection"] != "center" else ""), ("suggested-action",))
        elif "bar-widget" in plugin["kinds"]:
            button(_("Take out of the bar"), lambda: self.act_take_out(plugin))
        elif "bar" not in plugin["kinds"] and plugin["canDisable"]:
            if plugin["enabled"]:
                button(_("Switch off"), lambda: self.act_take_out(plugin))
            else:
                button(_("Switch on"), lambda: self.act_put(plugin), ("suggested-action",))
        if self.behind.get(plugin["id"]):
            button(_("Update"), lambda: self.act_update(plugin), ("suggested-action",))
        if "panel" in plugin["kinds"] and plugin["enabled"]:
            button(_("Open its panel"), lambda: self.job(_("Opening…"), lambda: core.open_plugin(plugin["id"])))
        if plugin["installed"]:
            button(_("Open its folder"), lambda: self.open_folder(plugin["folder"]))
        if plugin.get("repoUrl"):
            button(_("GitHub page"), lambda: self.open_uri(plugin["repoUrl"]))
        if plugin["installed"] and plugin["id"] != core.OWN_ID:
            button(_("Remove…"), lambda: self.act_remove(plugin), ("destructive-action",))
        self.detail_box.append(actions)

        # Its places in the bar, each with its settings.
        for section, index in plugin["places"]:
            entry = next((e for e in self.data["layout"].get(section, []) if e["index"] == index), None)
            group = Adw.PreferencesGroup(title=_("In the bar: {0}").format(_(SECTION_NAMES[section])),
                                         description=_("Position {0} of {1} in this section.").format(
                                             [e["index"] for e in self.data["layout"][section]].index(index) + 1,
                                             len(self.data["layout"][section])))
            group.set_header_suffix(self.move_buttons(plugin["id"], section, index))
            settings = entry["settings"] if entry else {}
            if not settings:
                group.add(Adw.ActionRow(title=_("No settings stored"),
                                        subtitle=_("The plugin keeps its defaults; it may have its own settings page in its popup.")))
            for key in sorted(settings):
                group.add(self.setting_row(plugin, section, index, key, settings[key]))
            self.detail_box.append(group)

        facts = Adw.PreferencesGroup(title=_("Facts"))

        def fact(title, value):
            if value:
                row = Adw.ActionRow(title=title, subtitle=escape(value))
                row.set_subtitle_selectable(True)
                facts.add(row)

        fact(_("Id"), plugin["id"])
        fact(_("Kinds"), ", ".join(_(KIND_NAMES.get(k, k)) for k in plugin["kinds"]))
        fact(_("License"), plugin["license"])
        fact(_("Category"), plugin["category"])
        fact(_("Folder"), plugin["folder"] + (" → " + str(Path(plugin["folder"]).resolve()) if plugin["link"] else ""))
        if plugin.get("git"):
            fact(_("Git"), " · ".join(p for p in (plugin.get("branch"), plugin.get("commit"),
                                                 day(plugin.get("committed", 0)),
                                                 _("local changes") if plugin.get("dirty") else "") if p))
            fact(_("Remote"), plugin.get("remote"))
        if plugin["clonedFrom"]:
            fact(_("Cloned from"), plugin["clonedFrom"])
        if plugin["firstParty"]:
            fact(_("Source"), _("Built into Omarchy"))
        self.detail_box.append(facts)
        guard_text_fields(self.detail_box, self)
        if self.current_page() == "detail":
            self.page_title.set_text(plugin["name"])

    def setting_row(self, plugin: dict, section: str, index: int, key: str, value) -> Gtk.Widget:
        def save(new):
            expected = self.shown([section])          # what the user saw when acting, not when the job runs
            self.job(_("Saving {0}…").format(key), lambda: core.set_setting(plugin["id"], key, new, section, index, expected),
                     _("Saved. The widget uses it at once."))

        title = escape(key)            # names come from shell.json: plain text
        if isinstance(value, bool):
            row = Adw.SwitchRow(title=title, active=value)
            row.connect("notify::active", lambda r, _p: save(r.get_active()) if r.get_active() != value else None)
            return row
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            digits = 0 if isinstance(value, int) else 2
            adjustment = Gtk.Adjustment(lower=-1e9, upper=1e9, step_increment=1 if digits == 0 else 0.1, value=value)
            row = Adw.SpinRow(title=title, adjustment=adjustment, digits=digits)
            pending = {"source": 0}

            def changed(*_args):
                # Saved a moment after the last change, so typing or holding + makes one save.
                if pending["source"]:
                    GLib.source_remove(pending["source"])
                pending["source"] = GLib.timeout_add(900, commit)

            def commit():
                pending["source"] = 0
                new = int(row.get_value()) if digits == 0 else round(row.get_value(), digits)
                if new != value:
                    save(new)
                return False
            row.connect("notify::value", changed)
            return row
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        row = Adw.EntryRow(title=title if isinstance(value, str) else escape(_("{0} (JSON)").format(key)),
                           show_apply_button=True)
        row.set_text(text)

        def applied(r):
            try:
                new = core.parse_setting(r.get_text(), value)
            except ValueError as exc:
                self.toast(_("Not saved: {0}").format(exc))
                return
            save(new)
        row.connect("apply", applied)
        return row

    def move_buttons(self, pid: str, section: str, index: int) -> Gtk.Box:
        box = Gtk.Box(spacing=4)
        for step, icon, tip in ((-1, "go-previous-symbolic", _("One place to the left")),
                                (1, "go-next-symbolic", _("One place to the right"))):
            target = core.move_step(self.data["layout"], pid, section, index, step)
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, css_classes=["flat"], sensitive=target is not None)
            if target:
                b.connect("clicked", lambda _b, t=target: self.act_move(pid, section, index, *t))
            box.append(b)
        menu = Gtk.Popover()
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for target in core.SECTIONS:
            if target == section:
                continue
            b = Gtk.Button(label=_("Move to: {0}").format(_(SECTION_NAMES[target])), css_classes=["flat"])
            b.get_child().set_xalign(0)
            b.connect("clicked", lambda _b, t=target: (menu.popdown(), self.act_move(pid, section, index, t, len(self.data["layout"].get(t, [])))))
            inner.append(b)
        menu.set_child(inner)
        box.append(Gtk.MenuButton(icon_name="view-more-symbolic", popover=menu, css_classes=["flat"], tooltip_text=_("Move to")))
        return box

    def act_move(self, pid: str, from_section: str, from_index: int, section: str, position: int):
        """position counts the target section's entries without the moved one, as the shell's
        moveBarWidget index does (it takes the entry out first, then inserts it there)."""
        self.bar_selected = pid
        expected = self.shown([from_section, section])
        self.job(_("Moving…"), lambda: core.move(pid, from_section, from_index, section, position, expected))

    # --- Bar page helpers ----------------------------------------------------------------------

    def widget_name(self, wid: str) -> tuple:
        plugin = self.plugin(wid)
        if plugin is None:
            return wid, False, None
        return plugin["name"], plugin["installed"], plugin

    # --- Settings page -------------------------------------------------------------------------

    def build_settings_page(self):
        box = page_box()
        group = Adw.PreferencesGroup(title=_("Settings Manager"))
        names = [_("System language")] + [name for _c, name in i18n.LANGUAGES]
        codes = ["auto"] + [code for code, _n in i18n.LANGUAGES]
        language = Adw.ComboRow(title=_("Language"), subtitle=_("Takes effect when the window is opened again."),
                                model=Gtk.StringList.new(names))
        current = i18n.language_setting()
        language.set_selected(codes.index(current) if current in codes else 0)

        def on_language_selected(row, _param):
            try:
                i18n.save_language(codes[row.get_selected()])
            except OSError as exc:
                self.toast(_("Not saved: {0}").format(exc))

        language.connect("notify::selected", on_language_selected)
        group.add(language)
        check = Adw.SwitchRow(title=_("Check for updates when opened"),
                              subtitle=_("Fetches each plugin's git remote (nothing is installed)."),
                              active=self.settings["check_updates"])
        check.connect("notify::active", lambda r, _p: self.set_setting("check_updates", r.get_active()))
        group.add(check)
        builtin = Adw.SwitchRow(title=_("Show Omarchy's own plugins"),
                                subtitle=_("The built-in widgets, panels and services in the Plugins list."),
                                active=self.settings["show_builtin"])
        builtin.connect("notify::active", lambda r, _p: (self.set_setting("show_builtin", r.get_active()), self.fill_plugins()))
        group.add(builtin)
        maprisma = Adw.SwitchRow(title=_("Show the Maprisma pages"),
                                 subtitle=_("Maprisma apps and AI (the helper Maprisma apps share) in the sidebar, when a Maprisma app is installed."),
                                 active=self.settings["show_maprisma"])
        maprisma.connect("notify::active", lambda r, _p: self.set_show_maprisma(r.get_active()))
        group.add(maprisma)
        plugins_row = Adw.SwitchRow(title=_("Show the Plugins page"),
                                    subtitle=_("Manage installed Omarchy shell plugins and updates in the sidebar, when other plugins are installed."),
                                    active=self.settings["show_plugins"])
        plugins_row.connect("notify::active", lambda r, _p: self.set_show_plugins(r.get_active()))
        group.add(plugins_row)
        like = (_("Like the windows ({0} px)").format(self.window_rounding) if self.window_rounding is not None
                else _("Like the windows"))
        corner_row = Adw.ComboRow(title=_("Corners"), subtitle=_("How round the cards, buttons and fields are."),
                                  model=Gtk.StringList.new([like, _("Slightly rounded ({0} px)").format(corners.SLIGHT),
                                                            _("Rounded ({0} px)").format(corners.ROUNDED), _("Square")]))
        corner_row.set_selected(corners.CHOICES.index(self.settings["corners"]))
        corner_row.connect("notify::selected", lambda r, _p: (self.set_setting("corners", corners.CHOICES[r.get_selected()]),
                                                              self.apply_theme()))
        group.add(corner_row)
        shot = Adw.SwitchRow(title=_("F12 saves a screenshot"),
                             subtitle=_("A picture of this window in ~/Pictures/Settings Manager, with an optional note."),
                             active=self.settings["screenshot_key"])
        shot.connect("notify::active", lambda r, _p: self.set_setting("screenshot_key", r.get_active()))
        group.add(shot)
        box.append(group)

        about = Adw.PreferencesGroup(title=_("About"))
        about.add(Adw.ActionRow(title=_("Settings Manager {0}").format(VERSION),
                                subtitle=_("Manage Omarchy plugins and Hyprland desktop settings in one window.")))
        keys = Adw.ActionRow(title=_("Keys"), subtitle=_("Ctrl+K quick search · Ctrl+1…9 pages · Ctrl+B bar · Ctrl+, settings · Ctrl+F filter · "
                                                          "F5 reload · Backspace back · Esc back or close · F12 screenshot"))
        about.add(keys)
        folder = Adw.ActionRow(title=_("Folder"), subtitle=escape(str(HERE)), activatable=True)
        folder.connect("activated", lambda *_: self.open_folder(str(HERE)))
        about.add(folder)
        box.append(about)
        self.stack.add_named(scrolled(box), "settings")

    def set_show_maprisma(self, show: bool):
        self.set_setting("show_maprisma", show)
        self.rebuild_sidebar()
        if self.page_hidden(self.current_page()):
            self.show_page("system_apps")

    def set_show_plugins(self, show: bool):
        self.set_setting("show_plugins", show)
        self.rebuild_sidebar()
        if self.page_hidden(self.current_page()):
            self.show_page("system_apps")

    def set_setting(self, key: str, value):
        self.settings[key] = value
        try:
            save_setting(key, value)
        except OSError as exc:
            self.toast(_("Not saved: {0}").format(exc))


def main() -> int:
    app = SettingsManager()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
