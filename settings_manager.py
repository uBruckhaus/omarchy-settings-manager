#!/usr/bin/env python3
"""Settings Manager: manage Omarchy plugins and Hyprland/Omarchy desktop settings in one window.

Laid out like Maprisma Settings (a sidebar of page groups left, the page right; sidebar_view):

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
import difflib
import os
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
import hypr_core  # noqa: E402
import i18n  # noqa: E402
import plugins_core as core  # noqa: E402
import presets_core  # noqa: E402
import screenshot  # noqa: E402
import shortcuts_core  # noqa: E402
import self_update  # noqa: E402
from update_view import Updates, mark_update, update_button  # noqa: E402
import sidebar_core  # noqa: E402
import theme  # noqa: E402
from i18n import N_, _, ngettext  # noqa: E402
from page_registry import PAGES, PAGE_MAP, PAGE_KEYS, PAGE_ALIASES, PAGE_SEARCH_META  # noqa: E402
from pages_apps import AppsPages  # noqa: E402
from pages_bar import BarView  # noqa: E402
from pages_desktop import DesktopPages  # noqa: E402
from pages_home import HomePages  # noqa: E402
from pages_presets import PresetsPages  # noqa: E402
from pages_services import ServicesPages  # noqa: E402
from pages_shortcuts import ShortcutsPages  # noqa: E402
from pages_system import SystemPages  # noqa: E402
from pages_wallpaper import WallpaperPages  # noqa: E402
from pages_theme import ThemePages  # noqa: E402
from pages_tune import TunePages  # noqa: E402
from sidebar_view import SidebarView  # noqa: E402

atexit.register(shortcuts_core.leave_capture)
from ui_helpers import (  # noqa: E402, F401
    set_symbol,
    symbol_button,
    clear,
    action_wrap,
    copy_to_clipboard,
    escape,
    guard_text,
    guard_text_fields,
    run_async,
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
    return "1.9.0"


VERSION = _load_version()
CONFIG_DIR = Path.home() / ".config/omarchy/settings-manager"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
i18n.SETTINGS_FILE = SETTINGS_FILE

SEPARATOR = "---"
MAPRISMA_PAGES = ("apps", "ai")     # the optional Maprisma section (Settings › "Show the Maprisma pages")
PLUGINS_PAGES = ("plugins",)        # the optional Plugins page (Settings › "Show the Plugins page")


def maprisma_installed() -> bool:
    """Detect Maprisma launchers, standalone AppImages and shared AI settings."""
    home = Path.home()
    folders = (home / ".local/share/applications", Path("/usr/share/applications"))
    try:
        if any(image.is_file() for image in (home / "Applications").glob("Maprisma-*.AppImage")):
            return True
        if any(any(f.glob("com.maprisma.*.desktop")) for f in folders if f.is_dir()):
            return True
    except OSError:
        pass
    return (home / ".config/maprisma-ai").is_dir()


def other_plugins_installed() -> bool:
    """At least one Omarchy shell plugin besides Settings Manager itself is installed."""
    return any(pid != core.OWN_ID for pid in core.installed_folders())


DEFAULT_SIDEBAR_ORDER = [*(key for key, _t, _i in PAGES if key != "settings"), SEPARATOR, "settings"]

SIDEBAR_LEGEND_ITEMS: tuple[tuple[str, str, str], ...] = (
    (
        "list-drag-handle-symbolic",
        N_("Edit sidebar"),
        N_("Drag a group heading to reorder groups, or drag a page into another group."),
    ),
    (
        "view-more-symbolic",
        N_("Right-click menu"),
        N_("Use Edit to arrange the sidebar or Ctrl+K to find a setting."),
    ),
    (
        "view-pin-symbolic",
        N_("Pinned pages"),
        N_("Pinned pages stay in a quick-access card at the top of the sidebar."),
    ),
    (
        "view-conceal-symbolic",
        N_("Hidden items"),
        N_("Hidden pages and groups stay out of sight; use the bottom bar to reveal or restore them."),
    ),
    (
        "starred-symbolic",
        N_("Sidebar presets"),
        N_("Switch between Everyday and Power User views from the sidebar menu or Settings."),
    ),
    (
        "system-search-symbolic",
        N_("Quick search"),
        N_("Press Ctrl+K to jump to any page, including hidden ones."),
    ),
    (
        "pan-end-symbolic",
        N_("Resize sidebar"),
        N_("Drag the sidebar edge to resize; double-click to reset to default width."),
    ),
)


# Setting-level entries indexed by Ctrl+K: (page_key, label_en, section_en, keywords)
SETTING_SEARCH_ITEMS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("input", N_("Natural scrolling"), N_("Touchpad"), ("trackpad", "scroll", "reverse", "two-finger", "swipe")),
    ("input", N_("Tap to click"), N_("Touchpad"), ("trackpad", "tap", "click", "touchpad")),
    ("input", N_("Keyboard layout"), N_("Keyboard"), ("qwertz", "qwerty", "azerty", "keymap", "de", "us")),
    ("input", N_("Caps Lock & Compose key"), N_("Keyboard"), ("capslock", "escape", "ctrl", "umlaut", "compose")),
    ("input", N_("Mouse speed & acceleration"), N_("Mouse"), ("pointer", "dpi", "sensitivity", "flat", "accel")),
    ("displays", N_("Monitor arrangement"), N_("Displays"), ("dual", "screen", "position", "left", "right", "above", "below")),
    ("displays", N_("Display scaling & refresh rate"), N_("Displays"), ("hidpi", "fractional", "hz", "120hz", "144hz", "zoom")),
    ("displays", N_("HDR & VRR (Adaptive Sync)"), N_("Displays"), ("hdr", "vrr", "freesync", "gsync", "gaming")),
    ("theme", N_("Dark & light theme"), N_("Theme"), ("dark mode", "light mode", "colorscheme", "palette")),
    ("theme", N_("Omarchy Themes"), N_("Theme"), ("marketplace", "install", "download", "browse")),
    ("theme", N_("Font & effects…"), N_("Theme"), ("glassy", "opaque", "transparent", "text colour", "monospace")),
    ("theme", N_("Favorites"), N_("Theme"), ("star",)),
    ("wallpaper", N_("Change the wallpaper"), N_("Wallpaper"), ("slideshow", "rotation", "diashow", "diaporama", "presentación", "presentazione", "diavoorstelling", "pokaz slajdów", "apresentação")),
    ("wallpaper", N_("Search the web"), N_("Wallpaper"), ("wallhaven", "pictures")),
    ("appearance", N_("System & terminal fonts"), N_("Fonts"), ("nerd font", "monospace", "font size", "text size", "dpi")),
    ("appearance", N_("Window & workspace animations"), N_("Animations"), ("speed", "popin", "slide", "motion", "reduced")),
    ("appearance", N_("Window spacing"), N_("Appearance"), ("gaps", "rounding", "radius", "borders")),
    ("appearance", N_("Window snapping"), N_("Appearance"), ("snap", "edges", "floating")),
    ("appearance", N_("Tiling layout"), N_("Appearance"), ("dwindle", "master", "scrolling", "split")),
    ("appearance", N_("Focus and opacity"), N_("Appearance"), ("transparency", "dim", "inactive")),
    ("appearance", N_("Background blur"), N_("Appearance"), ("blur", "frosted", "glass")),
    ("appearance", N_("Shadows and glow"), N_("Appearance"), ("shadow", "glow")),
    ("appearance", N_("Grouped windows"), N_("Appearance"), ("groupbar", "tabs", "gradients")),
    ("power", N_("Battery health"), N_("Power"), ("capacity", "cycles", "charge")),
    ("appearance", N_("Cursor theme & size"), N_("Cursor"), ("hyprcursor", "mouse pointer", "cursor")),
    ("power", N_("Power profile"), N_("Power"), ("performance", "balanced", "power saver", "battery", "laptop")),
    ("power", N_("Screen lock, screensaver & idle"), N_("Power"), ("sleep", "suspend", "lock", "timeout", "stay awake", "caffeinate")),
    ("network", N_("Wi-Fi networks & passwords"), N_("Network"), ("wifi", "wireless", "ssid", "connect", "password")),
    ("network", N_("VPN connections"), N_("Network"), ("wireguard", "openvpn", "tailscale", "vpn")),
    ("bluetooth", N_("Pair & connect Bluetooth devices"), N_("Bluetooth"), ("headphones", "earbuds", "speaker", "mouse", "pair")),
    ("sound", N_("Output device, microphone & volume"), N_("Sound"), ("speakers", "headset", "mic", "mute", "pipewire", "boost")),
    ("notifications", N_("Do Not Disturb & reminders"), N_("Notifications"), ("dnd", "mute", "silence", "alerts", "crash")),
    ("applications", N_("Default browser, editor & file manager"), N_("Default Apps"), ("browser", "chrome", "firefox", "vivaldi", "mime")),
    ("applications", N_("Autostart apps at login"), N_("Autostart"), ("startup", "boot", "login", "autostart")),
    ("shortcuts", N_("Essential Omarchy shortcuts"), N_("Shortcuts"), ("cheat sheet", "hotkeys", "super", "basics", "help")),
    ("shortcuts", N_("Custom keyboard shortcuts & conflicts"), N_("Shortcuts"), ("keybind", "hotkey", "remap", "conflict")),
    ("bar", N_("Top bar widgets & Icon Picker"), N_("Bar"), ("waybar", "quickshell", "tray", "clock", "icon")),
    ("presets", N_("Workspace window limits & tiling layouts"), N_("Presets"), ("tile", "tiling", "split", "grid", "app preset")),
    ("optimize", N_("DNS servers & TCP BBR"), N_("Optimize"), ("cloudflare", "quad9", "dns", "bbr", "latency", "speed")),
    ("optimize", N_("Pacman mirrors & Wi-Fi power saving"), N_("Optimize"), ("mirrors", "arch", "wifi", "bluez", "fastconnectable")),
    ("voice", N_("Dictation & speech-to-text"), N_("Voice"), ("superwhisper", "voxtype", "whisper", "microphone", "stt")),
    ("settings", N_("My Omarchy changes"), N_("Settings"), ("overrides", "saved", "active")),
    ("displays", N_("HDR"), N_("Displays"), ("hdr",)),
    ("storage", N_("Mounted space"), N_("Storage & System"), ("disk usage", "free space", "festplatte", "speicherplatz", "espace libre", "espacio libre", "spazio libero", "espaço livre", "schijfruimte", "wolne miejsce")),
    ("storage", N_("Low space"), N_("Storage & System"), ("low space", "disk full", "wenig speicherplatz")),
    ("storage", N_("Disks, LUKS encryption, Btrfs & RAM"), N_("Storage & System"), ("nvme", "ssd", "free space", "luks", "btrfs", "swap")),
    ("system_apps", N_("System updates & uninstall apps"), N_("Apps"), ("pacman", "aur", "flatpak", "remove", "uninstall", "upgrade")),
    ("time", N_("Time zone, NTP & system locale"), N_("Time & Language"), ("clock", "date", "24h", "timezone", "locale")),
    ("settings", N_("Updates"), N_("Settings"), ("automatic", "auto-update", "autoupdate", "upgrade", "maprisma", "plugins", "apps")),
    ("settings", N_("Interface language & window corners"), N_("Settings"), ("deutsch", "english", "radius", "square", "rounded", "sidebar")),
)

_EFFECT_SEARCH_GROUPS: frozenset[str] = frozenset((
    "Window spacing",
    "Window snapping",
    "Tiling layout",
    "Focus and opacity",
    "Background blur",
    "Shadows and glow",
    "Grouped windows",
))

_PAGE_TOPIC_MAP: dict[str, str] = {
    page: topic for topic, pages in sidebar_core.TOPICS for page in pages
}


def walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from walk_widgets(child)
        child = child.get_next_sibling()


_TARGETS = {
    "Updates": "updates",
    "System & terminal fonts": "fonts", "Cursor theme & size": "cursor",
    "Pair & connect Bluetooth devices": "bt-scan", "Power profile": "power-profile",
    "Dark & light theme": "theme-mode", "Favorites": "favorites",
    "Omarchy Themes": "theme-market", "Font & effects…": "theme-look",
    "Change the wallpaper": "slideshow", "Search the web": "web",
    "Mounted space": "space", "Low space": "low", "HDR": "hdr",
    "Autostart apps at login": "startup", "Default browser, editor & file manager": "defaults",
    "DNS servers & TCP BBR": "dns", "Time zone, NTP & system locale": "ntp",
    "Window & workspace animations": "animations", "Interface language & window corners": "language",
    "Wi-Fi networks & passwords": "wifi", "VPN connections": "vpn",
    "Screen lock, screensaver & idle": "idle", "Output device, microphone & volume": "output",
    "Keyboard layout": "kb_layout", "Natural scrolling": "tp_natural_scroll",
    "Tap to click": "tp_tap_to_click", "Mouse speed & acceleration": "sensitivity",
    "Do Not Disturb & reminders": "dnd", "Caps Lock & Compose key": "caps_option", "My Omarchy changes": "changes",
}


def search_all(
    query: str,
    visible_keys: list[str] | tuple[str, ...],
    recent_keys: list[str] | tuple[str, ...] = (),
    groups=(),
) -> list[dict]:
    """Return matching pages and individual settings for the Ctrl+K command palette."""
    tokens = [tok for tok in (query or "").strip().casefold().split() if tok]
    visible_set = set(visible_keys)
    group_labels = {key: group.shown for group in groups for key in group.pages}

    def topic_for(key):
        return group_labels.get(key, sidebar_core.topic_name(_PAGE_TOPIC_MAP.get(key, "")))

    if not tokens:
        out: list[dict] = []
        seen: set[str] = set()
        for key in recent_keys:
            if key in visible_set and key in PAGE_MAP and key not in seen:
                seen.add(key)
                _k, title_en, icon = PAGE_MAP[key]
                topic = topic_for(key)
                sub = f"{_('Recent')} · {topic}" if topic else _("Recent")
                out.append({"kind": "page", "key": key, "title": _(title_en), "subtitle": sub, "icon": icon})
        for hit in search_pages("", visible_keys):
            if hit["key"] not in seen:
                topic = topic_for(hit["key"])
                sub = f"{topic} · {hit['subtitle']}" if topic and hit["subtitle"] else (hit["subtitle"] or topic)
                out.append({"kind": "page", **hit, "subtitle": sub})
        return out

    scored: list[tuple[int, int, dict]] = []
    # 1. Matching pages
    for idx, hit in enumerate(search_pages(query, visible_keys)):
        key = hit["key"]
        _k, title_en, _icon = PAGE_MAP[key]
        title_loc = hit["title"]
        title_cf = f"{title_loc} {title_en}".casefold()
        rank = 0 if (title_loc.casefold().startswith(tokens[0]) or title_en.casefold().startswith(tokens[0])) \
            else (1 if all(tok in title_cf for tok in tokens) else 3)
        topic = topic_for(key)
        sub = f"{topic} · {hit['subtitle']}" if topic and hit["subtitle"] else (hit["subtitle"] or topic)
        scored.append((rank, idx, {"kind": "page", **hit, "subtitle": sub}))

    # 2. Matching individual settings
    for idx, (page_key, label_en, section_en, extra) in enumerate(SETTING_SEARCH_ITEMS):
        if page_key not in visible_set or page_key not in PAGE_MAP:
            continue
        _k, page_title_en, icon = PAGE_MAP[page_key]
        label_loc = _(label_en)
        section_loc = _(section_en)
        page_loc = _(page_title_en)
        label_cf = f"{label_loc} {label_en}".casefold()
        hay = " ".join((label_loc, label_en, section_loc, section_en, page_loc, page_title_en, *extra)).casefold()
        if not all(tok in hay for tok in tokens):
            continue
        rank = 0 if (label_loc.casefold().startswith(tokens[0]) or label_en.casefold().startswith(tokens[0])) \
            else (2 if all(tok in label_cf for tok in tokens) else 4)
        topic = topic_for(page_key)
        crumb = f"{topic} › {page_loc}" if topic else page_loc
        target = _TARGETS.get(label_en, "")
        if target == "fonts" and "text" in tokens:
            target = "text_size"
        if target == "dns" and "bbr" in tokens:
            target = "bbr"
        if target and " ".join(tokens) in (label_en.casefold(), label_loc.casefold(), *extra):
            rank = -1
        scored.append((rank, 1000 + idx, {
            "target": target,
            "kind": "setting",
            "key": page_key,
            "title": label_loc,
            "subtitle": f"{crumb} · {section_loc}" if section_loc != page_loc else crumb,
            "icon": icon,
            "essentials": (page_key == "shortcuts" and label_en == "Essential Omarchy shortcuts"),
            "effect_group": label_en if (page_key == "appearance" and label_en in _EFFECT_SEARCH_GROUPS) else "",
        }))

    if not scored and 4 <= len(query) <= 64:
        titles = {title.casefold(): key for key, name, _icon in PAGES if key in visible_set
                  for title in (name, _(name))}
        suggestions = difflib.get_close_matches(query.strip().casefold(), titles, n=3, cutoff=0.76)
        return [{"kind": "page", **search_pages("", [titles[t]])[0]} for t in suggestions]
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]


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


# window width (sp) below which the sidebar collapses into an overlay; above it the sidebar gets
# narrower than the user's width when the page would have less than sidebar_core.PAGE_ROOM
COLLAPSE_BELOW_SP = 648
WINDOW_MIN_SIZE = (540, 420)
WINDOW_MAX_SIZE = (3840, 2160)
FRONT_GRACE = 1.0
LISTING_URL = "https://plugins.omarchy.org/plugin.html?id={}"
FETCH_WORKERS = 4


_PROFILE_MAX_BYTES = 256 * 1024


def export_profile_dict(settings: dict) -> dict:
    """Build a portable, validated Settings Manager profile snapshot (no secrets/paths)."""
    groups = settings.get("sidebar_groups")
    out = {
        "schema": 1,
        "app": "omarchy-settings-manager",
        "corners": settings.get("corners", "theme"),
        "check_updates": bool(settings.get("check_updates", True)),
        "screenshot_key": bool(settings.get("screenshot_key", True)),
        "show_builtin": bool(settings.get("show_builtin", False)),
        "show_maprisma": bool(settings.get("show_maprisma", True)),
        "show_plugins": bool(settings.get("show_plugins", True)),
        "hidden_pages": sidebar_core.clean_hidden_pages(settings.get("hidden_pages"), PAGE_KEYS),
        "sidebar_pinned": sidebar_core.clean_pinned_pages(settings.get("sidebar_pinned"), PAGE_KEYS),
        "welcome_seen": bool(settings.get("welcome_seen", False)),
        "quickstart_dismissed": bool(settings.get("quickstart_dismissed", False)),
        "quickstart_done": [x for x in (settings.get("quickstart_done") or []) if isinstance(x, str)],
        "language": i18n.language_setting(),
    }
    if isinstance(groups, list) and groups and hasattr(groups[0], "to_json"):
        out["sidebar_groups"] = sidebar_core.to_json(groups)
    return out


def import_profile_dict(raw: object) -> dict | None:
    """Validate an imported Settings Manager profile dictionary; return cleaned settings or None."""
    if not isinstance(raw, dict) or raw.get("app") != "omarchy-settings-manager":
        return None
    cleaned: dict = {}
    if isinstance(raw.get("corners"), str) and raw["corners"] in corners.CHOICES:
        cleaned["corners"] = raw["corners"]
    for bkey in ("check_updates", "screenshot_key", "show_builtin", "show_maprisma",
                 "show_plugins", "welcome_seen", "quickstart_dismissed"):
        if isinstance(raw.get(bkey), bool):
            cleaned[bkey] = raw[bkey]
    if "hidden_pages" in raw:
        cleaned["hidden_pages"] = sidebar_core.clean_hidden_pages(raw["hidden_pages"], PAGE_KEYS)
    if "sidebar_pinned" in raw:
        cleaned["sidebar_pinned"] = sidebar_core.clean_pinned_pages(raw["sidebar_pinned"], PAGE_KEYS)
    if isinstance(raw.get("quickstart_done"), list):
        cleaned["quickstart_done"] = [x for x in raw["quickstart_done"] if isinstance(x, str)][:20]
    if isinstance(raw.get("sidebar_groups"), list):
        cleaned["sidebar_groups"] = sidebar_core.merge_groups(raw["sidebar_groups"], PAGE_KEYS)
    lang = raw.get("language")
    if isinstance(lang, str) and (lang == "auto" or lang in i18n.CODES):
        cleaned["language"] = lang
    return cleaned if cleaned else None


def profile_changes(settings, imported):
    """Describe only the preferences that would change, using the same normalized keys as export."""
    current = export_profile_dict(settings)
    names = {
        "sidebar_groups": _("Groups and order of the pages"), "sidebar_pinned": _("Pinned pages"),
        "hidden_pages": _("Hidden items"), "check_updates": _("Check for updates when opened"),
        "corners": _("Corners"), "language": _("Language"), "screenshot_key": _("F12 saves a screenshot"),
        "show_builtin": _("Show Omarchy's own plugins"), "show_maprisma": _("Show the Maprisma pages"),
        "show_plugins": _("Show the Plugins page"), "welcome_seen": _("Navigation & sidebar") + " · " + _("Dismiss"),
        "quickstart_done": _("New to Omarchy? Quick Start"), "quickstart_dismissed": _("New to Omarchy? Quick Start") + " · " + _("Dismiss"),
    }

    def describe(key, value):
        if isinstance(value, bool):
            return _("On") if value else _("Off")
        if key == "sidebar_groups":
            lines = []
            for group in value:
                name = group.get("name") or sidebar_core.topic_name(group.get("topic", ""))
                flags = (" ▸" if group.get("collapsed") else "") + (" · " + _("Hidden") if group.get("hidden") else "")
                lines.append(f"{name}{flags} — {describe('pages', group['pages'])}")
            return "\n".join(lines)
        if isinstance(value, list):
            return ", ".join(_(PAGE_MAP[k][1]) if k in PAGE_MAP else k for k in value) or _("None")
        if key == "language":
            return _("System language") if value == "auto" else i18n.language_name(value)
        return str(value)

    lines = []
    for key, value in imported.items():
        new = sidebar_core.to_json(value) if key == "sidebar_groups" else value
        old = current.get(key)
        if new != old:
            lines.append(f"{names.get(key, key)}\n{describe(key, old)} → {describe(key, new)}")
    return "\n\n".join(lines)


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


def load_sidebar_groups(data: dict) -> list:
    """The sidebar's groups: the saved ones made fit, else an older flat `sidebar_order` turned
    into groups (its separators start new ones), else the default groups by topic."""
    if isinstance(data.get("sidebar_groups"), list) and data["sidebar_groups"]:
        return sidebar_core.merge_groups(data["sidebar_groups"], PAGE_KEYS)
    if isinstance(data.get("sidebar_order"), list) and data["sidebar_order"]:
        return sidebar_core.groups_from_order(normalize_sidebar_order(data["sidebar_order"]))
    return sidebar_core.default_groups(PAGE_KEYS)


def load_settings() -> dict:
    data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
    data = data if isinstance(data, dict) else {}
    return {**self_update.preferences(data),
            "check_updates": data.get("check_updates", True) is not False,
            "check_app_updates": data.get("check_app_updates", data.get("check_updates", True)) is not False,
            "show_builtin": data.get("show_builtin") is True,
            "corners": corners.choice(data.get("corners")),
            "screenshot_key": data.get("screenshot_key", True) is not False,
            "show_maprisma": data.get("show_maprisma", True) is not False,
            "show_plugins": data.get("show_plugins", True) is not False,
            "sidebar_groups": load_sidebar_groups(data),
            "sidebar_width": sidebar_core.saved_width(data.get("sidebar_width")),
            "hidden_pages": sidebar_core.clean_hidden_pages(data.get("hidden_pages"), PAGE_KEYS),
            "sidebar_pinned": sidebar_core.clean_pinned_pages(data.get("sidebar_pinned"), PAGE_KEYS),
            "welcome_seen": data.get("welcome_seen") is True,
            "quickstart_dismissed": data.get("quickstart_dismissed") is True,
            "quickstart_done": [x for x in (data.get("quickstart_done") or []) if isinstance(x, str)][:20],
            "shortcut_dialog_size": shortcuts_core.normalize_dialog_size(data.get("shortcut_dialog_size")),
            "window_size": normalize_window_size(data.get("window_size"))}


def save_setting(key: str, value) -> None:
    data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
    data = data if isinstance(data, dict) else {}
    if key == "check_updates":
        data.setdefault("check_app_updates", data.get("check_updates", True) is not False)
    if key in ("check_updates", "self_auto_update"):
        # Persist the migrated schedule before changing the old plugin-check preference.
        data["self_update_schedule"] = self_update.preferences(data)["self_update_schedule"]
    data[key] = value
    core.write_private_json(SETTINGS_FILE, data)


def remove_saved_settings(*keys: str) -> None:
    data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
    data = data if isinstance(data, dict) else {}
    if any(key in data for key in keys):
        for key in keys:
            data.pop(key, None)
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
        self.updates = Updates(self, VERSION)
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
        window.connect("notify::default-width", lambda *_: (self._schedule_save_window_size(), self._fit_sidebar()))
        window.connect("notify::default-height", lambda *_: self._schedule_save_window_size())
        window.connect("close-request", self._on_window_close)
        self.window = window
        self.window_rounding = None
        self.apply_theme()
        self._load_window_rounding_async()
        self.watch_files()

        # Not homogeneous: the page that is shown sets the width it needs, so one wide page can't make
        # every other page wider than the window (it would be cut off on the right).
        gtk_anim = self._animations_enabled()
        self.stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE if gtk_anim else Gtk.StackTransitionType.NONE,
            transition_duration=160 if gtk_anim else 0,
            hexpand=True, vexpand=True, hhomogeneous=False, vhomogeneous=False,
        )
        header = Adw.HeaderBar(css_classes=["sm-header"])
        # Keep the page name aligned with the leading controls on a wide or tiled window.
        header.set_title_widget(Gtk.Box())
        self.sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic",
                                               tooltip_text=_("Toggle sidebar"), css_classes=["flat"])
        header.pack_start(self.sidebar_toggle)
        quick = Gtk.Button(icon_name="system-search-symbolic", tooltip_text=_("Quick search (Ctrl+K)"), visible=False)
        quick.connect("clicked", lambda *_: self.open_quick_search())
        header.pack_start(quick)
        history = Gtk.Box(spacing=2)
        self.previous_btn = Gtk.Button(icon_name="go-previous-symbolic", css_classes=["flat"],
                                       tooltip_text=_("Previous page") + "  Alt+←")
        self.next_btn = Gtk.Button(icon_name="go-next-symbolic", css_classes=["flat"],
                                   tooltip_text=_("Next page") + "  Alt+→")
        self.previous_btn.connect("clicked", lambda *_: self.nav_back())
        self.next_btn.connect("clicked", lambda *_: self.nav_forward())
        history.append(self.previous_btn)
        history.append(self.next_btn)
        self.history_box = history
        header.pack_start(history)
        self.back_button = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Back (Backspace)"),
                                      visible=False)
        self.back_button.connect("clicked", lambda *_: self.go_back())
        header.pack_start(self.back_button)
        self.page_title = Gtk.Label(css_classes=["sm-page-title"], xalign=0, ellipsize=3)
        header.pack_start(self.page_title)
        self.pin_button = Gtk.Button(icon_name="view-pin-symbolic", css_classes=["flat"])
        self.pin_button.connect("clicked", lambda *_: self.toggle_page_pinned(self.current_page()))
        header.pack_end(self.pin_button)
        self.legend_button = Gtk.MenuButton(
            icon_name="help-about-symbolic",
            tooltip_text=_("Navigation & sidebar legend"),
            css_classes=["flat"],
        )
        self.legend_button.set_create_popup_func(lambda btn: btn.set_popover(self._build_legend_popover()))
        header.pack_end(self.legend_button)
        self.update_button = Gtk.Button(icon_name="software-update-available-symbolic",
                                        tooltip_text=_("Updates"), css_classes=["flat"])
        self.update_button.connect("clicked", lambda *_: self.focus_setting("settings", "updates"))
        header.pack_end(self.update_button)
        self.spinner = Gtk.Spinner(visible=False)
        self.job_label = label("", ("sm-dim",))
        self.job_label.set_ellipsize(3)
        self.job_label.set_max_width_chars(16)
        header.pack_end(self.spinner)
        header.pack_end(self.job_label)
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.stack)
        self.welcome_bar = self._build_welcome_bar()
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.restart_banner = Adw.Banner(button_label=_("Restart the shell"))
        self.restart_banner.connect("button-clicked", lambda *_: self.restart_shell())
        content_box.append(self.restart_banner)
        content_box.append(self.welcome_bar)
        content_box.append(self.toasts)
        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(content_box)

        self.sidebar_view = SidebarView(self, PAGE_MAP)
        sidebar_pane = self.sidebar_view.build()

        self.split_view = Adw.OverlaySplitView(
            sidebar_position=Gtk.PackType.START,
            min_sidebar_width=sidebar_core.DEFAULT_WIDTH,
            max_sidebar_width=sidebar_core.DEFAULT_WIDTH,
            show_sidebar=True,
        )
        self.split_view.set_sidebar_width_unit(Adw.LengthUnit.PX)
        self.split_view.set_sidebar(sidebar_pane)
        self.split_view.set_content(view)
        self.split_view.bind_property(
            "show-sidebar", self.sidebar_toggle, "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )

        # Below this width the page list becomes an overlay (Toggle sidebar button in the header), so a
        # page always keeps at least ~408 px next to the sidebar (tests/test_layout_width.py): the sidebar
        # (280 by default, or the width the user dragged) gets narrower first (_fit_sidebar).
        cond = Adw.BreakpointCondition.parse(f"max-width: {COLLAPSE_BELOW_SP}sp")
        bp = Adw.Breakpoint.new(cond)
        bp.add_setter(self.split_view, "collapsed", True)
        self.header_search = quick
        window.add_breakpoint(bp)

        window.set_content(self.split_view)
        self.sidebar_view.apply_width()

        self.build_plugins_page()
        self.build_detail_page()
        self.bar_view = BarView(self)
        self.stack.add_named(self.bar_view.build(), "bar")
        self.home_pages = HomePages(self)
        self.system_pages = SystemPages(self)
        self.desktop_pages = DesktopPages(self)
        self.theme_pages = ThemePages(self)
        self.wallpaper_pages = WallpaperPages(self)
        self.presets_pages = PresetsPages(self)
        self.shortcuts_pages = ShortcutsPages(self)
        self.apps_pages = AppsPages(self)
        self.page_groups = [self.home_pages, self.system_pages, self.desktop_pages, self.theme_pages, self.wallpaper_pages,
                            self.presets_pages, self.shortcuts_pages, self.apps_pages, ServicesPages(self),
                            TunePages(self)]
        for group in self.page_groups:
            group.build_all(self.stack)
        self.build_settings_page()

        gtk_settings = Gtk.Settings.get_default()
        gtk_settings.set_property("gtk-enable-primary-paste", False)
        self.split_view.connect("notify::collapsed", lambda *_: self._fit_sidebar())
        self.split_view.connect("notify::collapsed", lambda *_: self.sync_navigation())
        self.split_view.connect("notify::show-sidebar", lambda *_:
                                quick.set_visible(self.split_view.get_collapsed() or not self.split_view.get_show_sidebar()))
        gtk_settings.connect("notify::gtk-enable-animations", self._on_animations_changed)
        if gtk_settings.find_property("gtk-interface-reduced-motion"):
            gtk_settings.connect("notify::gtk-interface-reduced-motion", self._on_animations_changed)
        guard_text_fields(window, self)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        window.add_controller(keys)
        self._recent_pages: list[str] = []
        self._nav_history: list[str] = []
        self._nav_index: int = -1
        self._return_page: str = ""
        self.show_page("system_apps" if self.page_hidden("home") else "home")

    # --- sidebar -------------------------------------------------------------------------------

    def _build_legend_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_start=14,
            margin_end=14,
            margin_top=12,
            margin_bottom=12,
            width_request=340,
        )
        heading = label(_("Navigation & sidebar"), ("heading",))
        box.append(heading)
        box.append(Gtk.Separator())
        for icon_name, title_en, desc_en in SIDEBAR_LEGEND_ITEMS:
            row = Gtk.Box(spacing=10)
            icon = Gtk.Image(icon_name=icon_name, pixel_size=16, valign=Gtk.Align.START, margin_top=2)
            row.append(icon)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            col.append(label(_(title_en), ("caption-heading",)))
            desc = label(_(desc_en), ("sm-dim", "caption"), wrap=True)
            desc.set_max_width_chars(42)
            col.append(desc)
            row.append(col)
            box.append(row)
        pop.set_child(box)
        return pop

    def _build_welcome_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(spacing=10, css_classes=["card"], margin_start=12, margin_end=12, margin_top=8, margin_bottom=4)
        bar.set_visible(not self.settings.get("welcome_seen", False))
        icon = Gtk.Image(icon_name="preferences-system-symbolic", pixel_size=18, margin_start=10)
        bar.append(icon)
        msg = label(
            _("Use Edit to arrange the sidebar or Ctrl+K to find a setting."),
            ("caption",),
        )
        msg.set_hexpand(True)
        msg.set_wrap(True)
        msg.set_margin_top(6)
        msg.set_margin_bottom(6)
        bar.append(msg)
        everyday_btn = Gtk.Button(label=_("Everyday view"), valign=Gtk.Align.CENTER)
        everyday_btn.connect("clicked", lambda *_: (
            self.apply_sidebar_preset("everyday"),
            self.dismiss_welcome(),
        ))
        bar.append(everyday_btn)
        close_btn = Gtk.Button(icon_name="window-close-symbolic", tooltip_text=_("Dismiss"),
                               css_classes=["flat"], valign=Gtk.Align.CENTER, margin_end=4)
        close_btn.connect("clicked", lambda *_: self.dismiss_welcome())
        bar.append(close_btn)
        return bar

    def dismiss_welcome(self) -> None:
        if getattr(self, "welcome_bar", None) is not None:
            self.welcome_bar.set_visible(False)
        self.set_setting("welcome_seen", True)

    def system_page_hidden(self, key: str) -> bool:
        """Install/feature-gated hiding (not user-hideable)."""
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

    def page_hidden(self, key: str) -> bool:
        """True if hidden by install gate or by the user (unless show-hidden is on)."""
        if key in MAPRISMA_PAGES:
            if not self.settings.get("show_maprisma", True):
                return True
            if getattr(self, "_maprisma_found", None) is None:
                self._maprisma_found = maprisma_installed()
            if not self._maprisma_found:
                return True
        if key in PLUGINS_PAGES:
            if not self.settings.get("show_plugins", True):
                return True
            if getattr(self, "_plugins_found", None) is None:
                self._plugins_found = other_plugins_installed()
            if not self._plugins_found:
                return True
        if key == "settings" or getattr(self, "_show_hidden_sidebar", False):
            return False
        if key in self.settings.get("hidden_pages", []):
            return True
        for g in self.settings.get("sidebar_groups", []):
            if g.hidden and key in g.pages:
                return True
        return False

    def user_hidden_count(self) -> int:
        hidden_p = set(self.settings.get("hidden_pages", []))
        hidden_g = [g for g in self.settings.get("sidebar_groups", []) if g.hidden]
        hidden_g_pages = {p for g in hidden_g for p in g.pages}
        empty_hidden_groups = sum(1 for g in hidden_g if not g.pages)
        return len((hidden_p | hidden_g_pages) - {"settings"}) + empty_hidden_groups

    def toggle_page_hidden(self, key: str) -> None:
        if key == "settings" or key not in PAGE_MAP:
            return
        cur = list(self.settings.get("hidden_pages", []))
        if key in cur:
            cur = [p for p in cur if p != key]
        else:
            cur.append(key)
        self.set_setting("hidden_pages", sidebar_core.clean_hidden_pages(cur, PAGE_KEYS))
        self.rebuild_sidebar()
        if self.page_hidden(self.current_page()):
            self.show_page(self.sidebar_pages()[0] if self.sidebar_pages() else "settings")

    def toggle_group_hidden(self, gid) -> None:
        groups = self.settings["sidebar_groups"]
        gi = sidebar_core.index_of(groups, gid)
        if gi is None:
            return
        nxt = sidebar_core.set_group_hidden(groups, gi, not groups[gi].hidden)
        self.set_groups(nxt)
        if self.page_hidden(self.current_page()):
            self.show_page(self.sidebar_pages()[0] if self.sidebar_pages() else "settings")

    def toggle_page_pinned(self, key: str) -> None:
        nxt = sidebar_core.toggled_pinned(self.settings.get("sidebar_pinned", []), key, PAGE_KEYS)
        self.set_setting("sidebar_pinned", nxt)
        self.rebuild_sidebar()

    def apply_sidebar_preset(self, preset: str) -> None:
        self._show_hidden_sidebar = False
        hidden = sidebar_core.preset_hidden_pages(preset, PAGE_KEYS)
        self.set_setting("hidden_pages", hidden)
        self.set_groups(sidebar_core.unhide_all_groups(self.settings["sidebar_groups"]))
        if self.page_hidden(self.current_page()):
            self.show_page(self.sidebar_pages()[0] if self.sidebar_pages() else "settings")
        self.toast(_("Everyday sidebar applied.") if preset == "everyday" else _("Power User sidebar applied."))

    def restore_hidden_sidebar(self) -> None:
        self._show_hidden_sidebar = False
        self.set_setting("hidden_pages", [])
        self.set_groups(sidebar_core.unhide_all_groups(self.settings["sidebar_groups"]))
        self.toast(_("All hidden categories and pages restored."))

    def toggle_show_hidden_sidebar(self) -> None:
        self._show_hidden_sidebar = not getattr(self, "_show_hidden_sidebar", False)
        self.rebuild_sidebar()

    def sidebar_pages(self) -> list[str]:
        """The pages the sidebar shows, pinned first, then in group order (Ctrl+1…9, quick search)."""
        pinned = [p for p in self.settings.get("sidebar_pinned", []) if p in PAGE_MAP and not self.page_hidden(p)]
        rest = [p for g in self.settings["sidebar_groups"] for p in g.pages
                if p in PAGE_MAP and not self.page_hidden(p) and p not in pinned]
        return [*pinned, *rest]

    def rebuild_sidebar(self):
        view = getattr(self, "sidebar_view", None)
        if view is not None:
            view.rebuild()
        if hasattr(self, "updates"):
            self.updates.sync_sources()

    def _fit_sidebar(self):
        view = getattr(self, "sidebar_view", None)
        if view is not None:
            GLib.idle_add(lambda: (view.apply_width(), False)[1])

    def set_groups(self, groups: list, *, rebuild=True) -> None:
        """The sidebar's groups changed (by a drag or a menu): saved, drawn again."""
        self.settings["sidebar_groups"] = groups
        try:
            data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
            data = data if isinstance(data, dict) else {}
            data["sidebar_groups"] = sidebar_core.to_json(groups)
            data.pop("sidebar_order", None)        # the old flat order is in the groups now
            core.write_private_json(SETTINGS_FILE, data)
        except OSError as exc:
            self.toast(_("Not saved: {0}").format(exc))
        if rebuild:
            self.sidebar_view.rebuild_later()

    def reset_sidebar(self) -> None:
        """The default groups by topic and the default width back (the saved ones are removed)."""
        previous = sidebar_core.copy_all(self.settings["sidebar_groups"])
        values = {k: self.settings.get(k) for k in ("sidebar_width", "hidden_pages", "sidebar_pinned")}

        def undo(*_args):
            for key, value in values.items():
                self.set_setting(key, value)
            self.set_groups(previous)
            self.sidebar_view.apply_width()

        toast = Adw.Toast(title=escape(_("Default groups by topic")), button_label=_("Undo"), timeout=8)
        toast.connect("button-clicked", undo)
        self.toasts.add_toast(toast)
        self._show_hidden_sidebar = False
        self.settings["sidebar_groups"] = sidebar_core.default_groups(PAGE_KEYS)
        self.settings["hidden_pages"] = []
        self.settings["sidebar_pinned"] = []
        self.remove_settings("sidebar_groups", "sidebar_order", "sidebar_width", "hidden_pages", "sidebar_pinned")
        self.sidebar_view.apply_width()
        self.sidebar_view.rebuild_later()

    def on_active(self, window, _param):
        if not window.is_active():
            self.left_front = time.monotonic()
            return
        if getattr(self, "apps_pages", None) is not None and self.apps_pages._refresh_on_focus:
            self._refresh_apps_after_change()
            self.apps_pages.on_window_active()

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
        if self.system_pages.handle_close_during_display_change():
            return True
        # Cancellation is asynchronous. Let the worker reap the child, remove
        # its directory and release local models before exiting or restarting.
        if self.wallpaper_pages.ask_jobs:
            self.wallpaper_pages.cancel_search()
            self.toast(_("Wait until the running task is done."))
            return True
        # These writes use daemon workers. Ordinary reads (including network checks)
        # may be abandoned, but exiting mid-write can leave a partial installation.
        dialog = self.window.get_visible_dialog()
        if (self.busy or self.updates.installing or self.apps_pages.updating_app
                or self.theme_pages.applying or self.wallpaper_pages.busy
                or self.presets_pages._mutating or self.shortcuts_pages._mutating
                or (dialog and not dialog.get_can_close())):
            self.toast(_("Wait until the running task is done."))
            return True
        self.updates.stop()
        self._persist_window_size()
        shortcuts_core.leave_capture()
        return False

    def focus_setting(self, page, target, *, return_to=""):
        """Wait for async content and dialog dismissal. Never activate the target."""
        self.show_page(page, return_to=return_to)
        if page == "network":
            self.desktop_pages._net_stack.set_visible_child_name("connections")
        serial = self._jump_serial
        deadline = time.monotonic() + 9

        def find():
            if serial != self._jump_serial or page != self.current_page():
                return False
            if time.monotonic() >= deadline:
                self.toast(_("This control is unavailable on this system."))
                return False
            if self.window.get_visible_dialog():
                return True
            if target == "slideshow" and not self.wallpaper_pages.options.get_expanded():
                self.wallpaper_pages.options.set_expanded(True)
            root = self.stack.get_child_by_name(page)
            widget = next((w for w in walk_widgets(root) if
                           (w.get_name() == "sm-" + target or
                            (target == "low" and w.has_css_class("sm-low-target")) or
                            (target == "hdr" and w.has_css_class("sm-hdr")))
                           and w.is_sensitive() and w.get_mapped()), None)
            if widget is None or not widget.grab_focus():
                return True
            widget.add_css_class("sm-found")
            self._found_widget = widget
            if self._animations_enabled():
                widget.add_css_class("sm-found-tint")
                GLib.timeout_add(140, lambda: widget.remove_css_class("sm-found-tint"))

            def center():
                if self._jump_serial != serial or not widget.get_mapped():
                    return False
                sw = widget.get_ancestor(Gtk.ScrolledWindow)
                if sw:
                    # Mapped pages may still be awaiting their first size allocation.
                    if widget.get_height() <= 0 or sw.get_vadjustment().get_page_size() <= 0:
                        return time.monotonic() < deadline
                    viewport = sw.get_child()
                    content = viewport.get_child() if isinstance(viewport, Gtk.Viewport) else viewport
                    ok, rect = widget.compute_bounds(content)
                    if ok:
                        adj = sw.get_vadjustment()
                        offset = 56 if target == "updates" else max(0, (adj.get_page_size() - rect.get_height()) / 2)
                        adj.set_value(rect.get_y() - offset)
                return False
            GLib.timeout_add(220 if self._animations_enabled() else 50, center)
            return False
        GLib.timeout_add(80, find)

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

        visible_keys = [p for p in PAGE_KEYS if not self.system_page_hidden(p)]

        def _jump(row: Gtk.ListBoxRow | None) -> None:
            key = getattr(row, "page_key", "") if row is not None else ""
            if not key:
                return
            essentials = bool(getattr(row, "open_essentials", False))
            effect_group = getattr(row, "effect_group", "")
            dialog.close()
            if essentials and getattr(self, "shortcuts_pages", None) is not None:
                self.shortcuts_pages.set_filter_mode("essentials")
            if row.target:
                self.focus_setting(key, row.target)
            else:
                self.show_page(key)
            if effect_group and getattr(self, "desktop_pages", None) is not None:
                self.desktop_pages.reveal_effect_group(effect_group)

        def _populate() -> None:
            clear(listbox)
            hits = search_all(entry.get_text(), visible_keys, getattr(self, "_recent_pages", ()), self.settings["sidebar_groups"])
            empty_lbl.set_visible(not hits)
            scroll.set_visible(bool(hits))
            first_row = None
            for hit in hits:
                sub = hit["subtitle"]
                if self.page_hidden(hit["key"]):
                    sub = f"{sub} · {_('Hidden')}" if sub else _("Hidden")
                row = Adw.ActionRow(activatable=True)
                row.set_use_markup(False)
                row.set_title(hit["title"])
                row.set_subtitle(sub)
                row.set_subtitle_lines(1)
                row.add_prefix(Gtk.Image(icon_name=hit["icon"], pixel_size=16))
                row.page_key = hit["key"]
                row.target = hit.get("target", "")
                row.open_essentials = bool(hit.get("essentials"))
                row.effect_group = hit.get("effect_group", "")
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

        entry.connect("changed", lambda *_: _populate())
        listbox.connect("row-activated", lambda _lb, row: _jump(row))
        _populate()

        self._quick_search_dialog = dialog
        dialog.connect("closed", lambda *_: setattr(self, "_quick_search_dialog", None))
        dialog.present(self.window)
        entry.grab_focus()

    def on_key(self, _ctrl, keyval, _code, state):
        if screenshot.handle_key(self, self.window, keyval, state):
            return True
        if self.window.get_visible_dialog() is not None:
            return False                           # a confirm or output dialog handles its own keys
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        focus = self.window.get_focus()
        typing = isinstance(focus, (Gtk.Text, Gtk.Entry, Gtk.TextView, Gtk.SearchEntry, Gtk.Editable))
        if self.current_page() == "wallpaper" and self.wallpaper_pages.on_key(keyval, ctrl, typing):
            return True
        if keyval == Gdk.KEY_Escape:
            if typing:
                if isinstance(focus, Gtk.Text) and isinstance(focus.get_parent(), Gtk.SearchEntry) and focus.get_text():
                    return False                   # the search entry clears itself first
                self.window.set_focus(None)
                return True
            if self.split_view.get_collapsed() and self.split_view.get_show_sidebar():
                self.split_view.set_show_sidebar(False)
                return True
            if self.current_page() == "detail" or getattr(self, "_return_page", ""):
                self.go_back()
            else:
                self.window.close()
            return True
        if ctrl and keyval in (Gdk.KEY_k, Gdk.KEY_K):
            self.open_quick_search()
            return True
        if ctrl and keyval == Gdk.KEY_question:
            self.open_shortcuts_dialog()
            return True
        alt = state & Gdk.ModifierType.ALT_MASK
        if alt and not typing and keyval == Gdk.KEY_Left:
            self.nav_back()
            return True
        if alt and not typing and keyval == Gdk.KEY_Right:
            self.nav_forward()
            return True
        if keyval == Gdk.KEY_BackSpace and not typing and (
            self.current_page() == "detail" or getattr(self, "_return_page", "")
        ):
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
            self.open_quick_search()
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

    def show_page(self, key: str, _from_history: bool = False, return_to: str = ""):
        self._jump_serial = getattr(self, "_jump_serial", 0) + 1
        if getattr(self, "_found_widget", None):
            self._found_widget.remove_css_class("sm-found")
            self._found_widget = None
        if key != "detail" and key not in PAGE_MAP:
            return
        if self.system_page_hidden(key):
            key = "system_apps"
        if key != "detail":
            self._return_page = return_to if (return_to and return_to != key and return_to in PAGE_MAP) else ""
        self.stack.set_visible_child_name(key)
        ret = getattr(self, "_return_page", "")
        self.back_button.set_visible(key == "detail" or bool(ret))
        if key == "detail":
            plugin = self.plugin(self.detail_id)
            self.page_title.set_text(plugin["name"] if plugin else _("Plugin"))
        else:
            page_name = _(PAGE_MAP[key][1])
            self.page_title.set_text(page_name)
            self.back_button.set_tooltip_text(_(PAGE_MAP[ret][1]) if ret in PAGE_MAP else _("Back (Backspace)"))
            self.sidebar_view.select(key)
            recent = getattr(self, "_recent_pages", None)
            if isinstance(recent, list):
                if key in recent:
                    recent.remove(key)
                recent.insert(0, key)
                del recent[5:]
            if not _from_history and isinstance(getattr(self, "_nav_history", None), list):
                idx = getattr(self, "_nav_index", -1)
                if idx < 0 or self._nav_history[idx] != key:
                    del self._nav_history[idx + 1:]
                    self._nav_history.append(key)
                    if len(self._nav_history) > 40:
                        self._nav_history.pop(0)
                    self._nav_index = len(self._nav_history) - 1
        self.sync_navigation()
        if getattr(self, "split_view", None) is not None and self.split_view.get_collapsed():
            self.split_view.set_show_sidebar(False)
        if key not in self.loaded_pages or (key == "home" and self.home_pages._snapshot is not None):
            group = self.page_group(key)
            if group is not None:
                self.loaded_pages.add(key)
                group.refresh(key)

    def sync_pin_button(self) -> None:
        key = self.current_page()
        self.pin_button.set_visible(key in PAGE_MAP and not self.page_hidden(key))
        pinned = key in self.settings.get("sidebar_pinned", [])
        set_symbol(self.pin_button, "view-pin-symbolic", _("Unpin") if pinned else _("Pin to top"))
        if pinned:
            self.pin_button.add_css_class("sm-pinned")
        else:
            self.pin_button.remove_css_class("sm-pinned")

    def sync_navigation(self) -> None:
        compact = self.split_view.get_collapsed()
        self.header_search.set_visible(compact or not self.split_view.get_show_sidebar())
        self.history_box.set_visible(not compact and not self.back_button.get_visible())
        self.previous_btn.set_sensitive(self._nav_index > 0)
        self.next_btn.set_sensitive(self._nav_index + 1 < len(self._nav_history))
        self.page_title.set_tooltip_text(self.page_title.get_text())
        self.sync_pin_button()

    def nav_back(self) -> None:
        hist = getattr(self, "_nav_history", None)
        idx = getattr(self, "_nav_index", -1)
        if isinstance(hist, list) and idx > 0:
            self._nav_index = idx - 1
            self.show_page(hist[self._nav_index], _from_history=True)

    def nav_forward(self) -> None:
        hist = getattr(self, "_nav_history", None)
        idx = getattr(self, "_nav_index", -1)
        if isinstance(hist, list) and 0 <= idx < len(hist) - 1:
            self._nav_index = idx + 1
            self.show_page(hist[self._nav_index], _from_history=True)

    def open_shortcuts_dialog(self) -> None:
        if self.window is None or self.window.get_visible_dialog() is not None:
            return
        items = (
            ("<Control>k", _("Quick search")),
            ("<Alt>Left", _("Previous page")),
            ("<Alt>Right", _("Next page")),
            ("<Control>1", _("Jump to sidebar page 1–9")),
            ("<Control>b", _("Open Bar page")),
            ("<Control>comma", _("Open Settings")),
            ("<Control>f", _("Filter current page")),
            ("F5", _("Reload current page")),
            ("F12", _("Take screenshot")),
            ("<Control>question", _("Keyboard shortcuts")),
        )
        if hasattr(Adw, "ShortcutsDialog"):
            dlg = Adw.ShortcutsDialog()
            sec = Adw.ShortcutsSection(title=_("Navigation & actions"))
            for accel, title in items:
                sec.add(Adw.ShortcutsItem(title=title, accelerator=accel))
            dlg.add(sec)
            dlg.present(self.window)
            return
        body = "\n".join(f"{accel}  —  {title}" for accel, title in items)
        dlg = Adw.AlertDialog(heading=_("Keyboard shortcuts"), body=body)
        dlg.add_response("close", _("Close"))
        dlg.present(self.window)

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
        else:
            self.sidebar_view.select(page)
            if self.split_view.get_collapsed():
                self.split_view.set_show_sidebar(False)

    def go_back(self):
        if self.current_page() == "detail":
            self.show_page(getattr(self, "detail_from", "system_apps"))
            return
        ret = getattr(self, "_return_page", "")
        if ret:
            self._return_page = ""
            self.show_page(ret)
            return
        self.show_page(getattr(self, "detail_from", "system_apps"))

    # --- theme ---------------------------------------------------------------------------------

    def _load_window_rounding_async(self):
        def work():
            result = core.run(["hyprctl", "getoption", "decoration:rounding", "-j"], timeout=2)
            return corners.parse_rounding(result.out) if result.ok else None

        def done(rounding):
            if rounding != self.window_rounding:
                self.window_rounding = rounding
                self.apply_theme()
            return False

        threading.Thread(target=lambda: GLib.idle_add(done, work()), daemon=True).start()

    def _animations_enabled(self) -> bool:
        settings = Gtk.Settings.get_default()
        if settings is None:
            return True
        return bool(settings.get_property("gtk-enable-animations")) and not (
            settings.find_property("gtk-interface-reduced-motion")
            and settings.get_property("gtk-interface-reduced-motion"))

    def _on_animations_changed(self, *_args) -> None:
        anim = self._animations_enabled()
        if getattr(self, "stack", None) is not None:
            self.stack.set_transition_type(
                Gtk.StackTransitionType.CROSSFADE if anim else Gtk.StackTransitionType.NONE
            )
            self.stack.set_transition_duration(160 if anim else 0)
            for widget in walk_widgets(self.window):
                if widget.has_css_class("sm-disclosure"):
                    widget.set_transition_duration(150 if anim else 0)
        if not anim and getattr(self, "theme_pages", None):
            self.theme_pages._cancel_auto()
            for card in self.theme_pages.cards.values():
                card.cancel()
        self.apply_theme()

    def apply_theme(self):
        colors = theme.read_colors()
        self.theme_colors = theme.effective_colors(colors)
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.FORCE_LIGHT if theme.is_light(colors["background"]) else Adw.ColorScheme.FORCE_DARK)
        provider = Gtk.CssProvider()
        radius = corners.radius(self.settings["corners"], self.window_rounding)
        provider.load_from_string(theme.css(colors, radius, animate=self._animations_enabled()))
        display = Gdk.Display.get_default()
        if self.provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self.provider)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.provider = provider
        if getattr(self, "bar_view", None) is not None:
            self.bar_view.on_theme_changed()
        if getattr(self, "theme_pages", None) is not None:
            self.theme_pages.on_theme_changed()
        if getattr(self, "system_pages", None) is not None:
            self.system_pages.on_theme_changed()
        if getattr(self, "presets_pages", None) is not None:
            self.presets_pages.on_theme_changed()
        if getattr(self, "shortcuts_pages", None) is not None:
            self.shortcuts_pages.on_theme_changed()

    def _watch_dir(self, path: Path, callback):
        try:
            monitor = Gio.File.new_for_path(str(path)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            monitor.connect("changed", callback)
            self.monitors.append(monitor)
        except GLib.Error:
            pass

    def watch_files(self):
        self.monitors = []
        self._presets_reload_pending = False
        self._theme_reload_pending = False
        self._apps_reload_pending = False
        self._tm_monitor = None
        self._watch_dir(theme.THEME_DIR.parent, self._on_theme_dir_changed)
        # shell.json changes (another tool, the bar's own menu) and theme-manager/ creation:
        self._watch_dir(core.SHELL_JSON.parent, self._config_changed)
        self._watch_dir(core.PLUGINS_DIR, self._config_changed)
        self._watch_dir(Path.home() / "Applications", self._on_apps_dir_changed)
        self._watch_dir(Path.home() / ".local/share/applications", self._on_apps_dir_changed)
        self._watch_presets_dir()

    def _on_apps_dir_changed(self, *_args):
        if getattr(self, "_apps_reload_pending", False):
            return
        self._apps_reload_pending = True
        GLib.timeout_add(600, self._apps_reload_later)

    def _apps_reload_later(self):
        self._apps_reload_pending = False
        self._refresh_apps_after_change()
        if getattr(self, "apps_pages", None) is not None:
            self.apps_pages.refresh_installed_views()
        return False

    def _refresh_apps_after_change(self):
        was_hidden = self.system_page_hidden("apps")
        self._maprisma_found = maprisma_installed()
        if self.system_page_hidden("apps") != was_hidden:
            self.rebuild_sidebar()
        if getattr(self, "home_pages", None) is not None and "home" in self.loaded_pages:
            self.home_pages.refresh("home")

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
        gen = getattr(self, "_reload_gen", 0) + 1
        self._reload_gen = gen

        def work():
            data = core.collect()
            GLib.idle_add(self.loaded, data, first, gen)
        threading.Thread(target=work, daemon=True).start()

    def open_wanted_plugin(self):
        pid, self.wanted_plugin = getattr(self, "wanted_plugin", ""), ""
        if pid and self.plugin(pid):
            self.open_detail(pid)

    def loaded(self, data: dict, first: bool, gen: int | None = None):
        if gen is not None and gen != getattr(self, "_reload_gen", gen):
            return False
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
        if first:
            self.updates.start()
            if self.settings["check_app_updates"]:
                self.apps_pages.check_on_startup()
        if self._check_updates_now or (first and self.settings["check_updates"]):
            self.check_updates(fetch=True, include_self=self._check_updates_now)
            self._check_updates_now = False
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

    def confirm_restart(self):
        def restart():
            if self.busy or self._shell_restarting:
                self.toast(_("Wait until the running task is done."))
                return
            if self._on_window_close():
                return
            self.restart_page = self.current_page()
            self.quit()

        self.confirm(_("Restart {0}?").format(_("Settings Manager")), self.updates.status,
                     _("Restart"), restart)

    def updated_plugins(self, plugins):
        if any(p["id"] == core.OWN_ID for p in plugins):
            self.updates.installed = True
            self.updates.candidate = None
            self.updates.status = _("Restart Settings Manager to use the update.")
            self.updates.sync()
            self.confirm_restart()
        if any(p.get("inBar") or p.get("places") for p in plugins):
            self.offer_shell_restart(_("Restart the shell to load updated bar widgets."))

    def offer_shell_restart(self, text: str):
        """After an update: a bar widget's new code only loads with a fresh shell."""
        self.restart_banner.set_title(escape(text))
        self.restart_banner.set_revealed(True)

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
        self.restart_banner.set_revealed(False)

        def finished(result):
            self._shell_restarting = False
            if not result.ok:
                why = result.text().splitlines()[-1][:200] if result.text() else ""
                self.offer_shell_restart(_("The shell did not restart: {0}").format(why or _("no answer")))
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
            if self.updates.pending:
                self.updates.resume()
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
        places = plugin.get("places") or []
        if section and places:
            from_sec, from_idx = places[0]
            if from_sec == section:
                self.toast(_("{0} is in the bar: {1}.").format(plugin["name"], where))
                return
            expected = self.shown([from_sec, section])
            target_idx = len(self.data["layout"].get(section, []))
            self.job(
                _("Switching on {0}…").format(plugin["name"]),
                lambda: core.move(plugin["id"], from_sec, from_idx, section, target_idx, expected),
                _("{0} is in the bar: {1}.").format(plugin["name"], where),
            )
            return
        if "bar-widget" in plugin["kinds"]:
            done = _("{0} is in the bar: {1}.").format(plugin["name"], where)
        else:
            done = _("{0} is on.").format(plugin["name"])
        self.job(_("Switching on {0}…").format(plugin["name"]), lambda: core.put_in_bar(plugin["id"], section), done)

    def act_take_out(self, plugin: dict):
        done = _("{0} is out of the bar.").format(plugin["name"]) if "bar-widget" in plugin["kinds"] \
            else _("{0} is off.").format(plugin["name"])
        self.job(_("Switching off {0}…").format(plugin["name"]), lambda: core.take_out(plugin["id"]), done)

    def plugin_update_button(self, plugin):
        return update_button(lambda: self.act_update(plugin), hint=plugin["name"],
                             blocked=DIRTY_UPDATE_HINT() if plugin.get("dirty") else "")

    def act_update(self, plugin: dict):
        if plugin.get("dirty"):
            self.toast(DIRTY_UPDATE_HINT())
            return

        def after(result):
            if result.ok:
                self.behind[plugin["id"]] = 0
                self.incoming.pop(plugin["id"], None)
                self.updated_plugins([plugin])
        self.job(_("Updating {0}…").format(plugin["name"]), lambda: core.update(plugin["folderName"]), "", after)

    def act_update_all(self):
        targets = [p for p in self.listed()
                   if p["installed"] and not p.get("dirty") and self.behind.get(p["id"])]
        if not targets:
            return
        updated_ids: list[str] = []

        def work():
            failed = []
            for p in targets:
                result = core.update(p["folderName"])
                if result.ok:
                    updated_ids.append(p["id"])
                else:
                    failed.append(f"{p['name']}:\n{result.text()}")
            return core.Result(1, "", "\n\n".join(failed)) if failed else core.Result(0)

        def after(result):
            for pid in updated_ids:
                self.behind[pid] = 0
                self.incoming.pop(pid, None)
            self.updated_plugins([p for p in targets if p["id"] in updated_ids])

        self.job(_("Updating {0} plugins…").format(len(targets)), work, "", after)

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
        if folder and os.path.isdir(folder):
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
            if self.behind.get(plugin["id"]) and not plugin.get("dirty"):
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
        top = action_wrap(8, Gtk.Align.FILL)
        self.plugin_search = Gtk.SearchEntry(placeholder_text=_("Filter plugins (Ctrl+F)"), hexpand=True)
        self.plugin_search.connect("search-changed", lambda *_: self.fill_plugins())
        top.append(self.plugin_search)
        self.check_button = Gtk.Button(label=_("Check for updates"))
        self.check_button.connect("clicked", lambda *_: self.check_updates(fetch=True))
        top.append(self.check_button)
        self.plugins_refresh_button = symbol_button("view-refresh-symbolic", _("Refresh"))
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
        updatable = [p for p in pending if not p.get("dirty")]
        self.updates.set_count("plugins", len(pending))
        self.update_all.set_visible(len(updatable) > 0)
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
            missed = [p["name"] for p in git if p["id"] in self.behind and self.behind[p["id"]] is None]
            if missed:
                prefix = self.updates_status.get_text() + " " if pending else ""
                self.updates_status.set_text(prefix + _("Not checked: {0}.").format(", ".join(missed)))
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
                if plugin.get("dirty"):
                    row.set_subtitle(row.get_subtitle() + "\n" + escape(DIRTY_UPDATE_HINT()))
                row.add_suffix(self.plugin_update_button(plugin))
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
        refresh_btn = symbol_button("view-refresh-symbolic", _("Refresh") + " · " + _("New Omarchy Plugins"),
                                    flat=True, sensitive=not self.discovering_plugins)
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
            row.set_activatable_widget(refresh_btn)
            group.add(row)
        elif self.plugins_discovery_failed and not discovered_all:
            row = Adw.ActionRow(
                title=escape(_("Could not check for new plugins")),
                subtitle=escape(_("Check your internet connection and click Refresh to try again.")),
            )
            row.set_activatable_widget(refresh_btn)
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
            commits = ngettext("{0} new commit", "{0} new commits", behind).format(behind)
            mark_update(row, commits, self.plugin_update_button(plugin),
                        extra=_("has local changes") if plugin.get("dirty") else plugin["version"])
        elif plugin.get("dirty"):
            row.add_suffix(label(_("changed"), ("sm-warn",)))
        row.add_suffix(self.plugin_menu(plugin))
        row.connect("activated", lambda *_: self.open_detail(plugin["id"]))
        return row

    # --- updates -------------------------------------------------------------------------------

    def check_updates(self, fetch: bool = True, *, include_self: bool = True):
        if self.checking:
            return
        targets = [p for p in self.data["plugins"] if p["installed"] and p.get("git") and p.get("remote")
                   and (include_self or p["id"] != core.OWN_ID)]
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

        def button(text, callback, css=(), *, icon=None):
            b = symbol_button(icon, text, flat=True) if icon else Gtk.Button(label=text, css_classes=list(css))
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
            head.append(label(_("Update available"), ("heading",)))
            if plugin.get("dirty"):
                head.append(label(DIRTY_UPDATE_HINT(), ("sm-warn",), wrap=True))
            actions.append(self.plugin_update_button(plugin))
        if "panel" in plugin["kinds"] and plugin["enabled"]:
            button(_("Open its panel"), lambda: self.job(_("Opening…"), lambda: core.open_plugin(plugin["id"])))
        if plugin["installed"]:
            button(_("Open its folder"), lambda: self.open_folder(plugin["folder"]), icon="folder-open-symbolic")
        if plugin.get("repoUrl"):
            button(_("Open on GitHub"), lambda: self.open_uri(plugin["repoUrl"]), icon="adw-external-link-symbolic")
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

            def cancel_pending(*_args):
                if pending["source"]:
                    GLib.source_remove(pending["source"])
                    pending["source"] = 0

            def changed(*_args):
                # Saved a moment after the last change, so typing or holding + makes one save.
                cancel_pending()
                pending["source"] = GLib.timeout_add(900, commit)

            def commit(flush: bool = False):
                pending["source"] = 0
                if not flush and row.get_root() is None:
                    return False
                new = int(row.get_value()) if digits == 0 else round(row.get_value(), digits)
                if new != value:
                    save(new)
                return False

            def flush_on_unmap(*_args):
                if pending["source"]:
                    cancel_pending()
                    commit(flush=True)

            row.connect("notify::value", changed)
            row.connect("unmap", flush_on_unmap)
            row.connect("destroy", cancel_pending)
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

    def _changes_row(self):
        fold = Adw.ExpanderRow(title=_("My Omarchy changes"),
                               subtitle=escape(" · ".join((_("Displays"), _("Input devices"), _("Appearance")))))
        fold.set_name("sm-changes")
        children = []
        generation = 0

        def replace(rows):
            for row in children:
                fold.remove(row)
            children[:] = rows
            for row in children:
                fold.add_row(row)

        def value_text(value):
            if value is None:
                return _("Unknown")
            if isinstance(value, bool):
                return _("On") if value else _("Off")
            return str(value) or _("Default")

        def review(item):
            key, page = item["key"], item["page"]
            if page == "appearance":
                spec = hypr_core.effects.OPTIONS[key]
                name = _(spec.title)
                target = "effect-" + key
            elif page == "displays":
                name = item["output"] + " · " + {
                    "enabled": _("Enabled"), "scale": _("Scale"), "transform": _("Orientation"),
                    "mode": _("Resolution & refresh rate"), "position": _("Position"),
                    "mirror": _("Mirror"), "vrr": _("Variable refresh rate (VRR)"), "hdr": _("HDR"),
                }.get(key, key)
                target = item["output"] + "-" + key
            else:
                target = key
                widget = next((w for w in walk_widgets(self.stack.get_child_by_name(page))
                               if w.get_name() == "sm-" + key), None)
                name = widget.get_title() if isinstance(widget, Adw.PreferencesRow) else key.replace("_", " ")
                if key.startswith(("tp_", "mouse_")):
                    name = (_("Touchpad") if key.startswith("tp_") else _("Mouse")) + " · " + name
            subtitle = _("Saved {0} · Active {1}").format(value_text(item["saved"]), value_text(item["live"]))
            row = Adw.ActionRow(title=escape(name), subtitle=escape(subtitle), activatable=True)
            match = item["matches"]
            icon = {None: "dialog-question-symbolic", True: "object-select-symbolic",
                    False: "dialog-warning-symbolic"}[match]
            row.add_prefix(Gtk.Image(icon_name=icon))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))

            def open_setting(*_args):
                self.focus_setting(page, target, return_to="settings")
                if page == "appearance":
                    self.desktop_pages._effect_sections[spec.group].set_expanded(True)
            row.connect("activated", open_setting)
            return row

        def load(*_args):
            nonlocal generation
            generation += 1
            if not fold.get_expanded():
                return
            ticket = generation
            replace([Adw.ActionRow(title="…")])

            def done(result):
                if generation != ticket:
                    return
                if isinstance(result, list):
                    replace([review(item) for item in result] or [Adw.ActionRow(title=_("No overrides written yet"))])
                else:
                    replace([Adw.ActionRow(title=_("Unavailable"))])
            run_async(self, lambda: hypr_core.compare_overrides(cancelled=lambda: ticket != generation), done)

        fold.connect("notify::expanded", load)
        return fold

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

        language.set_name("sm-language")
        language.connect("notify::selected", on_language_selected)
        group.add(language)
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

        self.updates.build(box)

        sidebar = Adw.PreferencesGroup(title=_("Sidebar"))
        order = Adw.ActionRow(title=_("Groups and order of the pages"),
                              subtitle=_("Use Edit to arrange the sidebar or Ctrl+K to find a setting."))
        reset = Gtk.Button(label=_("Reset to default"), valign=Gtk.Align.CENTER)
        reset.connect("clicked", lambda *_: self.reset_sidebar())
        order.add_suffix(reset)
        sidebar.add(order)

        preset_row = Adw.ActionRow(title=_("Sidebar preset"),
                                   subtitle=_("Everyday hides advanced pages; Power User shows all available pages."))
        preset_box = action_wrap()
        everyday_btn = Gtk.Button(label=_("Everyday"))
        everyday_btn.connect("clicked", lambda *_: self.apply_sidebar_preset("everyday"))
        power_btn = Gtk.Button(label=_("Power User"))
        power_btn.connect("clicked", lambda *_: self.apply_sidebar_preset("power"))
        preset_box.append(everyday_btn)
        preset_box.append(power_btn)
        preset_row.add_suffix(preset_box)
        sidebar.add(preset_row)
        box.append(sidebar)

        backup = Adw.PreferencesGroup(
            title=escape(_("Backup & managed files")),
            description=_("Export or restore your sidebar layout, presets, and Settings Manager preferences."),
        )
        profile_row = Adw.ActionRow(
            title=_("Profile backup"),
            subtitle=_("Save or load a portable JSON profile for reinstalls or another Omarchy machine."),
        )
        profile_btns = action_wrap()
        exp_btn = Gtk.Button(label=_("Export…"))
        exp_btn.connect("clicked", lambda *_: self._export_profile_dialog())
        imp_btn = Gtk.Button(label=_("Import…"))
        imp_btn.connect("clicked", lambda *_: self._import_profile_dialog())
        profile_btns.append(exp_btn)
        profile_btns.append(imp_btn)
        profile_row.add_suffix(profile_btns)
        backup.add(self._changes_row())
        backup.add(profile_row)

        managed_paths = [
            Path.home() / ".config/hypr/settings-manager.lua",
            Path.home() / ".config/hypr/settings-manager-shortcuts.lua",
            SETTINGS_FILE,
        ]
        active_files = [p.name for p in managed_paths if p.is_file()]
        managed_row = Adw.ActionRow(
            title=_("Managed configuration files"),
            subtitle=escape(", ".join(active_files) if active_files else _("No overrides written yet")),
        )
        backup.add(managed_row)
        box.append(backup)

        about = Adw.PreferencesGroup(title=_("About"))
        about.add(Adw.ActionRow(title=_("Settings Manager {0}").format(VERSION),
                                subtitle=_("Manage Omarchy plugins and Hyprland desktop settings in one window.")))
        keys = Adw.ActionRow(title=_("Keys"),
                             subtitle=_("Ctrl+K quick search · Alt+Left/Right history · Ctrl+1…9 pages · Ctrl+B bar · "
                                        "Ctrl+, settings · Ctrl+F filter · F5 reload · F12 screenshot · Ctrl+? shortcuts"),
                             activatable=True)
        keys.connect("activated", lambda *_: self.open_shortcuts_dialog())
        about.add(keys)
        folder = Adw.ActionRow(title=_("Folder"), subtitle=escape(str(HERE)), activatable=True)
        folder.connect("activated", lambda *_: self.open_folder(str(HERE)))
        about.add(folder)
        box.append(about)
        self.stack.add_named(scrolled(box), "settings")

    def _export_profile_dialog(self) -> None:
        dlg = Gtk.FileDialog(title=_("Export profile"), initial_name="omarchy-settings-profile.json")

        def _done(d, res):
            try:
                gfile = d.save_finish(res)
            except GLib.Error:
                return
            if gfile is None:
                return
            try:
                data = export_profile_dict(self.settings)
                payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                gfile.replace_contents(payload, None, False, Gio.FileCreateFlags.PRIVATE, None)
                self.toast(_("Profile exported."))
            except (OSError, GLib.Error) as exc:
                self.toast(_("Could not export profile: {0}").format(exc))

        dlg.save(self.window, None, _done)

    def _import_profile_dialog(self) -> None:
        dlg = Gtk.FileDialog(title=_("Import profile"))

        def _done(d, res):
            try:
                gfile = d.open_finish(res)
            except GLib.Error:
                return
            path = gfile.get_path() if gfile is not None else None
            if not path:
                return
            raw = core.read_json_file(Path(path), _PROFILE_MAX_BYTES)
            imported = import_profile_dict(raw)
            if imported is None:
                self.toast(_("Invalid Settings Manager profile file."))
                return
            changes = profile_changes(self.settings, imported)
            if changes:
                self.confirm(_("Import profile"), changes, _("Apply"), lambda: apply(imported))
            else:
                self.toast(_("No changes."))

        def apply(imported):
            data = core.read_json_file(SETTINGS_FILE, 64 * 1024)
            data = data if isinstance(data, dict) else {}
            data["self_update_schedule"] = self.settings["self_update_schedule"]
            data["check_app_updates"] = self.settings["check_app_updates"]
            data.update(imported)
            if "sidebar_groups" in imported:
                data["sidebar_groups"] = sidebar_core.to_json(imported["sidebar_groups"])
                data.pop("sidebar_order", None)
            if len(json.dumps(data, indent=1, ensure_ascii=False).encode()) > 64 * 1024:
                self.toast(_("Invalid Settings Manager profile file."))
                return
            try:
                core.write_private_json(SETTINGS_FILE, data)
            except OSError as exc:
                self.toast(_("Not saved: {0}").format(exc))
                return
            self.settings.update({k: v for k, v in imported.items() if k != "language"})
            if "language" in imported:
                i18n._lang = None
            self.welcome_bar.set_visible(not self.settings.get("welcome_seen"))
            self.apply_theme()
            self.rebuild_sidebar()
            old = self.stack.get_child_by_name("settings")
            if old is not None:
                self.stack.remove(old)
            self.build_settings_page()
            self.show_page("settings")
            if getattr(self, "home_pages", None) is not None and "home" in self.loaded_pages:
                self.home_pages.refresh("home")
            self.toast(_("Profile imported."))

        dlg.open(self.window, None, _done)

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
        had_prev = key in self.settings
        prev = self.settings.get(key)
        self.settings[key] = value
        try:
            save_setting(key, value)
        except OSError as exc:
            if had_prev:
                self.settings[key] = prev
            else:
                self.settings.pop(key, None)
            self.toast(_("Not saved: {0}").format(exc))

    def remove_settings(self, *keys: str):
        """Saved values gone (their defaults count again)."""
        defaults = {"sidebar_width": None}
        for key in keys:
            if key in defaults:
                self.settings[key] = defaults[key]
        try:
            remove_saved_settings(*keys)
        except OSError as exc:
            self.toast(_("Not saved: {0}").format(exc))


def main() -> int:
    app = SettingsManager()
    status = app.run(sys.argv)
    if getattr(app, "restart_page", None):
        os.execv(sys.executable, [sys.executable, str(HERE / "settings_manager.py"), "--page", app.restart_page])
    return status


if __name__ == "__main__":
    raise SystemExit(main())
