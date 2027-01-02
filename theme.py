"""Settings Manager: the window's colours from the current Omarchy theme (colors.toml).

libadwaita's named colours are set from the theme, so every widget follows it; the window
reloads them when the theme changes (a file monitor in the app)."""

from __future__ import annotations

import os
import stat
import tomllib
from pathlib import Path

THEME_DIR = Path.home() / ".local/state/omarchy/current/theme"
COLORS_TOML = THEME_DIR / "colors.toml"
MAX_THEME_BYTES = 64 * 1024

DEFAULTS = {
    "background": "#1e1e2e", "foreground": "#cdd6f4", "accent": "#89b4fa", "selection": "#45475a",
    "muted": "#888894", "red": "#f04452", "yellow": "#f9e2af", "green": "#a6e3a1",
}
LIGHT_DEFAULTS = {
    "muted": "#5c5f77", "red": "#c01c28", "yellow": "#9a5b00", "green": "#1b7a3d",
}


def read_colors(path: Path = COLORS_TOML) -> dict:
    """The theme's colours, the defaults for any it doesn't name or can't be read."""
    colors = dict(DEFAULTS)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)    # a FIFO must not block
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError("not a regular file")
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_THEME_BYTES + 1)
        theme = tomllib.loads(data.decode("utf-8", "replace")) if len(data) <= MAX_THEME_BYTES else {}
    except (OSError, ValueError, RecursionError):
        theme = {}
    for key in colors:
        value = theme.get(key)
        if isinstance(value, str) and _is_hex(value):
            colors[key] = value
    if not isinstance(theme.get("muted"), str):
        for alt in ("dark_foreground", "color8"):
            if isinstance(theme.get(alt), str) and _is_hex(theme[alt]):
                colors["muted"] = theme[alt]
                break
    if is_light(colors["background"]):
        for key, fallback in LIGHT_DEFAULTS.items():
            if not (isinstance(theme.get(key), str) and _is_hex(theme[key])):
                if key == "muted" and any(isinstance(theme.get(a), str) and _is_hex(theme[a]) for a in ("dark_foreground", "color8")):
                    continue
                colors[key] = fallback
    return colors


def _is_hex(value: str) -> bool:
    text = value.lstrip("#")
    return value.startswith("#") and len(text) in (6, 8) and all(c in "0123456789abcdefABCDEF" for c in text)


def _hex_to_rgb(value: str) -> tuple[float, float, float] | None:
    if not isinstance(value, str) or not _is_hex(value):
        return None
    text = value.lstrip("#")
    return (int(text[0:2], 16) / 255.0, int(text[2:4], 16) / 255.0, int(text[4:6], 16) / 255.0)


