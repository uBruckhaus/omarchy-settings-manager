"""Settings Manager: the Maprisma apps and System apps pages (port of Maprisma Settings' pages).

Maprisma apps: the Maprisma apps on this computer (how each is installed, its version, whether
it runs, whether a newer reviewed release is available) and the catalog apps that aren't installed, with an
Install that downloads the release AppImage in a visible terminal. Updates of installed bundles and
AppImages are verified and applied in this window by app_updates.

System apps: every app with a launcher, by where it comes from (pacman, AUR, Flatpak, AppImages,
web apps, local launchers), with update, running and login marks, details and Uninstall. Every
change runs in a visible Omarchy terminal (or moves a user file to the trash) after a dialog.

All listing runs off the GTK thread (``run_async``); network checks run once per page load or
Refresh. Every dynamic text placed into a row, group or dialog passes through ``escape()``.
"""

from __future__ import annotations

import math
import os
import tempfile
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

import app_updates  # noqa: E402
import apps_core  # noqa: E402
import icons_core  # noqa: E402
import release_pins  # noqa: E402
import shortcuts_core  # noqa: E402
import system_core  # noqa: E402
import theme as app_theme  # noqa: E402
from i18n import N_, _, ngettext  # noqa: E402
from update_view import mark_update, update_button  # noqa: E402
from pages_base import PageGroup  # noqa: E402
from ui_helpers import (  # noqa: E402
    set_symbol,
    symbol_button,
    clear,
    copy_to_clipboard,
    escape,
    format_bytes,
    guard_text_fields,
    label,
    make_header_row,
    run_async,
)

ICON_SIZE = 32
FALLBACK_ICON = "application-x-executable-symbolic"
UPDATE_RECHECK_SECONDS = 60

SECTION_TITLES = {
    "pacman": N_("System packages"),
    "aur": N_("AUR"),
    "flatpak": N_("Flatpak"),
    "appimage": N_("AppImages"),
    "webapp": N_("Web apps"),
    "local": N_("Local apps"),
}
SECTION_NOTES = {
    "pacman": N_("Installed with pacman and kept current by Omarchy's update."),
    "aur": N_("Built from the Arch User Repository; Omarchy's update updates them too."),
    "flatpak": N_("Sandboxed apps from Flathub or another Flatpak remote."),
    "appimage": N_("Single-file apps in ~/Applications."),
    "webapp": N_("Websites in their own window."),
    "local": N_("Launchers in ~/.local/share/applications and other apps without a package."),
}
HOW_NAMES = {
    "pacman": N_("pacman package"),
    "tarball": N_("release archive in ~/.local/lib or ~/.local/opt"),
    "appimage": N_("AppImage"),
    "source": N_("built from source"),
    "desktop": N_("launcher only"),
}

MAPRISMA_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("ai", N_("AI & Agents"), N_("Visual agent maps, model benchmarks, and local LLM & AI activity monitors.")),
    ("desktop", N_("Desktop & Customization"), N_("Cross-desktop settings, launchers, themes, clipboard, and notifications.")),
    ("media", N_("Media, Audio & Everyday"), N_("World radio, music chords, voice dictation, captions, and price tracking.")),
    ("monitors", N_("Monitors & Hardware"), N_("Smart lights, Wi-Fi network maps, and Bluetooth device monitors.")),
    ("other", N_("More from Maprisma"), N_("Additional Maprisma apps published on GitHub.")),
)

# key -> (category, preview_kind, tagline, summary, highlights)
MAPRISMA_SHOWCASE: dict[str, tuple[str, str, str, str, tuple[str, ...]]] = {
    "maprisma": (
        "ai", "graph",
        N_("Visual map of your AI agents, MCP servers, local LLMs, and skills"),
        N_("Design and wire up Claude, Codex, Gemini, Ollama, and MCP tools by dragging connections on an interactive canvas. Includes subagents, Smart Check diagnostics, and usage tracking."),
        (N_("Interactive AI map"), N_("MCP & Skills"), N_("Local & Cloud")),
    ),
    "playground": (
        "ai", "arena",
        N_("Benchmark and compare AI models head-to-head"),
        N_("Pit local and cloud AI models against each other in chess, speed & cost tests, and vision tasks — all from one clean native desktop window."),
        (N_("Head-to-head tests"), N_("Speed & cost"), N_("Local & Cloud")),
    ),
    "ai-monitor": (
        "ai", "chart",
        N_("Track AI sessions, topics, and coding-agent activity"),
        N_("Keep an automatic plain-language log of what your AI assistants worked on across projects without cluttering your terminal or leaking secrets."),
        (N_("Session timeline"), N_("MCP integration"), N_("Privacy-first")),
    ),
    "llm": (
        "ai", "chart",
        N_("Live GPU VRAM, KV-cache, and local LLM monitor"),
        N_("See which models are resident on your GPU in llama.cpp, Ollama, LM Studio, or vLLM, monitor VRAM spill, and free GPU memory in one click."),
        (N_("GPU VRAM split"), N_("Multi-runtime"), N_("One-click free GPU")),
    ),
    "mail": (
        "media", "default",
        N_("Email for multiple accounts"),
        N_("Read, organize and send mail from IMAP and JMAP accounts in one window."),
        ("IMAP", "JMAP", "SMTP"),
    ),
    "settings": (
        "desktop", "settings",
        N_("Full cross-desktop control center for Linux & macOS"),
        N_("Manage displays, themes, shortcuts, apps, audio, storage, and hardware from one unified, customizable settings app across Omarchy, GNOME, KDE, COSMIC, and macOS."),
        (N_("Cross-desktop"), N_("Display canvas"), N_("Custom sidebar")),
    ),
    "launcher": (
        "desktop", "grid",
        N_("Fast app launcher with global shortcuts & tray control"),
        N_("Launch desktop apps, web apps, and AppImages instantly, organize folders, bind global keyboard shortcuts, and control running tray apps."),
        (N_("Instant search"), N_("Global shortcuts"), N_("Tray & folders")),
    ),
    "theme": (
        "desktop", "theme",
        N_("Theme gallery, wallpaper manager & Wallhaven search"),
        N_("Preview and switch themes with live swatches, organize per-theme wallpapers by drag-and-drop, and discover curated backgrounds from Wallhaven."),
        (N_("Live previews"), N_("Wallhaven search"), N_("Per-theme walls")),
    ),
    "control": (
        "desktop", "default",
        N_("Quick-access desktop bar and tray control hub"),
        N_("A compact desktop applet and system tray companion giving one-click access to your Maprisma ecosystem."),
        (N_("Tray & bar hub"), N_("Lightweight"), N_("Quick actions")),
    ),
    "clipboard": (
        "desktop", "default",
        N_("Smart searchable clipboard history & pinned snippets"),
        N_("Never lose copied text or images again — search recent items, pin favorites, and paste cleanly on Wayland and X11."),
        (N_("Instant history"), N_("Pinned items"), N_("Wayland-ready")),
    ),
    "notifier": (
        "desktop", "default",
        N_("Clean notification center, history & Do Not Disturb"),
        N_("Review missed desktop notifications, filter noisy apps, and toggle quiet hours from a distraction-free panel."),
        (N_("History log"), N_("Do Not Disturb"), N_("Clean UI")),
    ),
    "radio": (
        "media", "radio",
        N_("Interactive world map of live radio stations & guides"),
        N_("Spin the globe to tune into thousands of radio stations worldwide with curated regional programme guides and instant playback."),
        (N_("World radio map"), N_("Signed guides"), N_("Favorites")),
    ),
    "chords": (
        "media", "chords",
        N_("Chord progressions, voicings & musical practice companion"),
        N_("Explore chord shapes, scales, and progressions interactively with clean visual keyboard and fretboard diagrams."),
        (N_("Visual voicings"), N_("Progressions"), N_("Practice tool")),
    ),
    "narrator": (
        "media", "audio",
        N_("On-demand screen OCR & neural text-to-speech reader"),
        N_("Select any region on screen to extract text with local OCR and listen with natural local neural voices like Kokoro or Piper."),
        (N_("Local OCR"), N_("Neural voices"), N_("Hands-free")),
    ),
    "video": (
        "media", "audio",
        N_("Live speech-to-text captions & real-time translation"),
        N_("Turn system audio or your microphone into floating Wayland subtitles translated live into your preferred language."),
        (N_("Live captions"), N_("Real-time translate"), N_("Local Whisper")),
    ),
    "dictation": (
        "media", "audio",
        N_("Fast local Whisper voice-to-text dictation anywhere"),
        N_("Hold a key, speak naturally, and have text typed directly into any focused app using local Vulkan-accelerated whisper.cpp."),
        (N_("100% local"), N_("Vulkan Whisper"), N_("Auto-type")),
    ),
    "lights": (
        "monitors", "default",
        N_("Philips Hue room, scene & brightness control"),
        N_("Control rooms, brightness, color temperature, and scenes on your local Philips Hue bridge over pinned TLS."),
        (N_("Local CLIP v2"), N_("Scenes & rooms"), N_("Instant toggle")),
    ),
    "wlan": (
        "monitors", "chart",
        N_("Live Wi-Fi device scanner, network map & mesh view"),
        N_("Discover every device on your Wi-Fi, spot newcomers, organize groups, and inspect FRITZ!Box mesh topology."),
        (N_("Device map"), N_("New-device alerts"), N_("FRITZ!Box mesh")),
    ),
    "bluetooth": (
        "monitors", "default",
        N_("Wireless battery levels, pairing & Logitech HID++"),
        N_("Monitor battery levels for mice, keyboards, and headphones, pair devices, and tune Logitech Unifying/Bolt DPI and SmartShift."),
        (N_("Battery monitor"), N_("Quick pairing"), N_("Logitech HID++")),
    ),
}


# Maprisma catalog key -> (omarchy_plugin_id, plugin_display_name, git_repo_url, app_stack)
MAPRISMA_PLUGIN_ALTERNATIVES: dict[str, tuple[str, str, str, str]] = {
    "maprisma": ("ubruckhaus.ai-agents-map", "AI Agents Map",
                 "https://github.com/uBruckhaus/omarchy-ai-agents-map.git", "Flutter"),
    "settings": ("ubruckhaus.settings-manager", "Settings Manager",
                 "https://github.com/uBruckhaus/omarchy-settings-manager.git", "Flutter"),
    "launcher": ("ubruckhaus.simple-launcher-for-fools", "App Manager",
                 "https://github.com/uBruckhaus/omarchy-simple-launcher-for-fools.git", "Flutter"),
    "theme": ("ubruckhaus.theme-manager", "Theme Manager",
              "https://github.com/uBruckhaus/omarchy-theme-manager.git", "Flutter"),
    "playground": ("ubruckhaus.ai-playground", "AI Playground",
                   "https://github.com/uBruckhaus/omarchy-ai-playground.git", "Flutter"),
    "chords": ("ubruckhaus.chords", "Chords",
               "https://github.com/uBruckhaus/omarchy-chords.git", "Flutter"),
    "radio": ("ubruckhaus.earth-radio-map", "Earth Radio Map",
              "https://github.com/uBruckhaus/omarchy-earth-radio-map.git", "Flutter"),
    "ai-monitor": ("ubruckhaus.ai-monitor", "AI Journal",
                   "https://github.com/uBruckhaus/omarchy-ai-monitor.git", "Flutter"),
    "lights": ("ubruckhaus.hue-lights", "Hue Lights",
               "https://github.com/uBruckhaus/omarchy-hue-lights.git", "Rust"),
    "narrator": ("ubruckhaus.simple-reader", "Screen Narrator",
                 "https://github.com/uBruckhaus/omarchy-simple-reader.git", "Flutter"),
    "video": ("ubruckhaus.video-trans", "Video Trans",
              "https://github.com/uBruckhaus/omarchy-video-trans.git", "Flutter"),
    "wlan": ("ubruckhaus.wlan-monitor", "WLAN Monitor",
             "https://github.com/uBruckhaus/omarchy-wlan-monitor.git", "Rust"),
    "llm": ("ubruckhaus.llm-usage", "LLM Monitor",
            "https://github.com/uBruckhaus/omarchy-llm-usage.git", "Rust"),
    "bluetooth": ("ubruckhaus.bluetooth-monitor", "Bluetooth Monitor",
                  "https://github.com/uBruckhaus/omarchy-bluetooth-monitor.git", "Rust"),
}

_MAPRISMA_APP_STACK: dict[str, str] = {
    "mail": "Flutter",
    "control": "Rust",
    "clipboard": "Rust",
    "notifier": "Rust",
    "dictation": "Rust",
}

