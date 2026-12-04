"""Appearance backend for Omarchy Settings Manager: fonts, text size, text rendering, CJK glyph forms,
the mouse cursor and the shell text colour. Standard library only, no GTK.

Every outside command runs through `plugins_core.run` (fixed argv, no shell, capped output, one
deadline) or `plugins_core.launch` (a visible terminal window), and every value is checked first:
a font family must be one fontconfig lists (`fc-list`), sizes are clamped, choices come from fixed
tables. Tests replace `plugins_core.run`/`launch` and point HOME / XDG_* at a temporary folder, so
they never touch the real fonts, cursor, gsettings or configs.

What is written, and where:
- GTK/GNOME settings in `org.gnome.desktop.interface` (gsettings): font-name, document-font-name,
  text-scaling-factor, font-antialiasing, font-hinting, font-rgba-order, cursor-theme, cursor-size.
- The monospace font, the one-knob text size and the CJK glyph forms through Omarchy's own commands
  (`omarchy font set`, `omarchy display text size`, `omarchy font cjk`), which update terminals,
  bar, lock screen and fontconfig the way Omarchy does.
- Terminal font sizes: only the size key in the user's own terminal config under ~/.config
  (Alacritty `[font] size`, Ghostty `font-size`, Kitty `font_size`, Foot `font=…:size=`), atomically,
  everything else kept. Theme switches never rewrite these files (themes only regenerate the
  included colour files under ~/.local/state/omarchy/current/theme).
- Text rendering for non-GTK apps: ONE managed fontconfig file
  `$XDG_CONFIG_HOME/fontconfig/conf.d/60-settings-manager-rendering.conf` (owned marker inside;
  Reset removes it). Omarchy's own fontconfig files (fonts.conf, 50-omarchy-*.conf) are never touched.
- The cursor: live with `hyprctl setcursor`, persistent as `hl.env(...)` lines in the managed
  `~/.config/hypr/settings-manager.lua` (hypr_core, loaded after Omarchy's envs.lua so it wins).
- The shell text colour: `text = "#rrggbb" # settings-manager` in [bar], [popups], [tooltip],
  [notifications], [launcher] and [menu] of the shell's machine-level override
  `~/.config/omarchy/shell.toml` (user keys win over every theme), written in place like Omarchy
  does, every other line kept; Reset takes out only the marked lines.
"""

from __future__ import annotations

import math
import os
import re
import shlex
import shutil
import signal
import stat
from pathlib import Path

import hypr_core
import plugins_core as core

SCHEMA = "org.gnome.desktop.interface"

# Limits and choices -------------------------------------------------------------------------------

FONT_SIZE_MIN, FONT_SIZE_MAX = 6.0, 72.0
TERMINAL_SIZE_MIN, TERMINAL_SIZE_MAX = 4.0, 72.0
SCALING_MIN, SCALING_MAX = 50, 300            # percent
SCALING_PRESETS = (100, 110, 125, 150)        # percent
DESKTOP_TEXT_MIN, DESKTOP_TEXT_MAX, DESKTOP_TEXT_DEFAULT = 9, 20, 12   # omarchy display text size (px)
CURSOR_SIZE_MIN, CURSOR_SIZE_MAX, CURSOR_SIZE_DEFAULT = 12, 128, 24
CURSOR_SIZE_PRESETS = (24, 32, 48, 64)
OMARCHY_DEFAULT_MONOSPACE = "JetBrainsMono Nerd Font"

ANTIALIASING = ("none", "grayscale", "rgba")          # gsettings font-antialiasing ("rgba" = subpixel)
HINTING = ("none", "slight", "medium", "full")        # gsettings font-hinting
RGBA_ORDERS = ("rgb", "bgr", "vrgb", "vbgr")          # gsettings font-rgba-order
CJK_VARIANTS = ("default", "jp", "kr", "sc", "tc", "hk")

MAX_FAMILIES = 4000
MAX_CURSOR_THEMES = 400
MAX_CONFIG_BYTES = 512 * 1024
SHELL_RESTART_TIMEOUT = 180   # omarchy font set / font cjk restart the shell (waits up to 90 s)

RENDERING_FILE_NAME = "60-settings-manager-rendering.conf"
RENDERING_MARKER = "omarchy-settings-manager-rendering"

# The Nerd Fonts Omarchy's own menu offers (Install → Style → Font), used when its menu file cannot
# be read: (menu label, display name, package, family).
NERD_FONTS_FALLBACK = (
    ("Cascadia Mono", "Cascadia Mono", "ttf-cascadia-mono-nerd", "CaskaydiaMono Nerd Font"),
    ("Meslo LG Mono", "Meslo LG Mono", "ttf-meslo-nerd", "MesloLGL Nerd Font"),
    ("Fira Code", "Fira Code", "ttf-firacode-nerd", "FiraCode Nerd Font"),
    ("Victor Code", "Victor Code", "ttf-victor-mono-nerd", "VictorMono Nerd Font"),
    ("Bitstream Vera Mono", "Bitstream Vera Code", "ttf-bitstream-vera-mono-nerd", "BitstromWera Nerd Font"),
    ("Iosevka", "Iosevka", "ttf-iosevka-nerd", "Iosevka Nerd Font Mono"),
)

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_NUMBER_RE = re.compile(r"\A[0-9]{1,4}(?:\.[0-9]{1,4})?\Z")
PACKAGE_RE = re.compile(r"\A[a-z0-9][a-z0-9@._+-]{0,99}\Z")
CURSOR_THEME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+ -]{0,63}\Z")
_MENU_FONT_RE = re.compile(r'"install\.style\.font\.[a-z0-9-]+"\s*:\s*(\{.*\})\s*,?\s*\Z')
_STYLE_WORDS = frozenset((
    "regular", "book", "normal", "bold", "italic", "oblique", "light", "medium", "semi-bold",
    "semibold", "demi-bold", "ultra-bold", "extra-bold", "heavy", "black", "thin", "ultra-light",
    "extra-light", "semi-light", "condensed", "semi-condensed", "expanded", "small-caps",
))


# --- paths ---------------------------------------------------------------------------------------

def home() -> Path:
    value = os.environ.get("HOME") or ""
    return Path(value) if os.path.isabs(value) else Path.home()


def _xdg(var: str, fallback: Path) -> Path:
    value = os.environ.get(var) or ""
    return Path(value) if os.path.isabs(value) else fallback


def config_home() -> Path:
    return _xdg("XDG_CONFIG_HOME", home() / ".config")


