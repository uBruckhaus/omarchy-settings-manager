# Settings Manager (Omarchy plugin)

Manage your Omarchy desktop, apps and plugins in one window. Press **Ctrl+K** to find
a setting, pin the pages you use most and see available updates on Overview.

Version 1.13.1 · plugin id `ubruckhaus.settings-manager` · MIT

![Settings Manager showing Overview, Wallpaper and per-drive storage](preview.png)

[View the four-screen tour](preview.gif) · [Install](#install) · [Updates](#updates) · [Remove](#remove)

## What's new in 1.13

- **Find settings faster.** Pin favorite pages, resize the sidebar and use Quick Start to set up a new desktop.
- **Change your look.** Browse and install Omarchy themes, save fonts and effects, or preview a wallpaper on your desktop before you apply it.
- **Check storage at a glance.** Each drive shows its usage even when collapsed. Expand it to inspect individual partitions.
- **Review updates in one place.** Install supported Maprisma app updates here, with a backup and confirmation before stopping a running app. Automatic installation is optional and applies only to Settings Manager.
- **Keep your changes.** Display recovery starts before a mode change. Editing a shortcut keeps its selected app action, and a failed preset save reports the error.

The screenshots show the running GTK interface with example hardware and app data. The artwork comes from the Gruvbox theme included with Omarchy.

**Designed for Omarchy 4.5 and 4.6.** Omarchy 4.6 installs the coding agents as system packages; the AI page finds them on PATH first, then in mise (Omarchy 4.5). After the Maprisma Icon Picker changes or resets a bar icon, the shell is restarted (`omarchy restart shell`), because the shell keeps a named tray icon cached while it runs; this window stays open.

## Install

With Omarchy's plugin command:

```bash
omarchy plugin add https://github.com/uBruckhaus/omarchy-settings-manager.git --enable
```

The standard installation uses Python 3 with PyGObject, GTK 4 and libadwaita, git, curl,
`wl-paste`, and standard desktop tools (`hyprctl`, `pactl`, `bluetoothctl`, `nmcli`/`iwctl`,
`powerprofilesctl`, `xdg-mime`, `omarchy-*`). It runs as your user. Optional features use additional tools, including `pw-play` for speaker tests, `heif-dec` for HEIC import and `checkupdates` for Arch package checks. A few changes on the Optimize,
Time & Language, System apps and Voice pages need the administrator password: they ask for it only when you
click them (polkit, or sudo inside a visible terminal) — see "How it changes things".

## Remove

```bash
omarchy plugin remove ubruckhaus.settings-manager
```

Its own files outside the plugin folder, deleted by hand if you want them gone:
`~/.config/omarchy/settings-manager/` (its settings, Hyprland override state, shortcut state, and backed-up bar
icons), `~/.cache/omarchy-settings-manager/` (cached Iconify gallery packs, only if you opened the
Online gallery tab), `~/.cache/settings-manager/theme-previews/` (theme previews),
`~/.cache/theme-manager/` (shared wallpaper search images, also used by Theme Manager), `~/.config/hypr/settings-manager.lua` (only created if you save Hyprland
overrides), `~/.config/hypr/settings-manager-shortcuts.lua` (only created if you add, rebind or
disable shortcuts), `~/.local/state/omarchy/settings-manager/desktop-ids/` (links to launchers whose file
names are not valid desktop IDs, only if a shortcut or Test needed one),
`~/.local/state/omarchy/settings-manager/wallpapers/` (checked copies of the wallpapers you applied;
the one on the desktop and the newest three are kept — switch the wallpaper before deleting it),
`~/.local/state/omarchy/settings-manager/apply-bin/` (two do-nothing stand-ins, see Theme below), `~/Pictures/Settings Manager/`
(F12 screenshots, only if you took any), `~/.config/fontconfig/conf.d/60-settings-manager-rendering.conf`
(only if you applied Text rendering) and the lines marked `# settings-manager` in
`~/.config/omarchy/shell.toml` (only if you set a Shell text colour; **Reset** on the Appearance page
takes them out). The Presets page shares its files with Workspace Presets
(`ubruckhaus.simple-tile`) and Omarchy, so they stay when Settings Manager is removed:
`~/.config/omarchy/theme-manager/workspaces.json`, `~/.local/state/ubruckhaus.simple-tile/autostart.json`
and `~/.local/state/omarchy/workspace-layouts/<n>.lua`.

## Pages

Overview opens with four shortcuts showing theme, display, power and disk status.
The header offers Back and Forward, Updates and a pin for the current page. Pinned pages
appear once at the top. Edit mode shows their original positions for rearranging.
Settings stays at the bottom of the default sidebar and can still be moved.

The sidebar groups 25 pages by topic. Click a heading to fold the group. The open page
stays visible, with one active highlight even when the page is pinned. Press **Ctrl+K**
to find a page or a setting. Try “slideshow”, “HDR”, “disk usage” or “low space”.
Search opens the matching section and focuses the control without changing its value.
An empty query shows the five most recent pages first, including available hidden pages.

Choose **Edit** to see hidden pages, arrange groups, move pages or apply the Everyday
and Power User presets. Drag a page onto **New group** to start a group with it.
Right-click or press **Menu** or **Shift+F10** for keyboard-accessible actions. Changes
save automatically. Resetting the sidebar offers **Undo**. Choose **Done** to browse
without drag handles. Drag the right edge to resize it and double-click to return to automatic
width. Automatic width is about 30% of the window, normally 240–300 logical pixels.
Group and page names wrap to two lines. Page fades, group disclosures and search highlights
follow GTK animation and reduced-motion preferences.

On narrow windows (under 648 sp), the sidebar automatically collapses into an overlay
drawer toggled from the header bar. Pages are checked to fit the window down to that width, also with large text (1.36×):
rows of buttons (page headers, filters, workspace cards) wrap onto a second line instead of widening
the page, and the page shown sets the width, not the widest page. **Maprisma Apps** and **AI** appear automatically when a Maprisma
app is installed (Settings › "Show the Maprisma pages", on by default); **Plugins** appears
automatically when at least one other user plugin is installed besides Settings Manager itself
(Settings › "Show the Plugins page", on by default).

- **Apps**: every app with a launcher, by source: System packages (explicitly installed pacman
  packages), AUR, Flatpak, AppImages (older copies grouped), Web apps (Omarchy's and browsers') and
  Local apps (other launchers, Omarchy TUIs). Marks for updates (`checkupdates`, `yay`/`paru -Qua`,
  `flatpak remote-ls --updates`), running and start at login; filter; Details (`pacman -Qi`,
  `flatpak info`). **Needs the admin password** (asked in the terminal, by sudo): Uninstall of a package
  (`omarchy-pkg-drop`) and Update all / Update the system (`omarchy-update`, Omarchy's full update: Arch
  has no partial upgrades). Flatpak uninstall/update, web app and TUI removal (`omarchy-webapp-remove`,
  `omarchy-tui-remove`) run in the same visible terminal without a password; AppImages and local
  launchers go to the trash (`gio trash`). Every action asks first. An app icon given as a file is
  read only when it is a regular file up to 512 KiB, a PNG/JPEG/WebP of at most 2048 px per side
  (checked in its header before decoding) or an SVG that passes the Icon Picker's check, and is
  decoded at 64 px. Each app row shows clickable shortcut chips for any bound Hyprland shortcuts
  (clicking opens the shortcut editor). Each app's ⋮ menu also has **App actions** (the launcher's
  own Desktop Actions, such as a browser's Private Window, started like the app) and shortcut
  actions: **Add shortcut** (or **Add another shortcut** when bound; opens the Shortcuts dialog with
  that app or action chosen and saves only when you assign a key), **Edit shortcut…**, and **Remove
  shortcut** / **Reset shortcut** / **Disable shortcut** (which removes a custom binding, resets an
  overridden binding, or disables an original binding via the same Shortcuts backend). The same
  entries are on the Maprisma Apps page.
- **Maprisma Apps**: the Maprisma apps on this computer (release archive in `~/.local/lib` or `~/.local/opt`, only from your own folders no other account can write to; AppImage in
  `~/Applications`, pacman package, or built from source), with version, a *running* mark and an update
  mark when the release **pinned in this version** is newer than the installed one (an app without a pin
  would ask GitHub for its latest release instead: on page load / Refresh only, unauthenticated, cached
  10 min). ⋮ menu: Open, Details, Show folder, GitHub/release page, remove older AppImage copies (to the
  trash). **Update** downloads, verifies and installs a reviewed build inside Settings Manager.
  You can cancel during the download or while waiting for an open app to close. Packages use the system updater. Catalog apps that aren't installed get **Install** for the release **pinned in
  this version** (`release_pins.py`: exact tag, AppImage file and SHA-256, reviewed with the plugin, as
  the Maprisma plugin pins its build): a visible terminal downloads that file into `~/Applications`,
  checks the pinned SHA-256 and never replaces a file. The update mark, Details and Release page name
  the pinned release too, never GitHub's current "latest". A newer release comes with a Settings
  Manager update that pins it. No password needed. The page's **Refresh** button (only that, never
  page load or `F5`) also lists public Maprisma apps that are not in the catalog yet: it reads the
  repository lists of the `maprisma` GitHub organization and the `uBruckhaus` user's `maprisma-*`
  repositories (two unauthenticated GitHub API requests, 2 MiB cap each, cached 10 min). Such apps,
  and catalog apps without a pin, only get **Open on GitHub**, never a one-click install.