def _srgb_linear(c: float) -> float:
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    rgb = _hex_to_rgb(hex_color)
    if rgb is None:
        return 0.0
    r, g, b = (_srgb_linear(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(c1: str, c2: str) -> float:
    l1 = _relative_luminance(c1)
    l2 = _relative_luminance(c2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _on_color(hex_color: str) -> str:
    """Choose '#111116' or '#ffffff' for highest WCAG luminance contrast on hex_color."""
    dark, light = "#111116", "#ffffff"
    return dark if _contrast_ratio(hex_color, dark) >= _contrast_ratio(hex_color, light) else light


def _darken_for_light(hex_color: str, bg: str, min_ratio: float = 4.5, fallback: str = "#33333b") -> str:
    """Darken hex_color if needed so it reaches at least min_ratio WCAG contrast against a light bg."""
    rgb = _hex_to_rgb(hex_color)
    if rgb is None:
        return fallback
    if _contrast_ratio(hex_color, bg) >= min_ratio:
        return hex_color
    lo, hi = 0.0, 1.0
    best = fallback
    for _ in range(12):
        mid = (lo + hi) / 2.0
        cand = "#{:02x}{:02x}{:02x}".format(
            max(0, min(255, round(rgb[0] * mid * 255))),
            max(0, min(255, round(rgb[1] * mid * 255))),
            max(0, min(255, round(rgb[2] * mid * 255))),
        )
        if _contrast_ratio(cand, bg) >= min_ratio:
            best = cand
            lo = mid
        else:
            hi = mid
    return best


def effective_colors(colors: dict) -> dict:
    """Return a copy of colors with light-theme contrast safety applied to green/yellow/red/muted."""
    out = dict(colors)
    bg = out.get("background", DEFAULTS["background"])
    if is_light(bg):
        for key, fallback in LIGHT_DEFAULTS.items():
            val = out.get(key)
            if not (isinstance(val, str) and _is_hex(val)) or val.casefold() == DEFAULTS[key].casefold():
                val = fallback
            out[key] = _darken_for_light(val, bg, min_ratio=4.5, fallback=fallback)
    return out


def is_light(background: str) -> bool:
    try:
        r, g, b = (int(background.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return False
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.5


def css(colors: dict, radius: int = 8, animate: bool = True) -> str:
    eff = effective_colors(colors)
    bg, fg, accent = eff["background"], eff["foreground"], eff["accent"]
    red, green, yellow = eff["red"], eff["green"], eff["yellow"]
    accent_fg = _on_color(accent)
    red_fg = _on_color(red)
    green_fg = _on_color(green)
    yellow_fg = _on_color(yellow)
    # Use theme-relative surfaces. Secondary labels must still be legible on raised cards.
    light = is_light(bg)
    card = f"color-mix(in srgb, {bg} 40%, white)" if light else f"color-mix(in srgb, {fg} 5%, {bg})"
    pane = f"color-mix(in srgb, {fg} 4%, {bg})"
    line = f"color-mix(in srgb, {fg} 11%, transparent)"
    secondary = f"color-mix(in srgb, {fg} 76%, {bg})"
    ink = accent if _contrast_ratio(accent, bg) >= 5 else fg
    selected = f"color-mix(in srgb, {accent} 17%, {pane})"
    control = min(radius, 10)
    pairs = {
        "window-bg-color": bg, "window-fg-color": fg, "view-bg-color": bg, "view-fg-color": fg,
        "headerbar-bg-color": bg, "headerbar-fg-color": fg, "popover-bg-color": bg, "popover-fg-color": fg,
        "dialog-bg-color": bg, "dialog-fg-color": fg, "card-bg-color": card, "card-fg-color": fg,
        "sidebar-bg-color": pane, "sidebar-fg-color": fg, "accent-color": accent, "accent-bg-color": accent,
        "accent-fg-color": accent_fg, "destructive-color": red, "destructive-bg-color": red, "destructive-fg-color": red_fg,
        "success-color": green, "success-bg-color": green, "success-fg-color": green_fg, "warning-color": yellow,
        "warning-bg-color": yellow, "warning-fg-color": yellow_fg, "error-color": red, "error-bg-color": red,
        "error-fg-color": red_fg,
    }
    return (":root { " + " ".join(f"--{k}: {v};" for k, v in pairs.items()) + " }\n"
            # Hyprland rounds (or not) the window itself.
            "window#settingsmanager-window { border-radius: 0; }\n"
            f".sm-header {{ box-shadow: inset 0 -1px {line}; min-height: 54px; }}\n"
            "button.sm-symbol.image-button { min-width: 34px; min-height: 34px; padding: 0; }\n"
            ".sm-page-title { font-size: 1.38em; font-weight: 720; letter-spacing: -0.5px; margin: 0 6px; }\n"
            f"button.sm-tile {{ background: {card}; border: 1px solid {line}; padding: 14px; }}\n"
            f"button.sm-tile:hover {{ background: {selected}; border-color: {ink}; }}\n"
            f"button.sm-tile .sm-tile-icon {{ color: {ink}; }}\n"
            f"button.sm-tile .sm-dim {{ color: {secondary}; opacity: 1; font-weight: 400; font-size: 0.92em; }}\n"
            f".sm-sidebar-pane {{ background: {pane}; }}\n"
            ".sm-brand { min-height: 54px; padding: 0 10px 0 16px; }\n"
            ".sm-brand .heading { font-size: 0.91em; }\n"
            f".sm-brand-icon {{ background: {accent}; color: {accent_fg}; padding: 5px; border-radius: {control}px; }}\n"
            f"button.sm-search {{ margin: 4px 10px 8px 14px; padding: 5px 10px; min-height: 26px; "
            f"background: {bg}; color: {secondary}; box-shadow: inset 0 0 0 1px {line}; }}\n"
            f"button.sm-search:hover {{ box-shadow: inset 0 0 0 1px {accent}; color: {fg}; }}\n"
            f".sm-keycap {{ font-family: monospace; font-size: 0.79em; font-weight: 500; "
            f"background: {pane}; border: 1px solid {line}; padding: 1px 5px; border-radius: {min(radius, 5)}px; }}\n"
            ".sm-sidebar { padding: 0 7px 10px 11px; background: transparent; }\n"
            ".sm-sidebar list { background: transparent; }\n"
            f".sm-footer {{ padding-top: 6px; padding-bottom: 6px; border-top: 1px solid {line}; }}\n"
            f".sm-sidebar .sm-group + .sm-group {{ border-top: 1px solid {line}; padding-top: 4px; }}\n"
            ".sm-group-head { min-height: 30px; padding: 0 8px; }\n"
            f".sm-group-head, .sm-nav-icon {{ color: {secondary}; }}\n"
            ".sm-group-name { font-weight: 700; }\n"
            ".sm-group-head .sm-group-name { font-size: 0.82em; letter-spacing: 0.55px; text-transform: uppercase; }\n"
            f".sm-group-count {{ color: {secondary}; font-size: 0.8em; font-feature-settings: 'tnum'; }}\n"
            f".sm-pinned, .sm-pins .sm-group-head {{ color: {ink}; }}\n"
            "button.sm-fold, button.sm-nav-tool.image-button { padding: 0; min-height: 30px; min-width: 30px; }\n"
            f"button.sm-fold:hover .sm-group-head {{ color: {fg}; }}\n"
            "button.sm-group-menu.image-button { min-width: 24px; min-height: 28px; padding: 0; }\n"
            f".sm-group-grab {{ min-height: 12px; border-radius: {min(radius, 16)}px; }}\n"
            f".sm-grab-bar {{ min-height: 3px; min-width: 28px; border-radius: 2px; background: color-mix(in srgb, {fg} 30%, transparent); }}\n"
            f".sm-group-head.sm-drop-into, .sm-group-grab.sm-drop-into, .sm-new-group.sm-drop-into {{ background: color-mix(in srgb, {accent} 14%, transparent); }}\n"
            f".sm-group-empty {{ min-height: 32px; margin: 0 4px; border: 1px solid color-mix(in srgb, {fg} 22%, transparent); border-radius: {min(radius, 16)}px; }}\n"
            f".sm-group-empty.sm-drop-into {{ border-color: {accent}; }}\n"
            f".sm-sidebar row {{ min-height: 32px; padding: 1px 10px; margin: 1px 0; border-radius: {control}px; }}\n"
            ".sm-nav-title { font-size: 0.96em; font-weight: 500; }\n"
            f".sm-sidebar row:hover {{ background: color-mix(in srgb, {fg} 7%, transparent); }}\n"
            f".sm-sidebar row:selected {{ background: {selected}; color: {fg}; box-shadow: inset 3px 0 {accent}; }}\n"
            ".sm-sidebar row:selected .sm-nav-title { font-weight: 700; }\n"
            f".sm-sidebar row:selected image {{ color: {ink}; }}\n"
            f".sm-sidebar row:selected label.sm-pill {{ color: {accent_fg}; }}\n"
            f".sm-sidebar row.sm-drop-before {{ box-shadow: inset 0 2px {accent}; }}\n"
            f".sm-sidebar row.sm-drop-after {{ box-shadow: inset 0 -2px {accent}; }}\n"
            f".sm-new-group {{ min-height: 32px; padding: 0 14px; border-radius: {min(radius, 16)}px; }}\n"
            f".sm-resizer {{ box-shadow: inset -1px 0 {line}; }}\n"
            f".sm-resizer:hover {{ box-shadow: inset -3px 0 {accent}; }}\n"
            f".sm-dim {{ color: {secondary}; }}\n"
            f".sm-pill {{ background: {accent}; color: {accent_fg}; border-radius: 999px; padding: 1px 8px; font-size: 0.85em; }}\n"
            f".sm-pill-dim {{ background: color-mix(in srgb, {fg} 12%, transparent); color: {fg}; border-radius: 999px; padding: 1px 8px; font-size: 0.85em; }}\n"
            f".sm-warn {{ color: {yellow}; }}\n"
            f".sm-ok {{ color: {green}; }}\n"
            f".sm-bar-area {{ background: color-mix(in srgb, {fg} 4%, {bg}); border: 1px solid color-mix(in srgb, {fg} 15%, transparent); border-radius: {radius}px; padding: 10px 12px; }}\n"
            f".sm-bar-area.sm-drop {{ border-color: {accent}; background: color-mix(in srgb, {accent} 8%, {card}); box-shadow: none; }}\n"
            f".sm-bar-chip {{ background: color-mix(in srgb, {fg} 7%, {bg}); border: 1px solid color-mix(in srgb, {fg} 14%, transparent); border-radius: {min(radius, 10)}px; padding: 4px 10px; }}\n"
            f".sm-bar-chip.mine {{ background: color-mix(in srgb, {accent} 18%, {bg}); border-color: color-mix(in srgb, {accent} 35%, transparent); }}\n"
            f".sm-bar-chip.selected, .sm-bar-chip:focus {{ border: 2px solid {accent}; padding: 3px 9px; }}\n"
            f".sm-bar-chip.sm-drop {{ box-shadow: inset 3px 0 {accent}; }}\n"
            ".sm-bar-icon-hint { font-size: 0.88em; }\n"
            f".sm-icon-chip {{ background: color-mix(in srgb, {fg} 6%, {bg}); border: 1px solid color-mix(in srgb, {fg} 18%, transparent); border-radius: {min(radius, 10)}px; padding: 4px 10px; min-height: 0; font-weight: normal; }}\n"
            f".sm-icon-chip:hover {{ background: color-mix(in srgb, {accent} 14%, {card}); border-color: color-mix(in srgb, {accent} 48%, transparent); }}\n"
            f".sm-icon-chip.changed {{ border-color: color-mix(in srgb, {accent} 52%, transparent); }}\n"
            f".sm-icon-changed {{ color: {accent}; }}\n"
            f".sm-icon-tile {{ border-radius: {min(radius, 10)}px; padding: 6px; border: 1px solid transparent; }}\n"
            f"flowbox.sm-icon-grid > flowboxchild:selected .sm-icon-tile {{ background: color-mix(in srgb, {accent} 20%, transparent); border-color: {accent}; }}\n"
            ".sm-log { font-family: monospace; font-size: 0.85em; }\n"
            f".sm-drop {{ box-shadow: inset 0 2px {accent}; }}\n"
            ".sm-dragging { opacity: 0.4; }\n"
            f".sm-sidebar .sm-current {{ padding: 6px 12px; background-color: alpha({accent}, 0.18); }}\n"
            f".sm-found {{ outline: 2px solid {accent}; outline-offset: -3px; }}\n"
            f".sm-found-tint {{ background-color: alpha({accent}, 0.18); }}\n"
            # Shared form hierarchy. Leave keyboard focus, checked and disabled states to Adwaita.
            "preferencesgroup > box > box > box > label.title { font-size: 1.08em; font-weight: 700; }\n"
            f"list.boxed-list {{ box-shadow: 0 0 0 1px {line}; }}\n"
            "list.boxed-list > row .title { font-weight: 550; }\n"
            f"list.boxed-list > row .subtitle {{ color: {secondary}; opacity: 1; font-size: 0.91em; }}\n"
            f"list.boxed-list > row.sm-has-updates .subtitle {{ color: {ink}; font-weight: 700; }}\n"
            "list.boxed-list > row spinbutton, scale value { font-feature-settings: 'tnum'; }\n"
            f"list.boxed-list > row spinbutton button {{ color: {ink}; }}\n"
            "list.boxed-list > row switch { min-height: 22px; min-width: 40px; }\n"
            "scale.horizontal trough, scale.horizontal highlight { min-height: 5px; }\n"
            "button.suggested-action label, button.destructive-action label { font-weight: 650; }\n"
            # The Corners setting: cards, lists, buttons and fields.
            f"list.boxed-list, .card {{ border-radius: {radius}px; }}\n"
            f"list.boxed-list > row:first-child {{ border-top-left-radius: {radius}px; border-top-right-radius: {radius}px; }}\n"
            f"list.boxed-list > row:last-child {{ border-bottom-left-radius: {radius}px; border-bottom-right-radius: {radius}px; }}\n"
            f"window#settingsmanager-window button:not(.circular), window#settingsmanager-window entry "
            f"{{ border-radius: {min(radius, 12)}px; }}\n"
            + (
                ".sm-found { transition: background-color 140ms ease-out; }\n"
                ".sm-sidebar row, .sm-group-head, .sm-overview-tile, .sm-bar-chip, .sm-icon-chip, .sm-icon-tile { "
                "transition: background-color 140ms cubic-bezier(0.25, 1, 0.5, 1), "
                "border-color 140ms cubic-bezier(0.25, 1, 0.5, 1), "
                "color 140ms cubic-bezier(0.25, 1, 0.5, 1), "
                "transform 110ms cubic-bezier(0.25, 1, 0.5, 1); }\n"
                ".sm-overview-tile:active, .sm-bar-chip:active, .sm-icon-chip:active { transform: scale(0.97); }\n"
                if animate else ""
            ))