def data_home() -> Path:
    return _xdg("XDG_DATA_HOME", home() / ".local/share")


def omarchy_path() -> Path:
    return _xdg("OMARCHY_PATH", Path("/usr/share/omarchy"))


SYSTEM_ICON_DIRS = (Path("/usr/share/icons"),)


def rendering_file() -> Path:
    return config_home() / "fontconfig" / "conf.d" / RENDERING_FILE_NAME


def shell_toml() -> Path:
    return home() / ".config/omarchy/shell.toml"


def _which(name: str) -> str | None:
    return shutil.which(name)


def has_omarchy() -> bool:
    return _which("omarchy") is not None


def on_hyprland() -> bool:
    return bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))


def _join(errors: list[str]) -> str:
    """The distinct error texts, in order."""
    return "; ".join(dict.fromkeys(e for e in errors if e))


def _err(res, fallback: str) -> str:
    text = res.text() if hasattr(res, "text") else ""
    return (text or fallback).strip()[:400]


# --- small value helpers -------------------------------------------------------------------------

def clean_family(value: object) -> str:
    """A font family name as fontconfig reports it, or "" (control characters, too long, empty)."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > 128 or _CTRL_RE.search(text):
        return ""
    return text


def clamp(value: object, low: float, high: float, default: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def round_half(value: float) -> float:
    return round(value * 2) / 2


def fmt_size(value: float) -> str:
    """12.0 → "12", 10.5 → "10.5"."""
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


# --- gsettings -----------------------------------------------------------------------------------

def parse_gvariant(text: str):
    """The few GVariant texts gsettings prints for these keys: a quoted string, a number, a bool."""
    raw = (text or "").strip()
    if not raw:
        return None
    if raw[0] in "'\"" and len(raw) >= 2 and raw[-1] == raw[0]:
        out, i, body = [], 0, raw[1:-1]
        while i < len(body):
            ch = body[i]
            if ch == "\\" and i + 1 < len(body):
                out.append(body[i + 1])
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    if raw in ("true", "false"):
        return raw == "true"
    token = raw.split()[-1]   # "uint32 24" → "24"
    try:
        return int(token)
    except ValueError:
        pass
    try:
        number = float(token)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def gvariant_string(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


GSETTINGS_KEYS = {
    # key: (kind, check)
    "font-name": "font",
    "document-font-name": "font",
    "text-scaling-factor": "double",
    "font-antialiasing": "enum",
    "font-hinting": "enum",
    "font-rgba-order": "enum",
    "cursor-theme": "cursor",
    "cursor-size": "int",
}
_ENUMS = {"font-antialiasing": ANTIALIASING, "font-hinting": HINTING, "font-rgba-order": RGBA_ORDERS}


def gsettings_available() -> bool:
    return _which("gsettings") is not None


def gsettings_get(key: str):
    if key not in GSETTINGS_KEYS:
        return None
    res = core.run(["gsettings", "get", SCHEMA, key], timeout=5.0, max_bytes=4096)
    if not res.ok:
        return None
    return parse_gvariant(res.out)


def _gsettings_value_text(key: str, value) -> str | None:
    """The checked GVariant text for one key, or None when the value is not allowed."""
    kind = GSETTINGS_KEYS.get(key)
    if kind == "font":
        if not isinstance(value, str) or not value.strip() or len(value) > 160 or _CTRL_RE.search(value):
            return None
        return gvariant_string(value.strip())
    if kind == "cursor":
        if not isinstance(value, str) or not CURSOR_THEME_RE.match(value):
            return None
        return gvariant_string(value)
    if kind == "enum":
        return gvariant_string(value) if value in _ENUMS[key] else None
    if kind == "double":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        if not SCALING_MIN / 100 <= float(value) <= SCALING_MAX / 100:
            return None
        return repr(round(float(value), 4))
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if not CURSOR_SIZE_MIN <= value <= CURSOR_SIZE_MAX:
            return None
        return str(value)
    return None


def gsettings_set(key: str, value) -> tuple[bool, str]:
    text = _gsettings_value_text(key, value)
    if text is None:
        return False, f"Invalid value for {key}"
    res = core.run(["gsettings", "set", SCHEMA, key, text], timeout=5.0, max_bytes=4096)
    return (True, "") if res.ok else (False, _err(res, f"gsettings set {key} failed"))


def gsettings_reset(key: str) -> tuple[bool, str]:
    if key not in GSETTINGS_KEYS:
        return False, f"Unknown key {key}"
    res = core.run(["gsettings", "reset", SCHEMA, key], timeout=5.0, max_bytes=4096)
    return (True, "") if res.ok else (False, _err(res, f"gsettings reset {key} failed"))


def gsettings_snapshot(keys) -> dict:
    """Current values of these keys (for Undo); unreadable keys are left out."""
    out = {}
    for key in keys:
        value = gsettings_get(key)
        if value is not None and _gsettings_value_text(key, value) is not None:
            out[key] = value
    return out


def restore_gsettings(snapshot: object) -> tuple[bool, str]:
    """Undo: write back a snapshot taken with gsettings_snapshot (every value checked again)."""
    if not isinstance(snapshot, dict) or not snapshot:
        return False, "Nothing to undo"
    for key, value in snapshot.items():
        ok, msg = gsettings_set(key, value)
        if not ok:
            return False, msg
    return True, ""


# --- font families -------------------------------------------------------------------------------

def _parse_family_lines(text: str) -> list[str]:
    seen: dict[str, str] = {}
    for line in (text or "").splitlines():
        family = clean_family(line.split(",")[0])
        if family and family.casefold() not in seen:
            seen[family.casefold()] = family
            if len(seen) >= MAX_FAMILIES:
                break
    return sorted(seen.values(), key=str.casefold)


def list_families() -> list[str]:
    """Every font family fontconfig knows (first name of each), sorted, deduplicated."""
    res = core.run(["fc-list", "--format", "%{family[0]}\n"], timeout=20.0, max_bytes=4 * 1024 * 1024)
    return _parse_family_lines(res.out) if res.ok else []


def list_monospace_families() -> list[str]:
    """The families Omarchy offers as monospace fonts (`omarchy font list`), else fontconfig's
    monospaced ones."""
    if has_omarchy():
        res = core.run(["omarchy", "font", "list"], timeout=20.0, max_bytes=1024 * 1024)
        if res.ok:
            return _parse_family_lines(res.out)
    res = core.run(["fc-list", ":spacing=100", "--format", "%{family[0]}\n"], timeout=20.0,
                   max_bytes=1024 * 1024)
    if not res.ok:
        return []
    return [f for f in _parse_family_lines(res.out)
            if not re.search(r"emoji|signwriting|omarchy", f, re.IGNORECASE)]


def current_monospace() -> str:
    if has_omarchy():
        res = core.run(["omarchy", "font", "current"], timeout=10.0, max_bytes=4096)
    else:
        res = core.run(["fc-match", "monospace", "-f", "%{family}\n"], timeout=10.0, max_bytes=4096)
    if not res.ok:
        return ""
    first = (res.out.splitlines() or [""])[0]
    return clean_family(first.split(",")[0])


def parse_font_name(value: object) -> tuple[str, float | None]:
    """A Pango font description ("Adwaita Sans 11", "Noto Sans Bold 10.5", "Font 3, 11") →
    (family with any style words, size or None)."""
    if not isinstance(value, str):
        return "", None
    text = value.strip()
    if not text:
        return "", None
    head, _sep, tail = text.rpartition(" ")
    size = None
    if head and _NUMBER_RE.match(tail.removesuffix("px")):
        size = float(tail.removesuffix("px"))
        text = head
    return clean_family(text.rstrip(", ").strip()), size


def split_style(family: str, families: list[str]) -> str:
    """The plain family of a font description ("Noto Sans Bold" → "Noto Sans") when that one is
    listed; otherwise the text as it is."""
    known = {f.casefold(): f for f in families}
    if family.casefold() in known:
        return known[family.casefold()]
    words = family.split()
    while len(words) > 1 and words[-1].casefold() in _STYLE_WORDS:
        words.pop()
        candidate = " ".join(words)
        if candidate.casefold() in known:
            return known[candidate.casefold()]
    return family


def format_font_name(family: str, size: float) -> str:
    """Pango text for family + size. A family that ends in a number gets a comma so the number is
    not read as the size ("Font 3, 11")."""
    last = family.split()[-1] if family.split() else ""
    sep = ", " if _NUMBER_RE.match(last) else " "
    return f"{family}{sep}{fmt_size(size)}"


def _match_family(family: object, families: list[str]) -> str:
    """The listed spelling of family, or "" when fontconfig does not know it."""
    name = clean_family(family)
    if not name:
        return ""
    for known in families:
        if known.casefold() == name.casefold():
            return known
    return ""


# --- Nerd Fonts (Omarchy's curated list) ----------------------------------------------------------

def _parse_menu_fonts(text: str) -> list[tuple[str, str, str, str]]:
    import json
    out = []
    for line in (text or "").splitlines():
        match = _MENU_FONT_RE.search(line.strip())
        if not match:
            continue
        try:
            entry = json.loads(match.group(1))
        except (ValueError, RecursionError):
            continue
        if not isinstance(entry, dict):
            continue
        label, action = entry.get("label"), entry.get("action")
        if not isinstance(label, str) or not isinstance(action, str):
            continue
        try:
            argv = shlex.split(action)
        except ValueError:
            continue
        if len(argv) != 4 or argv[0] != "omarchy-install-font":
            continue
        _cmd, name, package, family = argv
        label, name, family = clean_family(label), clean_family(name), clean_family(family)
        if (label and name and family and PACKAGE_RE.match(package)
                and not name.startswith("-") and not family.startswith("-")):
            out.append((label, name, package, family))
    return out[:40]


MAX_MENU_BYTES = 2 * 1024 * 1024


def _read_system_text(path: Path, max_bytes: int = MAX_MENU_BYTES) -> str | None:
    """A file of Omarchy's own (root's, or this user's for a dev checkout): a regular file, not a
    link, not writable by group or others, at most max_bytes; None when missing or refused."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.getuid())
                or st.st_mode & 0o022 or st.st_size > max_bytes):
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    return data.decode("utf-8", "replace") if len(data) <= max_bytes else None