- **Plugins**: every installed plugin, grouped *In the bar*, *Running in the background* and *Not in
  use*, with a filter, inline update checks (**Check for updates**, **Update all**, and an *Updates
  available* group with expandable incoming commit lists), and a ⋮ menu: put it in the bar (left,
  before or after the centre, tray, right), take it out, switch services and panels on or off, update,
  open its folder, GitHub and marketplace pages, remove. A click opens its **details**: what it is,
  where it sits in the bar (move it with ← / → or "Move to"), and the settings stored in its bar entry
  in `shell.json`, editable (switches, numbers, text; lists and objects as JSON). The group **New
  Omarchy Plugins** lists plugins by uBruckhaus that aren't installed: those listed on the
  marketplace and public `uBruckhaus/omarchy-*` GitHub repositories. It is filled only
  when you click its own **Refresh** button (page load, `F5` and the page's top Refresh stay local):
  it reads the Omarchy Marketplace `registry.json` (`raw.githubusercontent.com`, 32 MiB cap) and the
  `uBruckhaus` repository list (GitHub API, 1 MiB cap), unauthenticated, cached 10 min. Each entry
  offers the marketplace page (when listed there), the GitHub page and **Copy install command** (puts the
  `omarchy plugin add …` line on the clipboard); nothing is installed from here.
- **Network & Wireless**: Wi-Fi, wired and VPN connections via NetworkManager (`nmcli`) or `iwd` (`iwctl`),
  LAN devices and live traffic/socket monitor. Wi-Fi passphrases are never passed on a command line.
- **Bluetooth**: adapter power, scan, pair/connect/disconnect, trust and remove Bluetooth devices via
  `bluetoothctl`.
- **Appearance**: fonts, text size, text rendering, CJK glyph forms, the mouse cursor, text colour,
  Hyprland animations and a link to the Theme page / Theme Manager. Each group has **Apply** and
  **Reset to defaults**, shows its last error inline, and most changes offer **Undo** in the toast.
  - **Fonts**: interface and document font (GTK `font-name` / `document-font-name`; family from
    `fc-list`, size 6–72 pt), the monospace / terminal font through `omarchy font set` (terminals, bar,
    lock screen and fontconfig's monospace follow; the shell restarts), **Install a Nerd Font** with
    the same list as Omarchy's menu (Install › Style › Font) run as `omarchy install font …` in Omarchy's
    visible floating terminal, and a live preview line in each chosen font.
  - **Text size**: *Text size everywhere* is Omarchy's own knob (`omarchy display text size 9–20`:
    shell, GTK scaling and terminals together); *App text scaling* sets GTK's `text-scaling-factor`
    (100/110/125/150 % or custom 50–300 %); one row per installed terminal (Alacritty, Ghostty,
    Kitty, Foot) changes only the size key in its own config under `~/.config` (atomic, the rest kept,
    symlinked dotfiles followed; Kitty and Ghostty are told to reload: USR1 / USR2 only to your own processes running that terminal's binary). These files are yours: theme
    switches only regenerate the colour files they include. Reset runs `omarchy display text size reset`.
  - **Text rendering**: antialiasing, hinting and subpixel order for GTK (gsettings) plus one managed
    fontconfig file, `~/.config/fontconfig/conf.d/60-settings-manager-rendering.conf`, so Qt apps,
    terminals and browsers follow after a restart. Reset removes that file (only when it carries
    Settings Manager's marker); Omarchy's own `fonts.conf` and `50-omarchy-*.conf` are never touched.
  - **CJK glyph forms**: `omarchy font cjk default|jp|kr|sc|tc|hk` (restarts the shell).
  - **Cursor**: theme (installed themes with `cursors/` or a hyprcursor manifest in
    `~/.local/share/icons`, `~/.icons`, `/usr/share/icons`) and size (24/32/48/64 or 12–128): live via
    `hyprctl setcursor`, saved as `XCURSOR_*` / `HYPRCURSOR_*` `hl.env` lines in the managed
    `settings-manager.lua` (loaded after Omarchy's `envs.lua`), and in gsettings for GTK apps.
  - **Text colour**: text colours come from the Omarchy theme; that row opens the Theme page.
    **Shell text colour (Omarchy)** sets the text of the bar, its menus and popups, the launcher,
    notifications and tooltips (a palette of the theme's colours and greys in the window, or `#rrggbb`; nothing else is accepted): one
    `text = "#rrggbb" # settings-manager` line in `[bar]`, `[popups]`, `[tooltip]`, `[notifications]`,
    `[launcher]` and `[menu]` of the shell's own machine-level override `~/.config/omarchy/shell.toml`,
    whose keys win over every theme, so it survives theme switches. The file is written in place like
    `omarchy display text size` writes it (the shell watches it and follows at once); every other line,
    e.g. `[font] base-size`, is kept. A `text` line of your own there is kept as a
    `# settings-manager-saved:` comment and put back by **Reset**, which removes only the marked lines.
- **Theme**: Omarchy's themes (yours in `~/.config/omarchy/themes` first, then the stock ones) in a
  grid under a large preview. Click a card or use the arrow keys to select it. Moving the pointer
  leaves the selection in place. **Wallpaper** opens the selected theme’s gallery. The preview steps through the theme's wallpapers with ‹ ›
  (and once by itself after Theme Manager's delay, when animations are on) beside its name, dark/light
  mode, colours and a named Apply button. Double-click or Enter also applies the theme. Applying always
  sets a checked wallpaper: the one scrolled to in the big preview, else the one Omarchy remembers for
  the theme or its first one that passes. The picture comes strictly from the theme's own wallpaper
  files and is read once, checked (the same image checks as the preview, at most 2 MiB of metadata,
  compressed metadata counted unpacked) and copied to a private snapshot; only that copy goes to the
  desktop, the original is never opened again (a theme without such a wallpaper, or a picture that
  fails, is refused with a message before anything changes). Omarchy's background link is pointed at
  the copy, then `omarchy-theme-set <name>` runs with `OMARCHY_THEME_SKIP_BACKGROUND=1` (so it loads
  none of the theme's or the remembered pictures) and `omarchy-theme-bg-set <copy>` shows it. That
  run also skips Omarchy's closing thumbnail pass (`omarchy-theme-bg-cache` → `omarchy-menu-images
  --cache-only`, which would decode every file in the theme's backgrounds folders): do-nothing
  stand-ins for those two commands in `~/.local/state/omarchy/settings-manager/apply-bin/` (`0700`,
  rewritten on each Apply) come first on its `PATH`. Omarchy's own background picker still makes its
  thumbnails when you open it. Scrolling
  to a different wallpaper on the active theme enables **Apply** to switch just the wallpaper (the same
  checked copy, `omarchy-theme-bg-set` only). Dark/Light/All narrows the grid; the theme in use is framed with a check. When Theme
  Manager is installed its favourites get a star, its hidden themes stay out until the eye button
  shows them (both read only), and **More in Theme Manager…** opens it. Only JPEG, PNG and still WebP
  pictures are shown (checked, size-capped, metadata removed before decoding).
  - **Omarchy Themes** opens the [marketplace](https://themes.omarchy.org/). Scroll to load more
    previews automatically, or use **Load more**. Enter a name, artist or colour and press Enter to
    search online. **All themes** clears the search and returns to the full gallery. The search field
    on the main Theme page filters installed themes. Select a card to check its GitHub repository. **Install** downloads
    and selects it. **Install and apply** also switches themes with the same wallpaper checks and
    Undo as a local theme. Existing themes are never replaced. Online searches go to
    `themes.omarchy.org`, previews to `cdn.themes.omarchy.org`, and confirmed downloads to GitHub.
  - **Font & effects** saves a monospace font, window style and text colour for the selected theme.
    Preview the text and check contrast before saving. Applying another theme restores your defaults
    for settings it leaves unset. Both managers share `~/.config/omarchy/theme-manager/looks.json`.
    Settings Manager applies these choices on its own theme switches. For changes made outside
    Settings Manager, use Theme Manager’s integration or **Reapply**.
- **Wallpaper** is next to Theme in Appearance & Style. Pick a theme, filter its gallery, add files,
  drop pictures from a browser or file manager, or paste with Ctrl+V. HEIC conversion uses heif-dec.
  Open a tile for its actions. Hold Space to preview on the desktop or choose a five-second preview.
  Assign pictures to workspaces 1–10, hide or restore pictures, or create a theme from a picture's
  colors. Switching to another theme accepts checked still JPEG, PNG and WebP files, including selections beyond the first 60 previews. Deleting a writable wallpaper requires confirmation and offers Undo (Ctrl+Z). Shipped
  system and Git wallpapers are protected. Added pictures go in `~/.config/omarchy/backgrounds/<theme>/`.
  - Theme Manager and Settings Manager share the gallery, hidden list, assignments and settings
    under `~/.config/omarchy/theme-manager/`. Keep Theme Manager on the bar for automatic workspace
    changes, slideshows (5–120 minutes) and its optional picker synchronization.
  - **Search the web** (Ctrl+F) sends a submitted query to Wallhaven for SFW landscape images.
    Preview, add, apply or open a result's source. The optional **Ask AI** switch is shared with
    Theme Manager and off by default. Asking sends the words, theme name and colors to the chosen
    helper. Online helpers can use plan credits. A web-enabled helper may also find pictures on
    other public HTTPS sites. With a local model selected, a request can start the corresponding
    user service (`llama-server.service` or `ollama.service`) if it is stopped. The local
    connection is checked before sending a prompt. Images are size-checked and cached under
    the Theme Manager cache. Downloaded theme previews use `$XDG_CACHE_HOME/settings-manager/theme-previews`
    (normally under `~/.cache`).
- **Presets**: Workspace Presets (window limits 1–4, 9 tiling layouts with miniature previews, split ratios, bulk actions, undo) and App Presets (save/add/restore window sets, autostart toggle, conflict handling) — works standalone or alongside Workspace Presets (`ubruckhaus.simple-tile`).
  Saving writes the shared store `~/.config/omarchy/theme-manager/workspaces.json` (`0600`, atomic,
  links refused) and, when Workspace Presets is on the bar, the changed keys of its bar entry through
  `omarchy-shell shell setBarWidget`. A workspace's tiling mode goes through Omarchy's own
  `o.workspace_mode` (a fixed `hyprctl eval` template with checked numbers and names) and its file
  `~/.local/state/omarchy/workspace-layouts/<n>.lua`; live layouts are applied with fixed `hyprctl eval`
  templates (workspace 1–10, window addresses `0x…`, allowlisted preset names, split 0.20–0.80). The
  autostart switch writes `~/.local/state/ubruckhaus.simple-tile/autostart.json` and is only set by
  that switch. Restoring an App Preset happens only on click and starts installed `.desktop` entries
  (`uwsm-app --` / `gio launch`, argv, no stored command lines).
- **Bar**: Maprisma-style chip cards for Omarchy's six bar areas (Left, Before the centre, Centre,
  After the centre, Tray, Right) plus **Not in the bar** below. Drag chips between areas or slots to
  reorder, drag from *Not in the bar* into any area to add, or drop a removable chip onto *Not in the
  bar* to take it out. Double-click a plugin chip to open its details/settings. Focused chips support
  keyboard reordering (`Left`/`Right` along the bar, `Up`/`Down` between areas, `Delete` to take out,
  `Enter` to place). Widgets that expose an `icon` setting show a pencil button to edit or reset the
  stored icon name or symbol. Below the bar layout, a separate **Maprisma bar & tray icons** section
  lists clickable buttons for installed Maprisma hicolor SVGs (icon styles only, not movable bar
  widgets); clicking one opens the **Icon Picker** to browse your installed icon theme's symbolic
  SVGs, search an optional online gallery (Lucide, Tabler, Material Design, Bootstrap), choose your
  own SVG file, or reset to the original.
- **Displays**: live Hyprland monitor layout with an interactive drag-to-place arrangement canvas
  (Left, Right, Above, Below) preserving saved monitor settings with a 15-second Keep/Revert
  confirmation, plus resolution, refresh rate, scale, transform, position and VRR via `hyprctl` with
  opt-in persistence. A detached recovery helper starts before a display change. If it cannot start, the change is refused.
- **Sound**: PipeWire/PulseAudio output and input devices, volumes, mute switches and per-app streams
  via `pactl`.
- **Notifications**: Do not disturb of the shell's notification service (`omarchy-shell notifications
  setDnd`, as `omarchy toggle notification silencing`), a test notification, how many are on screen
  (Dismiss all, Show recent again), the shell's 24-hour history (read only: Omarchy has no command to
  clear it), crash notifications on/off and muted programs (`omarchy-toggle-crash-capture`,
  `omarchy-crash-mute`), reminders (`omarchy-reminder`) and Omarchy's notification keys. Popup
  position, duration and count are fixed in Omarchy 4.5, so there are no settings for them.
- **AI**: the AI helper all Maprisma apps use (`helper` and `web_search` in
  `~/.config/maprisma-ai/settings.json`, written under its `settings.lock` as the Maprisma apps do,
  every other key kept, a broken file never rewritten), the installed helpers (agent CLIs, pi/Hermes
  models, and running model servers on loopback — Ollama `:11434`, llama-server `:8080`, LM Studio
  `:1234`, probed only over `127.0.0.1` with a 0.6 s deadline and 256 KiB cap after verifying the
  listening socket's UID in `/proc/net/tcp`; none is started, the probe spends no tokens) and
  Omarchy's default coding agent (read only). Every list and Automatic use one order: llama-server
  and LM Studio, then Ollama, then AI agents; a chosen helper that is not ready is shown as not
  ready and never replaced by another one. The page names where Maprisma apps send their questions
  (the helper, and for a model server its address, e.g. "Ollama · qwen3 at 127.0.0.1:11434") with an
  always-visible warning that the helper may pass a question on to other services (for example a
  cloud model), which Settings Manager cannot check. No helper is called local or private, and
  nothing on this page sends a question.
- **Voice**: Omarchy dictation (`omarchy dictation`, backend in `~/.config/omarchy/defaults/dictation`):
  status, Start/Stop to try it, Superwhisper and Voxtype with Use/Install and Remove (Omarchy's own
  installer or remover in a visible terminal, which asks for the admin password there; Remove asks
  first), Superwhisper's mode, language, tone, microphone and switches through its CLI (only while its
  service runs), Voxtype's settings read only with its configuration and model setup in a terminal.
- **Power**: read-only laptop battery charge, health, and charge cycle count from
  `/sys/class/power_supply/*/uevent` (system batteries only, omitting device batteries), power
  profiles (`powerprofilesctl`), the Omarchy shell's screensaver and lock timers
  (`idle.screensaver` / `idle.lock` in `~/.config/omarchy/shell.json`, 0 = off) and Stay awake
  (`omarchy toggle idle`).
- **Optimize**: read-only view of Omarchy's pinned pacman mirrors (`/etc/pacman.d/mirrorlist` and
  `/etc/pacman.conf`; ranking in a visible terminal is only offered if the system does not use
  Omarchy-pinned mirrors), system DNS provider via `omarchy dns` (`DHCP`, `Cloudflare`, `Google`,
  or `Custom` in a visible terminal) with a lightweight DNS latency test, TCP BBR congestion control
  (`/etc/sysctl.d/99-zz-settings-manager-network.conf`), Wi-Fi power saving via NetworkManager, and
  BlueZ options in `/etc/bluetooth/main.conf` (`FastConnectable`, `Experimental`, `AutoEnable`,
  `ReconnectAttempts`). *Needs administrator password* (polkit/`pkexec`, only on explicit clicks)
  for changing DNS, toggling TCP BBR, modifying Wi-Fi power saving, saving/restarting Bluetooth and
  ranking mirrors (only offered when the mirrors are not Omarchy's pinned ones).
- **Time & Language**: automatic date and time (NTP) and searchable time zone picker via
  `timedatectl`, plus system language (`LANG`) and regional formats (`LC_TIME`, `LC_NUMERIC`,
  `LC_MONETARY`, `LC_MEASUREMENT`, `LC_PAPER`) via `localectl` (listing only generated locales).
  *Needs administrator password* (polkit, via `timedatectl`/`localectl`, only on explicit changes).
- **Storage & System** shows one collapsible card per drive, system first. With one or two
  drives, the system drive starts open. The header shows physical capacity and **Mounted space**.
  The percentage is total used bytes divided by used plus available bytes, counting each measured
  filesystem once. A volume at 90% or more is flagged even if the drive average is low.
  Locked, unmounted, unallocated or uncertain space is excluded. Shared pools have a separate
  reading. Expand a card to select partitions, inspect mount points, open folders or launch an
  installed disk analyzer. RAM, swap and folded system information follow the drives.
  Refresh retains the selection while the kernel disk sequence remains the same. A failed
  refresh disables previous readings until a successful retry.
- **Input devices**: keyboard layout, Caps Lock behaviour, repeat rate/delay, mouse and touchpad
  sensitivity, natural scroll and tap-to-click for Hyprland.
- **Shortcuts**: manage all live Hyprland and Omarchy keyboard shortcuts in collapsible subcategory
  group cards (*Custom & User*, *Apps*, *Navigation & Workspaces*, *Windows & Tiling*, *Menus & System*,
  *Capture & Media*, *Clipboard & Input*, *Other Originals*, *Disabled*), with instant search (`Ctrl+F`),
  filter pills with counts, tactile keycap badges, add/rebind/disable/restore/reset/undo, and a
  resizable Shortcut Overlay Dialog (saves its size) featuring live key capture via an empty Hyprland
  submap, two-step sequences, color-coded free/busy key grids, a **Test** button (via Hyprland Lua
  dispatch `hl.dsp.exec_cmd` / `hl.dsp.*`), and target pickers for custom commands, installed
  applications (with `[Desktop Action]` sub-actions), installed Omarchy plugins (including Settings
  Manager pages), installed Maprisma apps, and built-in Hyprland/Omarchy actions. Opt-in: writes
  `~/.config/hypr/settings-manager-shortcuts.lua` + `~/.config/omarchy/settings-manager/shortcuts.json`
  and appends one marked line (`-- omarchy-settings-manager-shortcuts`) to `~/.config/hypr/hyprland.lua`
  only when you save a change, rolling back automatically (files and a newly added hook line) when the
  reload fails or `hyprctl configerrors` reports a new error. Launchers whose file name is not a valid
  desktop ID are linked from `~/.local/state/omarchy/settings-manager/desktop-ids/` (private folder,
  only our own links are replaced); program paths are shell-quoted in the generated bindings.
- **Applications**: default applications (`xdg-mime`) for web, files, mail, media and text, plus
  user autostart entries in `~/.config/autostart`.
- **About** lets you copy individual values or preview system details with the hostname removed.
  Overview and About both show usage of the root filesystem.
- **Settings**: language (8 built in), update check on opening, Omarchy's own plugins in the list,
  the Maprisma pages, the Plugins page, Corners (like the windows, slightly rounded, rounded, square), F12 screenshot key, and app details.
  **My Omarchy changes** compares this plugin’s saved display, input and window effect overrides
  against live Hyprland readings. Unknown means the current value could not be verified.
  Select a row to review the setting. Profile import previews the changes to Settings Manager
  preferences and sidebar layout. Display, input and effect overrides remain on the original machine.

Hover over a symbol to see its action. On expanded Maprisma app cards, the keyboard adds or
edits a shortcut, the information button opens details and the outward arrow opens GitHub.
On the Theme page, the star filters favourites and the eye reveals hidden themes.

Keys: `Ctrl+K` quick search across all pages and settings · `Ctrl+1…9` first nine visible pages in current sidebar order · `Ctrl+B` Bar · `Ctrl+,` Settings · `Ctrl+F` filter
(local filter, Wallpaper web search or global search) · `F5` / `Ctrl+R` reload current page · `Backspace` back from plugin details · `Esc` unfocus input, close
overlay sidebar, go back to Apps, or close window · `F12` save a screenshot of the window into
`~/Pictures/Settings Manager/` (private folder, never over an older file) with an optional note
beside it. F12 includes open Settings Manager dialogs. While recording a new shortcut,
F12 remains available to bind as a key.

The bar icon opens or closes the window; right-click opens the Plugins page. From a terminal:
`settings-manager [--page home|system_apps|apps|plugins|network|bluetooth|appearance|theme|wallpaper|presets|bar|displays|sound|notifications|ai|voice|power|optimize|input|shortcuts|applications|time|storage|about|settings] [--plugin <id>]` (`--page updates` is accepted as an alias for `plugins`; `--page keybindings|hotkeys|keys` for `shortcuts`).

## How it changes things

### Security model

Settings Manager runs as your user. Almost everything uses user-level tools, session IPC or files
in your own home directory. The few system-wide changes happen only when you click them, and each one
asks for the administrator password itself:

| Page | Change | How |
| --- | --- | --- |
| Optimize | DNS provider | `omarchy dns <DHCP\|Cloudflare\|Google>` (Omarchy's script asks polkit); `Custom` in a visible terminal |
| Optimize | TCP BBR | one `pkexec /bin/sh -c '<constant script>' sh <allowlisted values>`: writes `/etc/sysctl.d/99-zz-settings-manager-network.conf` and runs `sysctl -w` |
| Optimize | Bluetooth options | one `pkexec` call with a constant script: copies the edited `main.conf` (size-capped, SHA-256 checked) into `/etc/bluetooth` and restarts Bluetooth; asks first |
| Optimize | Rank pacman mirrors (only offered when the mirrors are not Omarchy's pinned ones) | `pkexec /usr/bin/rate-mirrors … --save /etc/pacman.d/mirrorlist` or `pkexec /usr/bin/reflector … --save …` in a visible terminal; asks first |
| Optimize | Wi-Fi power saving | `nmcli connection modify` (NetworkManager's own polkit rules) |
| Time & Language | NTP, time zone, language, formats | `timedatectl` / `localectl` (they ask polkit themselves) |
| System apps | Uninstall a package, Update the system | `omarchy-pkg-drop`, `omarchy-update` in a visible terminal (sudo asks there) |
| Voice | Install/remove a dictation backend | Omarchy's own installer in a visible terminal |
| Appearance | Install a Nerd Font | `omarchy install font <name> <package> <family>` with an entry of Omarchy's own menu list (package checked against it), in Omarchy's visible floating terminal (`omarchy-pkg-add` asks for the password there) |

No value ever reaches a shell: scripts are constant strings, values go in as positional arguments and
are checked again inside the script. Nothing runs as root in the background.

- **Plugins & Bar**: every plugin and bar layout change goes through Omarchy's own plugin commands
  and the shell's IPC; Plugins & Bar never write `shell.json` or a plugin folder itself:

| Action | Command |
| --- | --- |
| Put in the bar / switch on | `omarchy-plugin-enable <id> [section]` |
| Take out / switch off | `omarchy-plugin-disable <id>` |
| Move | `omarchy-shell shell moveBarWidget <id> {fromSection, fromIndex, section, index}` |
| Change a setting | `omarchy-shell shell setBarWidget <id> <key> <json> {section, index}` |
| Update | `omarchy-plugin-update <folder> --yes` (fast-forward only, validated, rolled back on failure) |
| Remove | `omarchy-plugin-remove <folder> --yes` (a git checkout is deleted, a link unlinked, anything else moved to a backup) |

- **Opt-in Hyprland overrides (`~/.config/hypr/settings-manager.lua`, `settings-manager-shortcuts.lua`)**: reading Displays, Input,
  Appearance or Shortcuts never modifies `~/.config/hypr/hyprland.lua`. Only when you explicitly save
  Hyprland settings or shortcuts does Settings Manager write a single deterministic Lua file
  (`~/.config/hypr/settings-manager.lua` or `~/.config/hypr/settings-manager-shortcuts.lua`, backed by
  private `0600` JSON state in `~/.config/omarchy/settings-manager/`), append one marked `pcall(dofile, ...)`
  line to `~/.config/hypr/hyprland.lua` (refusing symlinks or non-owned files), reload Hyprland, and
  roll back automatically if `hyprctl configerrors` reports any new error. Displays, Input,
  Animations, Window layout & effects (30 allowlisted Hyprland options in `effects.py`), Cursor and
  Shortcuts save one at a time: each save holds one lock (a lock in the
  process plus an `flock` on `~/.config/omarchy/settings-manager/hypr-state.lock`) from re-reading the
  state through writing, reloading and any rollback, so a save started meanwhile waits for it, and a
  rollback puts back only the files that save found (every earlier successful save stays). The
  display "Keep these settings?" revert puts back only that display's entry. While the Shortcut Overlay
  Dialog is capturing keys, it enters an isolated empty capture submap (`settings-manager-capture`,
  escaped with `Super + Esc` or dialog close) via `hyprctl dispatch` / `hyprctl eval` of a constant Lua
  string. Testing a shortcut runs only on explicit click of the **Test** button via `hyprctl dispatch`.
- **Desktop & user tools**: Sound uses `pactl`, Bluetooth uses `bluetoothctl`, Network uses `nmcli`
  or `iwctl` (passing Wi-Fi secrets via a private `0600` temp file or stdin, never argv), Power uses
  `powerprofilesctl`, the `idle` object of `~/.config/omarchy/shell.json` (only that object is
  changed; links and unreadable JSON are refused) and `omarchy toggle idle`, and Applications uses `xdg-mime` and
  `~/.config/autostart`.
- **Notifications, AI, Voice**: the shell's `notifications` IPC, `omarchy-toggle-crash-capture`,
  `omarchy-crash-mute`, `omarchy-reminder`, `omarchy-dictation`, `superwhisper`, `voxtype`, and
  read-only `systemctl --user is-active` to check whether a dictation service is running; the only
  file written is `~/.config/maprisma-ai/settings.json` (two keys). The admin password is needed only
  for installing or removing a dictation backend, and only in the visible terminal Omarchy's own
  installer opens (`omarchy-launch-floating-terminal-with-presentation omarchy-install-dictation-…`).

- **Bar icon changes**: for installed Maprisma hicolor symbolic icons
  (`~/.local/share/icons/hicolor/scalable/apps/io.github.ubruckhaus.*-symbolic.svg` and sibling state
  variants), the Icon Picker validates every SVG (256 KiB cap, strict XML/SVG validator — no scripts,
  DOCTYPE/entities, processing instructions, disallowed namespaces, event handlers, external references,
  CSS escapes or CSS comments; element, `<use>` and filter counts capped), backs up the original under
  `~/.config/omarchy/settings-manager/icons/` for Reset, writes atomically (`O_EXCL`, `0644`), and
  refreshes the user icon cache (`gtk-update-icon-cache`), then restarts the shell so the bar shows it
  (see "Shell restart"). For Omarchy bar widgets that expose an
  `icon` setting in `shell.json`, edits go through `omarchy-shell shell setBarWidget`.

## Updates

Open **Overview → Updates**, the header shortcut or **Settings → Updates**. Settings Manager
can check on startup, daily or weekly while open. Choose **Off** to use **Check now** only.
The first schedule follows your previous startup-check preference. **Install automatically**
is off by default and applies only to Settings Manager. A manual check always leaves you in
control. Profiles cannot enable automatic installation. There is no background service.

The self-updater checks the official HTTPS origin and main branch in the installed plugin folder.
It requires a clean checkout and a higher three-part manifest version for the same plugin.
It fast-forwards to the checked commit, runs `omarchy-plugin-validate` and attempts to restore
the previous commit if validation fails. Local builds ahead of the published branch are skipped.
Choose **Restart** to load the new version, or cancel and use the restart button in Settings later.

When updates are available, the header button lights up and Overview shows a summary.
The sidebar and **Review updates** show counts by source. Look for **Update available**
and **Update** next to each app or plugin. The version change or number of new commits
appears below its name. Plugins with local edits explain why updating is disabled.
Apps with only a download link show **Release page**.

For Maprisma apps such as Mail, confirm the version change and watch progress in the same
window. Settings Manager checks the exact file size and SHA-256 before using the download.
For a bundle in `~/.local/lib` or `~/.local/opt`, it extracts the program from the verified
AppImage in a private folder, validates the bundle and exchanges directories using GNU
`mv --exchange`. For standalone AppImages, existing launch paths are linked to the new version.

If the app is running, save your work before confirming **Stop and update**. Cancel leaves it
running. Settings Manager asks the matching processes to exit, including Mail’s sync engine.
After five seconds it forces any remaining confirmed processes to quit. It reopens apps it
stopped after the update or a successful rollback. Apps that were closed stay closed.
Unrecognized helpers must be closed manually.
The previous build stays in a hidden backup folder beside the installation. The completion
dialog shows its path. Account data and settings stay in their original locations.

The **Check apps on startup** and **Check plugins on startup** switches are independent.
The initial app preference follows the existing plugin preference. Neither installs anything.
Opening an app page still checks its source. Plugins support individual and bulk updates.
Apps shows pending package versions, including packages without a launcher. Omarchy upgrades
the whole system and manages service restarts and reboot prompts. For Flatpak updates, return
to Settings Manager after the terminal finishes to confirm restarting updated apps still running
their previous version. Maprisma Apps lists versions that
could not be compared separately from available updates.

All commands run with an argument list (no shell), a timeout and an output cap; one that hangs is ended
with its process group. Text from manifests and system tools is cleaned before it is shown.

## Network and capabilities

- **Network:** the update check runs `git fetch` against each plugin checkout's `origin`, only when that
  is an https URL (you can turn the check off in Settings). The separate self-check fetches
  the official main branch and can install a newer version if enabled. On page load or refresh,
  Maprisma Apps asks GitHub's releases API for the latest release of an app that has no pin
  (unauthenticated and cached for 10 minutes).
  Startup app checks cover installed Maprisma apps and the same system update tools as Apps (`checkupdates`, `yay`/`paru -Qua`,
  `flatpak remote-ls --updates`). Everything else only when you click it: Update (Omarchy's `git pull`),
  the Maprisma Apps **Refresh** button (GitHub API: `orgs/maprisma/repos` and `users/uBruckhaus/repos`,
  2 MiB cap each), the **New Omarchy Plugins** Refresh button (the marketplace `registry.json` from
  `raw.githubusercontent.com`, 32 MiB cap, and `users/uBruckhaus/repos`, 1 MiB cap; all unauthenticated
  `curl --proto =https` without redirects, cached 10 min),
  installing a Maprisma AppImage from GitHub (the pinned release, size and SHA-256 checked), system/Flatpak updates, dictation
  installers and Voxtype model setup in a visible terminal, mirror ranking (on non-pinned systems),
  the DNS speed test (two small UDP queries per resolver), Network page connection actions, the Icon
  Picker's optional **Online gallery** tab (Iconify SVG packs from `cdn.jsdelivr.net`, allowlisted to
  Lucide, Tabler, Material Design and Bootstrap, `curl --proto =https`, 6 MiB cap, cached 7 days in
  `~/.cache/omarchy-settings-manager/icon-gallery/`, every SVG validated before display or saving),
  and GitHub or marketplace links, which open in your browser. On the **Maprisma Apps & Plugins** page,
  the **Install plugin** button offers an explicit confirmation dialog and, only after you confirm, runs
  `omarchy plugin add https://github.com/uBruckhaus/<repo>.git --enable` in a visible terminal for the
  allowlisted Omarchy plugin alternatives (`MAPRISMA_PLUGIN_ALTERNATIVES` in `pages_apps.py`); the
  **New Omarchy Plugins** discovery list only copies the install command to your clipboard.
- **Updating and removing other plugins** is only done when you press the button and, for remove, confirm a
  dialog. It runs Omarchy's own `omarchy-plugin-update` and `-remove` (argv, never a shell). Settings
  Manager refuses to remove itself.
- **Your files:** `shell.json` is changed through the shell's IPC, and only by your actions (move,
  put in, take out, a setting you edit, a Presets change while Workspace Presets is on the bar). The one exception is the Power page's idle timers: it rewrites
  only the `idle` object of `shell.json` itself (atomically, every other key and its order kept,
  refused when the file changed meanwhile), since the shell has no IPC for them. The AI page writes two
  keys of `~/.config/maprisma-ai/settings.json` the way the Maprisma apps do. Right before a move or a setting change the running shell's
  layout is read again; if the sections involved differ from what the window showed, or the shell doesn't
  answer, nothing is changed. The shell itself also refuses when the entry at that place is not the named
  widget. Its own settings and state files are written atomically (random-named temp file, `0600`,
  fsync, rename) and only into a folder that is its own: not a link, owned by you, not writable by
  others (made `0700`).
- **Shell restart:** after an update a "Restart the shell" button runs `omarchy restart shell` when you
  press it. After the Icon Picker changes or resets a Maprisma bar icon it runs `omarchy restart shell`
  by itself (the shell keeps a named tray icon cached while it runs, so the bar would keep the old one);
  this window runs in a scope of its own and stays open.
- **Untrusted text:** plugin manifests, commit subjects, system labels and `shell.json` keys are shown
  as plain text (control characters removed, markup escaped). Text fields read the clipboard only
  through `wl-paste` with a 16 KiB cap and a 2 s deadline, accept no text drops from other apps, and
  the Bar and Sidebar accept a drop only when GTK reports it as a drag from
  this window (`Gdk.Drop.get_drag()`). Wallpaper has a separate size-limited import path for external
  drops, files, web images and clipboard pictures. Clipboard writes
  use GTK's native `Gdk.Clipboard` directly. git runs with `core.fsmonitor=false`, no hooks, no
  credential helper or askpass, and only the https transport; local changes are found with
  `diff-index` / `diff-files`, which run no content filters.

## Files

- `settings_manager.py`: the GTK 4 / libadwaita window, Maprisma-style sidebar, Plugins (with inline updates) and Settings pages
- `sidebar_core.py`: the sidebar's groups without GTK (default groups by topic, old order conversion, move/split/delete/new group, width); `sidebar_view.py`: the GTK sidebar (group cards, drag and drop, menus, resizable edge)
- `pages_bar.py`, `icons_core.py`: chip-based Bar editor, Icon Picker dialog, SVG sanitizer, theme icon browser and Iconify gallery backend
- `pages_system.py`: Displays, Sound, Bluetooth, Power and About pages
- `pages_desktop.py`: Network, Appearance, Input devices and Applications pages
- `appearance_core.py`: Appearance backend (fonts, text size, text rendering, CJK glyph forms, cursor, shell text colour)
- `ui_helpers.py`: shared GTK 4 / libadwaita helpers, markup escaping and guarded text fields
- `plugins_core.py`: plugin list, bar layout, git facts and Omarchy plugin commands (`python3 plugins_core.py list`)
- `hypr_core.py`: Hyprland backend (Displays, Input, Animations, Cursor env, opt-in `settings-manager.lua`)
- `system_core.py`: Sound, Bluetooth, Power, Applications and About backend
- `network_core.py`: Wi-Fi, Wired, VPN, LAN devices and network monitor backend
- `theme.py`: colours from the current Omarchy theme, followed live; `corners.py`: the Corners setting
- `screenshot.py`: the F12 key
- `pages_base.py`: the base class of a group of sidebar pages
- `pages_apps.py`, `apps_core.py`, `app_updates.py`, `release_pins.py`: Maprisma apps (pinned AppImage releases) and System apps pages and their backend
- `pages_wallpaper.py` and `wallpaper/` implement the wallpaper gallery and Theme Manager integration.
- `pages_theme.py`, `theme_core.py`: Theme page and its backend (thumbnails decoded in a limited child process)
- `pages_presets.py`, `presets_core.py`: Presets page (Workspace Presets & App Presets) and its backend
- `pages_shortcuts.py`, `shortcuts_core.py`: Shortcuts page, resizable Shortcut Overlay Dialog, key capture, target discovery, Lua rendering and rollback backend
- `pages_services.py`, `services_core.py`: Notifications, AI and Voice pages and their backend
- `pages_tune.py`, `tune_core.py`: Optimize and Time & Language pages and their backend
- `i18n.py`, `translations/`: interface languages (`<lang>.json` plus one part file per page module in `<lang>/`)
- Settings: `~/.config/omarchy/settings-manager/settings.json`

## Development

```bash
python3 -m unittest discover -s tests
omarchy plugin validate "$PWD"
```

`tests/test_layout_width.py` builds the window through `tests/layout_probe.py` on a private,
offscreen GTK Broadway display (`gtk4-broadwayd` with its HTTP endpoint as a unix socket in its own
0700 runtime folder, its own HOME, no session D-Bus, settings in memory, nothing saved; skipped when
it is missing) and checks that no page, as built before its data loads, is wider than the window at
917 px and 560 px with 1.36× text and at 660 px with normal text.