MARKETPLACE_URL = "https://plugins.omarchy.org/plugin.html?id={}"


def _rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _build_maprisma_preview(kind: str, app_window) -> Gtk.DrawingArea:
    """Crisp, theme-aware miniature UI preview card drawn with Cairo (offline, HiDPI-clean)."""
    area = Gtk.DrawingArea(content_width=136, content_height=78)
    area.set_valign(Gtk.Align.START)

    def _draw(_area, cr, w, h):
        palette = getattr(app_window, "theme_colors", None) or app_theme.effective_colors(app_theme.read_colors())
        fg = app_theme._hex_to_rgb(palette.get("foreground", "")) or (0.80, 0.84, 0.96)
        acc = app_theme._hex_to_rgb(palette.get("accent", "")) or (0.35, 0.62, 0.95)
        grn = app_theme._hex_to_rgb(palette.get("green", "")) or (0.45, 0.80, 0.55)
        yel = app_theme._hex_to_rgb(palette.get("yellow", "")) or (0.95, 0.80, 0.45)

        # Mini window frame
        _rounded_rect(cr, 1, 1, w - 2, h - 2, 8)
        cr.set_source_rgba(*fg, 0.06)
        cr.fill_preserve()
        cr.set_line_width(1.0)
        cr.set_source_rgba(*fg, 0.18)
        cr.stroke()

        # Tiny window header dots
        for i, col in enumerate((acc, grn, yel)):
            cr.set_source_rgba(*col, 0.75)
            cr.arc(10 + i * 7, 9, 2.2, 0, 2 * math.pi)
            cr.fill()
        cr.set_source_rgba(*fg, 0.14)
        cr.rectangle(1, 16, w - 2, 1)
        cr.fill()

        if kind == "graph":
            nodes = ((28, 36, acc), (70, 28, grn), (108, 38, acc), (48, 60, yel), (92, 60, grn))
            edges = ((0, 1), (1, 2), (0, 3), (1, 3), (1, 4), (2, 4))
            cr.set_line_width(1.4)
            cr.set_source_rgba(*acc, 0.45)
            for a, b in edges:
                cr.move_to(nodes[a][0], nodes[a][1])
                cr.line_to(nodes[b][0], nodes[b][1])
                cr.stroke()
            for nx, ny, col in nodes:
                cr.set_source_rgba(*col, 0.28)
                cr.arc(nx, ny, 8, 0, 2 * math.pi)
                cr.fill()
                cr.set_source_rgba(*col, 0.95)
                cr.arc(nx, ny, 4, 0, 2 * math.pi)
                cr.fill()
        elif kind == "settings":
            _rounded_rect(cr, 7, 22, 32, 48, 4)
            cr.set_source_rgba(*fg, 0.10)
            cr.fill()
            for i in range(4):
                cr.set_source_rgba(*(acc if i == 1 else fg), 0.75 if i == 1 else 0.25)
                _rounded_rect(cr, 11, 27 + i * 10, 24, 5, 2)
                cr.fill()
            for i in range(3):
                _rounded_rect(cr, 45, 23 + i * 16, 82, 12, 4)
                cr.set_source_rgba(*fg, 0.09)
                cr.fill()
                _rounded_rect(cr, 108, 26 + i * 16, 14, 6, 3)
                cr.set_source_rgba(*(acc if i != 2 else fg), 0.85 if i != 2 else 0.25)
                cr.fill()
        elif kind == "grid":
            _rounded_rect(cr, 12, 22, w - 24, 9, 4)
            cr.set_source_rgba(*fg, 0.12)
            cr.fill()
            for row in range(2):
                for col in range(4):
                    x = 12 + col * 29
                    y = 36 + row * 19
                    _rounded_rect(cr, x, y, 24, 15, 4)
                    cr.set_source_rgba(*(acc if (row == 0 and col == 1) else fg), 0.35 if (row == 0 and col == 1) else 0.11)
                    cr.fill()
        elif kind == "theme":
            swatches = (acc, grn, yel, fg)
            for i, col in enumerate(swatches):
                x = 10 + i * 30
                _rounded_rect(cr, x, 24, 24, 44, 5)
                cr.set_source_rgba(*col, 0.28)
                cr.fill_preserve()
                cr.set_line_width(1.4 if i == 0 else 0.8)
                cr.set_source_rgba(*col, 0.9 if i == 0 else 0.45)
                cr.stroke()
        elif kind == "arena":
            for i, (val, col) in enumerate(((0.85, acc), (0.68, grn), (0.52, yel))):
                y = 26 + i * 16
                _rounded_rect(cr, 12, y, w - 24, 9, 4)
                cr.set_source_rgba(*fg, 0.10)
                cr.fill()
                _rounded_rect(cr, 12, y, (w - 24) * val, 9, 4)
                cr.set_source_rgba(*col, 0.80)
                cr.fill()
        elif kind == "chords":
            for i in range(7):
                x = 12 + i * 16
                _rounded_rect(cr, x, 24, 14, 44, 3)
                hi = i in (0, 2, 4)
                cr.set_source_rgba(*(acc if hi else fg), 0.35 if hi else 0.12)
                cr.fill()
            for i in (0, 1, 3, 4, 5):
                x = 22 + i * 16
                _rounded_rect(cr, x, 24, 9, 25, 2)
                cr.set_source_rgba(*fg, 0.45)
                cr.fill()
        elif kind == "radio":
            cr.set_source_rgba(*acc, 0.22)
            cr.arc(42, 47, 20, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgba(*acc, 0.85)
            cr.set_line_width(1.3)
            cr.arc(42, 47, 20, 0, 2 * math.pi)
            cr.stroke()
            cr.arc(42, 47, 10, 0, 2 * math.pi)
            cr.stroke()
            heights = (12, 22, 30, 18, 26, 14)
            for i, bh in enumerate(heights):
                _rounded_rect(cr, 74 + i * 9, 47 - bh / 2, 5, bh, 2)
                cr.set_source_rgba(*(grn if i % 2 else acc), 0.82)
                cr.fill()
        elif kind == "audio":
            heights = (10, 22, 34, 24, 38, 28, 16, 30, 20, 12)
            for i, bh in enumerate(heights):
                _rounded_rect(cr, 14 + i * 11, 47 - bh / 2, 6, bh, 3)
                cr.set_source_rgba(*(acc if i % 3 else grn), 0.80)
                cr.fill()
        elif kind == "chart":
            pts = ((12, 60), (32, 50), (50, 54), (70, 36), (90, 40), (110, 26), (124, 30))
            cr.move_to(pts[0][0], 68)
            for px, py in pts:
                cr.line_to(px, py)
            cr.line_to(pts[-1][0], 68)
            cr.close_path()
            cr.set_source_rgba(*acc, 0.18)
            cr.fill()
            cr.set_line_width(2.0)
            cr.set_source_rgba(*acc, 0.92)
            cr.move_to(*pts[0])
            for px, py in pts[1:]:
                cr.line_to(px, py)
            cr.stroke()
        else:
            _rounded_rect(cr, 12, 25, w - 24, 18, 5)
            cr.set_source_rgba(*acc, 0.22)
            cr.fill()
            _rounded_rect(cr, 12, 49, (w - 24) * 0.65, 14, 5)
            cr.set_source_rgba(*fg, 0.12)
            cr.fill()

    area.set_draw_func(_draw)
    return area


class AppsPages(PageGroup):
    PAGE_KEYS = ('apps', 'system_apps')

    def __init__(self, app):
        super().__init__(app)
        self.data: dict = {"apps": None, "system_apps": None}
        self.search: dict[str, Gtk.SearchEntry] = {}
        self.status: dict[str, Gtk.Label] = {}
        self.lists: dict[str, Gtk.Box] = {}
        self._sys_tab = "all"
        self._sys_tab_buttons: dict[str, Gtk.ToggleButton] = {}
        self._maprisma_tab = "all"
        self._maprisma_tab_buttons: dict[str, Gtk.ToggleButton] = {}
        self.icons = apps_core.IconCache()  # icon file bytes per page -> Gdk.Texture (or None: unusable)
        self.updates: dict | None = None   # check_system_updates() answer
        self._repeat_updates = False
        self._repeat_discovery = False
        self.updates_at = 0.0
        self.checking_updates = False
        self.releases: dict = {}
        self.releases_at = 0.0
        self.checking_releases = False
        self.discovered_apps: list[dict] = []
        self.org_fetch_failed = False
        self._discover_on_next_load = False
        self._refresh_on_focus = False
        self.updating_app = False

    # --- building --------------------------------------------------------------------------

    def description(self, key: str) -> str:
        if key == "apps":
            return _("The Maprisma apps on this computer, how each is installed and whether a newer reviewed "
                     "release is available.")
        return _("Every app with a launcher, by where it comes from. Updates and removals open a terminal "
                 "with Omarchy's own command, so you see what runs and give the password there.")

    def build(self, stack: Gtk.Stack, key: str) -> None:
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        top.append(make_header_row(self.description(key), lambda k=key: self.refresh_clicked(k)))
        search = Gtk.SearchEntry(placeholder_text=_("Type to filter"), hexpand=True)
        search.connect("search-changed", lambda *_a, k=key: self.render(k))
        top.append(search)
        guard_text_fields(search, self.app)
        self.search[key] = search
        if key == "apps":
            tab_bar = Gtk.FlowBox(
                selection_mode=Gtk.SelectionMode.NONE,
                min_children_per_line=1,
                max_children_per_line=5,
                column_spacing=6,
                row_spacing=6,
                homogeneous=False,
            )
            for tab_id, tab_label in (
                ("all", _("All")),
                ("categories", _("Categories")),
                ("updates", _("Update needed")),
                ("new_install", _("New / Install")),
                ("installed", _("Installed")),
            ):
                btn = Gtk.ToggleButton(label=tab_label, active=(tab_id == self._maprisma_tab), css_classes=["pill"])
                btn.connect("toggled", lambda b, tid=tab_id: self._on_maprisma_tab(tid, b))
                tab_bar.append(btn)
                self._maprisma_tab_buttons[tab_id] = btn
            top.append(tab_bar)
        elif key == "system_apps":
            tab_bar = Gtk.FlowBox(
                selection_mode=Gtk.SelectionMode.NONE,
                min_children_per_line=1,
                max_children_per_line=5,
                column_spacing=6,
                row_spacing=6,
                homogeneous=False,
            )
            for tab_id, tab_label in (
                ("all", _("All")),
                ("categories", _("Categories")),
                ("updates", _("Update needed")),
                ("running", _("Running")),
                ("autostart", _("Starts at login")),
            ):
                btn = Gtk.ToggleButton(label=tab_label, active=(tab_id == self._sys_tab), css_classes=["pill"])
                btn.connect("toggled", lambda b, tid=tab_id: self._on_sys_tab(tid, b))
                tab_bar.append(btn)
                self._sys_tab_buttons[tab_id] = btn
            top.append(tab_bar)
        status = label("", ("sm-dim",), wrap=True)
        status.set_visible(False)
        top.append(status)
        self.status[key] = status
        self.lists[key] = self.add_page(stack, key, top)

    def _invalidate_updates(self):
        self.updates_at = 0.0
        self._repeat_updates = self.checking_updates

    def refresh_clicked(self, key: str) -> None:
        """The Refresh button: asks update tools / GitHub again on demand."""
        if key == "system_apps":
            self._invalidate_updates()
        elif key == "apps":
            self._discover_on_next_load = True
        self.refresh(key)

    def load(self, key: str, gen: int) -> None:
        box = self.lists[key]
        if self.data.get(key) is None:
            clear(box)
            box.append(_loading_group(_("Reading the installed apps…")))
        worker = apps_core.read_maprisma_apps if key == "apps" else apps_core.read_system_apps
        # A Refresh click asks for GitHub discovery for this one load only; a later load (page
        # switch, F5) never inherits it, whatever happens to this one.
        discover = key == "apps" and self._discover_on_next_load
        if key == "apps":
            self._discover_on_next_load = False

        def done(result):
            if not self.current(key, gen):
                return
            if not isinstance(result, dict) or not result.get("ok"):
                self.data[key] = None
                self.app.updates.set_count(key, 0)
                self.icons.set_page(key, {})
                clear(box)
                error = result.get("error") if isinstance(result, dict) else ""
                box.append(_note_group(_("The apps could not be read."), str(error or "")))
                return
            self.data[key] = result
            self.icons.set_page(key, result.get("icons") or {})
            self.render(key)
            shortcuts_pages = getattr(self.app, "shortcuts_pages", None)
            if shortcuts_pages is not None and getattr(shortcuts_pages, "snapshot", None) is None:
                shortcuts_pages.ensure_snapshot(self.on_shortcuts_changed)
            if key == "apps":
                self.check_releases(discover_org=discover)
            else:
                self.check_updates()

        run_async(self.app, worker, done, busy_text=_("Reading the installed apps…"))

    # --- network checks ----------------------------------------------------------------------

    def check_on_startup(self):
        """Check sources off the GTK thread without building hidden pages or discovering new apps."""
        if "system_apps" not in self.app.loaded_pages:
            self.check_updates()
        if self.app.system_page_hidden("apps") or "apps" in self.app.loaded_pages:
            return

        def done(data):
            if ("apps" in self.app.loaded_pages or self.app.updates.closed
                    or not isinstance(data, dict) or not data.get("ok")):
                return
            self.data["apps"] = data
            self.refresh_count("apps")
            self.check_releases()

        run_async(self.app, apps_core.read_maprisma_apps, done)

    def refresh_count(self, key):
        if key == "apps":
            installed = (self.data.get(key) or {}).get("installed", [])
            count = sum(1 for app in installed if self._maprisma_update(app))
        else:
            if self.data.get(key) is None:
                flatpaks = len((self.updates or {}).get("flatpak") or {})
            else:
                installed = self.data[key].get("sections", {}).get("flatpak", [])
                flatpaks = len({app["flatpak"] for app in installed if self._update_of(app)})
            count = self._package_updates() + flatpaks
        self.app.updates.set_count(key, count)

    def check_updates(self) -> None:
        if self.checking_updates or (self.updates is not None and self.updates_at
                                     and time.monotonic() - self.updates_at < UPDATE_RECHECK_SECONDS):
            self._set_update_status()
            return
        self.checking_updates = True
        have = (self.data.get("system_apps") or {}).get("tools")
        self._set_status("system_apps", _("Checking for updates…"))

        def done(result):
            self.checking_updates = False
            if self._repeat_updates:
                self._repeat_updates = False
                if not self.app.updates.closed:
                    self.check_updates()
                return
            self.updates = result if isinstance(result, dict) and "pacman" in result else {
                "pacman": None, "aur": None, "flatpak": None, "errors": [str((result or {}).get("error", ""))]}
            self.updates_at = time.monotonic()
            self.render("system_apps")

        run_async(self.app, lambda: apps_core.check_system_updates(have), done)

    def check_releases(self, *, discover_org: bool = False) -> None:
        data = self.data.get("apps") or {}
        # A pinned app shows its pinned release, so GitHub is asked only about apps without a pin,
        # or on explicit Refresh for bounded org discovery (never unsolicited on initial load).
        candidates = list(data.get("installed", []))
        if "apps" in self.app.loaded_pages:
            candidates.extend(data.get("available", []))
        repos = [a["repo"] for a in candidates
                 if a.get("release") and a.get("repo") and release_pins.pinned_tag(a["repo"]) is None]
        if self.checking_releases:
            self._repeat_discovery |= discover_org
            return
        if not repos and not discover_org:
            return
        self.checking_releases = True
        force = bool(self.releases_at)
        self._asking_releases = bool(repos)
        self._set_status("apps", self._checking_text())

        def work():
            releases = apps_core.check_releases(repos, force=force) if repos else {}
            org_apps = apps_core.discover_github_apps(force=force) if discover_org else None
            return {"releases": releases, "org_apps": org_apps, "discovered": discover_org}

        def done(result):
            self.checking_releases = False
            if isinstance(result, dict) and "ok" not in result and "releases" in result:
                if isinstance(result["releases"], dict):
                    self.releases.update(result["releases"])
                if result.get("discovered"):
                    org_apps = result.get("org_apps")
                    if isinstance(org_apps, list):
                        self.discovered_apps = org_apps
                        self.org_fetch_failed = False
                    else:
                        self.org_fetch_failed = True
            elif discover_org:
                self.org_fetch_failed = True
            self.releases_at = time.monotonic()
            self.render("apps")
            if self._repeat_discovery:
                self._repeat_discovery = False
                if not self.app.updates.closed:
                    self.check_releases(discover_org=True)

        run_async(self.app, work, done)

    def _checking_text(self) -> str:
        if getattr(self, "_asking_releases", True):
            return _("Asking GitHub for the latest releases…")
        return _("Checking GitHub for Maprisma apps…")

    def _set_status(self, key: str, text: str) -> None:
        status = self.status.get(key)
        if status is not None:
            status.set_text(text)
            status.set_visible(bool(text))

    def _set_update_status(self) -> None:
        if self.checking_updates:
            self._set_status("system_apps", _("Checking for updates…"))
            return
        if self.updates is None:
            self._set_status("system_apps", "")
            return
        count = sum(1 for a in self._all_system_apps() if self._update_of(a))
        packages = self._package_updates()
        if count:
            parts = [ngettext("{0} app has an update.", "{0} apps have updates.", count).format(count)]
        elif not packages and self._updates_incomplete():
            parts = [_("Could not check for updates")]
        elif not packages:
            parts = [_("Everything is up to date.")]
        else:
            parts = [_("No app in the list has an update.")]
        if packages:
            parts.append(ngettext("{0} package in all can be updated (Update all under System packages).",
                                  "{0} packages in all can be updated (Update all under System packages).",
                                  packages).format(packages))
        missing = self._unchecked_sources()
        if missing:
            parts.append(_("Not checked: {0}.").format(", ".join(missing)))
        if self.updates.get("errors"):
            parts.append(_("Some checks failed: {0}").format("; ".join(self.updates["errors"])[:300]))
        self._set_status("system_apps", " ".join(parts))

    # --- icons -------------------------------------------------------------------------------

    def icon(self, name: str) -> Gtk.Image:
        """A 32 px icon: a theme icon by name, or an icon file read (size-capped) by the backend and
        turned into a texture once per file content (a changed file gets a new one on reload)."""
        image = Gtk.Image(pixel_size=ICON_SIZE)
        if name and name.startswith("/"):
            texture = self.icons.get(name, lambda data: _icon_texture(data, ICON_SIZE * 2))
            if texture is not None:
                image.set_from_paintable(texture)
            else:
                image.set_from_icon_name(FALLBACK_ICON)
            return image
        display = Gdk.Display.get_default()
        theme = Gtk.IconTheme.get_for_display(display) if display is not None else None
        if name and "/" not in name and theme is not None and theme.has_icon(name):
            image.set_from_icon_name(name)
        else:
            image.set_from_icon_name(FALLBACK_ICON)
        return image

    # --- rendering ---------------------------------------------------------------------------

    def _query(self, key: str) -> list[str]:
        entry = self.search.get(key)
        return entry.get_text().strip().casefold().split() if entry is not None else []

    @staticmethod
    def _matches(words: list[str], *fields) -> bool:
        hay = " ".join(str(f or "") for f in fields).casefold()
        return all(w in hay for w in words)

    def render(self, key: str) -> None:
        self.refresh_count(key)
        if key not in self.app.loaded_pages:
            return
        if key == "apps":
            self.render_maprisma()
        else:
            self.render_system()

    # ===== Maprisma apps =====================================================================

    def _release_of(self, app: dict) -> dict | None:
        # The pinned release for a pinned app (never GitHub's current "latest"), else GitHub's answer.
        return apps_core.offered_release(app, self.releases)

    def _maprisma_update(self, app: dict) -> str:
        return apps_core.maprisma_update(app, self.releases)

    def _showcase_of(self, app: dict) -> tuple[str, str, str, str, tuple[str, ...]]:
        key = app.get("key") or ""
        if key in MAPRISMA_SHOWCASE:
            return MAPRISMA_SHOWCASE[key]
        desc = app.get("description") or _("Cross-desktop Maprisma application on GitHub.")
        return ("other", "default", desc, desc, (N_("Open Source"), N_("Cross-desktop")))

    def _plugin_alternative_for(self, app: dict) -> dict | None:
        """Return Omarchy plugin alternative metadata + installed status for a Maprisma catalog app."""
        key = str(app.get("key") or "").casefold()
        entry = MAPRISMA_PLUGIN_ALTERNATIVES.get(key)
        if entry is None:
            return None
        pid, pname, repo_url, stack = entry
        installed_plugin = self._bar_plugin_for(app) or self.app.plugin(pid)
        is_installed = bool(installed_plugin and installed_plugin.get("installed"))
        actual_id = installed_plugin["id"] if is_installed else pid
        return {
            "id": actual_id,
            "name": installed_plugin.get("name", pname) if is_installed else pname,
            "repo_url": repo_url,
            "marketplace_url": MARKETPLACE_URL.format(actual_id),
            "installed": is_installed,
            "stack": stack,
        }

    def _confirm_install_plugin(self, alt: dict) -> None:
        cmd = ["omarchy", "plugin", "add", alt["repo_url"], "--enable"]
        body = _("Opens a terminal and runs:\n{0}\n\nInstalls the lightweight Omarchy bar plugin ({1}) directly from GitHub and enables it in the top bar.").format(
            " ".join(cmd), alt["name"]
        )
        self.confirm(
            _("Install plugin {0}?").format(alt["name"]),
            body,
            _("Install plugin"),
            lambda: self.terminal(cmd, _("A terminal installs plugin {0}.").format(alt["name"])),
        )

    def _build_maprisma_explainer(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Omarchy plugins vs. Maprisma apps"))
        row = Adw.ExpanderRow(
            title=escape(_("What is the difference? (Python/QML plugins vs. Flutter/Rust apps)")),
            subtitle=escape(_("Most Maprisma apps have a lightweight Omarchy plugin alternative — recommended on Omarchy.")),
        )
        row.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic", pixel_size=20))

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("top", "bottom", "start", "end"):
            getattr(body, f"set_margin_{side}")(12)
        body.append(label(
            _("• Omarchy plugins (QML + Python / GTK — recommended on Omarchy): lightweight bar widgets and popups built specifically for Omarchy/Hyprland, running directly inside the top bar with minimal footprint and instant theme integration."),
            ("sm-dim",), wrap=True,
        ))
        body.append(label(
            _("• Maprisma apps (Flutter / Rust — standalone cross-desktop suite): full-window native apps (AppImage or release bundle) built for Omarchy, GNOME, KDE, COSMIC, and macOS — ideal if you want standalone desktop apps or use multiple Linux/macOS machines."),
            ("sm-dim",), wrap=True,
        ))
        links = Gtk.Box(spacing=8)
        site_btn = Gtk.Button(label=_("Explore maprisma.com"), css_classes=["flat"])
        site_btn.connect("clicked", lambda *_: self.app.open_uri("https://maprisma.com"))
        links.append(site_btn)
        if not self.app.system_page_hidden("plugins"):
            plg_btn = Gtk.Button(label=_("Open Plugins"), css_classes=["flat"])
            plg_btn.connect("clicked", lambda *_: self.app.show_page("plugins", return_to="apps"))
            links.append(plg_btn)
        body.append(links)
        wrap_row = Gtk.ListBoxRow(activatable=False, selectable=False)
        wrap_row.set_child(body)
        row.add_row(wrap_row)
        group.add(row)
        return group

    def _build_expandable_card(self, app: dict, *, installed: bool, data: dict | None = None) -> Adw.ExpanderRow:
        _cat, preview_kind, tagline_en, summary_en, highlights = self._showcase_of(app)
        tagline = _(tagline_en)
        summary = _(summary_en)

        if installed:
            meta = [p for p in (_(HOW_NAMES.get(app.get("how"), "launcher only")), app.get("version")) if p]
            if app.get("older"):
                meta.append(ngettext("{0} older copy", "{0} older copies", len(app["older"])).format(len(app["older"])))
            subtitle = " · ".join([*meta, tagline]) if tagline else " · ".join(meta)
        else:
            release = release_pins.pinned_release(app.get("repo", "")) if app.get("release") else None
            image = (release or {}).get("appimage")
            if image:
                badge_info = _("{0} · AppImage, {1}").format(release["version"] or release["tag"], format_bytes(image["size"]))
            elif app.get("release") and self.checking_releases:
                badge_info = _("Asking GitHub…")
            elif app.get("release"):
                badge_info = _("No release AppImage found for this computer")
            elif app.get("discovered") or app.get("github_ready"):
                badge_info = _("Available on GitHub")
            else:
                badge_info = _("Built from source")
            subtitle = f"{badge_info} · {tagline}" if tagline else badge_info

        row = Adw.ExpanderRow(title=escape(app["name"]), subtitle=escape(subtitle))
        row.set_title_lines(1)
        row.set_subtitle_lines(2)
        row.add_prefix(self.icon(app.get("icon") or ""))

        alt = self._plugin_alternative_for(app)
        app_shortcuts = self._shortcuts_for(app, is_maprisma=True) if installed else []
        if installed:
            update = self._maprisma_update(app)
            if update:
                action = self.update_action(app)
                button = update_button(action[1], hint=action[0], external=action[0] == _("Release page")) if action else None
                mark_update(row, f"{app['version']} → {update}", button,
                            extra=_("running") if app.get("running") else "")
            elif app.get("running"):
                row.add_suffix(_pill(_("running"), "sm-pill-dim", _("Running now")))
            sc_chip = self._shortcut_chip(app_shortcuts, compact=bool(update))
            if sc_chip is not None:
                row.add_suffix(sc_chip)
            row.add_suffix(self._menu(lambda: self.maprisma_menu(app, data or {})))
        else:
            release = release_pins.pinned_release(app.get("repo", "")) if app.get("release") else None
            image = (release or {}).get("appimage")
            if alt is not None and not alt["installed"]:
                plg_btn = Gtk.Button(
                    label=_("Install plugin"),
                    valign=Gtk.Align.CENTER,
                    css_classes=["suggested-action"],
                    tooltip_text=_("Recommended on Omarchy: install the {0} bar plugin").format(alt["name"]),
                )
                plg_btn.connect("clicked", lambda *_a, a=alt: self._confirm_install_plugin(a))
                row.add_suffix(plg_btn)
            elif alt is not None and alt["installed"]:
                row.add_suffix(_pill(_("Plugin installed"), "sm-pill-dim",
                                     _("Omarchy plugin {0} is installed").format(alt["name"])))
            if image:
                btn_css = ["suggested-action"] if alt is None else []
                button = Gtk.Button(
                    label=_("Install app") if alt is not None else _("Install"),
                    valign=Gtk.Align.CENTER,
                    css_classes=btn_css,
                )
                button.connect("clicked", lambda *_a: self.confirm_install(app))
                row.add_suffix(button)
            url = _github(app.get("repo", ""))
            if url:
                menu_items = [(_("Open on GitHub"), lambda u=url: self.app.open_uri(u), ())]
                if alt is not None:
                    menu_items.insert(0, (_("Marketplace page"), lambda m=alt["marketplace_url"]: self.app.open_uri(m), ()))
                row.add_suffix(self._menu(lambda items=menu_items: items))

        # Expanded detail card with miniature preview, full description, highlight chips & actions
        detail = Gtk.Box(spacing=14)
        for side in ("top", "bottom", "start", "end"):
            getattr(detail, f"set_margin_{side}")(12)
        detail.append(_build_maprisma_preview(preview_kind, self.app))

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
        info.append(label(summary, ("sm-dim",), wrap=True))

        chips = Adw.WrapBox(child_spacing=6, line_spacing=6)
        stack_name = (alt["stack"] if alt is not None else _MAPRISMA_APP_STACK.get(str(app.get("key") or "").casefold(), ""))
        if stack_name:
            chips.append(label(stack_name, ("sm-pill-dim",)))
        if alt is not None:
            chips.append(label(_("Omarchy plugin: {0}").format(alt["name"]), ("sm-pill-dim",)))
        for hi in highlights:
            chips.append(label(_(hi), ("sm-pill-dim",)))
        info.append(chips)

        actions = Adw.WrapBox(child_spacing=6, line_spacing=6)
        tools = Gtk.Box(spacing=4)
        url = _github(app.get("repo", ""))

        def tool(icon, text, callback):
            btn = symbol_button(icon, text + " · " + app["name"], flat=True)
            btn.connect("clicked", lambda *_: callback())
            tools.append(btn)

        if installed:
            if apps_core.open_argv(app):
                open_btn = Gtk.Button(label=_("Open"), css_classes=["suggested-action"])
                open_btn.connect("clicked", lambda *_a: self.launch(
                    apps_core.open_argv(app), _("Starting {0}…").format(app["name"])))
                actions.append(open_btn)
            if app_shortcuts:
                tool("input-keyboard-symbolic", _("Edit shortcut…"), lambda: self._edit_shortcut(app_shortcuts[0]))
            elif self._can_bind_shortcut(app):
                tool("input-keyboard-symbolic", _("Add shortcut…"), lambda: self._add_shortcut(app))
            tool("help-about-symbolic", _("Details…"), lambda: self.maprisma_details(app))
            if url:
                tool("adw-external-link-symbolic", _("Open on GitHub"), lambda: self.app.open_uri(url))
            actions.append(tools)
            if app_shortcuts and self._can_bind_shortcut(app):
                add_sc_btn = Gtk.Button(label=_("Add another shortcut…"), css_classes=["flat"])
                add_sc_btn.connect("clicked", lambda *_a: self._add_shortcut(app))
                actions.append(add_sc_btn)
            tray_bin = apps_core.tray_binary_for(app)
            if tray_bin:
                tray_btn = Gtk.Button(label=_("Show in tray bar"), css_classes=["flat"])
                tray_btn.connect("clicked", lambda *_a, tb=tray_bin: self.launch(
                    [tb], _("Starting {0} tray…").format(app["name"])))
                actions.append(tray_btn)
            bar_icon_item = self._bar_icon_for(app)
            if bar_icon_item is not None:
                icon_btn = Gtk.Button(label=_("Bar icon…"), css_classes=["flat"])
                icon_btn.connect("clicked", lambda *_a, it=bar_icon_item: self._open_bar_icon_picker(it))
                actions.append(icon_btn)
        else:
            if alt is not None and not alt["installed"]:
                inst_plg_btn = Gtk.Button(label=_("Install plugin"), css_classes=["suggested-action"])
                inst_plg_btn.connect("clicked", lambda *_a, a=alt: self._confirm_install_plugin(a))
                actions.append(inst_plg_btn)
            release = release_pins.pinned_release(app.get("repo", "")) if app.get("release") else None
            if (release or {}).get("appimage"):
                inst_btn = Gtk.Button(
                    label=_("Install AppImage"),
                    css_classes=["suggested-action"] if alt is None else [],
                )
                inst_btn.connect("clicked", lambda *_a: self.confirm_install(app))
                actions.append(inst_btn)
        if alt is not None:
            mp_btn = Gtk.Button(label=_("Marketplace"), css_classes=["flat"])
            mp_btn.connect("clicked", lambda *_a, u=alt["marketplace_url"]: self.app.open_uri(u))
            actions.append(mp_btn)
        if not installed and url:
            tool("adw-external-link-symbolic", _("Open on GitHub"), lambda: self.app.open_uri(url))
            actions.append(tools)
        if installed:
            uninstall_cb = self._maprisma_uninstall_action(app, data or {})
            if uninstall_cb is not None:
                ulabel, ufn = uninstall_cb
                un_btn = Gtk.Button(label=ulabel, css_classes=["destructive-action"])
                un_btn.connect("clicked", lambda *_a, fn=ufn: fn())
                actions.append(un_btn)
        info.append(actions)
        detail.append(info)

        detail_row = Gtk.ListBoxRow(activatable=False, selectable=False)
        detail_row.set_child(detail)
        row.add_row(detail_row)
        return row

    def _on_maprisma_tab(self, tab_id: str, btn: Gtk.ToggleButton) -> None:
        if not btn.get_active():
            if self._maprisma_tab == tab_id:
                btn.set_active(True)
            return
        self._maprisma_tab = tab_id
        for tid, other in self._maprisma_tab_buttons.items():
            if tid != tab_id and other.get_active():
                other.set_active(False)
        self.render("apps")

    def _update_maprisma_tab_counts(self, all_installed: list[dict], all_available: list[dict]) -> None:
        if not self._maprisma_tab_buttons:
            return
        total = len(all_installed) + len(all_available)
        updates = sum(1 for a in all_installed if self._maprisma_update(a))
        labels = {
            "all": f"{_('All')} ({total})",
            "categories": _("Categories"),
            "updates": f"{_('Update needed')} ({updates})" if updates else _("Update needed"),
            "new_install": f"{_('New / Install')} ({len(all_available)})" if all_available else _("New / Install"),
            "installed": f"{_('Installed')} ({len(all_installed)})" if all_installed else _("Installed"),
        }
        for tid, text in labels.items():
            btn = self._maprisma_tab_buttons.get(tid)
            if btn is not None:
                btn.set_label(text)

    def render_maprisma(self) -> None:
        box = self.lists["apps"]
        data = self.data.get("apps")
        if data is None:
            return
        clear(box)
        words = self._query("apps")

        def _match_app(app: dict) -> bool:
            _cat, _pk, tag_en, sum_en, his = self._showcase_of(app)
            return self._matches(
                words, app["name"], app.get("repo"), app.get("how"), app.get("id"),
                app.get("description"), tag_en, _(tag_en), sum_en, _(sum_en), *his,
            )

        all_installed = list(data.get("installed", []))
        extra = apps_core.filter_discovered_apps(
            self.discovered_apps, all_installed, data.get("available", [])
        )
        all_available = [*data.get("available", []), *extra]
        self._update_maprisma_tab_counts(all_installed, all_available)

        installed = [a for a in all_installed if _match_app(a)]
        available = [a for a in all_available if _match_app(a)]
        unchecked = [a for a in all_installed if not apps_core.can_compare_release(a, self.releases)]
        if self.checking_releases:
            self._set_status("apps", self._checking_text())
        elif self.releases_at:
            pending = sum(1 for a in all_installed if self._maprisma_update(a))
            asked = [a for a in [*all_installed, *data.get("available", [])]
                     if a.get("release") and release_pins.pinned_tag(a.get("repo") or "") is None]
            unanswered = sum(1 for a in asked if self.releases.get(a["repo"]) is None)
            text = (ngettext("{0} app has an update.", "{0} apps have updates.", pending).format(pending)
                    if pending else _("No app in the list has an update.") if unchecked else _("Everything is up to date."))
            if unanswered:
                text += " " + _("GitHub didn't answer for {0} of them (offline or rate limit).").format(unanswered)
            elif self.org_fetch_failed:
                text += " " + _("GitHub couldn't be reached (offline or rate limit).")
            self._set_status("apps", text)

        if self._maprisma_tab == "categories":
            by_cat: dict[str, list[tuple[bool, dict]]] = {cid: [] for cid, _t, _d in MAPRISMA_CATEGORIES}
            for app in installed:
                by_cat.setdefault(self._showcase_of(app)[0], []).append((True, app))
            for app in available:
                by_cat.setdefault(self._showcase_of(app)[0], []).append((False, app))
            shown = 0
            for cid, ctitle, cdesc in MAPRISMA_CATEGORIES:
                entries = by_cat.get(cid) or []
                if not entries:
                    continue
                shown += len(entries)
                inst_n = sum(1 for is_inst, _a in entries if is_inst)
                sub = ngettext("{0} app", "{0} apps", len(entries)).format(len(entries))
                if inst_n:
                    sub += " · " + _("{0} installed").format(inst_n)
                group = Adw.PreferencesGroup(
                    title=escape(_(ctitle)),
                    description=escape(f"{sub} · {_(cdesc)}"),
                )
                for is_inst, app in entries:
                    group.add(self.maprisma_row(app, data) if is_inst else self.available_row(app))
                box.append(group)
            if not shown:
                box.append(_status_page(_("No app matches") if words else _("No Maprisma apps found")))
            return

        if self._maprisma_tab == "updates":
            updating = [a for a in installed if self._maprisma_update(a)]
            if updating:
                group = Adw.PreferencesGroup(
                    title=escape(_("Update needed")),
                    description=escape(ngettext("{0} app", "{0} apps", len(updating)).format(len(updating))),
                )
                for app in updating:
                    group.add(self.maprisma_row(app, data))
                box.append(group)
            unknown = [app for app in unchecked if _match_app(app)]
            if unknown and not self.checking_releases:
                group = Adw.PreferencesGroup(title=escape(_("Could not check for updates")))
                for app in unknown:
                    reason = _("Version") + " · " + _("unknown") if not app.get("version") else _("no release")
                    if app.get("version") and app.get("release"):
                        reason = _("Could not check for updates")
                    row = Adw.ActionRow(title=escape(app["name"]), subtitle=escape(reason))
                    row.add_suffix(self._menu(lambda a=app: self.maprisma_menu(a, data)))
                    group.add(row)
                box.append(group)
            elif not updating:
                empty_msg = _("No app matches") if words else (
                    self._checking_text() if self.checking_releases else _("Everything is up to date")
                )
                box.append(_status_page(empty_msg))
            return

        if self._maprisma_tab == "new_install":
            if not available:
                box.append(_status_page(_("No app matches") if words else _("All Maprisma apps are installed")))
                return
            by_cat_new: dict[str, list[dict]] = {cid: [] for cid, _t, _d in MAPRISMA_CATEGORIES}
            for app in available:
                by_cat_new.setdefault(self._showcase_of(app)[0], []).append(app)
            for cid, ctitle, cdesc in MAPRISMA_CATEGORIES:
                items = by_cat_new.get(cid) or []
                if not items:
                    continue
                group = Adw.PreferencesGroup(
                    title=escape(_(ctitle)),
                    description=escape(_(cdesc)),
                )
                for app in items:
                    group.add(self.available_row(app))
                box.append(group)
            return

        if self._maprisma_tab == "installed":
            if not installed:
                box.append(_status_page(_("No app matches") if words else _("No Maprisma apps installed")))
                return
            group = Adw.PreferencesGroup(
                title=escape(_("Installed")),
                description=escape(ngettext("{0} app", "{0} apps", len(installed)).format(len(installed))),
            )
            for app in installed:
                group.add(self.maprisma_row(app, data))
            box.append(group)
            return

        if not words:
            box.append(self._build_maprisma_explainer())

        if not installed and not available:
            box.append(_status_page(_("No app matches") if words else _("No Maprisma apps found")))
            return
        if installed:
            group = Adw.PreferencesGroup(
                title=escape(_("Installed")),
                description=escape(ngettext("{0} app", "{0} apps", len(installed)).format(len(installed))))
            for app in installed:
                group.add(self.maprisma_row(app, data))
            box.append(group)
        if available:
            by_cat: dict[str, list[dict]] = {cid: [] for cid, _t, _d in MAPRISMA_CATEGORIES}
            for app in available:
                cat = self._showcase_of(app)[0]
                by_cat.setdefault(cat, []).append(app)
            for cid, ctitle, cdesc in MAPRISMA_CATEGORIES:
                items = by_cat.get(cid) or []
                if not items:
                    continue
                group = Adw.PreferencesGroup(
                    title=escape(_(ctitle)),
                    description=escape(_(cdesc)),
                )
                for app in items:
                    group.add(self.available_row(app))
                box.append(group)

    def maprisma_row(self, app: dict, data: dict) -> Adw.ExpanderRow:
        return self._build_expandable_card(app, installed=True, data=data)

    def available_row(self, app: dict) -> Adw.ExpanderRow:
        return self._build_expandable_card(app, installed=False)

    def _bar_plugin_for(self, app: dict) -> dict | None:
        """Find the installed Omarchy bar-widget plugin corresponding to a Maprisma app, if any."""
        mapping = {
            "maprisma": ("ubruckhaus.ai-agents-map",),
            "settings": ("ubruckhaus.settings-manager",),
            "launcher": ("ubruckhaus.simple-launcher-for-fools",),
            "theme": ("ubruckhaus.theme-manager",),
            "playground": ("ubruckhaus.ai-playground",),
            "chords": ("ubruckhaus.chords",),
            "radio": ("ubruckhaus.earth-radio-map",),
            "ai-monitor": ("ubruckhaus.ai-monitor",),
            "lights": ("ubruckhaus.lights", "ubruckhaus.hue-lights"),
            "narrator": ("ubruckhaus.simple-reader",),
            "video": ("ubruckhaus.video-trans",),
            "wlan": ("ubruckhaus.wlan-monitor",),
            "llm": ("ubruckhaus.llm-usage",),
            "bluetooth": ("ubruckhaus.bluetooth-monitor",),
            "mail": ("ubruckhaus.maprisma-mail",),
        }
        key = str(app.get("key") or "").casefold()
        candidates = mapping.get(key, ())
        if not candidates:
            return None
        for plugin in (self.app.data.get("plugins") or []):
            if not isinstance(plugin, dict) or not plugin.get("installed"):
                continue
            if plugin.get("id") in candidates and (
                "bar-widget" in (plugin.get("kinds") or ()) or plugin.get("isBarWidget")
            ):
                return plugin
        return None

    def _bar_icon_for(self, app: dict) -> dict | None:
        """Find a changeable Maprisma bar/tray icon item matching `app`, if any."""
        try:
            items = icons_core.list_changeable_bar_icons()
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(items, list):
            return None
        key = str(app.get("key") or "").casefold()
        name = str(app.get("name") or "").casefold()
        short = name.removeprefix("maprisma ").strip()
        for it in items:
            if not isinstance(it, dict):
                continue
            it_key = str(it.get("key") or "").casefold()
            it_name = str(it.get("name") or "").casefold()
            if "problem" in it_key:
                continue
            if (short and (it_name == short or it_name == name)) or (key and key in it_key):
                return it
        return None

    def _open_bar_icon_picker(self, item: dict) -> None:
        import pages_bar
        on_changed = (lambda: self.app.bar_view._load_maprisma_icons()) if getattr(self.app, "bar_view", None) else None
        pages_bar.open_icon_picker(self.app, item, on_changed=on_changed)

    def _maprisma_uninstall_action(self, app: dict, data: dict):
        settings = data.get("settings_program") or ""
        if app.get("how") == "appimage" and app.get("file"):
            return _("Uninstall…"), lambda: self.confirm_trash_appimage(app, "apps")
        if app.get("how") in ("tarball", "pacman") and settings and app.get("key") != "settings":
            return _("Uninstall in Maprisma Settings…"), lambda: self.open_maprisma_settings(settings)
        launcher = app.get("desktop") or ""
        if launcher and apps_core.trashable(launcher, [apps_core.USER_APPS]):
            return _("Remove from the app list…"), lambda: self.confirm_trash_launcher({**app, "path": launcher})
        return None

    def maprisma_menu(self, app: dict, data: dict) -> list:
        items = []
        if apps_core.open_argv(app):
            items.append((_("Open"), lambda: self.launch(apps_core.open_argv(app),
                                                         _("Starting {0}…").format(app["name"])), ()))
        actions = [a for a in (app.get("actions") or []) if apps_core.open_action_argv(app, a["id"])]
        if actions:
            items.append((_("App actions"), [
                (a["name"], lambda aid=a["id"], aname=a["name"]: self.launch(
                    apps_core.open_action_argv(app, aid),
                    _("Starting {0}…").format(aname)), ())
                for a in actions
            ], ("submenu",)))
        items.extend(self._shortcut_menu_items(app, actions, is_maprisma=True))
        tray_sub = []
        bar_plugin = self._bar_plugin_for(app)
        if bar_plugin is not None:
            for sec_key, sec_label in (
                ("left", _("Put in bar: Left")),
                ("centerBegin", _("Put in bar: Before the centre")),
                ("center", _("Put in bar: Centre")),
                ("centerEnd", _("Put in bar: After the centre")),
                ("right", _("Put in bar: Right")),
            ):
                tray_sub.append((sec_label, lambda pl=bar_plugin, s=sec_key: self.app.act_put(pl, s), ()))
            if bar_plugin.get("places"):
                tray_sub.append((_("Take out of the bar"), lambda pl=bar_plugin: self.app.act_take_out(pl), ("error",)))
            tray_sub.append(None)
        tray_bin = apps_core.tray_binary_for(app)
        if tray_bin:
            tray_sub.append((_("Show in tray bar"), lambda tb=tray_bin: self.launch(
                [tb], _("Starting {0} tray…").format(app["name"])), ()))
        bar_icon_item = self._bar_icon_for(app)
        if bar_icon_item is not None:
            tray_sub.append((_("Choose bar icon…"), lambda it=bar_icon_item: self._open_bar_icon_picker(it), ()))
        tray_sub.append((_("Open Bar settings"), lambda: self.app.show_page("bar", return_to="apps"), ()))
        items.append((_("Tray & bar"), tray_sub, ("submenu",)))
        items.append((_("Details…"), lambda: self.maprisma_details(app), ()))
        if app.get("folder"):
            items.append((_("Show folder"), lambda: self.app.open_folder(app["folder"]), ()))
        if self._maprisma_update(app):
            action = self.update_action(app)
            if action:
                items.append(action)
            release = self._release_of(app)
            if release and release.get("page") and (not action or action[0] != _("Release page")):
                items.append((_("Release page"), lambda: self.app.open_uri(release["page"]), ()))
        url = _github(app.get("repo", ""))
        if url:
            items.append((_("Open on GitHub"), lambda u=url: self.app.open_uri(u), ()))
        if app.get("how") == "appimage" and app.get("older"):
            items.append((_("Remove older copies…"), lambda: self.confirm_trash_older(app, "apps"), ()))
        uninstall_cb = self._maprisma_uninstall_action(app, data)
        if uninstall_cb is not None:
            items.append((uninstall_cb[0], uninstall_cb[1], ("error",)))
        return items

    def update_action(self, app: dict):
        """Keep application updates in this window. Packages belong to Omarchy."""
        if app.get("how") == "pacman":
            return _("Update the system…"), lambda: self.confirm_update_all("pacman"), ()
        if (app.get("how") in ("appimage", "tarball") and self._maprisma_update(app)
                and apps_core.reviewed_image(app.get("repo", ""))):
            return _("Update"), lambda: self.confirm_update(app), ()
        release = self._release_of(app)
        if release and release.get("page"):
            return _("Release page"), lambda: self.app.open_uri(release["page"]), ()
        return None

    def confirm_update(self, app):
        version = self._maprisma_update(app)
        image = apps_core.reviewed_image(app.get("repo", ""))
        if not version or not image:
            self.app.toast(_("Installation changed. Check for updates again."))
            return
        body = _("Update available: {0} → {1}").format(app["version"], version)
        body += "\n\n" + _("Download and verify {0}, then replace the installed app. "
                            "The previous version will be saved.").format(format_bytes(image["size"]))
        self.confirm(_("Update {0}?").format(app["name"]), body, _("Update"),
                     lambda: self.run_update(app, version))

    def run_update(self, app, version):
        if self.app.busy:
            self.app.toast(_("Wait until the running task is done."))
            return
        self.updating_app = self.app.busy = True
        cancel = threading.Event()
        title = _("Updating {0}…").format(app["name"])
        dialog = Adw.AlertDialog(heading=title, body=_("Downloading…"), can_close=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        bar = Gtk.ProgressBar()
        stop = Gtk.Button(label=_("Cancel"), halign=Gtk.Align.CENTER)
        stop.connect("clicked", lambda *_: (cancel.set(), stop.set_sensitive(False)))
        box.append(bar)
        box.append(stop)
        dialog.set_extra_child(box)
        dialog.present(self.app.window)

        def display(text, fraction):
            dialog.set_body(text)
            bar.set_visible(fraction is not None)
            bar.set_fraction(fraction or 0)
            stop.set_sensitive(not cancel.is_set() and fraction != 1)
            return False

        decision = threading.Event()

        def request_stop():
            if cancel.is_set():
                return False
            display(_("Save your work first. Settings Manager will stop {0}, force it to quit "
                      "if needed, then restart it after the update.").format(app["name"]), None)
            approve = Gtk.Button(label=_("Stop and update"))
            approve.add_css_class("destructive-action")

            def accept(_button):
                if not cancel.is_set():
                    box.remove(approve)
                    stop.set_sensitive(False)
                    dialog.set_body(_("Stopping {0}…").format(app["name"]))
                    decision.set()

            approve.connect("clicked", accept)
            box.insert_child_after(approve, bar)
            stop.grab_focus()
            return False

        def confirm_stop():
            GLib.idle_add(request_stop)
            while not decision.wait(0.1):
                if cancel.is_set():
                    return False
            return not cancel.is_set()

        def work():
            try:
                return app_updates.install(app, lambda t, f: GLib.idle_add(display, t, f), cancel,
                                           confirm_stop=confirm_stop)
            except app_updates.Cancelled:
                return None
            except app_updates.RestartFailed as warning:
                return warning

        def done(result):
            self.updating_app = self.app.busy = False
            self.app.set_busy(False)
            dialog.set_extra_child(None)
            dialog.set_can_close(True)
            if result is None:
                dialog.force_close()
            else:
                if isinstance(result, dict):
                    dialog.set_heading(_("Update failed"))
                    dialog.set_body(result.get("error") or _("Update failed"))
                else:
                    dialog.set_heading(_("{0} updated to {1}.").format(app["name"], version))
                    warning = isinstance(result, app_updates.RestartFailed)
                    body = _("Previous version saved in {0}.").format(result.backup if warning else result)
                    dialog.set_body(str(result) + "\n\n" + body if warning else body)
                dialog.add_response("close", _("Close"))
                dialog.set_close_response("close")
                dialog.set_default_response("close")
                self.refresh_installed_views()
            if self.app.updates.pending:
                self.app.updates.resume()

        self.app.set_busy(True)
        run_async(self.app, work, done)

    def open_maprisma_settings(self, program: str) -> None:
        self._refresh_on_focus = True
        self.launch(apps_core.maprisma_settings_argv(program), _("Opening Maprisma Settings…"))

    def maprisma_details(self, app: dict) -> None:
        release = self._release_of(app)
        if release:
            latest = release["tag"]
        else:
            latest = _("not checked") if app.get("release") else _("no release")
        # A pinned app names the release reviewed with this version, not GitHub's current "latest".
        release_label = _("Reviewed release") if (release or {}).get("pinned") else _("Latest release")
        facts = [
            (_("Installed as"), _(HOW_NAMES.get(app.get("how"), "launcher only"))),
            (_("Version"), app.get("version") or _("unknown")),
            (release_label, latest),
            (_("GitHub"), _github(app["repo"]) if app.get("repo") else ""),
            (_("Folder"), app.get("folder") or ""),
            (_("Program"), app.get("program") or ""),
            (_("Desktop file"), app.get("desktop") or ""),
            (_("Running now"), _("yes") if app.get("running") else _("no")),
        ]
        for old in app.get("older") or []:
            facts.append((_("Older copy"), f"{old['file']} ({format_bytes(old.get('size', 0))})"))
        self.show_facts(app["name"], [(k, v) for k, v in facts if v])

    def confirm_install(self, app: dict) -> None:
        command = apps_core.install_command(app.get("repo", ""))
        release = release_pins.pinned_release(app.get("repo", ""))
        if command is None or release is None:
            self.app.toast(_("{0} can't be installed from here: the file is already in ~/Applications, or this "
                             "version of Settings Manager has no reviewed release of it for this "
                             "computer.").format(app["name"]))
            return
        image = release["appimage"]
        body = _("Downloads {0} ({1}) from the GitHub release {2} into ~/Applications. A terminal shows the "
                 "download; the file is checked against the SHA-256 reviewed with this version of Settings "
                 "Manager and never replaces another file. Newer releases come with a Settings Manager update "
                 "or through Maprisma Launcher. Open it from here or from Maprisma Launcher afterwards.").format(
            image["name"], format_bytes(image["size"]), release["tag"])
        self.confirm(_("Install {0}?").format(app["name"]), body, _("Install"),
                     lambda: self.terminal(command, _("A terminal installs {0}.").format(app["name"])))

    # ===== System apps =======================================================================

    def _all_system_apps(self) -> list[dict]:
        data = self.data.get("system_apps") or {}
        return [a for source in apps_core.SOURCES for a in data.get("sections", {}).get(source, [])]

    def _source_package_updates(self, source: str) -> int:
        """Package updates belonging specifically to `source` ('pacman' or 'aur')."""
        if not self.updates or source not in ("pacman", "aur"):
            return 0
        return len(self.updates.get(source) or {})

    def _package_updates(self) -> int:
        """Every package with an update, also those without a launcher (libraries, tools)."""
        if not self.updates:
            return 0
        return len({*(self.updates.get("pacman") or {}), *(self.updates.get("aur") or {})})

    def _unchecked_sources(self) -> list[str]:
        sections = (self.data.get("system_apps") or {}).get("sections", {})
        tools = (("pacman", "checkupdates (pacman-contrib)"), ("aur", "yay / paru"), ("flatpak", "Flatpak"))
        return [name for key, name in tools if self.updates.get(key) is None and sections.get(key)]

    def _updates_incomplete(self) -> bool:
        if not self.updates:
            return False
        return bool(self.updates.get("errors") or self._unchecked_sources()) or all(
            self.updates.get(k) is None for k in ("pacman", "aur", "flatpak")
        )

    def _update_of(self, app: dict) -> tuple | None:
        """(installed, available) when an update is known for the app and the app isn't at that
        version already (the list may be newer than the last check)."""
        if not self.updates:
            return None
        source = app.get("source")
        if source in ("pacman", "aur"):
            pair = (self.updates.get("aur") or {}).get(app.get("package")) if source == "aur" else None
            pair = pair or (self.updates.get("pacman") or {}).get(app.get("package"))
            if pair and app.get("version") and app["version"] == pair[1]:
                return None
            return pair
        if source == "flatpak":
            new = (self.updates.get("flatpak") or {}).get(app.get("flatpak"))
            if new is None or (new and app.get("version") == new):
                return None
            return (app.get("version") or "?", new or "?")
        return None

    def _on_sys_tab(self, tab_id: str, btn: Gtk.ToggleButton) -> None:
        if not btn.get_active():
            if self._sys_tab == tab_id:
                btn.set_active(True)
            return
        self._sys_tab = tab_id
        for tid, other in self._sys_tab_buttons.items():
            if tid != tab_id and other.get_active():
                other.set_active(False)
        self.render("system_apps")

    def _update_sys_tab_counts(self) -> None:
        if not self._sys_tab_buttons:
            return
        all_apps = self._all_system_apps()
        updates = self.app.updates.counts["system_apps"]
        running = sum(1 for a in all_apps if a.get("running"))
        autostart = sum(1 for a in all_apps if a.get("autostart"))
        labels = {
            "all": f"{_('All')} ({len(all_apps)})",
            "categories": _("Categories"),
            "updates": f"{_('Update needed')} ({updates})" if updates else _("Update needed"),
            "running": f"{_('Running')} ({running})" if running else _("Running"),
            "autostart": f"{_('Starts at login')} ({autostart})" if autostart else _("Starts at login"),
        }
        for tid, text in labels.items():
            btn = self._sys_tab_buttons.get(tid)
            if btn is not None:
                btn.set_label(text)

    def render_system(self) -> None:
        box = self.lists["system_apps"]
        data = self.data.get("system_apps")
        if data is None:
            return
        clear(box)
        self._set_update_status()
        self._update_sys_tab_counts()
        words = self._query("system_apps")
        shown = 0
        if self._sys_tab in ("categories", "updates", "running", "autostart"):
            card_group = Adw.PreferencesGroup()
            for source in apps_core.SOURCES:
                members = [a for a in data.get("sections", {}).get(source, [])
                           if self._matches(words, a["name"], a.get("package"), a.get("flatpak"), a.get("id"),
                                            a.get("comment"), a.get("url"), a.get("file"), _(SECTION_TITLES[source]))]
                if self._sys_tab == "updates":
                    members = [a for a in members if self._update_of(a)]
                elif self._sys_tab == "running":
                    members = [a for a in members if a.get("running")]
                elif self._sys_tab == "autostart":
                    members = [a for a in members if a.get("autostart")]
                pkg_updates = self._source_package_updates(source) if self._sys_tab in ("categories", "updates") else 0
                # Libraries and command-line packages have no launcher. Still show what the
                # system update includes, and let users filter by package name.
                extra = []
                if self._sys_tab == "updates" and pkg_updates:
                    packages = (self.updates or {}).get(source) or {}
                    listed = {app.get("package") for app in members}
                    extra = [(pkg, pair) for pkg, pair in sorted(packages.items())
                             if pkg not in listed and self._matches(words, pkg, *pair)]
                if not members and not extra:
                    continue
                shown += len(members) + len(extra)
                pending = [a for a in members if self._update_of(a)]
                if extra:
                    count = len(extra) + len(members)
                    desc = ngettext("{0} package update", "{0} package updates", count).format(count)
                else:
                    desc = ngettext("{0} app", "{0} apps", len(members)).format(len(members))
                    if pending:
                        desc += " · " + ngettext("{0} update", "{0} updates", len(pending)).format(len(pending))
                    elif pkg_updates:
                        desc += " · " + ngettext("{0} package update", "{0} package updates", pkg_updates).format(pkg_updates)
                expander = Adw.ExpanderRow(
                    title=escape(_(SECTION_TITLES[source])),
                    subtitle=escape(desc),
                    expanded=True,
                )
                if apps_core.update_command(source) and (pending or pkg_updates):
                    button = Gtk.Button(label=_("Update all"), valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
                    button.connect("clicked", lambda *_a, s=source: self.confirm_update_all(s))
                    expander.add_suffix(button)
                for app in members:
                    expander.add_row(self.system_row(app))
                if extra:
                    # A single selectable text block scales to large rolling-release updates.
                    text = "\n".join(f"{pkg}   {old} → {new}" for pkg, (old, new) in extra)
                    lines = label(text, ("sm-log",), wrap=True, selectable=True)
                    lines.set_margin_start(14)
                    lines.set_margin_end(14)
                    lines.set_margin_top(10)
                    lines.set_margin_bottom(10)
                    expander.add_row(lines)
                card_group.add(expander)
            if shown:
                box.append(card_group)
            else:
                if words:
                    empty_msg = _("No app matches")
                elif self._sys_tab == "running":
                    empty_msg = _("No apps running")
                elif self._sys_tab == "autostart":
                    empty_msg = _("No startup apps")
                elif self._sys_tab == "updates":
                    if self.checking_updates:
                        empty_msg = _("Checking for updates…")
                    elif self._updates_incomplete():
                        empty_msg = _("Could not check for updates")
                    elif self.updates is not None:
                        empty_msg = _("Everything is up to date")
                    else:
                        empty_msg = _("Updates have not been checked yet")
                else:
                    empty_msg = _("No installed apps found")
                box.append(_status_page(empty_msg))
            return

        for source in apps_core.SOURCES:
            members = [a for a in data.get("sections", {}).get(source, [])
                       if self._matches(words, a["name"], a.get("package"), a.get("flatpak"), a.get("id"),
                                        a.get("comment"), a.get("url"), a.get("file"), _(SECTION_TITLES[source]))]
            if not members:
                continue
            shown += len(members)
            pending = [a for a in members if self._update_of(a)]
            pkg_updates = self._source_package_updates(source)
            desc = ngettext("{0} app", "{0} apps", len(members)).format(len(members))
            if pending:
                desc += " · " + ngettext("{0} update", "{0} updates", len(pending)).format(len(pending))
            elif pkg_updates:
                desc += " · " + ngettext("{0} package update", "{0} package updates", pkg_updates).format(pkg_updates)
            group = Adw.PreferencesGroup(title=escape(_(SECTION_TITLES[source])),
                                         description=escape(desc + " · " + _(SECTION_NOTES[source])))
            if apps_core.update_command(source) and (pending or pkg_updates):
                button = Gtk.Button(label=_("Update all"), valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
                button.connect("clicked", lambda *_a, s=source: self.confirm_update_all(s))
                group.set_header_suffix(button)
            for app in members:
                group.add(self.system_row(app))
            box.append(group)
        if not shown:
            box.append(_status_page(_("No app matches") if words else _("No installed apps found")))

    def system_update_action(self, app):
        if app["source"] == "flatpak":
            return _("Update…"), lambda: self.confirm_flatpak_update(app), ()
        return _("Update the system…"), lambda: self.confirm_update_all(app["source"]), ()

    def system_row(self, app: dict) -> Adw.ActionRow:
        parts = []
        if app.get("version"):
            parts.append(app["version"])
        if app.get("package") and app["package"].casefold() != app["name"].casefold():
            parts.append(app["package"])
        if app.get("flatpak"):
            parts.append(app["flatpak"])
        if app["source"] == "webapp":
            parts.append(_("Omarchy web app") if app.get("kind") == "omarchy" else _("browser web app"))
            if app.get("url"):
                parts.append(app["url"])
        if app["source"] == "local":
            parts.append(_("terminal app") if app.get("kind") == "tui" else
                         _("system launcher") if app.get("kind") == "system" else _("launcher"))
        if app.get("older"):
            parts.append(ngettext("{0} older copy", "{0} older copies", len(app["older"])).format(len(app["older"])))
        if app.get("source") == "appimage" and app.get("file") and not app.get("id"):
            parts.append(os.path.basename(app["file"]))
        row = Adw.ActionRow(title=escape(app["name"]), subtitle=escape(" · ".join(parts)), activatable=True)
        row.set_title_lines(1)
        row.set_subtitle_lines(1)
        row.add_prefix(self.icon(app.get("icon") or ""))
        update = self._update_of(app)
        if update:
            action, callback, _css = self.system_update_action(app)
            details = [text for key, text in (("running", _("running")), ("autostart", _("at login"))) if app.get(key)]
            mark_update(row, " → ".join(update), update_button(callback, hint=action), extra=" · ".join(details))
        else:
            if app.get("running"):
                row.add_suffix(_pill(_("running"), "sm-pill-dim", _("Running now")))
            if app.get("autostart"):
                row.add_suffix(_pill(_("at login"), "sm-pill-dim", _("Starts at login")))
        sc_chip = self._shortcut_chip(self._shortcuts_for(app), compact=bool(update))
        if sc_chip is not None:
            row.add_suffix(sc_chip)
        row.add_suffix(self._menu(lambda: self.system_menu(app)))
        row.connect("activated", lambda *_a: self.system_details(app))
        return row

    def on_shortcuts_changed(self) -> None:
        if self.data.get("apps") is not None:
            self.render("apps")
        if self.data.get("system_apps") is not None:
            self.render("system_apps")

    def _shortcuts_for(self, app: dict, *, is_maprisma: bool = False) -> list[dict]:
        shortcuts_pages = getattr(self.app, "shortcuts_pages", None)
        snap = getattr(shortcuts_pages, "snapshot", None) if shortcuts_pages is not None else None
        if snap is None:
            return []
        return shortcuts_core.shortcuts_for_app(snap.items, app, is_maprisma=is_maprisma)

    def _shortcut_chip(self, app_shortcuts: list[dict], *, compact=False) -> Gtk.Button | None:
        if not app_shortcuts:
            return None
        shortcuts_pages = getattr(self.app, "shortcuts_pages", None)
        snap = getattr(shortcuts_pages, "snapshot", None) if shortcuts_pages is not None else None
        kmap = snap.keycode_map if snap is not None else None
        first = app_shortcuts[0]
        primary_lbl = shortcuts_core.combo_label(first["combo"], kmap)
        text = f"{primary_lbl} +{len(app_shortcuts) - 1}" if len(app_shortcuts) > 1 else primary_lbl
        all_labels = ", ".join(shortcuts_core.combo_label(it["combo"], kmap) for it in app_shortcuts)
        btn = Gtk.Button(
            label=text,
            valign=Gtk.Align.CENTER,
            css_classes=["flat", "sm-sc-cap"],
            tooltip_text=_("Shortcut: {0} (click to edit)").format(all_labels),
        )
        if compact:
            set_symbol(btn, "input-keyboard-symbolic", btn.get_tooltip_text())
        btn.connect("clicked", lambda *_a, it=first: self._edit_shortcut(it))
        return btn

    def _can_bind_shortcut(self, app: dict) -> bool:
        return bool(app.get("id") or app.get("path") or app.get("desktop") or app.get("file") or app.get("program"))

    def _add_shortcut(self, app: dict, action_id: str = "") -> None:
        shortcuts_pages = getattr(self.app, "shortcuts_pages", None)
        if shortcuts_pages is not None:
            shortcuts_pages.open_add_for_app(app, action_id=action_id)

    def _edit_shortcut(self, item: dict) -> None:
        shortcuts_pages = getattr(self.app, "shortcuts_pages", None)
        if shortcuts_pages is not None:
            shortcuts_pages.open_edit_item(item)

    def _reset_or_remove_shortcut(self, item: dict) -> None:
        shortcuts_pages = getattr(self.app, "shortcuts_pages", None)
        if shortcuts_pages is not None:
            shortcuts_pages.reset_or_remove_item(item)

    def _shortcut_menu_item(self, app: dict, actions: list[dict], *, another: bool = False):
        if actions:
            sub = [
                (_("Open {0}").format(app["name"]), lambda: self._add_shortcut(app), ()),
                None,
                *[
                    (a["name"], lambda aid=a["id"]: self._add_shortcut(app, aid), ())
                    for a in actions
                ],
            ]
            return (_("Add another shortcut") if another else _("Add shortcut"), sub, ("submenu",))
        return (_("Add another shortcut…") if another else _("Add shortcut…"), lambda: self._add_shortcut(app), ())

    def _shortcut_menu_items(self, app: dict, actions: list[dict], *, is_maprisma: bool = False) -> list:
        out = []
        app_shortcuts = self._shortcuts_for(app, is_maprisma=is_maprisma)
        if app_shortcuts:
            first = app_shortcuts[0]
            etype = str(first.get("entry_type") or "")
            out.append((_("Edit shortcut…"), lambda it=first: self._edit_shortcut(it), ()))
            reset_label = (
                _("Reset shortcut")
                if etype == "override"
                else (_("Remove shortcut") if etype == "custom" else _("Disable shortcut"))
            )
            out.append((reset_label, lambda it=first: self._reset_or_remove_shortcut(it), ()))
            if self._can_bind_shortcut(app):
                out.append(self._shortcut_menu_item(app, actions, another=True))
        elif self._can_bind_shortcut(app):
            out.append(self._shortcut_menu_item(app, actions, another=False))
        return out

    def system_menu(self, app: dict) -> list:
        items = []
        if apps_core.open_argv(app):
            items.append((_("Open"), lambda: self.launch(apps_core.open_argv(app),
                                                         _("Starting {0}…").format(app["name"])), ()))
        actions = [a for a in (app.get("actions") or []) if apps_core.open_action_argv(app, a["id"])]
        if actions:
            items.append((_("App actions"), [
                (a["name"], lambda aid=a["id"], aname=a["name"]: self.launch(
                    apps_core.open_action_argv(app, aid),
                    _("Starting {0}…").format(aname)), ())
                for a in actions
            ], ("submenu",)))
        items.extend(self._shortcut_menu_items(app, actions, is_maprisma=False))
        items.append((_("Details…"), lambda: self.system_details(app), ()))
        if self._update_of(app):
            items.append(self.system_update_action(app))
        if app.get("id") and app.get("path") and system_core.valid_desktop_id(app["id"]):
            if app.get("autostart"):
                items.append((_("Don't start at login"), lambda: self.set_autostart(app, False), ()))
            elif app["source"] != "webapp":
                items.append((_("Start at login"), lambda: self.set_autostart(app, True), ()))
        if app.get("url"):
            items.append((_("Open website"), lambda: self.app.open_uri(app["url"]), ()))
        folder = os.path.dirname(app.get("file") or app.get("path") or "")
        if folder:
            items.append((_("Show folder"), lambda: self.app.open_folder(folder), ()))
        if app.get("path"):
            items.append((_("Copy desktop file path"), lambda: self.copy(app["path"]), ()))
        if app["source"] == "appimage" and app.get("older"):
            items.append((_("Remove older copies…"), lambda: self.confirm_trash_older(app, "system_apps"), ()))
        remove = self.remove_action(app)
        if remove is not None:
            items.append((remove[0], remove[1], ("error",)))
        return items

    def remove_action(self, app: dict):
        source = app["source"]
        if apps_core.uninstall_command(app) is not None:
            return _("Uninstall…"), lambda: self.confirm_uninstall(app)
        if source == "appimage" and app.get("file"):
            return _("Uninstall…"), lambda: self.confirm_trash_appimage(app, "system_apps")
        if source == "local" and app.get("kind") == "app" and \
                apps_core.trashable(app.get("path", ""), [apps_core.USER_APPS]):
            return _("Remove from the app list…"), lambda: self.confirm_trash_launcher(app)
        return None

    def system_details(self, app: dict) -> None:
        facts = [
            (_("Comes from"), _(SECTION_TITLES.get(app["source"], "Local apps"))),
            (_("Version"), app.get("version") or ""),
            (_("Package"), app.get("package") or ""),
            (_("Flatpak id"), app.get("flatpak") or ""),
            (_("Website"), app.get("url") or ""),
            (_("File"), app.get("file") or ""),
            (_("Size"), format_bytes(app["size"]) if app.get("size") else ""),
            (_("Desktop file"), (app.get("path") or "") + (" " + _("(a link)") if app.get("link") else "")),
            (_("Command"), app.get("exec") or ""),
            (_("Running now"), _("yes") if app.get("running") else _("no")),
            (_("Starts at login"), _("yes") if app.get("autostart") else _("no")),
        ]
        update = self._update_of(app)
        if update:
            facts.insert(2, (_("Update available"), f"{update[0]} → {update[1]}"))
        for old in app.get("older") or []:
            facts.append((_("Older copy"), f"{old['file']} ({format_bytes(old.get('size', 0))})"))
        if app.get("kind") == "browser":
            facts.append((_("Remove"), _("A browser's web app is removed in the browser that made it.")))
        facts = [(k, v) for k, v in facts if v]
        if app["source"] not in ("pacman", "aur", "flatpak"):
            self.show_facts(app["name"], facts, application=True)
            return

        def done(result):
            more = result.get("facts") if isinstance(result, dict) else None
            if more:
                facts.append(("", ""))
                facts.extend(more)
            elif isinstance(result, dict) and result.get("error"):
                facts.append((_("Package details"), result["error"]))
            self.show_facts(app["name"], facts, application=True)

        run_async(self.app, lambda: apps_core.package_info(app), done, busy_text=_("Reading the package details…"))

    def confirm_update_all(self, source: str) -> None:
        command = apps_core.update_command(source)
        if command is None:
            return
        if source in ("pacman", "aur"):
            body = _("Opens a terminal with omarchy-update, Omarchy's own update: it updates the whole system "
                     "(packages, AUR packages and Omarchy itself) after a snapshot, and asks for your password "
                     "there. Arch doesn't support updating single packages.")
        else:
            body = _("Opens a terminal with flatpak update; it shows what it will update and asks before it starts.")
        self.confirm(_("Update all?"), body, _("Update all"),
                     lambda: self.terminal(command, _("A terminal runs the update.")))

    def confirm_flatpak_update(self, app: dict) -> None:
        command = apps_core.update_command("flatpak", app.get("flatpak", ""))
        if command is None:
            return
        body = _("Opens a terminal with flatpak update {0}; it shows what it will update and asks before it "
                 "starts.").format(app["flatpak"])
        self.confirm(_("Update {0}?").format(app["name"]), body, _("Update"),
                     lambda: self.terminal(command, _("A terminal updates {0}.").format(app["name"])))

    def confirm_uninstall(self, app: dict) -> None:
        command = apps_core.uninstall_command(app)
        if command is None:
            return
        source = app["source"]
        if source in ("pacman", "aur"):
            package = app["package"]

            def ready(needed):
                others = [a["name"] for a in self._all_system_apps()
                          if a.get("package") == package and a.get("key") != app.get("key")]
                body = _("Opens a terminal with omarchy-pkg-drop {0}: pacman removes the package with the "
                         "dependencies nothing else needs (pacman -Rns), and asks for your password there.").format(package)
                if others:
                    body += "\n\n" + _("These apps of the same package go too: {0}").format(", ".join(others[:12]))
                if isinstance(needed, list) and needed:
                    body += "\n\n" + _("Careful: {0} needs it, so pacman will refuse.").format(", ".join(needed[:12]))
                self.confirm(_("Uninstall {0}?").format(app["name"]), body, _("Uninstall"),
                             lambda: self.terminal(command, _("A terminal removes {0}.").format(app["name"])),
                             destructive=True)

            run_async(self.app, lambda: apps_core.required_by(package), ready,
                      busy_text=_("Reading the package details…"))
            return
        if source == "flatpak":
            body = _("Opens a terminal with flatpak uninstall {0}; it asks before it removes the app. Its data in "
                     "~/.var/app stays.").format(app["flatpak"])
        elif source == "webapp":
            body = _("Opens a terminal with omarchy-webapp-remove: the launcher and its icon are removed. The "
                     "website and your browser's data for it stay.")
        else:
            body = _("Opens a terminal with omarchy-tui-remove: the launcher and its icon are removed. The program "
                     "it starts stays installed.")
        self.confirm(_("Uninstall {0}?").format(app["name"]), body, _("Uninstall"),
                     lambda: self.terminal(command, _("A terminal removes {0}.").format(app["name"])),
                     destructive=True)

    def confirm_trash_appimage(self, app: dict, key: str) -> None:
        files = [app["file"], *[o["path"] for o in app.get("older") or []]]
        launcher = app.get("desktop") or (app.get("path") if app.get("source") == "appimage" else "")
        if launcher and not app.get("link") and apps_core.trashable(launcher, [apps_core.USER_APPS]):
            files.append(launcher)
        files = [f for f in files if apps_core.trashable(f, [*apps_core.APPIMAGE_DIRS, apps_core.USER_APPS])]
        if not files:
            self.app.toast(_("Nothing to remove: the files are links or not in ~/Applications."))
            return
        body = _("These files go to the trash (you can restore them from there):") + "\n" + \
            "\n".join(os.path.basename(f) for f in files[:15])
        if len(files) > 15:
            body += "\n" + _("… and {0} more").format(len(files) - 15)
        body += "\n\n" + _("Settings it keeps elsewhere stay.")
        self.confirm(_("Uninstall {0}?").format(app["name"]), body, _("Move to trash"),
                     lambda: self.trash(files, key, _("{0} is in the trash.").format(app["name"])), destructive=True)

    def confirm_trash_older(self, app: dict, key: str) -> None:
        kept = [o for o in app.get("older") or [] if apps_core.trashable(o["path"], apps_core.APPIMAGE_DIRS)]
        files = [o["path"] for o in kept]
        if not files:
            return
        size = sum(o.get("size", 0) for o in kept)
        body = _("These copies of {0} go to the trash ({1}); the one in use stays:").format(
            app["name"], format_bytes(size)) + "\n" + "\n".join(os.path.basename(f) for f in files[:15])
        if len(files) > 15:
            body += "\n" + _("… and {0} more").format(len(files) - 15)
        self.confirm(_("Remove older copies?"), body, _("Move to trash"),
                     lambda: self.trash(files, key, _("The older copies are in the trash.")), destructive=True)

    def confirm_trash_launcher(self, app: dict) -> None:
        body = _("Only the launcher {0} goes to the trash: the app disappears from the app menu, the program it "
                 "starts stays where it is.").format(app["path"])
        self.confirm(_("Remove {0} from the app list?").format(app["name"]), body, _("Move to trash"),
                     lambda: self.trash([app["path"]], "system_apps", _("{0} is in the trash.").format(app["name"]),
                                        launcher=True), destructive=True)

    # --- actions -----------------------------------------------------------------------------

    def launch(self, argv, busy: str) -> None:
        def done(result):
            ok, err = _pair(result)
            if not ok:
                self.app.toast(_("It didn't start: {0}").format(err))

        run_async(self.app, lambda: apps_core.launch(argv), done, busy_text=busy)

    def terminal(self, command, done_text: str) -> None:
        self._invalidate_updates()

        def done(result):
            ok, err = _pair(result)
            if ok:
                self._refresh_on_focus = True
            self.app.toast(done_text + " " + _("Refresh the page when it is done.") if ok
                           else _("The terminal didn't open: {0}").format(err))

        if command[:2] == ["flatpak", "update"]:
            run_async(self.app, lambda: self._flatpak_update(command), done)
        else:
            run_async(self.app, lambda: apps_core.run_in_terminal(command), done)

    def _flatpak_update(self, command):
        before = apps_core.flatpak_deployments(command[-1] if "--" in command else "")
        if not before:
            return apps_core.run_in_terminal(command)
        # A detached terminal can lose focus before the update completes. Remove a
        # private empty directory as a completion signal, even for partial updates.
        marker = tempfile.TemporaryDirectory(prefix="settings-flatpak-")
        script = 'marker=$1; shift; "$@"; code=$?; rmdir -- "$marker" 2>/dev/null; exit "$code"'
        result = apps_core.run_in_terminal(["bash", "-c", script, "flatpak-update", marker.name, *command])
        if not result[0]:
            marker.cleanup()
            return result
        deadline = time.monotonic() + 3600

        def finished():
            if not os.path.exists(marker.name):
                marker.cleanup()
                self._invalidate_updates()
                self.refresh_installed_views()
                run_async(self.app, lambda: apps_core.flatpak_restarts(before),
                          lambda pending: self._offer_flatpak_restart(before, pending))
                return False
            if time.monotonic() >= deadline:
                marker.cleanup()
                return False
            return True

        GLib.timeout_add_seconds(1, finished)
        return result

    def _offer_flatpak_restart(self, before, pending):
        if not pending or "error" in pending:
            return
        names = ", ".join(sorted({ref.split("/")[0] for ref in pending.values()}))

        def done(result):
            self.updating_app = self.app.busy = False
            self.app.set_busy(False)
            ok, error = _pair(result)
            if not ok:
                self.app.show_output(_("Restart"), error)
            self.refresh_installed_views()
            if self.app.updates.pending:
                self.app.updates.resume()

        def restart():
            if self.app.busy:
                self.app.toast(_("Wait until the running task is done."))
                return
            self.updating_app = self.app.busy = True
            self.app.set_busy(True, _("Restarting {0}…").format(names))
            run_async(self.app, lambda: apps_core.restart_flatpaks(before, pending), done)

        self.confirm(_("Restart {0}?").format(names),
                     _("Save your work first. This will force the updated apps to quit and reopen them."),
                     _("Restart"), restart, destructive=True)

    def on_window_active(self) -> None:
        if not self._refresh_on_focus:
            return
        self._refresh_on_focus = False
        self.refresh_installed_views()

    def refresh_installed_views(self) -> None:
        for key in ("apps", "system_apps"):
            if key in self.app.loaded_pages:
                self.refresh(key)

    def trash(self, files: list[str], key: str, done_text: str, launcher: bool = False) -> None:
        def work():
            if launcher:
                return apps_core.trash(files, [apps_core.USER_APPS])
            return apps_core.trash(files, [*apps_core.APPIMAGE_DIRS, apps_core.USER_APPS])

        def done(result):
            ok, err = _pair(result)
            self.app.toast(done_text if ok else _("Not moved to the trash: {0}").format(err))
            self.refresh(key)

        run_async(self.app, work, done, busy_text=_("Moving to the trash…"))

    def set_autostart(self, app: dict, on: bool) -> None:
        desktop_id = app["id"]

        def work():
            if not on:
                return system_core.remove_autostart(desktop_id)
            result = system_core.add_autostart(desktop_id)
            if result == (False, "already in autostart"):     # switched off there (Hidden=true): on again
                return system_core.toggle_autostart(desktop_id, True)
            return result

        def done(result):
            ok, err = _pair(result)
            if ok:
                text = _("{0} starts at login.") if on else _("{0} no longer starts at login.")
                self.app.toast(text.format(app["name"]))
            else:
                self.app.toast(_("That didn't work: {0}").format(err))
            self.refresh("system_apps")

        run_async(self.app, work, done)

    def copy(self, text: str) -> None:
        if copy_to_clipboard(text):
            self.app.toast(_("Copied"))

    # --- dialogs and widgets -----------------------------------------------------------------

    def confirm(self, heading: str, body: str, action: str, run, destructive: bool = False) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("go", action)
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                       else Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: run() if response == "go" else None)
        dialog.present(self.app.window)

    def show_facts(self, heading: str, facts: list, *, application=False) -> None:
        dialog = Adw.AlertDialog(heading=heading)
        grid = Gtk.Grid(column_spacing=14, row_spacing=6)
        for i, (key, value) in enumerate(facts):
            if not key and not value:
                grid.attach(Gtk.Separator(margin_top=4, margin_bottom=4), 0, i, 2, 1)
                continue
            name = label(key, ("sm-dim",))
            name.set_valign(Gtk.Align.START)
            grid.attach(name, 0, i, 1, 1)
            text = label(str(value), wrap=True, selectable=True)
            text.set_hexpand(True)
            text.set_max_width_chars(60)
            grid.attach(text, 1, i, 1, 1)
        box = Gtk.ScrolledWindow(min_content_height=160, max_content_height=420, propagate_natural_height=True,
                                 hscrollbar_policy=Gtk.PolicyType.NEVER)
        box.set_child(grid)
        dialog.set_extra_child(box)
        if application:
            dialog.add_response("startup", _("Startup applications"))
            dialog.add_response("defaults", _("Default applications"))

            def open_settings(_dialog, response):
                if response in ("startup", "defaults"):
                    self.app.focus_setting("applications", response, return_to="system_apps")
            dialog.connect("response", open_settings)
        dialog.add_response("close", _("Close"))
        dialog.set_close_response("close")
        dialog.present(self.app.window)

    def _menu(self, items_func) -> Gtk.MenuButton:
        """A ⋮ button whose popover is built when it opens, with slide-in submenus and separators."""
        button = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                tooltip_text=_("Actions"))

        def create(menu_button):
            popover = Gtk.Popover()
            stack = Gtk.Stack(
                transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
                transition_duration=150,
                vhomogeneous=False,
                hhomogeneous=False,
            )
            root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            root_box.set_margin_top(4)
            root_box.set_margin_bottom(4)
            sub_idx = 0

            def add_entries(target_box: Gtk.Box, entries: list) -> None:
                nonlocal sub_idx
                for entry in entries:
                    if entry is None:
                        target_box.append(Gtk.Separator(margin_top=3, margin_bottom=3))
                        continue
                    text, target, css = entry
                    if "submenu" in css and isinstance(target, list):
                        sub_idx += 1
                        page_name = f"sub_{sub_idx}"
                        sub_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                        sub_box.set_margin_top(4)
                        sub_box.set_margin_bottom(4)
                        back_btn = Gtk.Button(css_classes=["flat"])
                        back_row = Gtk.Box(spacing=6)
                        back_row.append(Gtk.Image.new_from_icon_name("go-previous-symbolic"))
                        back_lbl = Gtk.Label(label=text, xalign=0, hexpand=True)
                        back_lbl.add_css_class("heading")
                        back_row.append(back_lbl)
                        back_btn.set_child(back_row)
                        back_btn.connect("clicked", lambda *_a: stack.set_visible_child_name("main"))
                        sub_box.append(back_btn)
                        sub_box.append(Gtk.Separator(margin_top=2, margin_bottom=2))
                        add_entries(sub_box, target)
                        stack.add_named(sub_box, page_name)

                        nav_btn = Gtk.Button(css_classes=["flat"])
                        nav_row = Gtk.Box(spacing=12)
                        nav_row.append(Gtk.Label(label=text, xalign=0, hexpand=True))
                        nav_row.append(Gtk.Image.new_from_icon_name("go-next-symbolic"))
                        nav_btn.set_child(nav_row)
                        nav_btn.connect("clicked", lambda *_a, p=page_name: stack.set_visible_child_name(p))
                        target_box.append(nav_btn)
                    else:
                        item = Gtk.Button(label=text, css_classes=["flat", *css])
                        item.get_child().set_xalign(0)
                        item.connect("clicked", lambda *_a, cb=target: (popover.popdown(), cb()))
                        target_box.append(item)

            add_entries(root_box, items_func())
            stack.add_named(root_box, "main")
            stack.set_visible_child_name("main")
            popover.set_child(stack)
            menu_button.set_popover(popover)

        button.set_create_popup_func(create)
        return button


def _github(repo: str) -> str:
    if not isinstance(repo, str) or not apps_core.SLUG_RE.match(repo) or ".." in repo:
        return ""
    return f"https://github.com/{repo}"


def _pair(result) -> tuple[bool, str]:
    if isinstance(result, tuple) and len(result) >= 2:
        return bool(result[0]), str(result[1] or "")
    if isinstance(result, dict):
        return bool(result.get("ok")), str(result.get("error") or "")
    return False, _("It failed without a message.")


def _pill(text: str, css: str, tooltip: str = "") -> Gtk.Label:
    pill = label(text, (css,))
    pill.set_valign(Gtk.Align.CENTER)
    pill.set_ellipsize(Pango.EllipsizeMode.END)
    pill.set_max_width_chars(18)
    if tooltip:
        pill.set_tooltip_text(tooltip)
    return pill


def _loading_group(message: str) -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(title=escape(message))
    row.add_prefix(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
    group.add(row)
    return group


def _note_group(title: str, subtitle: str = "") -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup()
    row = Adw.ActionRow(title=escape(title))
    if subtitle:
        row.set_subtitle(escape(subtitle))
    group.add(row)
    return group


def _status_page(title: str) -> Adw.StatusPage:
    return Adw.StatusPage(icon_name="system-search-symbolic", title=title, description="")   # plain text


def _icon_texture(data: bytes, px: int) -> Gdk.Texture | None:
    """A texture of an icon file's bytes (already checked by apps_core.icon_bytes_ok: a bounded
    canvas, PNG/JPEG/WebP or a validated SVG), decoded at px × px, not at its own size."""
    try:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        pixbuf = GdkPixbuf.Pixbuf.new_from_stream_at_scale(stream, px, px, True, None)
    except GLib.Error:
        return None
    return Gdk.Texture.new_for_pixbuf(pixbuf) if pixbuf is not None else None