def nerd_fonts() -> list[tuple[str, str, str, str]]:
    """(label, name, package, family) of each Nerd Font Omarchy's menu offers to install."""
    text = _read_system_text(omarchy_path() / "default/omarchy/omarchy-menu.jsonc")
    parsed = _parse_menu_fonts(text or "")
    return parsed or list(NERD_FONTS_FALLBACK)


def install_nerd_font(package: object) -> tuple[bool, str]:
    """Install one of Omarchy's curated Nerd Fonts in Omarchy's visible floating terminal
    (`omarchy install font <name> <package> <family>`: the package install, then font set)."""
    for _label, name, pkg, family in nerd_fonts():
        if pkg == package:
            if not has_omarchy():
                return False, "omarchy: not found"
            return core.launch(["omarchy", "install", "font", name, pkg, family])
    return False, "Unknown font package"


# --- 1. Fonts -------------------------------------------------------------------------------------

def read_fonts() -> dict:
    families = list_families()
    out: dict = {
        "families": families,
        "gsettings": gsettings_available(),
        "omarchy": has_omarchy(),
        "monospace_families": [],
        "monospace": "",
        "nerd_fonts": [],
    }
    for key, name in (("interface", "font-name"), ("document", "document-font-name")):
        raw = gsettings_get(name) if out["gsettings"] else None
        family, size = parse_font_name(raw)
        out[key] = {"raw": raw if isinstance(raw, str) else "",
                    "family": split_style(family, families) if family else "",
                    "size": size}
    if out["omarchy"]:
        out["monospace_families"] = list_monospace_families()
        out["monospace"] = current_monospace()
    known = {f.casefold() for f in families}
    out["nerd_fonts"] = [
        {"label": label, "name": name, "package": pkg, "family": family,
         "installed": family.casefold() in known}
        for label, name, pkg, family in nerd_fonts()
    ]
    return out


def set_font(which: str, family: object, size: object) -> tuple[bool, str]:
    """Interface ("font-name") or document ("document-font-name") font: family must be one
    fontconfig lists, size clamped to 6–72 pt in half points."""
    if which not in ("font-name", "document-font-name"):
        return False, "Unknown font setting"
    name = _match_family(family, list_families())
    if not name:
        return False, "Font family not found"
    value = round_half(clamp(size, FONT_SIZE_MIN, FONT_SIZE_MAX, 11.0))
    return gsettings_set(which, format_font_name(name, value))


