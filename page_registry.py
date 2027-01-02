"""Canonical Omarchy page and command destinations."""
from i18n import N_

PAGES = (
    ("home", N_("Overview"), "go-home-symbolic"),
    ("system_apps", N_("Apps"), "view-app-grid-symbolic"),
    ("apps", N_("Maprisma Apps & Plugins"), "application-x-addon-symbolic"),
    ("plugins", N_("Plugins"), "system-software-install-symbolic"),
    ("network", N_("Network & Wireless"), "network-wireless-symbolic"),
    ("bluetooth", N_("Bluetooth"), "bluetooth-active-symbolic"),
    ("appearance", N_("Appearance"), "preferences-desktop-appearance-symbolic"),
    ("theme", N_("Theme"), "applications-graphics-symbolic"),
    ("wallpaper", N_("Wallpaper"), "preferences-desktop-wallpaper-symbolic"),
    ("presets", N_("Presets"), "view-paged-symbolic"),
    ("bar", N_("Bar"), "view-dual-symbolic"),
    ("displays", N_("Displays"), "preferences-desktop-display-symbolic"),
    ("sound", N_("Sound"), "audio-speakers-symbolic"),
    ("notifications", N_("Notifications"), "preferences-system-notifications-symbolic"),
    ("ai", N_("AI"), "starred-symbolic"),
    ("voice", N_("Voice"), "audio-input-microphone-symbolic"),
    ("power", N_("Power"), "system-shutdown-symbolic"),
    ("optimize", N_("Optimize"), "power-profile-performance-symbolic"),
    ("input", N_("Input devices"), "input-keyboard-symbolic"),
    ("shortcuts", N_("Shortcuts"), "preferences-desktop-keyboard-shortcuts-symbolic"),
    ("applications", N_("Default Apps & Autostart"), "preferences-desktop-apps-symbolic"),
    ("time", N_("Time & Language"), "preferences-desktop-locale-symbolic"),
    ("storage", N_("Storage & System"), "drive-harddisk-symbolic"),
    ("about", N_("About"), "dialog-information-symbolic"),
    ("settings", N_("Settings"), "preferences-system-symbolic"),
)
PAGE_MAP = {key: (key, title, icon) for key, title, icon in PAGES}
PAGE_KEYS = tuple(key for key, _title, _icon in PAGES)
PAGE_ALIASES = {
    "wallpapers": "wallpaper",
    "updates": "plugins",
    "system-apps": "system_apps",
    "installed-apps": "system_apps",
    "systemApps": "system_apps",
    "keybindings": "shortcuts",
    "hotkeys": "shortcuts",
    "keys": "shortcuts",
}

PAGE_SEARCH_META: dict[str, tuple[str, tuple[str, ...]]] = {
    "home": (
        N_("System snapshot, quick links, and first-run checklist for new Omarchy users"),
        ("home", "overview", "start", "quickstart", "welcome", "guide", "help", "checklist", "status"),
    ),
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
        N_("Dark & light theme"),
        ("theme", "themes", "dark", "light", "colors", "favorites", "favourites", "marketplace", "omarchy themes",
         "download themes", "font & effects"),
    ),
    "wallpaper": (
        N_("A wallpaper for each workspace"),
        ("wallpaper", "wallpapers", "background", "backgrounds", "pictures", "slideshow", "wallhaven",
         "workspace", "rotation", "desktop", "images", "photo", "hintergrundbild", "fond d’écran", "fondo de pantalla", "sfondo", "papel de parede", "achtergrond", "tapeta"),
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
    "storage": (
        N_("Drives, partitions, free space, LUKS encryption, Btrfs, RAM, hardware and software config"),
        ("storage", "disk", "partition", "nvme", "ssd", "luks", "btrfs", "fstab", "ram", "memory", "cpu", "gpu"),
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