def set_monospace(family: object) -> tuple[bool, str]:
    """`omarchy font set <family>`: terminals, bar, lock screen and fontconfig's monospace (it
    restarts the shell). Only a family `omarchy font list` offers."""
    if not has_omarchy():
        return False, "omarchy: not found"
    name = _match_family(family, list_monospace_families())
    if not name:
        return False, "Font family not found"
    res = core.run(["omarchy", "font", "set", name], timeout=SHELL_RESTART_TIMEOUT)
    return (True, "") if res.ok else (False, _err(res, "omarchy font set failed"))


def reset_fonts() -> tuple[bool, str]:
    """Interface and document fonts back to the GNOME defaults; the monospace font back to Omarchy's
    default (JetBrainsMono Nerd Font) when that is installed and not already in use."""
    errors = []
    for key in ("font-name", "document-font-name"):
        ok, msg = gsettings_reset(key)
        if not ok:
            errors.append(msg)
    if has_omarchy() and current_monospace().casefold() != OMARCHY_DEFAULT_MONOSPACE.casefold():
        if _match_family(OMARCHY_DEFAULT_MONOSPACE, list_monospace_families()):
            ok, msg = set_monospace(OMARCHY_DEFAULT_MONOSPACE)
            if not ok:
                errors.append(msg)
    return (False, _join(errors)) if errors else (True, "")


# --- 2. Text size ---------------------------------------------------------------------------------

def _read_text(path: Path, limit: int = MAX_CONFIG_BYTES) -> str | None:
    """A regular file owned by this user (a symlink is followed to such a file), or None."""
    try:
        real = _real_target(path)
    except OSError:
        return None
    if real is None:
        return None
    try:
        return hypr_core._read_regular_text(real, limit)
    except OSError:
        return None


def _real_target(path: Path) -> Path | None:
    """The file to read/write for path: itself, or the regular file its symlink points at (dotfile
    managers link configs; Omarchy's own scripts follow such links too). None when absent."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        real = Path(os.path.realpath(path))
        try:
            st = os.lstat(real)
        except FileNotFoundError:
            return None
        path = real
    if not stat.S_ISREG(st.st_mode):
        raise OSError(f"Not a regular file: {path}")
    if st.st_uid != os.getuid():
        raise PermissionError(f"File is not owned by you: {path}")
    return path


def read_desktop_text_size() -> int:
    """Omarchy's one-knob text size in px (the shell's [font] base-size in ~/.config/omarchy/shell.toml)."""
    text = _read_text(shell_toml(), 256 * 1024) or ""
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.split("#")[0].strip()
            continue
        if section == "[font]" and re.match(r"base-size\s*=", stripped):
            value = stripped.split("=", 1)[1].split("#")[0].strip()
            if value.isdigit():
                return int(clamp(int(value), DESKTOP_TEXT_MIN, DESKTOP_TEXT_MAX, DESKTOP_TEXT_DEFAULT))
    return DESKTOP_TEXT_DEFAULT


def set_desktop_text_size(px: object) -> tuple[bool, str]:
    """`omarchy display text size <9–20>`: shell, GTK scaling and terminals together."""
    if not has_omarchy():
        return False, "omarchy: not found"
    value = int(round(clamp(px, DESKTOP_TEXT_MIN, DESKTOP_TEXT_MAX, DESKTOP_TEXT_DEFAULT)))
    res = core.run(["omarchy", "display", "text", "size", str(value)], timeout=30.0)
    return (True, "") if res.ok else (False, _err(res, "omarchy display text size failed"))


def set_text_scaling(percent: object) -> tuple[bool, str]:
    value = int(round(clamp(percent, SCALING_MIN, SCALING_MAX, 100)))
    return gsettings_set("text-scaling-factor", round(value / 100, 4))


# Terminal configs: (id, label, binary, path under ~, Omarchy default size)
TERMINALS = (
    ("alacritty", "Alacritty", "alacritty", ".config/alacritty/alacritty.toml", 9.0),
    ("ghostty", "Ghostty", "ghostty", ".config/ghostty/config", 9.0),
    ("kitty", "Kitty", "kitty", ".config/kitty/kitty.conf", 9.0),
    ("foot", "Foot", "foot", ".config/foot/foot.ini", 9.0),
)
_TERMINAL_IDS = {t[0]: t for t in TERMINALS}


def terminal_config(term_id: str) -> Path:
    return home() / _TERMINAL_IDS[term_id][3]


def _num(text: str) -> float | None:
    text = text.strip().strip("\"'")
    if not _NUMBER_RE.match(text):
        return None
    return float(text)


def _toml_section(line: str) -> str | None:
    match = re.match(r"\s*(\[\[?)\s*([^\]#]+?)\s*\]\]?\s*(#.*)?$", line)
    if not match:
        return None
    return ("[[" if match.group(1) == "[[" else "[") + match.group(2)


def _edit_alacritty(text: str, size: float | None) -> tuple[str, float | None]:
    """Read (size None) or set `size` in the [font] table (or a top-level `font.size`)."""
    lines = text.splitlines()
    section = ""
    found = None
    font_header = None
    for i, line in enumerate(lines):
        sec = _toml_section(line)
        if sec is not None:
            section = sec
            if sec == "[font":
                font_header = i
            continue
        key_re = r"\s*size\s*=\s*([^#]*)" if section == "[font" else (
            r"\s*font\.size\s*=\s*([^#]*)" if section == "" else None)
        if key_re is None:
            continue
        match = re.match(key_re, line)
        if match:
            found = (i, _num(match.group(1)))
            break
    if size is None:
        return text, found[1] if found else None
    value = fmt_size(size)
    if found:
        indent = re.match(r"\s*", lines[found[0]]).group(0)
        key = "font.size" if lines[found[0]].strip().startswith("font.size") else "size"
        lines[found[0]] = f"{indent}{key} = {value}"
    elif font_header is not None:
        lines.insert(font_header + 1, f"size = {value}")
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(["[font]", f"size = {value}"])
    return "\n".join(lines) + "\n", size


def _edit_keyed(text: str, size: float | None, key_re: str, render) -> tuple[str, float | None]:
    """Read/set an active `key = value` / `key value` line (every active one: the last one wins in
    Ghostty and Kitty, so all are set). Missing: appended at the end."""
    lines = text.splitlines()
    hits = [i for i, line in enumerate(lines) if re.match(key_re, line)]
    if size is None:
        if not hits:
            return text, None
        match = re.match(key_re, lines[hits[-1]])
        return text, _num(match.group(1).split("#")[0]) if match else None
    for i in hits:
        indent = re.match(r"\s*", lines[i]).group(0)
        lines[i] = indent + render(size)
    if not hits:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(render(size))
    return "\n".join(lines) + "\n", size


def _edit_foot(text: str, size: float | None) -> tuple[str, float | None]:
    """The primary font's `:size=` in the first `font=` line of [main] (or before any section)."""
    lines = text.splitlines()
    section = "main"
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.strip("[] ").lower()
            continue
        if section != "main":
            continue
        match = re.match(r"(\s*font\s*=\s*)(.*)$", line)
        if not match:
            continue
        prefix, value = match.group(1), match.group(2)
        primary, comma, rest = value.partition(",")
        size_match = re.search(r":size=([0-9.]+)", primary)
        if size is None:
            return text, _num(size_match.group(1)) if size_match else None
        if size_match:
            primary = primary[:size_match.start()] + f":size={fmt_size(size)}" + primary[size_match.end():]
        else:
            primary = primary.rstrip() + f":size={fmt_size(size)}"
        lines[i] = prefix + primary + comma + rest
        return "\n".join(lines) + "\n", size
    if size is None:
        return text, None
    raise ValueError("No font= line in foot.ini")


def _edit_terminal(term_id: str, text: str, size: float | None) -> tuple[str, float | None]:
    if term_id == "alacritty":
        return _edit_alacritty(text, size)
    if term_id == "ghostty":
        return _edit_keyed(text, size, r"\s*font-size\s*=\s*(.*)$", lambda s: f"font-size = {fmt_size(s)}")
    if term_id == "kitty":
        return _edit_keyed(text, size, r"\s*font_size\s+(.*)$", lambda s: f"font_size {float(s):.1f}")
    if term_id == "foot":
        return _edit_foot(text, size)
    raise ValueError("Unknown terminal")


def read_terminals() -> list[dict]:
    """Each installed terminal (its program is on PATH): config path, current size, Omarchy default."""
    out = []
    for term_id, label, binary, rel, default in TERMINALS:
        if _which(binary) is None:
            continue
        path = home() / rel
        text = _read_text(path)
        size = None
        if text is not None:
            try:
                _t, size = _edit_terminal(term_id, text, None)
            except ValueError:
                size = None
        out.append({
            "id": term_id, "label": label, "path": str(path), "display_path": "~/" + rel,
            "exists": text is not None, "size": size, "default": default,
            # Kitty: Omarchy creates a missing kitty.conf (omarchy font set does too).
            "creatable": term_id == "kitty",
        })
    return out


def set_terminal_size(term_id: object, size: object) -> tuple[bool, str]:
    """Set only the size key in this terminal's own config (atomic, the rest kept), then nudge the
    running terminals to reload (Kitty USR1, Ghostty USR2; Alacritty reloads by itself)."""
    if term_id not in _TERMINAL_IDS:
        return False, "Unknown terminal"
    value = round_half(clamp(size, TERMINAL_SIZE_MIN, TERMINAL_SIZE_MAX, 9.0))
    path = terminal_config(term_id)  # type: ignore[arg-type]
    try:
        real = _real_target(path)
    except OSError as exc:
        return False, str(exc)
    if real is None:
        if term_id != "kitty":
            return False, f"{path} not found"
        real, text, mode = path, "", 0o644
    else:
        text = _read_text(real)
        if text is None:
            return False, f"Could not read {path}"
        mode = os.lstat(real).st_mode & 0o777
    try:
        updated, _size = _edit_terminal(term_id, text, value)  # type: ignore[arg-type]
        hypr_core._atomic_write_text(real, updated, mode=mode or 0o644)
    except (OSError, ValueError) as exc:
        return False, str(exc)
    if term_id in _RELOAD_SIGNALS:
        signal_own_terminals(term_id)  # type: ignore[arg-type]
    return True, ""


_RELOAD_SIGNALS = {"kitty": signal.SIGUSR1, "ghostty": signal.SIGUSR2}
PROC_SCAN_MAX = 65536
PROC_DIR = "/proc"


def signal_own_terminals(term_id: str) -> int:
    """Tell this user's running Kitty / Ghostty to reload their config (USR1 / USR2): only processes
    of this user whose executable is the terminal's own binary on PATH (never a process merely named
    kitty, whose default USR1 action would end it). Returns how many were signalled."""
    sig = _RELOAD_SIGNALS.get(term_id)
    binary = next((b for t, _l, b, _r, _d in TERMINALS if t == term_id), None)
    found = _which(binary) if sig is not None and binary else None
    if not found:
        return 0
    target = os.path.realpath(found)
    uid, me, count = os.getuid(), os.getpid(), 0
    try:
        with os.scandir(PROC_DIR) as it:
            for n, ent in enumerate(it):
                if n >= PROC_SCAN_MAX:
                    break
                if not ent.name.isdigit() or int(ent.name) == me:
                    continue
                try:
                    if os.stat(f"{PROC_DIR}/{ent.name}").st_uid != uid:
                        continue
                    exe = os.readlink(f"{PROC_DIR}/{ent.name}/exe")
                    if exe not in (target, target + " (deleted)"):
                        continue
                    os.kill(int(ent.name), sig)
                    count += 1
                except (OSError, ValueError):
                    continue
    except OSError:
        return count
    return count


def read_text_size() -> dict:
    factor = gsettings_get("text-scaling-factor") if gsettings_available() else None
    percent = None
    if isinstance(factor, (int, float)) and not isinstance(factor, bool):
        percent = int(round(clamp(factor * 100, SCALING_MIN, SCALING_MAX, 100)))
    return {
        "omarchy": has_omarchy(),
        "desktop_px": read_desktop_text_size(),
        "scaling_percent": percent,
        "terminals": read_terminals(),
    }


def reset_text_size() -> tuple[bool, str]:
    """Omarchy's own reset (`omarchy display text size reset`: shell 12 px, GTK 1.0, terminals 9 pt);
    without Omarchy only the GTK scaling factor."""
    if has_omarchy():
        res = core.run(["omarchy", "display", "text", "size", "reset"], timeout=30.0)
        return (True, "") if res.ok else (False, _err(res, "omarchy display text size reset failed"))
    return gsettings_reset("text-scaling-factor")


# --- 3. Text rendering ----------------------------------------------------------------------------

def read_rendering() -> dict:
    available = gsettings_available()
    path = rendering_file()
    managed = False
    text = _read_text(path, 64 * 1024)
    if text is not None:
        managed = RENDERING_MARKER in text
    shown = str(path)
    if path.is_relative_to(home()):
        shown = "~/" + str(path.relative_to(home()))
    out = {"gsettings": available, "file": str(path), "display_file": shown,
           "file_present": text is not None, "managed": managed}
    for key, name, choices, default in (
        ("antialiasing", "font-antialiasing", ANTIALIASING, "grayscale"),
        ("hinting", "font-hinting", HINTING, "slight"),
        ("rgba", "font-rgba-order", RGBA_ORDERS, "rgb"),
    ):
        value = gsettings_get(name) if available else None
        out[key] = value if value in choices else default
    return out


def render_fontconfig(antialiasing: str, hinting: str, rgba: str) -> str:
    """The managed fontconfig file for these choices (pure)."""
    aa_on = antialiasing != "none"
    sub = antialiasing == "rgba"
    edits = [
        f'    <edit name="antialias" mode="assign"><bool>{"true" if aa_on else "false"}</bool></edit>',
        f'    <edit name="hinting" mode="assign"><bool>{"false" if hinting == "none" else "true"}</bool></edit>',
        f'    <edit name="hintstyle" mode="assign"><const>hint{hinting}</const></edit>',
        f'    <edit name="rgba" mode="assign"><const>{rgba if sub else "none"}</const></edit>',
        f'    <edit name="lcdfilter" mode="assign"><const>{"lcddefault" if sub else "lcdnone"}</const></edit>',
    ]
    return "\n".join([
        '<?xml version="1.0"?>',
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">',
        f"<!-- {RENDERING_MARKER}: managed by Omarchy Settings Manager (Appearance, Text rendering).",
        "     Apply there rewrites this file and Reset removes it. -->",
        "<fontconfig>",
        '  <match target="font">',
        *edits,
        "  </match>",
        "</fontconfig>",
        "",
    ])


def _owned_rendering_file(path: Path) -> tuple[bool, str]:
    """(present and ours, error) — a file of that name without our marker is the user's own."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False, ""
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False, f"{path} is not a regular file; left alone"
    text = _read_text(path, 64 * 1024)
    if text is None or RENDERING_MARKER not in text:
        return False, f"{path} was not written by Settings Manager; left alone"
    return True, ""


def set_rendering(antialiasing: object, hinting: object, rgba: object) -> tuple[bool, str]:
    if antialiasing not in ANTIALIASING or hinting not in HINTING or rgba not in RGBA_ORDERS:
        return False, "Invalid text rendering choice"
    path = rendering_file()
    _ours, err = _owned_rendering_file(path)
    if err:
        return False, err
    errors = []
    if gsettings_available():
        for key, value in (("font-antialiasing", antialiasing), ("font-hinting", hinting),
                           ("font-rgba-order", rgba)):
            ok, msg = gsettings_set(key, value)
            if not ok:
                errors.append(msg)
    try:
        hypr_core._verify_safe_dir(config_home(), create=True)
        hypr_core._verify_safe_dir(path.parent.parent, create=True)
        hypr_core._atomic_write_text(path, render_fontconfig(antialiasing, hinting, rgba), mode=0o644)  # type: ignore[arg-type]
    except OSError as exc:
        errors.append(str(exc))
    return (False, _join(errors)) if errors else (True, "")


def reset_rendering() -> tuple[bool, str]:
    errors = []
    if gsettings_available():
        for key in ("font-antialiasing", "font-hinting", "font-rgba-order"):
            ok, msg = gsettings_reset(key)
            if not ok:
                errors.append(msg)
    path = rendering_file()
    ours, err = _owned_rendering_file(path)
    if err:
        errors.append(err)
    elif ours:
        try:
            path.unlink()
        except OSError as exc:
            errors.append(str(exc))
    return (False, _join(errors)) if errors else (True, "")


# --- 4. CJK glyph forms ---------------------------------------------------------------------------

def read_cjk() -> dict:
    if not has_omarchy():
        return {"available": False, "variant": "default"}
    res = core.run(["omarchy", "font", "cjk"], timeout=10.0, max_bytes=4096)
    value = (res.out.strip().splitlines() or [""])[0].strip().lower() if res.ok else ""
    return {"available": res.ok, "variant": value if value in CJK_VARIANTS else "default"}


def set_cjk(variant: object) -> tuple[bool, str]:
    """`omarchy font cjk <variant>` (restarts the shell)."""
    if variant not in CJK_VARIANTS:
        return False, "Invalid CJK variant"
    if not has_omarchy():
        return False, "omarchy: not found"
    res = core.run(["omarchy", "font", "cjk", str(variant)], timeout=SHELL_RESTART_TIMEOUT)
    return (True, "") if res.ok else (False, _err(res, "omarchy font cjk failed"))


# --- 5. Cursor -----------------------------------------------------------------------------------

def icon_dirs() -> list[Path]:
    return [data_home() / "icons", home() / ".icons", *SYSTEM_ICON_DIRS]


def list_cursor_themes() -> list[dict]:
    """Installed cursor themes: a folder with cursors/ (XCursor) or a hyprcursor manifest, in
    ~/.local/share/icons, ~/.icons and /usr/share/icons (the first one found wins)."""
    seen: dict[str, dict] = {}
    for base in icon_dirs():
        try:
            entries = sorted(os.scandir(base), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if len(seen) >= MAX_CURSOR_THEMES:
                break
            name = entry.name
            if name in seen or not CURSOR_THEME_RE.match(name):
                continue
            try:
                if not entry.is_dir():
                    continue
                folder = Path(entry.path)
                xcursor = (folder / "cursors").is_dir()
                hyprcursor = (folder / "manifest.hl").is_file() or (folder / "manifest.toml").is_file()
            except OSError:
                continue
            if xcursor or hyprcursor:
                seen[name] = {"name": name, "hyprcursor": hyprcursor}
    return sorted(seen.values(), key=lambda t: t["name"].casefold())


def read_cursor() -> dict:
    available = gsettings_available()
    theme = gsettings_get("cursor-theme") if available else None
    size = gsettings_get("cursor-size") if available else None
    managed = hypr_core.read_managed_state().get("cursor") or {}
    if isinstance(managed, dict) and CURSOR_THEME_RE.match(str(managed.get("theme") or "")):
        theme = managed["theme"]
        size = managed.get("size", size)
    if not isinstance(size, int) or isinstance(size, bool):
        size = CURSOR_SIZE_DEFAULT
    return {
        "themes": list_cursor_themes(),
        "theme": theme if isinstance(theme, str) and CURSOR_THEME_RE.match(theme) else "",
        "size": int(clamp(size, CURSOR_SIZE_MIN, CURSOR_SIZE_MAX, CURSOR_SIZE_DEFAULT)),
        "gsettings": available,
        "hyprland": on_hyprland(),
    }


def _apply_cursor_live(theme: str, size: int) -> tuple[bool, str]:
    if not on_hyprland():
        return True, ""
    res = core.run(["hyprctl", "setcursor", theme, str(size)], timeout=10.0)
    return (True, "") if res.ok else (False, _err(res, "hyprctl setcursor failed"))


def set_cursor(theme: object, size: object) -> tuple[bool, str]:
    """Cursor theme + size: gsettings (GTK apps), the Hyprland env (XCURSOR_*/HYPRCURSOR_* in the
    managed settings-manager.lua, for apps started later and the next login) and live with
    `hyprctl setcursor`.

    Runs under hypr_core.managed_state_lock(): it waits for a running Displays/Input/Animations/
    Shortcuts save, and its read-modify-write + rollback touch only the cursor entry of the state
    re-read under the lock."""
    themes = {t["name"]: t for t in list_cursor_themes()}
    if not isinstance(theme, str) or theme not in themes:
        return False, "Cursor theme not found"
    value = int(round(clamp(size, CURSOR_SIZE_MIN, CURSOR_SIZE_MAX, CURSOR_SIZE_DEFAULT)))
    entry = {"theme": theme, "size": value, "hyprcursor": bool(themes[theme]["hyprcursor"])}
    try:
        with hypr_core.managed_state_lock():
            errors = []
            if gsettings_available():
                for key, val in (("cursor-theme", theme), ("cursor-size", value)):
                    ok, msg = gsettings_set(key, val)
                    if not ok:
                        errors.append(msg)

            def change(state: dict) -> None:
                state["cursor"] = dict(entry)

            ok, msg = hypr_core.update_managed_state(change, reload=on_hyprland())
            if not ok:
                errors.append(msg)
            ok, msg = _apply_cursor_live(theme, value)
            if not ok:
                errors.append(msg)
    except OSError as exc:
        return False, str(exc)
    return (False, _join(errors)) if errors else (True, "")


def reset_cursor() -> tuple[bool, str]:
    """gsettings back to their defaults, the cursor lines out of settings-manager.lua (Omarchy's
    XCURSOR_SIZE 24 applies again), and live to the default theme at 24 (locked like set_cursor)."""
    try:
        with hypr_core.managed_state_lock():
            errors = []
            if gsettings_available():
                for key in ("cursor-theme", "cursor-size"):
                    ok, msg = gsettings_reset(key)
                    if not ok:
                        errors.append(msg)
            if "cursor" in hypr_core.read_managed_state():
                def change(state: dict) -> None:
                    state.pop("cursor", None)

                ok, msg = hypr_core.update_managed_state(change, reload=on_hyprland())
                if not ok:
                    errors.append(msg)
            theme = gsettings_get("cursor-theme") if gsettings_available() else None
            if not isinstance(theme, str) or not CURSOR_THEME_RE.match(theme):
                theme = "Adwaita"
            ok, msg = _apply_cursor_live(theme, CURSOR_SIZE_DEFAULT)
            if not ok:
                errors.append(msg)
    except OSError as exc:
        return False, str(exc)
    return (False, _join(errors)) if errors else (True, "")


# --- 6. Shell text colour (Omarchy) ----------------------------------------------------------------

# The shell surfaces whose `text` colour this sets. The shell reads ~/.config/omarchy/shell.toml as
# its machine-level override over the active theme's shell.toml (user keys win, see
# Commons/Color.qml mergeShell), so these lines survive theme switches.
SHELL_TEXT_SECTIONS = ("bar", "popups", "tooltip", "notifications", "launcher", "menu")
SHELL_MARKER = "# settings-manager"
SHELL_SAVED_PREFIX = "# settings-manager-saved: "
SHELL_TOML_MAX = 256 * 1024
HEX_COLOUR_RE = re.compile(r"\A#[0-9a-fA-F]{6}\Z")
_SHELL_HEADER_RE = re.compile(r"\A\s*\[([^\[\]#]*)\]\s*(#.*)?\Z")
_SHELL_ARRAY_HEADER_RE = re.compile(r"\A\s*\[\[")
_SHELL_TEXT_KEY_RE = re.compile(r"\A\s*text\s*=")
_SHELL_OUR_HEADER_RE = re.compile(r"\A\[[a-z]+\] # settings-manager\Z")
_SHELL_OURS_RE = re.compile(r"\A\s*text\s*=\s*\"(#[0-9a-fA-F]{6})\"\s*# settings-manager\s*\Z")


def clean_hex_colour(value: object) -> str | None:
    """'#rrggbb' in lower case, or None (anything else is refused, never written)."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value.lower() if HEX_COLOUR_RE.match(value) else None



PALETTE_GREYS = ("#ffffff", "#e6e6e6", "#cccccc", "#b3b3b3", "#999999", "#808080", "#4d4d4d", "#000000")


def palette_colours(theme_colours: object) -> list[str]:
    """The Shell text colour palette: the theme's colours (only valid #rrggbb, an #rrggbbaa's
    alpha dropped), then greys; no duplicates, at most 24."""
    out: list[str] = []
    values = list(theme_colours.values()) if isinstance(theme_colours, dict) else []
    for value in [*values[:32], *PALETTE_GREYS]:
        hex_value = clean_hex_colour(value[:7]) if isinstance(value, str) and len(value) in (7, 9) else None
        if hex_value and hex_value not in out:
            out.append(hex_value)
    return out[:24]

def _shell_blocks(text: str) -> tuple[list[str], list[tuple[str, str | None, list[str]]]]:
    """(lines before the first table, [(header line, table name or None, body lines)])."""
    pre: list[str] = []
    blocks: list[tuple[str, str | None, list[str]]] = []
    for line in text.splitlines():
        if _SHELL_ARRAY_HEADER_RE.match(line):
            blocks.append((line, None, []))
            continue
        header = _SHELL_HEADER_RE.match(line)
        if header:
            blocks.append((line, header.group(1).strip(), []))
            continue
        (blocks[-1][2] if blocks else pre).append(line)
    return pre, blocks


def _edit_shell_body(body: list[str], color: str | None) -> list[str]:
    """One of our tables: our line out; with a colour, the user's own `text` line kept as a saved
    comment and ours added after the last non-empty line; without one (reset), the saved line back
    unless the user has set a new `text` line since."""
    body = [line for line in body if not _SHELL_OURS_RE.match(line)]
    own = [i for i, line in enumerate(body) if _SHELL_TEXT_KEY_RE.match(line)]
    saved = [i for i, line in enumerate(body) if line.startswith(SHELL_SAVED_PREFIX)]
    if color is None:
        out = []
        for i, line in enumerate(body):
            if i in saved:
                original = line[len(SHELL_SAVED_PREFIX):]
                if own or not _SHELL_TEXT_KEY_RE.match(original) or i != saved[-1]:
                    continue        # a newer own line wins; only the last saved one comes back
                line = original
            out.append(line)
        return out
    if own:
        # The newest own value is what a reset puts back; older saved comments are dropped.
        keep = own[-1]
        body = [(SHELL_SAVED_PREFIX + line if i == keep else line)
                for i, line in enumerate(body)
                if i not in saved and (i not in own or i == keep)]
    at = len(body)
    while at > 0 and not body[at - 1].strip():
        at -= 1
    body.insert(at, f'text = "{color}" {SHELL_MARKER}')
    return body


def shell_text_set(text: str, color: str | None) -> str:
    """shell.toml text with our `text = "#rrggbb" # settings-manager` line in every
    SHELL_TEXT_SECTIONS table (a missing table is appended at the end, its header marked too), or,
    with color None, only our lines taken out again (and a marked table of ours once it is empty).
    Every other line stays as it is."""
    pre, blocks = _shell_blocks(text)
    out = list(pre)
    seen: set[str] = set()
    for header, name, body in blocks:
        if name in SHELL_TEXT_SECTIONS:
            seen.add(name)
            body = _edit_shell_body(body, color)
            if color is None and _SHELL_OUR_HEADER_RE.match(header) and not any(l.strip() for l in body):
                if out and not out[-1].strip():
                    out.pop()                      # the blank line we put above our table
                continue                           # a table we added, empty again: gone
        out.append(header)
        out.extend(body)
    if color is not None:
        for name in SHELL_TEXT_SECTIONS:
            if name in seen:
                continue
            if out and out[-1].strip():
                out.append("")
            out.extend((f"[{name}] {SHELL_MARKER}", f'text = "{color}" {SHELL_MARKER}'))
    return "\n".join(out) + "\n" if out else ""


def shell_text_colour(text: str) -> str | None:
    """The shell text colour we set (our line in [bar]), or None."""
    _pre, blocks = _shell_blocks(text)
    for _header, name, body in blocks:
        if name != "bar":
            continue
        for line in body:
            match = _SHELL_OURS_RE.match(line)
            if match:
                return match.group(1).lower()
    return None


def _read_shell_toml() -> tuple[Path, str | None]:
    """(file to write, its text or None when absent). A symlink is followed to a regular file of
    this user (Omarchy's own `>` writes follow it too); anything else, or a file over 256 KiB, is
    refused with OSError so it is never overwritten with only our lines."""
    path = shell_toml()
    real = _real_target(path)
    if real is None:
        if os.path.lexists(path):
            raise OSError(f"Not a regular file: {path}")  # a dangling symlink
        return path, None
    text = hypr_core._read_regular_text(real, SHELL_TOML_MAX)
    return real, text


def _write_shell_toml(path: Path, text: str) -> None:
    """Write in place (truncate + write), not by rename: the shell watches this file, and Omarchy's
    `omarchy display text size` writes it the same way. Never follows a symlink here (path is the
    resolved target) and checks the opened file is this user's regular file."""
    data = text.encode("utf-8")
    if len(data) > SHELL_TOML_MAX:
        raise OSError(f"File exceeds size limit: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o644)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"Not a regular file: {path}")
        if st.st_uid != os.getuid():
            raise PermissionError(f"File is not owned by you: {path}")
        os.ftruncate(fd, 0)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"Short write: {path}")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


SHELL_TOML_SHOWN = "~/.config/omarchy/shell.toml"


def read_shell_text() -> dict:
    if not has_omarchy():
        return {"available": False, "color": None, "file": SHELL_TOML_SHOWN}
    try:
        _path, text = _read_shell_toml()
    except OSError as exc:
        return {"available": True, "color": None, "file": SHELL_TOML_SHOWN, "error": str(exc)[:400]}
    return {"available": True, "color": shell_text_colour(text or ""), "file": SHELL_TOML_SHOWN}


def set_shell_text(color: object) -> dict:
    """Our marked `text` line in the shell's surfaces (bar, popups, tooltip, notifications, launcher,
    menu) of ~/.config/omarchy/shell.toml; the shell picks it up live. Undo puts the old colour back
    (or resets when there was none)."""
    value = clean_hex_colour(color)
    if value is None:
        return {"ok": False, "error": "A colour as #rrggbb"}
    if not has_omarchy():
        return {"ok": False, "error": "omarchy: not found"}
    try:
        path, text = _read_shell_toml()
        old = shell_text_colour(text or "")
        _write_shell_toml(path, shell_text_set(text or "", value))
    except OSError as exc:
        return {"ok": False, "error": str(exc)[:400]}
    undo = (lambda: set_shell_text(old)) if old else reset_shell_text
    return {"ok": True, "error": "", "undo": undo}


def reset_shell_text() -> tuple[bool, str]:
    """Only our marked lines out again (and a `text` line of the user's own that we set aside back);
    the theme's text colour applies again. Nothing is written when there is nothing of ours."""
    try:
        path, text = _read_shell_toml()
        if text is None:
            return True, ""
        updated = shell_text_set(text, None)
        if updated != text:
            _write_shell_toml(path, updated)
    except OSError as exc:
        return False, str(exc)[:400]
    return True, ""


# --- everything for the page ---------------------------------------------------------------------

def read_all() -> dict:
    """One call for the Appearance page; a failing part reports its error instead of the others."""
    out: dict = {}
    for key, reader in (("fonts", read_fonts), ("text_size", read_text_size),
                        ("rendering", read_rendering), ("cjk", read_cjk), ("cursor", read_cursor),
                        ("shell_text", read_shell_text)):
        try:
            out[key] = reader()
        except Exception as exc:  # noqa: BLE001 - one part must never take the page down
            out[key] = {"error": str(exc)[:400]}
    return out
