"""Hyprland / Omarchy shortcuts backend for Settings Manager.

Standard library only, no GTK. Reads live compositor bindings via `hyprctl binds`
(plain text — Hyprland 0.56 emits malformed JSON for `-j binds`), enriches them
with Omarchy's default binding files (read-only) and user/plugin Lua files in
`~/.config/hypr/`, categorizes shortcuts into intuitive subcategories, checks
key conflicts, and renders managed additions, overrides, and disables into one
deterministic `~/.config/hypr/settings-manager-shortcuts.lua` backed by private
JSON state in `~/.config/omarchy/settings-manager/shortcuts.json`.

`~/.config/hypr/hyprland.lua` is never modified on read/load; only on explicit
save does this module append a single marked hook line
(`-- omarchy-settings-manager-shortcuts`) if `hyprland.lua` exists as a regular,
non-symlink file owned by the current user. Every save reloads Hyprland, checks
`hyprctl configerrors`, and rolls back automatically on any new error.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import shlex
import stat
import tempfile
from pathlib import Path

import hypr_core
import plugins_core as core

HYPR_DIR = Path.home() / ".config/hypr"
STATE_FILE = Path.home() / ".config/omarchy/settings-manager/shortcuts.json"
SHORTCUTS_LUA_NAME = "settings-manager-shortcuts.lua"
HYPRLAND_LUA_NAME = "hyprland.lua"
HOOK_MARKER = "-- omarchy-settings-manager-shortcuts"
HOOK_LINE = (
    'pcall(dofile, os.getenv("HOME") .. "/.config/hypr/settings-manager-shortcuts.lua") '
    "-- omarchy-settings-manager-shortcuts"
)

CAPTURE_SUBMAP = "settings-manager-capture"
CAPTURE_ESCAPE = "SUPER + Escape"
CAPTURE_LUA = (
    f'hl.define_submap("{CAPTURE_SUBMAP}", function() '
    f'hl.bind("{CAPTURE_ESCAPE}", hl.dsp.submap("reset")) end)'
)

MAX_LUA_BYTES = 512 * 1024
MAX_DESKTOP_BYTES = 64 * 1024
MAX_DESKTOP_FILES = 4000          # .desktop files read by list_desktop_apps, all folders together
MAX_DESKTOP_SCAN = 20000          # directory entries looked at per folder
MAX_DESKTOP_ACTIONS = 20          # [Desktop Action …] entries kept per app
MAX_DESC_LEN = 120
MAX_CMD_LEN = 512

DIALOG_MIN_SIZE = (460, 420)
DIALOG_MAX_SIZE = (1600, 1200)


def normalize_dialog_size(raw: object) -> tuple[int, int] | None:
    """Validate a persisted [width, height] pair for the shortcut dialog."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    w, h = raw[0], raw[1]
    if isinstance(w, bool) or isinstance(h, bool) or not isinstance(w, int) or not isinstance(h, int):
        return None
    min_w, min_h = DIALOG_MIN_SIZE
    max_w, max_h = DIALOG_MAX_SIZE
    return (max(min_w, min(max_w, w)), max(min_h, min(max_h, h)))

# --- Modifiers & keys ----------------------------------------------------------------------------

MOD_BITS = {"SHIFT": 1, "CTRL": 4, "ALT": 8, "SUPER": 64}
MOD_ORDER = ("SUPER", "SHIFT", "CTRL", "ALT")
MOD_ALIASES = {
    "SUPER": "SUPER", "WIN": "SUPER", "LOGO": "SUPER", "MOD4": "SUPER", "META": "SUPER",
    "SHIFT": "SHIFT",
    "CTRL": "CTRL", "CONTROL": "CTRL",
    "ALT": "ALT", "MOD1": "ALT",
}
MOD_LABELS = {"SUPER": "Super", "SHIFT": "Shift", "CTRL": "Ctrl", "ALT": "Alt"}

# Conflict classes (same model as App Manager).
FREE = "free"
SAME = "same"
MANAGED = "managed"
CUSTOM = "custom"
OMARCHY = "omarchy"

# Subcategory keys in display order.
CATEGORIES = (
    "custom",
    "apps",
    "navigation",
    "windows",
    "system",
    "media",
    "clipboard",
    "originals",
    "disabled",
)

EDITABLE_CATEGORIES = (
    "custom",
    "apps",
    "navigation",
    "windows",
    "system",
    "media",
    "clipboard",
)

# Built-in Hyprland / Omarchy actions available in the "New shortcut" dialog.
BUILTIN_ACTIONS: tuple[dict, ...] = (
    {"id": "close", "label": "Close window", "category": "windows",
     "kind": "omarchy_expr", "value": "hl.dsp.window.close()"},
    {"id": "close_all", "label": "Close all windows", "category": "windows",
     "kind": "command", "value": "omarchy-hyprland-window-close-all"},
    {"id": "fullscreen", "label": "Full screen", "category": "windows",
     "kind": "omarchy_expr", "value": 'hl.dsp.window.fullscreen({ mode = "fullscreen" })'},
    {"id": "fullwidth", "label": "Full width", "category": "windows",
     "kind": "omarchy_expr", "value": 'hl.dsp.window.fullscreen({ mode = "maximized" })'},
    {"id": "float", "label": "Toggle window floating/tiling", "category": "windows",
     "kind": "omarchy_expr", "value": 'hl.dsp.window.float({ action = "toggle" })'},
    {"id": "split", "label": "Toggle window split", "category": "windows",
     "kind": "omarchy_expr", "value": 'hl.dsp.layout("togglesplit")'},
    {"id": "pseudo", "label": "Pseudo window", "category": "windows",
     "kind": "omarchy_expr", "value": "hl.dsp.window.pseudo()"},
    {"id": "pop", "label": "Pop window out (float & pin)", "category": "windows",
     "kind": "command", "value": "omarchy-hyprland-window-pop"},
    {"id": "cycle_layout", "label": "Cycle workspace layout", "category": "windows",
     "kind": "command", "value": "omarchy-hyprland-workspace-layout-toggle"},
    {"id": "focus_left", "label": "Focus on left window", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ direction = "l" })'},
    {"id": "focus_right", "label": "Focus on right window", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ direction = "r" })'},
    {"id": "focus_up", "label": "Focus on above window", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ direction = "u" })'},
    {"id": "focus_down", "label": "Focus on below window", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ direction = "d" })'},
    {"id": "ws_next", "label": "Next workspace", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ workspace = "m+1" })'},
    {"id": "ws_prev", "label": "Previous workspace", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ workspace = "m-1" })'},
    {"id": "ws_former", "label": "Former workspace", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.focus({ workspace = "previous_per_monitor" })'},
    {"id": "scratchpad", "label": "Toggle scratchpad", "category": "navigation",
     "kind": "omarchy_expr", "value": 'hl.dsp.workspace.toggle_special("scratchpad")'},
    {"id": "menu_root", "label": "Omarchy menu", "category": "system",
     "kind": "omarchy_expr", "value": '{ menu = "root" }'},
    {"id": "menu_system", "label": "System menu", "category": "system",
     "kind": "omarchy_expr", "value": '{ menu = "system" }'},
    {"id": "menu_theme", "label": "Theme menu", "category": "system",
     "kind": "omarchy_expr", "value": '{ menu = "theme" }'},
    {"id": "toggle_bar", "label": "Toggle top bar", "category": "system",
     "kind": "command", "value": "omarchy-toggle-bar"},
    {"id": "lock", "label": "Lock system", "category": "system",
     "kind": "command", "value": "omarchy-system-lock"},
    {"id": "screenshot", "label": "Screenshot", "category": "media",
     "kind": "command", "value": "omarchy-capture-screenshot"},
    {"id": "screenrecord", "label": "Screenrecording", "category": "media",
     "kind": "command", "value": "omarchy-capture-screenrecording"},
    {"id": "colorpicker", "label": "Color picker", "category": "media",
     "kind": "command", "value": "pkill hyprpicker || hyprpicker -a"},
    {"id": "ocr", "label": "Extract text (OCR) from screenshot", "category": "media",
     "kind": "command", "value": "omarchy-capture-text"},
    {"id": "clipboard", "label": "Clipboard manager", "category": "clipboard",
     "kind": "omarchy_expr", "value": '{ panel = "omarchy.clipboard" }'},
    {"id": "emojis", "label": "Emojis", "category": "clipboard",
     "kind": "omarchy_expr", "value": '{ panel = "omarchy.emojis" }'},
    {"id": "terminal", "label": "Terminal", "category": "apps",
     "kind": "omarchy_expr", "value": "o.launch_terminal()"},
    {"id": "browser", "label": "Browser", "category": "apps",
     "kind": "omarchy_expr", "value": '{ omarchy = "browser" }'},
    {"id": "files", "label": "File manager", "category": "apps",
     "kind": "omarchy_expr", "value": '{ omarchy = "files" }'},
    {"id": "settings_manager", "label": "Settings Manager", "category": "system",
     "kind": "command", "value": shlex.quote(str(Path(__file__).resolve().parent / "settings-manager")) + " --toggle"},
)

_KEY_RE = re.compile(r"\A(?:code:\d{1,3}|mouse:\d{1,3}|mouse_(?:up|down)|[A-Za-z0-9_]{1,32})\Z")
_EDITABLE_KEY_RE = re.compile(r"\A(?:code:\d{1,3}|[A-Za-z0-9_]{1,32})\Z")
_ID_RE = re.compile(r"\A[A-Za-z0-9_.-]{1,64}\Z")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

# Parsing Lua binding files (Omarchy 4.0–4.6 & plain Hyprland Lua).
# `o.bind("KEYS", "Description", action)` (Omarchy) and `hl.bind("KEYS", action, { description = … })`
# (plain Hyprland Lua): the quoted description/nil in second place is optional.
_BIND_RE = re.compile(
    r'\b(o\.(?:re)?bind(?:_toggle|_hold)?|hl\.bind)\(\s*"([^"]+)"\s*,\s*(?:(?:"([^"]*)"|nil)\s*,\s*)?(.*)'
)
_BIND_CONCAT_RE = re.compile(
    r'\b(o\.(?:re)?bind(?:_toggle)?)\(\s*"([^"]+)"\s*\.\.\s*([A-Za-z0-9_.(""\')]+)\s*,\s*"([^"]*)"\s*,\s*(.*)'
)
_UNBIND_RE = re.compile(r'\bhl\.unbind\(\s*"([^"]+)"\s*\)')

# Strict argument grammar for safe Omarchy / Hyprland Lua expressions:
# ONLY empty args, primitive literals (double-quoted strings without control chars or
# unescaped quotes/backslashes, numbers, booleans), or a single flat `{ key = prim, ... }` table.
_LUA_STR = r'"(?:\\["\\]|[^"\\\x00-\x1f\x7f]){0,200}"'
_LUA_NUM = r'-?\d{1,6}(?:\.\d{1,4})?'
_LUA_BOOL = r'(?:true|false)'
_LUA_PRIM = rf'(?:{_LUA_STR}|{_LUA_NUM}|{_LUA_BOOL})'
_LUA_IDENT = r'[A-Za-z_][A-Za-z0-9_]{0,31}'
_LUA_FLAT_TABLE = (
    rf'\{{\s*(?:{_LUA_IDENT}\s*=\s*{_LUA_PRIM}'
    rf'(?:\s*,\s*{_LUA_IDENT}\s*=\s*{_LUA_PRIM}){{0,11}}\s*,?)?\s*\}}'
)
_LUA_CALL_ARGS = rf'\s*(?:{_LUA_FLAT_TABLE}|{_LUA_PRIM}(?:\s*,\s*{_LUA_PRIM}){{0,7}})?\s*'

# Safe Omarchy / Hyprland Lua expression allowlist for rebinding built-ins.
_SAFE_OMARCHY_EXPRS = (
    re.compile(
        rf'\Ahl\.dsp\.[A-Za-z_][A-Za-z0-9_]{{0,31}}(?:\.[A-Za-z_][A-Za-z0-9_]{{0,31}}){{0,3}}'
        rf'\({_LUA_CALL_ARGS}\)\Z'
    ),
    re.compile(rf'\Ao\.workspaces\.[A-Za-z_][A-Za-z0-9_]{{0,39}}\({_LUA_CALL_ARGS}\)\Z'),
    re.compile(r'\Ao\.launch_terminal\(\)\Z'),
    re.compile(r'\Ao\.universal_paste\Z'),
    re.compile(
        r'\A\{\s*(?:omarchy|menu|panel|ipc|audio|brightness|panel_at|tui|webapp|launch)\s*='
        r'\s*"[^"\\\x00-\x1f\x7f]{1,300}"(?:\s*,\s*focus\s*=\s*(?:true|false|"[^"\\\x00-\x1f\x7f]{1,120}"))?\s*\}\Z'
    ),
)
_FORBIDDEN_EXPR_TOKENS = (
    "os.", "io.", "dofile", "loadfile", "load(", "require",
    "..", "[", "]", ";", "\n", "\r", "--",
)
_FORBIDDEN_EXPR_WORDS_RE = re.compile(
    r"\b(?:_g|debug|function|loadstring|pcall|xpcall|rawget|rawset|getfenv|setfenv)\b",
    re.IGNORECASE,
)

# Readable names for media keys & direction/dispatcher fallbacks (Maprisma Settings v0.12.1 parity).
_DIR_WORDS = {
    "l": "left", "left": "left",
    "r": "right", "right": "right",
    "u": "above", "up": "above",
    "d": "below", "down": "below",
}
_XF86_LABELS = {
    "XF86AUDIORAISEVOLUME": "Volume up",
    "XF86AUDIOLOWERVOLUME": "Volume down",
    "XF86AUDIOMUTE": "Mute audio",
    "XF86AUDIOMICMUTE": "Mute microphone",
    "XF86AUDIOPLAY": "Play/pause media",
    "XF86AUDIOPAUSE": "Play/pause media",
    "XF86AUDIONEXT": "Next track",
    "XF86AUDIOPREV": "Previous track",
    "XF86AUDIOSTOP": "Stop media",
    "XF86MONBRIGHTNESSUP": "Brightness up",
    "XF86MONBRIGHTNESSDOWN": "Brightness down",
    "XF86KBDBRIGHTNESSUP": "Keyboard brightness up",
    "XF86KBDBRIGHTNESSDOWN": "Keyboard brightness down",
    "XF86KBDLIGHTONOFF": "Toggle keyboard light",
    "XF86CALCULATOR": "Calculator",
    "XF86DISPLAY": "Display",
    "XF86POWEROFF": "Power off",
    "XF86EJECT": "Eject",
    "XF86TOUCHPADTOGGLE": "Toggle touchpad",
    "XF86TOUCHPADON": "Enable touchpad",
    "XF86TOUCHPADOFF": "Disable touchpad",
}

# Fallback keycode labels when xkbcli is unavailable.
_FALLBACK_KEYCODES = {
    "10": "1", "11": "2", "12": "3", "13": "4", "14": "5",
    "15": "6", "16": "7", "17": "8", "18": "9", "19": "0",
    "20": "-", "21": "=", "34": "[", "35": "]", "49": "`",
    "59": ",", "60": ".", "61": "/",
}
_MOUSE_LABELS = {
    "mouse:272": "Left Mouse",
    "mouse:273": "Right Mouse",
    "mouse:274": "Middle Mouse",
    "mouse_down": "Scroll Down",
    "mouse_up": "Scroll Up",
}
_PRETTY_KEYS = {
    "RETURN": "Enter",
    "KP_ENTER": "Enter",
    "SPACE": "Space",
    "ESCAPE": "Esc",
    "BACKSPACE": "Backspace",
    "TAB": "Tab",
    "ISO_LEFT_TAB": "Tab",
    "DELETE": "Delete",
    "HOME": "Home",
    "END": "End",
    "PRIOR": "PageUp",
    "NEXT": "PageDown",
    "PRINT": "Print",
    "LEFT": "Left",
    "RIGHT": "Right",
    "UP": "Up",
    "DOWN": "Down",
    "COMMA": ",",
    "PERIOD": ".",
    "SLASH": "/",
    "MINUS": "-",
    "EQUAL": "=",
    "SEMICOLON": ";",
    "APOSTROPHE": "'",
    "GRAVE": "`",
    "BRACKETLEFT": "[",
    "BRACKETRIGHT": "]",
    "XF86AUDIORAISEVOLUME": "Vol+",
    "XF86AUDIOLOWERVOLUME": "Vol-",
    "XF86AUDIOMUTE": "Mute",
    "XF86AUDIOMICMUTE": "Mic Mute",
    "XF86AUDIOPLAY": "Play",
    "XF86AUDIOPAUSE": "Pause",
    "XF86AUDIONEXT": "Next",
    "XF86AUDIOPREV": "Prev",
    "XF86MONBRIGHTNESSUP": "Bright+",
    "XF86MONBRIGHTNESSDOWN": "Bright-",
    "XF86KBDBRIGHTNESSUP": "Kbd+",
    "XF86KBDBRIGHTNESSDOWN": "Kbd-",
    "XF86KBDLIGHTONOFF": "Kbd Light",
    "XF86CALCULATOR": "Calc",
    "XF86DISPLAY": "Display",
    "XF86POWEROFF": "Power",
    "XF86EJECT": "Eject",
    "XF86TOUCHPADTOGGLE": "Touchpad",
    "XF86TOUCHPADON": "Touchpad On",
    "XF86TOUCHPADOFF": "Touchpad Off",
}

_PRINTED_SYMS = {
    "GRAVE": "~", "DEAD_GRAVE": "~", "ASCIICIRCUM": "^", "DEAD_CIRCUMFLEX": "^",
    "ONEHALF": "½", "SECTION": "§", "TWOSUPERIOR": "²", "MASCULINE": "º",
    "BAR": "|", "PLUS": "+", "ASTERISK": "*", "PARENRIGHT": ")",
    "DEAD_ACUTE": "´", "EXCLAMDOWN": "¡", "GUILLEMOTLEFT": "«", "SSHARP": "ß",
    "IGRAVE": "Ì", "UDIAERESIS": "Ü", "OACUTE": "Ó", "EXCLAM": "!",
    "MINUS": "-", "EQUAL": "=", "COMMA": ",", "PERIOD": ".", "SLASH": "/",
    "BRACKETLEFT": "[", "BRACKETRIGHT": "]", "SEMICOLON": ";", "APOSTROPHE": "'",
}

_DESKTOP_ID_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9_.-]*\.desktop\Z")
DESKTOP_ALIAS_DIR = Path.home() / ".local/state/omarchy/settings-manager/desktop-ids"

_capturing = False


# --- Combo helpers -------------------------------------------------------------------------------

def clean_key(key: object, *, allow_mouse: bool = False) -> str | None:
    text = str(key or "").strip()
    regex = _KEY_RE if allow_mouse else _EDITABLE_KEY_RE
    if not text or not regex.fullmatch(text):
        return None
    if len(text) == 1 and text.isalpha():
        return text.upper()
    return text


def make_combo(mods, key: object, then: object = None, *, allow_mouse: bool = False) -> dict | None:
    cleaned = clean_key(key, allow_mouse=allow_mouse)
    if cleaned is None:
        return None
    mod_set = set()
    for m in (mods or ()):
        alias = MOD_ALIASES.get(str(m).strip().upper())
        if alias:
            mod_set.add(alias)
    combo: dict = {"mods": [m for m in MOD_ORDER if m in mod_set], "key": cleaned}
    if then:
        cleaned_then = clean_key(then, allow_mouse=False)
        if cleaned_then is None:
            return None
        combo["then"] = cleaned_then
    return combo


def leader(combo: dict) -> dict:
    return {"mods": list(combo["mods"]), "key": combo["key"]}


def parse_combo(text: object, *, allow_mouse: bool = False) -> dict | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    # Two-step notation: "SUPER + ALT + Space, N"
    then_part = None
    if "," in raw and not raw.strip().lower().endswith("comma"):
        # Only split two-step when a comma separates two non-empty pieces and isn't a trailing key
        left, right = raw.split(",", 1)
        if left.strip() and right.strip() and "+" not in right:
            raw = left.strip()
            then_part = right.strip()
    parts = [p.strip() for p in re.split(r"\+", raw) if p.strip()]
    if not parts:
        return None
    mods: list[str] = []
    for part in parts[:-1]:
        # Handle space-separated mods like "SUPER SHIFT"
        for sub in part.split():
            mod = MOD_ALIASES.get(sub.upper())
            if mod is None:
                return None
            mods.append(mod)
    return make_combo(mods, parts[-1], then_part, allow_mouse=allow_mouse)


def modmask(combo: dict) -> int:
    return sum(MOD_BITS[m] for m in combo.get("mods", ()) if m in MOD_BITS)


def mods_from_mask(mask: int) -> list[str]:
    return [m for m in MOD_ORDER if mask & MOD_BITS[m]]


def combo_id(combo: dict) -> tuple[int, str, str]:
    return (modmask(combo), str(combo["key"]).casefold(), str(combo.get("then") or "").casefold())


def collides(a: dict, b: dict) -> bool:
    if combo_id(a) == combo_id(b):
        return True
    return bool(a.get("then")) != bool(b.get("then")) and combo_id(leader(a)) == combo_id(leader(b))


def combo_string(combo: dict) -> str:
    """Hyprland Lua syntax for the first (or only) chord: 'SUPER + ALT + F'."""
    return " + ".join([*combo["mods"], combo["key"]])


def key_label(key: str, keycode_map: dict[str, str] | None = None) -> str:
    raw = str(key or "")
    if raw in _MOUSE_LABELS:
        return _MOUSE_LABELS[raw]
    if raw.lower().startswith("code:"):
        num = raw.split(":", 1)[1]
        if keycode_map and num in keycode_map:
            return keycode_map[num]
        return _FALLBACK_KEYCODES.get(num, raw)
    upper = raw.upper()
    if upper in _PRETTY_KEYS:
        return _PRETTY_KEYS[upper]
    return raw.upper() if len(raw) == 1 else raw


def combo_parts(combo: dict, keycode_map: dict[str, str] | None = None) -> list[str | None]:
    """List of keycap strings for UI rendering; None marks a 'then' separator for two-step."""
    parts: list[str | None] = [MOD_LABELS[m] for m in combo.get("mods", ()) if m in MOD_LABELS]
    if combo.get("key"):
        parts.append(key_label(combo["key"], keycode_map))
    if combo.get("then"):
        parts.append(None)
        parts.append(key_label(combo["then"], keycode_map))
    return parts


def combo_label(combo: dict, keycode_map: dict[str, str] | None = None) -> str:
    head = " + ".join([*(MOD_LABELS[m] for m in combo.get("mods", ()) if m in MOD_LABELS),
                       key_label(combo["key"], keycode_map)])
    if combo.get("then"):
        return f"{head}, {key_label(combo['then'], keycode_map)}"
    return head


def key_ids(combo: dict, keycode: int | None = None) -> set[str]:
    ids = {str(combo["key"]).casefold()}
    if keycode:
        ids.add(f"code:{int(keycode)}")
    return ids


def is_mouse_combo(combo: dict) -> bool:
    k = str(combo.get("key", "")).casefold()
    return k.startswith("mouse")


# --- Keycode resolution --------------------------------------------------------------------------

def load_keycode_map() -> dict[str, str]:
    """Resolve XKB keycodes (`code:20` -> `-` / `ß`) from the active keyboard layout."""
    mapping = dict(_FALLBACK_KEYCODES)
    layout = ""
    variant = ""
    for opt, target in (("input:kb_layout", "layout"), ("input:kb_variant", "variant")):
        val = hypr_core._hyprctl_option(opt, timeout=2.0)
        if isinstance(val, str):
            first = val.split(",", 1)[0].strip()
            if re.fullmatch(r"[A-Za-z0-9_-]{0,32}", first):
                if target == "layout":
                    layout = first
                else:
                    variant = first
    cmd = ["xkbcli", "compile-keymap"]
    if layout:
        cmd += ["--layout", layout]
        if variant:
            cmd += ["--variant", variant]
    res = core.run(cmd, timeout=3.0)
    if not res.ok or not res.out:
        return mapping
    section = ""
    code_by_name: dict[str, str] = {}
    sym_by_name: dict[str, str] = {}
    open_key = ""
    code_re = re.compile(r"<([A-Za-z0-9_]+)>\s*=\s*([0-9]+)\s*;")
    sym_inline_re = re.compile(r"key\s*<([A-Za-z0-9_]+)>\s*\{\s*\[\s*([^,\s\]]+)")
    sym_open_re = re.compile(r"key\s*<([A-Za-z0-9_]+)>\s*\{")
    sym_block_re = re.compile(r"symbols\[[^\]]*\]\s*=\s*\[\s*([^,\s\]]+)")
    for line in res.out.splitlines():
        if "xkb_keycodes" in line:
            section = "codes"
            continue
        if "xkb_symbols" in line:
            section = "syms"
            continue
        if section == "codes":
            m = code_re.search(line)
            if m:
                code_by_name[m.group(1)] = m.group(2)
        elif section == "syms":
            m = sym_inline_re.search(line)
            if m:
                sym_by_name[m.group(1)] = m.group(2)
                open_key = ""
            else:
                m2 = sym_open_re.search(line)
                if m2:
                    open_key = m2.group(1)
                elif open_key:
                    m3 = sym_block_re.search(line)
                    if m3:
                        sym_by_name[open_key] = m3.group(1)
                        open_key = ""
    for name, code in code_by_name.items():
        sym = sym_by_name.get(name, "")
        if sym and sym != "NoSymbol":
            up = sym.upper()
            mapping[code] = _PRINTED_SYMS.get(up, up if len(up) == 1 else _PRETTY_KEYS.get(up, sym))
    return mapping


# --- Lua & live binding parsing ------------------------------------------------------------------

def _strip_lua_comment(line: str) -> str:
    quote = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif line.startswith("--", i):
            return line[:i]
        i += 1
    return line


def _split_lua_args(rest: str) -> list[str]:
    """Split top-level comma-separated Lua arguments before the closing `)` of a call."""
    args: list[str] = []
    buf: list[str] = []
    depth_paren = 1  # we are inside the outer bind(...)
    depth_brace = 0
    quote: str | None = None
    i = 0
    while i < len(rest):
        ch = rest[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(rest):
                i += 1
                buf.append(rest[i])
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth_paren += 1
            buf.append(ch)
        elif ch == ")":
            depth_paren -= 1
            if depth_paren == 0:
                args.append("".join(buf).strip())
                break
            buf.append(ch)
        elif ch == "{":
            depth_brace += 1
            buf.append(ch)
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
            buf.append(ch)
        elif ch == "," and depth_paren == 1 and depth_brace == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    return args


def _unquote_lua(expr: str) -> str | None:
    expr = expr.strip()
    if len(expr) >= 2 and expr[0] == expr[-1] and expr[0] in ("'", '"'):
        inner = expr[1:-1]
        if expr[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return None


def _extract_action_from_lua(func_name: str, action_expr: str) -> tuple[str, str, str]:
    """Return (action_kind, action_value, summary) from a parsed Lua bind's action arg."""
    expr = action_expr.strip()
    if func_name.endswith("bind_toggle"):
        tok = _unquote_lua(expr)
        if tok:
            cmd = f"omarchy-toggle-{tok}"
            return "command", cmd, cmd
    quoted = _unquote_lua(expr)
    if quoted is not None:
        return "command", quoted, quoted
    if expr.startswith("hl.dsp.exec_cmd("):
        inner = _unquote_lua(expr[len("hl.dsp.exec_cmd("):-1]) if expr.endswith(")") else None
        if inner:
            return "command", inner, inner
    if is_safe_omarchy_expr(expr):
        return "omarchy_expr", expr, summarize_action("omarchy_expr", expr)
    # Non-portable local closure (e.g. clipboard.lua send_shortcut_once)
    return "builtin", expr, ""


def _strip_quoted_strings(text: str) -> str:
    """Replace double-quoted string literals with empty quotes so token checks ignore CLI flags like --private."""
    return re.sub(r'"(?:\\["\\]|[^"\\\x00-\x1f\x7f])*"', '""', text)


def is_safe_omarchy_expr(expr: object) -> bool:
    if not isinstance(expr, str):
        return False
    text = expr.strip()
    if not text or len(text) > 360:
        return False
    if _CTRL_RE.search(text):
        return False
    unquoted = _strip_quoted_strings(text)
    unquoted_cf = unquoted.casefold()
    if any(tok in unquoted_cf for tok in _FORBIDDEN_EXPR_TOKENS):
        return False
    if _FORBIDDEN_EXPR_WORDS_RE.search(unquoted_cf):
        return False
    # Reject unbalanced or nested parentheses outside string literals.
    open_p = unquoted.count("(")
    close_p = unquoted.count(")")
    if open_p != close_p or open_p > 1:
        return False
    if open_p == 1 and unquoted.index("(") > unquoted.index(")"):
        return False
    return any(rx.fullmatch(text) for rx in _SAFE_OMARCHY_EXPRS)


def _humanize_ident(name: str) -> str:
    cleaned = re.sub(r"[._-]+", " ", str(name or "").strip())
    cleaned = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def describe_dispatch(expr: str) -> str:
    """Return a readable fallback description for a common `hl.dsp.*(...)` expression."""
    e = str(expr or "").strip()
    m = re.match(r"^hl\.dsp\.([\w.]+)\(", e)
    if not m:
        return ""
    fn = m.group(1)

    def _arg(name: str) -> str | None:
        am = re.search(rf'\b{re.escape(name)}\s*=\s*(?:"([^"]*)"|(-?[\w.+:-]+))', e)
        return (am.group(1) if am.group(1) is not None else am.group(2)) if am else None

    dir_word = _DIR_WORDS.get((_arg("direction") or "").casefold())
    ws = _arg("workspace")
    mon = _arg("monitor")

    def _ws_name(w: str) -> str:
        if w in ("+1", "m+1", "e+1"):
            return "next workspace"
        if w in ("-1", "m-1", "e-1"):
            return "previous workspace"
        if w in ("previous", "previous_per_monitor"):
            return "former workspace"
        if w == "+10":
            return "next workspace group"
        if w == "-10":
            return "previous workspace group"
        if w == "e+0":
            return "current workspace"
        return "special workspace" if w.startswith("special") else f"workspace {w}"

    def _mon_name(v: str) -> str:
        dw = _DIR_WORDS.get(v.casefold())
        if dw:
            return f"monitor {dw}"
        if v == "+1":
            return "next monitor"
        if v == "-1":
            return "previous monitor"
        return f"monitor {v}"

    if fn == "focus":
        if dir_word:
            return f"Focus on {dir_word} window"
        if ws:
            return f"Go to {_ws_name(ws)}"
        if mon:
            return f"Focus {_mon_name(mon)}"
    elif fn == "window.move":
        if dir_word:
            return f"Move window {dir_word}"
        if ws:
            return f"Move window to {_ws_name(ws)}"
        if mon:
            return f"Move window to {_mon_name(mon)}"
        into = _DIR_WORDS.get((_arg("into_group") or "").casefold())
        if into:
            return f"Move window into group {into}"
        if _arg("out_of_group") is not None:
            return "Move window out of group"
    elif fn == "window.swap":
        if dir_word:
            return f"Swap window {dir_word}"
    elif fn == "workspace.move":
        if mon:
            return f"Move workspace to {_mon_name(mon)}"
    elif fn == "window.resize":
        rx, ry = _arg("x"), _arg("y")
        try:
            x, y = (int(rx) if rx is not None else None), (int(ry) if ry is not None else None)
        except ValueError:
            x, y = None, None
        if x is not None and y is not None:
            if x != 0:
                return f"{'Shrink' if x < 0 else 'Expand'} window width by {abs(x)} px"
            if y != 0:
                return f"{'Shrink' if y < 0 else 'Expand'} window height by {abs(y)} px"
        return "Resize window"
    elif fn == "group.active":
        idx = _arg("index")
        if idx:
            return f"Switch to group window {idx}"
    elif fn == "group.next":
        return "Next window in the group"
    elif fn == "group.prev":
        return "Previous window in the group"
    elif fn == "group.toggle":
        return "Toggle window group"
    elif fn == "window.close":
        return "Close window"
    elif fn == "window.pseudo":
        return "Pseudo window"
    elif fn == "window.pin":
        return "Pin window"
    elif fn == "window.center":
        return "Center window"
    elif fn == "window.float":
        return "Toggle window floating/tiling"
    elif fn == "window.drag":
        return "Move window with the mouse"
    elif fn == "window.fullscreen":
        return "Full width" if _arg("mode") == "maximized" else "Full screen"
    elif fn == "window.fullscreen_state":
        return "Fake full screen"
    elif fn == "workspace.toggle_special":
        nm = _arg("name")
        if not nm:
            sm = re.search(r'toggle_special\(\s*"([^"]+)"', e)
            nm = sm.group(1) if sm else "scratchpad"
        return f"Toggle {nm} workspace"
    elif fn == "layout":
        return "Toggle window split" if "togglesplit" in e else "Change layout"
    elif fn == "send_shortcut":
        return "Send a key to the window"
    elif fn == "global":
        gm = re.search(r'global\(\s*"([^"]+)"', e)
        if gm:
            g = gm.group(1)
            return _humanize_ident(g.rsplit(":", 1)[-1] if ":" in g else g)
    return ""


def live_dispatcher_label(dispatcher: str, arg: str = "") -> str:
    """Readable fallback label for a live `hyprctl binds` entry without a description."""
    dsp = str(dispatcher or "").strip()
    a = str(arg or "").strip()
    m = re.match(r"^HL\.Dispatcher\(([\w.]+)\)$", dsp)
    if m:
        inner = m.group(1)
        if inner == "exec_cmd":
            return a if (a and not a.isdigit()) else "Run command"
        return describe_dispatch(f"hl.dsp.{inner}()") or _humanize_ident(inner)
    if dsp.startswith("function"):
        return "Lua function"
    if dsp == "exec" and a:
        return a[:100]
    if dsp == "killactive":
        return "Close window"
    if dsp == "togglefloating":
        return "Toggle window floating/tiling"
    if dsp == "fullscreen":
        return "Full screen"
    if not dsp or dsp == "__lua":
        return ""
    return f"{_humanize_ident(dsp)} {a}".strip() if a else _humanize_ident(dsp)


def summarize_action(kind: str, value: str) -> str:
    """Short human-friendly summary of what a shortcut executes."""
    text = (value or "").strip()
    if not text:
        return ""
    if kind == "launch":
        base = Path(text.split(":", 1)[0]).stem
        return base
    if kind == "command":
        # Strip uwsm-app -- prefix and full paths to keep subtitles clean
        cleaned = re.sub(r"^(?:uwsm-app|uwsm app)\s+--\s+", "", text)
        return cleaned[:100]
    if kind == "omarchy_expr":
        m = re.search(r'(?:omarchy|menu|panel|ipc|audio|brightness|panel_at|tui|webapp|launch)\s*=\s*"([^"]+)"', text)
        if m:
            return m.group(1)[:100]
        if text == "o.launch_terminal()":
            return "omarchy-launch-terminal"
        if text == "o.universal_paste":
            return "universal paste"
        if text.startswith("hl.dsp."):
            return text[len("hl.dsp."):][:100]
        if text.startswith("o.workspaces."):
            return text[len("o."):][:100]
    return text[:100]


def _parse_lua_text(text: str, filename: str, *, expand_omarchy_loops: bool = False) -> tuple[list[dict], set[tuple]]:
    binds: list[dict] = []
    unbinds: set[tuple] = set()
    for line in text.splitlines():
        code = _strip_lua_comment(line).strip()
        if not code:
            continue
        m_un = _UNBIND_RE.search(code)
        if m_un:
            combo = parse_combo(m_un.group(1), allow_mouse=True)
            if combo:
                cid = combo_id(combo)
                binds = [b for b in binds if combo_id(b["combo"]) != cid]
                unbinds.add(cid)
            continue
        m_cat = _BIND_CONCAT_RE.search(code)
        if m_cat:
            # Handle keyboard.key("SLASH") / keyboard.key("PERIOD") / local slash
            func_name, prefix, key_expr, desc, rest = m_cat.groups()
            key_name = ""
            km = re.search(r'"([A-Za-z0-9_]+)"', key_expr)
            if km:
                key_name = km.group(1)
            elif "slash" in key_expr.casefold():
                key_name = "SLASH"
            if key_name:
                combo = parse_combo(prefix + key_name, allow_mouse=True)
                if combo:
                    args = _split_lua_args(rest)
                    action_expr = args[0] if args else ""
                    opts_expr = args[1] if len(args) > 1 else ""
                    kind, val, summary = _extract_action_from_lua(func_name, action_expr)
                    unbinds.discard(combo_id(combo))
                    binds.append({
                        "combo": combo,
                        "description": desc,
                        "action_kind": kind,
                        "action_value": val,
                        "summary": summary,
                        "options": opts_expr,
                        "file": filename,
                    })
            continue
        m_bind = _BIND_RE.search(code)
        if m_bind:
            func_name, raw_keys, desc, rest = m_bind.groups()
            if raw_keys.startswith("switch:"):
                continue
            combo = parse_combo(raw_keys, allow_mouse=True)
            if combo is None:
                continue
            args = _split_lua_args(rest)
            action_expr = args[0] if args else ""
            opts_expr = args[1] if len(args) > 1 else ""
            if not desc:
                dm = re.search(r'description\s*=\s*"([^"]*)"', code)
                desc = dm.group(1) if dm else ""
            # The key-up half of a hold bind (`{ release = true }` on keys bound just before) is the same shortcut.
            if opts_expr and re.search(r"\brelease\s*=\s*true\b", opts_expr):
                cid = combo_id(combo)
                if any(combo_id(b["combo"]) == cid for b in binds):
                    continue
            kind, val, summary = _extract_action_from_lua(func_name, action_expr)
            if not desc and action_expr:
                desc = describe_dispatch(action_expr)
            if not desc:
                desc = _XF86_LABELS.get(combo["key"].upper(), "")
            unbinds.discard(combo_id(combo))
            binds.append({
                "combo": combo,
                "description": desc or "",
                "action_kind": kind,
                "action_value": val,
                "summary": summary,
                "options": opts_expr,
                "file": filename,
            })

    if expand_omarchy_loops:
        if filename == "tiling.lua":
            for ws in range(1, 11):
                code_key = f"code:{ws + 9}"
                binds.append({
                    "combo": make_combo(["SUPER"], code_key),
                    "description": f"Switch to workspace {ws}",
                    "action_kind": "omarchy_expr",
                    "action_value": f"o.workspaces.focus({ws})",
                    "summary": f"workspaces.focus({ws})",
                    "options": "",
                    "file": filename,
                })
                binds.append({
                    "combo": make_combo(["SUPER", "SHIFT"], code_key),
                    "description": f"Move window to workspace {ws}",
                    "action_kind": "omarchy_expr",
                    "action_value": f"o.workspaces.move_window({ws})",
                    "summary": f"workspaces.move_window({ws})",
                    "options": "",
                    "file": filename,
                })
                binds.append({
                    "combo": make_combo(["SUPER", "SHIFT", "ALT"], code_key),
                    "description": f"Move window silently to workspace {ws}",
                    "action_kind": "omarchy_expr",
                    "action_value": f"o.workspaces.move_window({ws}, false)",
                    "summary": f"workspaces.move_window({ws}, false)",
                    "options": "",
                    "file": filename,
                })
            for idx in range(1, 6):
                code_key = f"code:{idx + 9}"
                binds.append({
                    "combo": make_combo(["SUPER", "ALT"], code_key),
                    "description": f"Switch to group window {idx}",
                    "action_kind": "omarchy_expr",
                    "action_value": f"hl.dsp.group.active({{ index = {idx} }})",
                    "summary": f"group.active({idx})",
                    "options": "",
                    "file": filename,
                })
        elif filename == "utilities.lua":
            for panel in range(1, 10):
                code_key = f"code:{panel + 9}"
                binds.append({
                    "combo": make_combo(["SUPER", "CTRL"], code_key),
                    "description": f"Bar panel {panel}",
                    "action_kind": "omarchy_expr",
                    "action_value": f'{{ panel_at = "right:{panel}" }}',
                    "summary": f"right:{panel}",
                    "options": "",
                    "file": filename,
                })
    return binds, unbinds


def _read_bounded_text(path: Path, max_bytes: int = MAX_LUA_BYTES) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        return None
    return data.decode("utf-8", "replace")


def omarchy_binding_files() -> list[Path]:
    root = Path(os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy") / "default/hypr/bindings"
    files: list[Path] = []
    if not root.is_dir():
        return files
    try:
        files.extend(sorted(p for p in root.glob("*.lua") if p.is_file()))
    except OSError:
        pass
    region = "global"
    region_file = Path(os.environ.get("OMARCHY_REGION_FILE") or "/etc/omarchy/region")
    text = _read_bounded_text(region_file, 256)
    if text and text.strip():
        cand = text.strip().splitlines()[0].strip()
        if re.fullmatch(r"[a-z0-9_-]{1,32}", cand):
            region = cand
    reg_path = root / "regions" / f"{region}.lua"
    if not reg_path.is_file():
        reg_path = root / "regions/global.lua"
    if reg_path.is_file():
        files.append(reg_path)
    return files


def read_omarchy_defaults(files: list[Path] | None = None) -> list[dict]:
    result: list[dict] = []
    for path in (omarchy_binding_files() if files is None else files):
        text = _read_bounded_text(path)
        if not text:
            continue
        binds, _un = _parse_lua_text(text, path.name, expand_omarchy_loops=True)
        for b in binds:
            b["origin"] = "omarchy"
            b["source_label"] = "Omarchy"
            result.append(b)
    return result


def user_config_files() -> list[Path]:
    if not HYPR_DIR.is_dir():
        return []
    # Keep deterministic load order: bindings.lua before plugin shortcut files.
    order_hint = {
        "bindings.lua": 0,
        "simple-launcher-shortcuts.lua": 2,
        "theme-manager-shortcuts.lua": 3,
    }
    try:
        files = [
            p for p in HYPR_DIR.glob("*.lua")
            if p.name not in (SHORTCUTS_LUA_NAME, HYPRLAND_LUA_NAME) and p.is_file()
        ]
    except OSError:
        return []
    return sorted(files, key=lambda p: (order_hint.get(p.name, 1), p.name))


def read_user_binds(files: list[Path] | None = None) -> tuple[list[dict], set[tuple]]:
    binds: list[dict] = []
    unbinds: set[tuple] = set()
    for path in (user_config_files() if files is None else files):
        text = _read_bounded_text(path)
        if not text:
            continue
        file_binds, file_unbinds = _parse_lua_text(text, path.name)
        for cid in file_unbinds:
            binds = [b for b in binds if combo_id(b["combo"]) != cid]
            unbinds.add(cid)
        for b in file_binds:
            cid = combo_id(b["combo"])
            unbinds.discard(cid)
            if path.name == "simple-launcher-shortcuts.lua":
                b["origin"] = "app_manager"
                b["source_label"] = "App Manager"
            elif path.name == "theme-manager-shortcuts.lua":
                b["origin"] = "theme_manager"
                b["source_label"] = "Theme Manager"
            else:
                b["origin"] = "user"
                b["source_label"] = path.name
            binds.append(b)
    return binds, unbinds


def parse_live_binds(text: str) -> list[dict]:
    """Parse plain `hyprctl binds` output into normalized dicts."""
    binds: list[dict] = []
    for block in re.split(r"\n\s*\n", text or ""):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            name, sep, value = line.strip().partition(":")
            if sep and name and name not in fields:
                fields[name] = value.strip()
        if "modmask" not in fields:
            continue
        if fields.get("submap", ""):
            continue
        try:
            mask = int(fields["modmask"])
        except ValueError:
            continue
        raw_key = fields.get("key", "").strip()
        if " + " in raw_key:
            raw_key = raw_key.rsplit(" + ", 1)[-1].strip()
        keycode_str = fields.get("keycode", "0").strip()
        if not raw_key and keycode_str and keycode_str != "0":
            raw_key = f"code:{keycode_str}"
        if not raw_key or raw_key == "code:201":
            continue
        combo = make_combo(mods_from_mask(mask), raw_key, allow_mouse=True)
        if combo is None:
            continue
        desc = fields.get("description", "").strip()
        dispatcher = fields.get("dispatcher", "").strip()
        arg = fields.get("arg", "").strip()
        # Skip internal unnamed Lua hooks (like selection layer bindings or lid switches),
        # while keeping unnamed HL.Dispatcher(...) and XF86* media binds so they get readable labels.
        if not desc and (dispatcher == "__lua" or dispatcher.startswith("function:")):
            if combo["key"].upper() not in _XF86_LABELS:
                continue
        binds.append({
            "combo": combo,
            "mask": mask,
            "key": combo["key"].casefold(),
            "keycode": int(keycode_str) if (keycode_str.isascii() and keycode_str.isdigit() and len(keycode_str) < 6) else 0,
            "description": desc,
            "dispatcher": dispatcher,
            "arg": arg,
            "flags": fields.get("flags", ""),
        })
    return binds


def read_live_binds() -> tuple[bool, list[dict], str]:
    res = core.run(["hyprctl", "binds"], timeout=4.0)
    if not res.ok:
        return False, [], res.text() or "hyprctl binds failed"
    return True, parse_live_binds(res.out), ""


# --- Categorization ------------------------------------------------------------------------------

_APP_KEYWORDS = (
    "terminal", "browser", "file manager", "editor", "calculator", "obsidian",
    "omawrite", "passwords", "docker", "music", "tmux", "herdr", "spotify",
    "signal", "chatgpt", "grok", "calendar", "email", "youtube", "whatsapp",
    "google ", "x post", "activity", "deepseek", "qwen", "bilibili", "amap",
    "weibo", "app manager", "launcher",
)
_NAV_KEYWORDS = (
    "workspace", "focus ", "scratchpad", "quake console", "group", "monitor",
    "cycle to", "reveal active",
)
_WIN_KEYWORDS = (
    "window", "full screen", "fullscreen", "full width", "floating", "tiling",
    "split", "pseudo", "pop ", "resize", "expand ", "shrink ", "swap ",
    "layout", "gaps", "transparency", "aspect", "minimize",
)
_MEDIA_KEYWORDS = (
    "screenshot", "screenrecord", "color picker", "ocr", "webcam", "transcode",
    "volume", "mute", "brightness", "track", "play", "pause", "eject",
    "media", "audio output", "touchpad", "microphone",
)
_CLIP_KEYWORDS = (
    "clipboard", "universal copy", "universal paste", "universal cut",
    "select all", "emoji", "dictation", "input language", "direct input",
)
_SYS_KEYWORDS = (
    "menu", "keybindings", "lock", "bar", "notification", "reminder", "panel",
    "theme", "background", "zoom", "share", "weather", "battery", "show time",
    "display", "audio", "bluetooth", "network", "power", "agents", "agent",
    "world clock", "calendar", "idle", "hdr",
)


def categorize_binding(entry: dict) -> str:
    """Assign a shortcut entry to one of CATEGORIES."""
    explicit = entry.get("category")
    if explicit in EDITABLE_CATEGORIES:
        return explicit

    origin = entry.get("origin", "")
    file_name = (entry.get("file") or "").casefold()
    desc = (entry.get("description") or "").casefold()
    action_val = (entry.get("action_value") or "").casefold()
    action_kind = entry.get("action_kind") or ""

    if origin == "settings_manager" and entry.get("entry_type") == "custom":
        if action_kind == "launch" or "launch" in action_val or "webapp" in action_val:
            return "apps"
        return "custom"

    if origin == "app_manager":
        if "clipboard" in desc:
            return "clipboard"
        return "apps"

    if file_name in ("applications.lua", "global.lua", "cn.lua"):
        return "apps"
    if file_name == "media.lua":
        return "media"
    if file_name in ("clipboard.lua", "dictation.lua", "input-method.lua"):
        return "clipboard"

    if origin == "user":
        if "{ launch" in action_val or "gtk-launch" in action_val or "webapp" in action_val:
            return "apps"
        if any(k in desc for k in _WIN_KEYWORDS):
            return "windows"
        if any(k in desc for k in _NAV_KEYWORDS):
            return "navigation"
        return "custom"

    if file_name == "tiling.lua":
        if any(k in desc for k in ("workspace", "focus ", "scratchpad", "quake", "group", "monitor")):
            if "layout" in desc or "gaps" in desc or "scaling" in desc:
                return "windows"
            return "navigation"
        return "windows"

    if file_name == "utilities.lua":
        if any(k in desc for k in _MEDIA_KEYWORDS):
            return "media"
        if any(k in desc for k in _CLIP_KEYWORDS):
            return "clipboard"
        if any(k in desc for k in ("window", "full screen", "gaps", "transparency", "aspect")):
            return "windows"
        if "activity" in desc:
            return "apps"
        return "system"

    # Generic fallback (live-only binds without source file match)
    if any(k in desc for k in _CLIP_KEYWORDS):
        return "clipboard"
    if any(k in desc for k in _MEDIA_KEYWORDS):
        return "media"
    if any(k in desc for k in _NAV_KEYWORDS):
        return "navigation"
    if any(k in desc for k in _WIN_KEYWORDS):
        return "windows"
    if any(k in desc for k in _SYS_KEYWORDS):
        return "system"
    if any(k in desc for k in _APP_KEYWORDS):
        return "apps"
    if origin == "omarchy":
        return "originals"
    return "originals"


# --- State storage (shortcuts.json) --------------------------------------------------------------

def _empty_state() -> dict:
    return {"custom": [], "overrides": [], "disabled": []}


def _clean_text(value: object, limit: int = MAX_DESC_LEN) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CTRL_RE.sub(" ", value)
    return " ".join(cleaned.split())[:limit]


def _clean_cmd(value: object, limit: int = MAX_CMD_LEN) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CTRL_RE.sub("", value).strip()
    return cleaned[:limit]


def _normalize_state(raw: object) -> dict:
    if not isinstance(raw, dict):
        return _empty_state()

    out = _empty_state()

    for item in raw.get("custom", []) if isinstance(raw.get("custom"), list) else []:
        if not isinstance(item, dict):
            continue
        combo = make_combo(item.get("mods", []), item.get("key", ""), item.get("then"))
        if combo is None:
            continue
        kind = item.get("action_kind", "command")
        if kind not in ("command", "launch", "omarchy_expr"):
            continue
        val = _clean_cmd(item.get("action_value", ""))
        if not val:
            continue
        if kind == "omarchy_expr" and not is_safe_omarchy_expr(val):
            continue
        cid = str(item.get("id") or "")
        if not _ID_RE.fullmatch(cid):
            cid = f"sc-{secrets.token_hex(6)}"
        cat = item.get("category", "custom")
        if cat not in EDITABLE_CATEGORIES:
            cat = "custom"
        out["custom"].append({
            "id": cid,
            "mods": combo["mods"],
            "key": combo["key"],
            **({"then": combo["then"]} if combo.get("then") else {}),
            "description": _clean_text(item.get("description", "")) or summarize_action(kind, val) or "Custom shortcut",
            "action_kind": kind,
            "action_value": val,
            "category": cat,
            "replaces": _clean_text(item.get("replaces", "")),
        })

    for item in raw.get("overrides", []) if isinstance(raw.get("overrides"), list) else []:
        if not isinstance(item, dict):
            continue
        orig_combo = make_combo(item.get("orig_mods", []), item.get("orig_key", ""), allow_mouse=True)
        new_combo = make_combo(item.get("mods", []), item.get("key", ""), item.get("then"))
        if orig_combo is None or new_combo is None:
            continue
        kind = item.get("action_kind", "command")
        if kind not in ("command", "launch", "omarchy_expr"):
            continue
        val = _clean_cmd(item.get("action_value", ""))
        if not val:
            continue
        if kind == "omarchy_expr" and not is_safe_omarchy_expr(val):
            continue
        cid = str(item.get("id") or "")
        if not _ID_RE.fullmatch(cid):
            cid = f"ov-{secrets.token_hex(6)}"
        cat = item.get("category", "originals")
        if cat not in EDITABLE_CATEGORIES and cat != "originals":
            cat = "originals"
        out["overrides"].append({
            "id": cid,
            "orig_mods": orig_combo["mods"],
            "orig_key": orig_combo["key"],
            "orig_source": _clean_text(item.get("orig_source", ""), 60),
            "mods": new_combo["mods"],
            "key": new_combo["key"],
            **({"then": new_combo["then"]} if new_combo.get("then") else {}),
            "description": _clean_text(item.get("description", "")) or summarize_action(kind, val),
            "action_kind": kind,
            "action_value": val,
            "category": cat,
            "replaces": _clean_text(item.get("replaces", "")),
        })

    for item in raw.get("disabled", []) if isinstance(raw.get("disabled"), list) else []:
        if not isinstance(item, dict):
            continue
        combo = make_combo(item.get("mods", []), item.get("key", ""), allow_mouse=True)
        if combo is None:
            continue
        cat = item.get("category", "originals")
        if cat not in EDITABLE_CATEGORIES and cat != "originals":
            cat = "originals"
        out["disabled"].append({
            "mods": combo["mods"],
            "key": combo["key"],
            "description": _clean_text(item.get("description", "")) or combo_label(combo),
            "source": _clean_text(item.get("source", ""), 60),
            "category": cat,
        })

    return out


def load_state() -> dict:
    data = core.read_json_file(STATE_FILE, 256 * 1024)
    return _normalize_state(data)


# --- Snapshot & Conflict Classification ----------------------------------------------------------

class ShortcutSnapshot:
    """Unified view of active, managed, external, and disabled shortcuts."""

    def __init__(
        self,
        state: dict,
        *,
        live_ok: bool = True,
        live_binds: list[dict] | None = None,
        live_error: str = "",
        defaults: list[dict] | None = None,
        user_binds: list[dict] | None = None,
        user_unbinds: set[tuple] | None = None,
        keycode_map: dict[str, str] | None = None,
    ) -> None:
        self.state = _normalize_state(state)
        self.live_ok = live_ok
        self.live_error = live_error
        self.live_binds = list(live_binds or [])
        self.defaults = list(defaults or [])
        self.user_binds = list(user_binds or [])
        self.user_unbinds = set(user_unbinds or set())
        self.keycode_map = dict(keycode_map or _FALLBACK_KEYCODES)
        self.items: list[dict] = []
        self._build_items()

    def _index_sources(self) -> tuple[dict, dict]:
        # Map (mask, key_cf) -> latest bind dict for user and omarchy defaults.
        def_by_id: dict[tuple[int, str], dict] = {}
        def_by_desc: dict[str, dict] = {}
        for b in self.defaults:
            c = b["combo"]
            def_by_id[(modmask(c), c["key"].casefold())] = b
            if b.get("description"):
                def_by_desc[b["description"].casefold()] = b
        user_by_id: dict[tuple[int, str], dict] = {}
        for b in self.user_binds:
            c = b["combo"]
            user_by_id[(modmask(c), c["key"].casefold())] = b
        return def_by_id, user_by_id

    def _build_items(self) -> None:
        def_by_id, user_by_id = self._index_sources()
        items: list[dict] = []

        # Track chords owned/overridden/disabled by Settings Manager
        managed_chords: set[tuple] = set()
        disabled_chords: set[tuple] = set()

        for sc in self.state["custom"]:
            combo = make_combo(sc["mods"], sc["key"], sc.get("then"))
            if combo is None:
                continue
            managed_chords.add(combo_id(combo))
            if combo.get("then"):
                managed_chords.add(combo_id(leader(combo)))
            item = {
                "id": sc["id"],
                "entry_type": "custom",
                "origin": "settings_manager",
                "source_label": "Settings Manager",
                "combo": combo,
                "description": sc["description"],
                "action_kind": sc["action_kind"],
                "action_value": sc["action_value"],
                "summary": summarize_action(sc["action_kind"], sc["action_value"]),
                "category": sc["category"],
                "replaces": sc.get("replaces", ""),
                "file": SHORTCUTS_LUA_NAME,
                "can_rebind": True,
                "is_original": False,
                "modified": True,
            }
            item["category"] = categorize_binding(item)
            items.append(item)

        for ov in self.state["overrides"]:
            orig = make_combo(ov["orig_mods"], ov["orig_key"], allow_mouse=True)
            combo = make_combo(ov["mods"], ov["key"], ov.get("then"))
            if orig is None or combo is None:
                continue
            managed_chords.add(combo_id(combo))
            if combo.get("then"):
                managed_chords.add(combo_id(leader(combo)))
            disabled_chords.add(combo_id(orig))
            item = {
                "id": ov["id"],
                "entry_type": "override",
                "origin": "settings_manager",
                "source_label": ov.get("orig_source") or "Omarchy",
                "combo": combo,
                "orig_combo": orig,
                "description": ov["description"],
                "action_kind": ov["action_kind"],
                "action_value": ov["action_value"],
                "summary": summarize_action(ov["action_kind"], ov["action_value"]),
                "category": ov["category"],
                "replaces": ov.get("replaces", ""),
                "file": SHORTCUTS_LUA_NAME,
                "can_rebind": True,
                "is_original": ov.get("orig_source", "") == "Omarchy",
                "modified": True,
            }
            item["category"] = categorize_binding(item)
            items.append(item)

        for dis in self.state["disabled"]:
            combo = make_combo(dis["mods"], dis["key"], allow_mouse=True)
            if combo is None:
                continue
            disabled_chords.add(combo_id(combo))
            items.append({
                "id": f"dis:{modmask(combo)}:{combo['key'].casefold()}",
                "entry_type": "disabled",
                "origin": "disabled",
                "source_label": dis.get("source") or "Omarchy",
                "combo": combo,
                "description": dis["description"],
                "action_kind": "builtin",
                "action_value": "",
                "summary": "",
                "category": "disabled",
                "orig_category": dis.get("category", "originals"),
                "replaces": "",
                "file": "",
                "can_rebind": False,
                "is_original": (dis.get("source") or "Omarchy") == "Omarchy",
                "modified": True,
            })

        # Now add live bindings (or fall back to static parsed bindings when Hyprland isn't running)
        seen_live: set[tuple] = set()
        source_stream: list[dict] = []
        if self.live_ok and self.live_binds:
            # A key-release bind next to a press bind on the same keys (hold-to-talk) is one shortcut.
            press_chords = {
                combo_id(lb["combo"])
                for lb in self.live_binds
                if "release" not in str(lb.get("flags") or "")
            }
            for lb in self.live_binds:
                combo = lb["combo"]
                cid = combo_id(combo)
                if "release" in str(lb.get("flags") or "") and cid in press_chords:
                    continue
                if cid in managed_chords or cid in disabled_chords:
                    continue
                if lb["description"].startswith("Settings Manager, then:"):
                    continue
                dedupe_key = (cid, lb["description"].casefold())
                if dedupe_key in seen_live:
                    continue
                seen_live.add(dedupe_key)
                k2 = (modmask(combo), combo["key"].casefold())
                # Also try matching by keycode -> code:N
                kc_key = (modmask(combo), f"code:{lb['keycode']}") if lb.get("keycode") else None
                src = user_by_id.get(k2) or (user_by_id.get(kc_key) if kc_key else None)
                if src is None:
                    src = def_by_id.get(k2) or (def_by_id.get(kc_key) if kc_key else None)
                if src is None and lb["description"]:
                    # Try matching description in defaults (for keyboard.key() layout-dependent keys)
                    for d in self.defaults:
                        if d["description"] == lb["description"] and modmask(d["combo"]) == modmask(combo):
                            src = d
                            break
                if src is not None:
                    origin = src["origin"]
                    source_label = src["source_label"]
                    action_kind = src["action_kind"]
                    action_value = src["action_value"]
                    summary = src["summary"]
                    file_name = src["file"]
                    raw_combo = src["combo"] if str(src["combo"]["key"]).startswith("code:") else combo
                else:
                    origin = "omarchy"
                    source_label = "Hyprland"
                    action_kind = "command" if lb["dispatcher"] == "exec" and lb["arg"] else "builtin"
                    action_value = lb["arg"] if action_kind == "command" else ""
                    summary = summarize_action(action_kind, action_value)
                    file_name = ""
                    raw_combo = combo

                xf86_desc = _XF86_LABELS.get(combo["key"].upper(), "")
                dsp_desc = live_dispatcher_label(lb.get("dispatcher", ""), lb.get("arg", ""))
                expr_desc = describe_dispatch(action_value) if action_kind == "omarchy_expr" else ""
                desc = (
                    lb["description"]
                    or (src["description"] if src else "")
                    or expr_desc
                    or xf86_desc
                    or summary
                    or dsp_desc
                    or combo_label(combo, self.keycode_map)
                )
                can_rebind = action_kind in ("command", "launch", "omarchy_expr") and bool(action_value) and not is_mouse_combo(raw_combo)
                source_stream.append({
                    "id": f"ext:{modmask(raw_combo)}:{raw_combo['key'].casefold()}:{len(source_stream)}",
                    "entry_type": "external",
                    "origin": origin,
                    "source_label": source_label,
                    "combo": raw_combo,
                    "description": desc,
                    "action_kind": action_kind,
                    "action_value": action_value,
                    "summary": summary,
                    "file": file_name,
                    "can_rebind": can_rebind,
                    "is_original": origin == "omarchy",
                    "modified": False,
                })
        else:
            # Offline fallback (tests or headless): synthesize from defaults + user binds
            combined: dict[tuple, dict] = {}
            for d in self.defaults:
                cid = combo_id(d["combo"])
                if cid in self.user_unbinds or cid in managed_chords or cid in disabled_chords:
                    continue
                combined[cid] = d
            for u in self.user_binds:
                cid = combo_id(u["combo"])
                if cid in managed_chords or cid in disabled_chords:
                    continue
                combined[cid] = u
            for idx, src in enumerate(combined.values()):
                raw_combo = src["combo"]
                can_rebind = src["action_kind"] in ("command", "launch", "omarchy_expr") and bool(src["action_value"]) and not is_mouse_combo(raw_combo)
                source_stream.append({
                    "id": f"ext:{modmask(raw_combo)}:{raw_combo['key'].casefold()}:{idx}",
                    "entry_type": "external",
                    "origin": src["origin"],
                    "source_label": src["source_label"],
                    "combo": raw_combo,
                    "description": src["description"] or src["summary"] or combo_label(raw_combo, self.keycode_map),
                    "action_kind": src["action_kind"],
                    "action_value": src["action_value"],
                    "summary": src["summary"],
                    "file": src["file"],
                    "can_rebind": can_rebind,
                    "is_original": src["origin"] == "omarchy",
                    "modified": False,
                })

        for item in source_stream:
            item["category"] = categorize_binding(item)
            items.append(item)

        self.items = items

    def classify(
        self,
        combo: dict,
        *,
        editing_id: str | None = None,
        editing_combo: dict | None = None,
        keycode: int | None = None,
    ) -> tuple[str, str]:
        """Classify a candidate combo as (FREE|SAME|MANAGED|CUSTOM|OMARCHY, owner_desc)."""
        if editing_combo is not None and combo_id(combo) == combo_id(editing_combo):
            return SAME, ""

        ids = key_ids(combo, keycode)
        mask = modmask(combo)
        then_cf = (combo.get("then") or "").casefold()

        def _matches_item(item: dict) -> bool:
            ic = item["combo"]
            if modmask(ic) != mask:
                return False
            if ic["key"].casefold() not in ids:
                return False
            return (ic.get("then") or "").casefold() == then_cf

        # 1. Settings Manager managed items (custom & overrides)
        for item in self.items:
            if item["entry_type"] not in ("custom", "override"):
                continue
            if editing_id and item["id"] == editing_id:
                continue
            if _matches_item(item):
                return MANAGED, item["description"]
            # Two-step collision with a managed single-step or vice versa
            if combo.get("then") and not item["combo"].get("then"):
                if modmask(item["combo"]) == mask and item["combo"]["key"].casefold() in ids:
                    return MANAGED, item["description"]
            if not combo.get("then") and item["combo"].get("then"):
                if modmask(item["combo"]) == mask and item["combo"]["key"].casefold() in ids:
                    return MANAGED, f"{item['description']} ({combo_label(item['combo'], self.keycode_map)})"

        # Two-step: if another managed two-step shares the same leader, leader is free to share
        if combo.get("then"):
            for item in self.items:
                if item["entry_type"] in ("custom", "override") and item["combo"].get("then"):
                    if modmask(item["combo"]) == mask and item["combo"]["key"].casefold() in ids:
                        return FREE, ""
            return self.classify(leader(combo), editing_id=editing_id, editing_combo=editing_combo, keycode=keycode)

        # 2. External active items (user/App Manager/Theme Manager vs Omarchy default)
        for item in self.items:
            if item["entry_type"] != "external":
                continue
            if editing_id and item["id"] == editing_id:
                continue
            if _matches_item(item):
                if item["origin"] == "omarchy":
                    return OMARCHY, item["description"]
                return CUSTOM, item["description"]

        return FREE, ""

    def grouped(self) -> dict[str, list[dict]]:
        groups: dict[str, list[dict]] = {cat: [] for cat in CATEGORIES}
        for item in self.items:
            cat = item.get("category", "originals")
            if cat not in groups:
                cat = "originals"
            groups[cat].append(item)
        for cat in groups:
            groups[cat].sort(key=lambda x: (
                0 if x.get("modified") else 1,
                _natural_key(x.get("description", "")),
                _natural_key(combo_label(x["combo"], self.keycode_map)),
            ))
        return groups

    def conflict_ids(self) -> set[str]:
        """Return IDs of active shortcuts that share a key chord (or single-step vs two-step leader)."""
        active = [it for it in self.items if it.get("entry_type") != "disabled"]
        by_cid: dict[tuple, list[str]] = {}
        singles_by_cid: dict[tuple, list[str]] = {}
        for it in active:
            cid = combo_id(it["combo"])
            by_cid.setdefault(cid, []).append(it["id"])
            if not it["combo"].get("then"):
                singles_by_cid.setdefault(cid, []).append(it["id"])
        conflicts: set[str] = set()
        for ids in by_cid.values():
            if len(ids) > 1:
                conflicts.update(ids)
        for it in active:
            if it["combo"].get("then"):
                lead_cid = combo_id(leader(it["combo"]))
                if lead_cid in singles_by_cid:
                    conflicts.add(it["id"])
                    conflicts.update(singles_by_cid[lead_cid])
        return conflicts


def _md_cell(text: object) -> str:
    cleaned = _CTRL_RE.sub(" ", str(text or ""))
    return " ".join(cleaned.split()).replace("|", r"\|")


def format_markdown_cheatsheet(
    snapshot: ShortcutSnapshot,
    category_titles: dict[str, str] | None = None,
    *,
    title: str = "Hyprland & Omarchy Shortcuts",
    headers: tuple[str, str, str] = ("Shortcut", "Action", "Source"),
) -> str:
    """Format active shortcuts grouped by category as a clean Markdown cheat sheet."""
    grouped = snapshot.grouped()
    kmap = snapshot.keycode_map
    lines: list[str] = [f"# {_md_cell(title)}", ""]
    h_key, h_act, h_src = (_md_cell(h) for h in headers)
    any_rows = False
    for cat in CATEGORIES:
        if cat == "disabled":
            continue
        items = [it for it in grouped.get(cat, []) if it.get("entry_type") != "disabled"]
        if not items:
            continue
        any_rows = True
        heading = (category_titles or {}).get(cat) or _humanize_ident(cat)
        lines.append(f"## {_md_cell(heading)}")
        lines.append("")
        lines.append(f"| {h_key} | {h_act} | {h_src} |")
        lines.append("| --- | --- | --- |")
        for it in items:
            key_lbl = _md_cell(combo_label(it["combo"], kmap)).replace("`", "'")
            desc = _md_cell(it.get("description") or it.get("summary") or "")
            src = _md_cell(it.get("source_label") or "")
            lines.append(f"| `{key_lbl}` | {desc} | {src} |")
        lines.append("")
    if not any_rows:
        return ""
    return "\n".join(lines).rstrip() + "\n"


def _natural_key(text: str) -> list:
    # ASCII digits only: "²" or "٣" pass str.isdigit() but int() refuses them
    return [int(tok) if (i % 2 and tok) else tok.casefold()
            for i, tok in enumerate(re.split(r"([0-9]+)", str(text or "")))]


def load_snapshot() -> ShortcutSnapshot:
    state = load_state()
    live_ok, live_binds, live_error = read_live_binds()
    defaults = read_omarchy_defaults()
    user_binds, user_unbinds = read_user_binds()
    keycode_map = load_keycode_map()
    return ShortcutSnapshot(
        state,
        live_ok=live_ok,
        live_binds=live_binds,
        live_error=live_error,
        defaults=defaults,
        user_binds=user_binds,
        user_unbinds=user_unbinds,
        keycode_map=keycode_map,
    )


# --- State mutations (pure on a state copy) ------------------------------------------------------

def add_custom(
    state: dict,
    combo: dict,
    description: str,
    action_kind: str,
    action_value: str,
    category: str = "custom",
    replaces: str = "",
) -> tuple[dict | None, str]:
    clean_combo = make_combo(combo.get("mods", []), combo.get("key", ""), combo.get("then"))
    if clean_combo is None:
        return None, "Invalid key combination"
    if not clean_combo["mods"]:
        return None, "Choose at least one modifier key"
    if action_kind not in ("command", "launch", "omarchy_expr"):
        return None, "Invalid action type"
    val = _clean_cmd(action_value)
    if not val:
        return None, "Action command cannot be empty"
    if action_kind == "omarchy_expr" and not is_safe_omarchy_expr(val):
        return None, "Unsupported Hyprland action expression"
    desc = _clean_text(description) or summarize_action(action_kind, val)
    if not desc:
        return None, "Description cannot be empty"
    cat = category if category in EDITABLE_CATEGORIES else "custom"

    nxt = copy.deepcopy(_normalize_state(state))
    # Drop any colliding managed shortcut or disabled entry on the same chord
    nxt["custom"] = [c for c in nxt["custom"] if not collides(c, clean_combo)]
    nxt["overrides"] = [o for o in nxt["overrides"] if not collides(o, clean_combo)]
    nxt["disabled"] = [d for d in nxt["disabled"] if combo_id(d) != combo_id(clean_combo)]
    nxt["custom"].append({
        "id": f"sc-{secrets.token_hex(6)}",
        "mods": clean_combo["mods"],
        "key": clean_combo["key"],
        **({"then": clean_combo["then"]} if clean_combo.get("then") else {}),
        "description": desc,
        "action_kind": action_kind,
        "action_value": val,
        "category": cat,
        "replaces": _clean_text(replaces),
    })
    return nxt, ""


def update_custom(
    state: dict,
    item_id: str,
    combo: dict,
    description: str,
    action_kind: str,
    action_value: str,
    category: str = "custom",
    replaces: str = "",
) -> tuple[dict | None, str]:
    clean_combo = make_combo(combo.get("mods", []), combo.get("key", ""), combo.get("then"))
    if clean_combo is None:
        return None, "Invalid key combination"
    if not clean_combo["mods"]:
        return None, "Choose at least one modifier key"
    if action_kind not in ("command", "launch", "omarchy_expr"):
        return None, "Invalid action type"
    val = _clean_cmd(action_value)
    if not val:
        return None, "Action command cannot be empty"
    if action_kind == "omarchy_expr" and not is_safe_omarchy_expr(val):
        return None, "Unsupported Hyprland action expression"
    desc = _clean_text(description) or summarize_action(action_kind, val)
    cat = category if category in EDITABLE_CATEGORIES else "custom"

    nxt = copy.deepcopy(_normalize_state(state))
    found = False
    kept_custom = []
    for c in nxt["custom"]:
        if c["id"] == item_id:
            found = True
            continue
        if collides(c, clean_combo):
            continue
        kept_custom.append(c)
    if not found:
        return None, "Shortcut not found"
    nxt["custom"] = kept_custom
    nxt["overrides"] = [o for o in nxt["overrides"] if not collides(o, clean_combo)]
    nxt["disabled"] = [d for d in nxt["disabled"] if combo_id(d) != combo_id(clean_combo)]
    nxt["custom"].append({
        "id": item_id,
        "mods": clean_combo["mods"],
        "key": clean_combo["key"],
        **({"then": clean_combo["then"]} if clean_combo.get("then") else {}),
        "description": desc,
        "action_kind": action_kind,
        "action_value": val,
        "category": cat,
        "replaces": _clean_text(replaces),
    })
    return nxt, ""


def rebind_shortcut(
    state: dict,
    *,
    orig_combo: dict,
    new_combo: dict,
    description: str,
    action_kind: str,
    action_value: str,
    category: str = "originals",
    orig_source: str = "Omarchy",
    replaces: str = "",
    override_id: str | None = None,
) -> tuple[dict | None, str]:
    clean_orig = make_combo(orig_combo.get("mods", []), orig_combo.get("key", ""), allow_mouse=True)
    clean_new = make_combo(new_combo.get("mods", []), new_combo.get("key", ""), new_combo.get("then"))
    if clean_orig is None or clean_new is None:
        return None, "Invalid key combination"
    if not clean_new["mods"]:
        return None, "Choose at least one modifier key"
    if action_kind not in ("command", "launch", "omarchy_expr"):
        return None, "This built-in shortcut cannot be rebound automatically"
    val = _clean_cmd(action_value)
    if not val:
        return None, "Shortcut action is missing"
    if action_kind == "omarchy_expr" and not is_safe_omarchy_expr(val):
        return None, "Unsupported Hyprland action expression"
    desc = _clean_text(description) or summarize_action(action_kind, val)
    cat = category if (category in EDITABLE_CATEGORIES or category == "originals") else "originals"

    nxt = copy.deepcopy(_normalize_state(state))
    # If rebound right back to the exact original combo with no two-step, remove the override cleanly!
    if combo_id(clean_orig) == combo_id(clean_new):
        nxt["overrides"] = [
            o for o in nxt["overrides"]
            if o["id"] != override_id
            and combo_id({"mods": o["orig_mods"], "key": o["orig_key"]}) != combo_id(clean_orig)
        ]
        nxt["disabled"] = [d for d in nxt["disabled"] if combo_id(d) != combo_id(clean_orig)]
        return nxt, ""

    nxt["custom"] = [c for c in nxt["custom"] if not collides(c, clean_new)]
    nxt["overrides"] = [
        o for o in nxt["overrides"]
        if o["id"] != override_id
        and combo_id({"mods": o["orig_mods"], "key": o["orig_key"]}) != combo_id(clean_orig)
        and not collides(o, clean_new)
    ]
    nxt["disabled"] = [
        d for d in nxt["disabled"]
        if combo_id(d) not in (combo_id(clean_orig), combo_id(clean_new))
    ]
    nxt["overrides"].append({
        "id": override_id if (override_id and _ID_RE.fullmatch(override_id)) else f"ov-{secrets.token_hex(6)}",
        "orig_mods": clean_orig["mods"],
        "orig_key": clean_orig["key"],
        "orig_source": _clean_text(orig_source, 60) or "Omarchy",
        "mods": clean_new["mods"],
        "key": clean_new["key"],
        **({"then": clean_new["then"]} if clean_new.get("then") else {}),
        "description": desc,
        "action_kind": action_kind,
        "action_value": val,
        "category": cat,
        "replaces": _clean_text(replaces),
    })
    return nxt, ""


def remove_custom(state: dict, item_id: str) -> dict:
    nxt = copy.deepcopy(_normalize_state(state))
    nxt["custom"] = [c for c in nxt["custom"] if c["id"] != item_id]
    return nxt


def reset_override(state: dict, item_id: str) -> dict:
    nxt = copy.deepcopy(_normalize_state(state))
    nxt["overrides"] = [o for o in nxt["overrides"] if o["id"] != item_id]
    return nxt


def disable_shortcut(
    state: dict,
    combo: dict,
    description: str,
    source: str = "Omarchy",
    category: str = "originals",
) -> tuple[dict | None, str]:
    clean = make_combo(combo.get("mods", []), combo.get("key", ""), allow_mouse=True)
    if clean is None:
        return None, "Invalid key combination"
    nxt = copy.deepcopy(_normalize_state(state))
    cid = combo_id(clean)
    # Remove any override whose original key matches this combo
    nxt["overrides"] = [
        o for o in nxt["overrides"]
        if combo_id({"mods": o["orig_mods"], "key": o["orig_key"]}) != cid
        and combo_id(o) != cid
    ]
    if not any(combo_id(d) == cid for d in nxt["disabled"]):
        nxt["disabled"].append({
            "mods": clean["mods"],
            "key": clean["key"],
            "description": _clean_text(description) or combo_label(clean),
            "source": _clean_text(source, 60) or "Omarchy",
            "category": category if (category in EDITABLE_CATEGORIES or category == "originals") else "originals",
        })
    return nxt, ""


def restore_disabled(state: dict, combo: dict) -> dict:
    clean = make_combo(combo.get("mods", []), combo.get("key", ""), allow_mouse=True)
    nxt = copy.deepcopy(_normalize_state(state))
    if clean is None:
        return nxt
    cid = combo_id(clean)
    nxt["disabled"] = [d for d in nxt["disabled"] if combo_id(d) != cid]
    return nxt


# --- Lua rendering & safe persistence ------------------------------------------------------------

def lua_comment(text: str) -> str:
    return "-- " + _CTRL_RE.sub(" ", str(text or ""))


def _submap_name(first: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", combo_string(first).casefold()).strip("-")
    return f"sm-seq-{slug}"


def uwsm_desktop_arg(desktop_path: str) -> str:
    """Return a valid Desktop Entry ID path for uwsm-app (symlinking non-standard filenames).

    The alias lives in DESKTOP_ALIAS_DIR (a private 0700 folder of ours), is named after the file
    plus a short hash of its full path (two files never share one), and only ever replaces our own
    symlink: a regular file or anything else already at that name is left alone.
    """
    path = Path(desktop_path)
    if _DESKTOP_ID_RE.fullmatch(path.name):
        return str(path)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", path.name[:-len(".desktop")]).strip("-.")[:48] or "app"
    if not re.match(r"[A-Za-z0-9_]", stem):
        stem = f"app-{stem}"
    digest = hashlib.sha256(str(path).encode("utf-8", "surrogateescape")).hexdigest()[:10]
    name = f"{stem}-{digest}.desktop"
    dfd = -1
    try:
        DESKTOP_ALIAS_DIR.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.mkdir(DESKTOP_ALIAS_DIR, 0o700)
        except FileExistsError:
            pass
        dfd = os.open(DESKTOP_ALIAS_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(dfd)
        if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return str(path)
        try:
            cur = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            cur = None
        if cur is not None:
            if not stat.S_ISLNK(cur.st_mode):
                return str(path)
            if os.readlink(name, dir_fd=dfd) == str(path):
                return str(DESKTOP_ALIAS_DIR / name)
        tmp = f".{stem}.{secrets.token_hex(8)}"
        try:
            os.symlink(str(path), tmp, dir_fd=dfd)
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        finally:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except FileNotFoundError:
                pass
        return str(DESKTOP_ALIAS_DIR / name)
    except OSError:
        return str(path)
    finally:
        if dfd >= 0:
            os.close(dfd)


def _launch_target_arg(action_value: str) -> str:
    """Resolve a `.desktop` path (with optional `:action-id`) for uwsm-app."""
    if ".desktop:" in action_value:
        desktop_part, action_id = action_value.rsplit(":", 1)
        if desktop_part.endswith(".desktop") and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", action_id):
            return f"{uwsm_desktop_arg(desktop_part)}:{action_id}"
    if action_value.endswith(".desktop"):
        return uwsm_desktop_arg(action_value)
    return action_value


def _dispatcher_lua(action_kind: str, action_value: str) -> str:
    if action_kind == "omarchy_expr":
        if is_safe_omarchy_expr(action_value):
            return action_value.strip()
        return hypr_core.escape_lua_string("true")  # unsupported expression: bound to a no-op, never run
    if action_kind == "launch":
        # Omarchy's o.launch runs "uwsm-app -- " .. target through a shell: quote it.
        target = shlex.quote(_launch_target_arg(action_value))
        return f"{{ launch = {hypr_core.escape_lua_string(target)} }}"
    return hypr_core.escape_lua_string(action_value)


def _omarchy_expr_to_command(expr: str) -> str | None:
    """Translate safe Omarchy table/helper expressions to an executable shell command."""
    text = expr.strip()
    if text == "o.launch_terminal()":
        return "omarchy-launch-terminal"
    m = re.search(r'(omarchy|menu|panel|ipc|audio|brightness|panel_at|tui|webapp|launch)\s*=\s*"([^"]+)"', text)
    if not m:
        return None
    k, v = m.group(1), m.group(2)
    if k == "omarchy":
        try:
            parts = shlex.split(v)
        except ValueError:
            return None
        if not parts or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", parts[0]):
            return None
        return shlex.join([f"omarchy-launch-{parts[0]}", *parts[1:]])
    if k == "menu":
        return f"omarchy-menu toggle {shlex.quote(v)}"
    if k == "panel":
        return f"omarchy-shell shell toggle {shlex.quote(v)}"
    if k == "ipc" and "." in v:
        target, method = v.rsplit(".", 1)
        return f"omarchy-shell {shlex.quote(target)} {shlex.quote(method)}"
    if k == "audio":
        return f"omarchy-audio-output-volume {shlex.quote(v)}"
    if k == "brightness":
        if v not in ("raise", "lower"):
            return None
        step = "+5%" if v == "raise" else "5%-"
        return f"omarchy-brightness-display {step}"
    if k == "panel_at" and ":" in v:
        section, idx = v.split(":", 1)
        return f"omarchy-shell -q shell togglePanelAt {shlex.quote(section)} {shlex.quote(idx)}"
    if k == "tui":
        return f"omarchy-launch-tui {shlex.quote(v)}"
    if k == "webapp":
        return f"omarchy-launch-webapp {shlex.quote(v)}"
    if k == "launch":
        try:
            parts = shlex.split(v)
        except ValueError:
            return None
        if not parts:
            return None
        return shlex.join(["uwsm-app", "--", *parts])
    return None


def _two_step_exec_lua(action_kind: str, action_value: str) -> str:
    if action_kind == "omarchy_expr" and is_safe_omarchy_expr(action_value):
        expr = action_value.strip()
        if expr.startswith("hl.dsp."):
            return f"    hl.dispatch({expr})"
        if expr.startswith("o.workspaces.") or expr == "o.launch_terminal()" or expr == "o.universal_paste":
            return f"    local _fn = {expr}\n    if type(_fn) == 'function' then _fn() else hl.dispatch(_fn) end"
        cmd = _omarchy_expr_to_command(expr)
        if cmd:
            return f"    hl.exec_cmd({hypr_core.escape_lua_string(cmd)})"
    if action_kind == "omarchy_expr":
        # never hand an expression we cannot lower to the shell as if it were a command
        return "    " + lua_comment(f"unsupported action skipped: {action_value}"[:200])
    if action_kind == "launch":
        target = _launch_target_arg(action_value)
        cmd = f"uwsm-app -- {shlex.quote(target)}"
        return f"    hl.exec_cmd({hypr_core.escape_lua_string(cmd)})"
    return f"    hl.exec_cmd({hypr_core.escape_lua_string(action_value)})"


def _dispatch_lua_expr(expr: str) -> tuple[bool, str]:
    res = core.run(["hyprctl", "dispatch", expr], timeout=4.0)
    out = res.out.strip()
    if not res.ok or out.lower().startswith("error"):
        return False, out or res.text() or "hyprctl dispatch failed"
    return True, "ok"


def _dispatch_exec_cmd(cmd: str) -> tuple[bool, str]:
    return _dispatch_lua_expr(f"hl.dsp.exec_cmd({hypr_core.escape_lua_string(cmd)})")


def test_action(action_kind: str, action_value: str) -> tuple[bool, str]:
    """Execute a shortcut's action once via Hyprland so the user can verify it works."""
    val = _clean_cmd(action_value)
    if not val:
        return False, "No action to test"
    if action_kind == "command":
        ok, msg = _dispatch_exec_cmd(val)
        return (True, "Dispatched command") if ok else (False, msg)
    if action_kind == "launch":
        target = _launch_target_arg(val)
        cmd = f"uwsm-app -- {shlex.quote(target)}"
        ok, msg = _dispatch_exec_cmd(cmd)
        return (True, "Launched application") if ok else (False, msg)
    if action_kind == "omarchy_expr":
        if not is_safe_omarchy_expr(val):
            return False, "Unsupported Hyprland action expression"
        if val.startswith("hl.dsp."):
            ok, msg = _dispatch_lua_expr(val)
            return (True, "Dispatched Hyprland action") if ok else (False, msg)
        m_ws = re.fullmatch(r"o\.workspaces\.focus\((\d{1,2})\)", val)
        if m_ws:
            ok, msg = _dispatch_lua_expr(f'hl.dsp.focus({{ workspace = "{m_ws.group(1)}" }})')
            return (True, "Switched workspace") if ok else (False, msg)
        cmd = _omarchy_expr_to_command(val)
        if cmd:
            ok, msg = _dispatch_exec_cmd(cmd)
            return (True, "Dispatched Omarchy action") if ok else (False, msg)
        return False, "This built-in Lua helper can only be tested via its key combination"
    return False, "This built-in shortcut cannot be triggered directly"


def render_lua(state: dict) -> str:
    """Pure function rendering deterministic settings-manager-shortcuts.lua."""
    clean = _normalize_state(state)
    lines: list[str] = [
        "-- Managed by Omarchy Settings Manager (Shortcuts).",
        "-- Changes here are overwritten on the next save; edit in Settings Manager.",
        "",
    ]

    # 1. Disabled bindings first (so a disabled chord reassigned below stays active)
    if clean["disabled"]:
        for dis in sorted(clean["disabled"], key=lambda d: combo_string(d).casefold()):
            lines.append(lua_comment(f"{dis['description']}: disabled"))
            lines.append(f"hl.unbind({hypr_core.escape_lua_string(combo_string(dis))})")
        lines.append("")

    # 2. Overrides: unbind original chords before binding new chords
    sequences: dict[tuple, tuple[dict, list[dict]]] = {}
    if clean["overrides"]:
        for ov in sorted(clean["overrides"], key=lambda o: o["description"].casefold()):
            orig_str = combo_string({"mods": ov["orig_mods"], "key": ov["orig_key"]})
            lines.append(lua_comment(f"{ov['description']} (rebound from {orig_str})"))
            lines.append(f"hl.unbind({hypr_core.escape_lua_string(orig_str)})")
            if ov.get("then"):
                first = leader(ov)
                sequences.setdefault(combo_id(first), (first, []))[1].append(ov)
                continue
            new_str = combo_string(ov)
            lines.append(f"hl.unbind({hypr_core.escape_lua_string(new_str)})")
            lines.append(
                f"o.bind({hypr_core.escape_lua_string(new_str)}, "
                f"{hypr_core.escape_lua_string(ov['description'])}, "
                f"{_dispatcher_lua(ov['action_kind'], ov['action_value'])})"
            )
        lines.append("")

    # 3. Custom shortcuts
    if clean["custom"]:
        for sc in sorted(clean["custom"], key=lambda c: c["description"].casefold()):
            if sc.get("then"):
                first = leader(sc)
                sequences.setdefault(combo_id(first), (first, []))[1].append(sc)
                continue
            key_str = combo_string(sc)
            note = f" (replaces: {sc['replaces']})" if sc.get("replaces") else ""
            lines.append(lua_comment(f"{sc['description']}{note}"))
            lines.append(f"hl.unbind({hypr_core.escape_lua_string(key_str)})")
            lines.append(
                f"o.bind({hypr_core.escape_lua_string(key_str)}, "
                f"{hypr_core.escape_lua_string(sc['description'])}, "
                f"{_dispatcher_lua(sc['action_kind'], sc['action_value'])})"
            )
        lines.append("")

    # 4. Two-step submaps
    for first, items in sorted(sequences.values(), key=lambda g: combo_string(g[0]).casefold()):
        name = _submap_name(first)
        first_str = combo_string(first)
        lines.append(lua_comment(f"Two-step shortcuts after {combo_label(first)}"))
        lines.append(f"hl.unbind({hypr_core.escape_lua_string(first_str)})")
        lines.append(f"hl.define_submap({hypr_core.escape_lua_string(name)}, function()")
        for item in sorted(items, key=lambda it: it["then"].casefold()):
            lines.append("  " + lua_comment(f"{key_label(item['then'])}: {item['description']}"))
            lines.append(f"  hl.bind({hypr_core.escape_lua_string(item['then'])}, function()")
            lines.append('    hl.dispatch(hl.dsp.submap("reset"))')
            lines.append(_two_step_exec_lua(item["action_kind"], item["action_value"]))
            lines.append(f"  end, {{ description = {hypr_core.escape_lua_string(item['description'])} }})")
        lines.append('  hl.bind("catchall", hl.dsp.submap("reset"))')
        lines.append("end)")
        summary = ", ".join(f"{key_label(it['then'])} {it['description']}" for it in items)
        lines.append(
            f"hl.bind({hypr_core.escape_lua_string(first_str)}, "
            f"hl.dsp.submap({hypr_core.escape_lua_string(name)}), "
            f"{{ description = {hypr_core.escape_lua_string(('Settings Manager, then: ' + summary)[:160])} }})"
        )
        lines.append("")

    # 5. Key capture submap for the Shortcut Overlay Dialog
    lines.append(lua_comment("Key capture while Settings Manager's shortcut dialog is open"))
    lines.append(CAPTURE_LUA)
    lines.append("")
    return "\n".join(lines)


def shortcuts_lua_path() -> Path:
    return HYPR_DIR / SHORTCUTS_LUA_NAME


def hyprland_lua_path() -> Path:
    return HYPR_DIR / HYPRLAND_LUA_NAME


def ensure_hook() -> tuple[bool, bool, str]:
    """Append the marked hook line to hyprland.lua if present (refusing symlinks)."""
    try:
        hypr_core._verify_safe_dir(HYPR_DIR, create=False)
    except OSError as exc:
        return False, False, str(exc)

    target = hyprland_lua_path()
    try:
        st = hypr_core._verify_safe_target(target)
    except OSError as exc:
        return False, False, str(exc)
    if st is None:
        return True, False, "hyprland.lua not present; skipped hook"

    try:
        content = hypr_core._read_regular_text(target)
    except OSError as exc:
        return False, False, str(exc)
    if content is None:
        return True, False, "hyprland.lua not present; skipped hook"

    if any(hypr_core.has_hook_marker(line, HOOK_MARKER) for line in content.splitlines()):
        return True, False, "Hook already present"

    sep = "" if (not content or content.endswith("\n")) else "\n"
    updated = f"{content}{sep}\n{HOOK_LINE}\n" if content else f"{HOOK_LINE}\n"
    mode = (st.st_mode & 0o666) or 0o600
    try:
        hypr_core._atomic_write_text(target, updated, mode=mode)
    except OSError as exc:
        return False, False, str(exc)
    return True, True, "Added hook to hyprland.lua"


def remove_hook() -> tuple[bool, str]:
    """Remove our marked hook line from hyprland.lua (refusing symlinks; other lines kept)."""
    try:
        hypr_core._verify_safe_dir(HYPR_DIR, create=False)
        target = hyprland_lua_path()
        st = hypr_core._verify_safe_target(target)
        if st is None:
            return True, "hyprland.lua not present"
        content = hypr_core._read_regular_text(target)
        if content is None:
            return True, "hyprland.lua not present"
        lines = content.splitlines()
        kept = [line for line in lines if not hypr_core.has_hook_marker(line, HOOK_MARKER)]
        if len(kept) == len(lines):
            return True, "Hook not present"
        while kept and kept[-1] == "":
            kept.pop()
        hypr_core._atomic_write_text(target, ("\n".join(kept) + "\n") if kept else "",
                                     mode=(st.st_mode & 0o666) or 0o600)
    except OSError as exc:
        return False, str(exc)
    return True, "Removed hook from hyprland.lua"


def save_and_apply(state: dict, *, reload_hypr: bool = True) -> tuple[bool, str]:
    """Persist shortcuts.json + settings-manager-shortcuts.lua, reload Hyprland, rollback on error.

    Holds hypr_core.managed_state_lock() for the whole save: it shares hyprland.lua (hook lines)
    and the Hyprland reload/config-error check with the Displays/Input/Animations/Cursor saves, so
    it waits for a running one and its rollback can only put back files it found itself."""
    try:
        with hypr_core.managed_state_lock():
            return _save_and_apply_locked(state, reload_hypr=reload_hypr)
    except OSError as exc:
        return False, str(exc)


def _save_and_apply_locked(state: dict, *, reload_hypr: bool) -> tuple[bool, str]:
    clean = _normalize_state(state)
    lua_path = shortcuts_lua_path()

    # Snapshot what is there now; a file that exists but cannot be read safely stops the save
    # (a rollback would otherwise replace it with nothing).
    try:
        old_state_text = hypr_core._read_regular_text(STATE_FILE, max_bytes=256 * 1024)
        old_lua_text = hypr_core._read_regular_text(lua_path)
    except OSError as exc:
        return False, str(exc)

    errors_before = ""
    if reload_hypr:
        pre = core.run(["hyprctl", "configerrors"], timeout=5.0)
        if not pre.ok:
            return False, pre.text() or "hyprctl configerrors failed"
        errors_before = pre.out.strip()

    hook_added = False
    try:
        hypr_core._atomic_write_text(lua_path, render_lua(clean), mode=0o600)
        ok_hook, hook_added, hook_msg = ensure_hook()
        if not ok_hook:
            raise OSError(hook_msg)
        core.write_private_json(STATE_FILE, clean)
    except OSError as exc:
        _rollback(lua_path, old_lua_text, old_state_text, hook_added)
        return False, str(exc)

    if not reload_hypr:
        return True, "Saved shortcuts"

    reloaded = core.run(["hyprctl", "reload"], timeout=10.0)
    if not reloaded.ok:
        _rollback(lua_path, old_lua_text, old_state_text, hook_added)
        core.run(["hyprctl", "reload"], timeout=5.0)
        return False, reloaded.text() or "hyprctl reload failed"

    errors = core.run(["hyprctl", "configerrors"], timeout=5.0)
    if not errors.ok:
        _rollback(lua_path, old_lua_text, old_state_text, hook_added)
        core.run(["hyprctl", "reload"], timeout=5.0)
        return False, errors.text() or "hyprctl configerrors failed"
    err_text = errors.out.strip()
    if err_text and err_text.lower() not in ("no errors", "none") and err_text != errors_before:
        _rollback(lua_path, old_lua_text, old_state_text, hook_added)
        core.run(["hyprctl", "reload"], timeout=5.0)
        return False, f"Hyprland config errors: {err_text}"
    return True, "Applied and reloaded Hyprland"


_safe_unlink_regular = hypr_core._safe_unlink_regular


def _rollback(lua_path: Path, old_lua: str | None, old_state: str | None, hook_added: bool = False) -> None:
    """Put back what save_and_apply found: the old files, or none where there was none, and no new hook."""
    if hook_added:
        remove_hook()
    try:
        if old_lua is None:
            _safe_unlink_regular(lua_path)
        else:
            hypr_core._atomic_write_text(lua_path, old_lua, mode=0o600)
    except OSError:
        pass
    try:
        if old_state is None:
            _safe_unlink_regular(STATE_FILE)
        else:
            hypr_core._atomic_write_text(STATE_FILE, old_state, mode=0o600)
    except OSError:
        pass


# --- Submap key capture (App Manager pattern) ----------------------------------------------------

def enter_capture() -> bool:
    """Switch Hyprland to an empty capture submap so all key chords reach our dialog."""
    global _capturing
    enter = f'hl.dsp.submap("{CAPTURE_SUBMAP}")'
    res = core.run(["hyprctl", "dispatch", enter], timeout=2.0)
    if not (res.ok and res.out.strip() == "ok"):
        core.run(["hyprctl", "eval", CAPTURE_LUA], timeout=2.0)
        res = core.run(["hyprctl", "dispatch", enter], timeout=2.0)
        if not (res.ok and res.out.strip() == "ok"):
            return False
    _capturing = True
    return True


def leave_capture() -> None:
    global _capturing
    if not _capturing:
        return
    cur = core.run(["hyprctl", "submap"], timeout=2.0)
    if cur.ok and cur.out.strip() == CAPTURE_SUBMAP:
        core.run(["hyprctl", "dispatch", 'hl.dsp.submap("reset")'], timeout=2.0)
    _capturing = False


# --- Installed applications & Omarchy plugins (for the "Application" target picker) --------------

_SETTINGS_MANAGER_PAGES: tuple[tuple[str, str], ...] = (
    ("system_apps", "Apps"),
    ("shortcuts", "Shortcuts"),
    ("network", "Network & Wireless"),
    ("bluetooth", "Bluetooth"),
    ("appearance", "Appearance"),
    ("theme", "Theme"),
    ("wallpaper", "Wallpaper"),
    ("presets", "Presets"),
    ("bar", "Bar"),
    ("displays", "Displays"),
    ("sound", "Sound"),
    ("notifications", "Notifications"),
    ("power", "Power"),
    ("optimize", "Optimize"),
    ("input", "Input devices"),
    ("applications", "Applications"),
    ("time", "Time & Language"),
    ("settings", "Settings"),
)


def _desktop_files_in(folder: Path) -> list[Path]:
    """The *.desktop files directly in `folder`, sorted; at most MAX_DESKTOP_SCAN directory entries
    are looked at and the first MAX_DESKTOP_FILES names (sorted) kept, so a huge folder can't stall
    the dialog."""
    names: list[str] = []
    try:
        with os.scandir(folder) as it:
            for count, entry in enumerate(it):
                if count >= MAX_DESKTOP_SCAN:
                    break
                if entry.name.endswith(".desktop") and not entry.name.startswith("."):   # as glob did
                    names.append(entry.name)
    except (OSError, ValueError):
        return []
    return [folder / name for name in sorted(names)[:MAX_DESKTOP_FILES]]


def list_desktop_apps(dirs: list[Path] | None = None) -> list[dict]:
    """Return sorted visible desktop apps with optional [Desktop Action ...] entries."""
    if dirs is None:
        data_home = core.xdg_home("XDG_DATA_HOME", Path.home() / ".local/share")   # relative values ignored
        data_dirs = core.xdg_dirs("XDG_DATA_DIRS", ["/usr/local/share", "/usr/share"])
        dirs = [data_home / "applications", *(d / "applications" for d in data_dirs)]

    seen_ids: set[str] = set()
    apps: list[dict] = []
    files_read = 0
    for folder in dirs:
        if files_read >= MAX_DESKTOP_FILES:
            break
        entries = _desktop_files_in(folder)
        for path in entries:
            if path.name in seen_ids:
                continue
            if files_read >= MAX_DESKTOP_FILES:
                break
            files_read += 1
            text = _read_bounded_text(path, MAX_DESKTOP_BYTES)
            if not text:
                continue
            section = ""
            name = ""
            exec_cmd = ""
            hidden = False
            app_type = "Application"
            action_order: list[str] = []
            action_names: dict[str, str] = {}
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith("[") and stripped.endswith("]"):
                    section = stripped[1:-1].strip()
                    continue
                if "=" not in stripped:
                    continue
                k, v = stripped.split("=", 1)
                k = k.strip()
                v = v.strip()
                if section == "Desktop Entry":
                    if k == "Name" and not name:
                        name = _clean_text(v, 100)
                    elif k == "Exec" and not exec_cmd:
                        exec_cmd = v
                    elif k in ("NoDisplay", "Hidden") and v.lower() == "true":
                        hidden = True
                    elif k == "Type":
                        app_type = v
                    elif k == "Actions":
                        action_order = [a.strip() for a in v.split(";") if a.strip()][:MAX_DESKTOP_ACTIONS]
                elif section.startswith("Desktop Action "):
                    act_id = section[len("Desktop Action "):].strip()
                    if (act_id and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", act_id) and k == "Name"
                            and act_id not in action_names and len(action_names) < MAX_DESKTOP_ACTIONS):
                        action_names[act_id] = _clean_text(v, 100)
            if hidden or app_type != "Application" or not name or not exec_cmd:
                continue
            seen_ids.add(path.name)
            actions = []
            ordered_ids = action_order or list(action_names.keys())
            for aid in ordered_ids:
                if len(actions) >= MAX_DESKTOP_ACTIONS:
                    break
                if aid in action_names and action_names[aid]:
                    actions.append({
                        "id": aid,
                        "name": action_names[aid],
                        "action_kind": "launch",
                        "action_value": f"{path}:{aid}",
                    })
            apps.append({
                "name": name,
                "desktop_id": path.name,
                "desktop_path": str(path),
                "exec": exec_cmd,
                "action_kind": "launch",
                "action_value": str(path),
                "subtitle": path.name,
                "actions": actions,
            })
    apps.sort(key=lambda a: a["name"].casefold())
    return apps


def list_plugin_targets(plugins_dir: Path | None = None) -> list[dict]:
    """Return installed Omarchy plugins (Settings Manager, App Manager, Theme Manager, shell panels)."""
    targets: list[dict] = []
    seen: set[str] = set()

    # Always include Settings Manager itself (even when run directly from a dev checkout)
    own_dir = Path(__file__).resolve().parent
    sm_bin = str(own_dir / "settings-manager")
    if Path(sm_bin).is_file():
        sm_actions = [
            {
                "id": f"page:{key}",
                "name": label_text,
                "action_kind": "command",
                "action_value": f"{shlex.quote(sm_bin)} --page {key}",
            }
            for key, label_text in _SETTINGS_MANAGER_PAGES
        ]
        targets.append({
            "name": "Settings Manager",
            "desktop_id": "ubruckhaus.settings-manager",
            "desktop_path": "",
            "action_kind": "command",
            "action_value": f"{shlex.quote(sm_bin)} --toggle",
            "subtitle": "Omarchy plugin · Settings & pages",
            "actions": sm_actions,
        })
        seen.add("ubruckhaus.settings-manager")

    root = plugins_dir if plugins_dir is not None else core.PLUGINS_DIR
    try:
        root_st = os.lstat(root)
        if not stat.S_ISDIR(root_st.st_mode) or root_st.st_uid != os.getuid():
            return targets
        folders = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return targets

    for folder in folders:
        try:
            fst = os.lstat(folder)
            if not stat.S_ISDIR(fst.st_mode) or fst.st_uid != os.getuid():
                continue
        except OSError:
            continue
        manifest = core.read_json_file(folder / "manifest.json", 64 * 1024)
        if not isinstance(manifest, dict):
            continue
        pid = str(manifest.get("id") or folder.name).strip()
        if not core.valid_id(pid) or pid in seen:
            continue
        name = _clean_text(manifest.get("name") or pid, 100)
        kinds = manifest.get("kinds") if isinstance(manifest.get("kinds"), list) else []

        # Standalone GTK/app plugins: executable `*-toggle` script (e.g. ai-agents-map-toggle,
        # launcher-toggle, theme-toggle, chords-toggle, shop-watch-toggle)
        toggle_scripts = sorted(
            p for p in folder.glob("*-toggle")
            if p.is_file() and not p.is_symlink() and os.access(p, os.X_OK)
        )
        if toggle_scripts:
            script = toggle_scripts[0]
            tog = shlex.quote(str(script))
            actions = []
            if script.name == "launcher-toggle":
                actions = [
                    {"id": "plugins", "name": "Widgets & Plugins", "action_kind": "command", "action_value": f"{tog} plugins"},
                ]
            targets.append({
                "name": name,
                "desktop_id": pid,
                "desktop_path": "",
                "action_kind": "command",
                "action_value": tog,
                "subtitle": f"Omarchy plugin · {pid}",
                "actions": actions,
            })
            seen.add(pid)
            continue

        # Standalone app plugins launched via `<short-id> --toggle` (e.g. ai-playground)
        short_name = pid.rsplit(".", 1)[-1]
        short_bin = folder / short_name
        if short_bin.is_file() and not short_bin.is_symlink() and os.access(short_bin, os.X_OK):
            targets.append({
                "name": name,
                "desktop_id": pid,
                "desktop_path": "",
                "action_kind": "command",
                "action_value": f"{shlex.quote(str(short_bin))} --toggle",
                "subtitle": f"Omarchy plugin · {pid}",
                "actions": [],
            })
            seen.add(pid)
            continue

        if any(k in ("bar-widget", "panel", "overlay", "menu") for k in kinds):
            targets.append({
                "name": name,
                "desktop_id": pid,
                "desktop_path": "",
                "action_kind": "command",
                "action_value": f"omarchy-shell shell toggle {pid}",
                "subtitle": f"Omarchy plugin · {pid}",
                "actions": [],
            })
            seen.add(pid)

    targets.sort(key=lambda t: (0 if t["desktop_id"] == "ubruckhaus.settings-manager" else 1, t["name"].casefold()))
    return targets


def list_maprisma_targets() -> list[dict]:
    """Return installed Maprisma apps detected by apps_core (desktop, AppImage, tarball, or binary)."""
    try:
        import apps_core
        installed = apps_core.read_maprisma_apps().get("installed") or []
    except Exception:  # noqa: BLE001
        return []

    targets: list[dict] = []
    for app in installed:
        if not isinstance(app, dict):
            continue
        name = _clean_text(app.get("name") or "", 100)
        if not name:
            continue
        desktop = str(app.get("desktop") or "").strip()
        desktop_id = str(app.get("id") or (Path(desktop).name if desktop else f"maprisma:{app.get('key', name)}")).strip()
        target_bin = str(app.get("file") or app.get("program") or "").strip()
        if desktop and Path(desktop).is_file():
            action_kind = "launch"
            action_value = desktop
        elif target_bin and Path(target_bin).is_file():
            action_kind = "launch"
            action_value = target_bin
        else:
            continue
        how = _clean_text(app.get("how") or "", 40)
        subtitle = f"Maprisma app · {how}" if how else "Maprisma app"
        targets.append({
            "name": name,
            "desktop_id": desktop_id,
            "desktop_path": desktop,
            "action_kind": action_kind,
            "action_value": action_value,
            "subtitle": subtitle,
            "actions": [],
        })
    targets.sort(key=lambda t: t["name"].casefold())
    return targets


def list_app_targets() -> list[dict]:
    """Combined list of installed Omarchy plugins (Settings Manager, etc.), Maprisma apps, and desktop apps."""
    plugins = list_plugin_targets()
    maprisma = list_maprisma_targets()
    apps = list_desktop_apps()

    # Deduplicate Maprisma apps that already have a visible .desktop entry (merge desktop actions if any)
    apps_by_id = {a["desktop_id"]: a for a in apps}
    deduped_maprisma: list[dict] = []
    claimed_desktop_ids: set[str] = set()
    for m in maprisma:
        existing = apps_by_id.get(m["desktop_id"])
        if existing is not None:
            merged = dict(existing)
            merged["subtitle"] = m["subtitle"]
            deduped_maprisma.append(merged)
            claimed_desktop_ids.add(m["desktop_id"])
        else:
            deduped_maprisma.append(m)

    remaining_apps = [a for a in apps if a["desktop_id"] not in claimed_desktop_ids]
    combined = [*plugins, *deduped_maprisma, *remaining_apps]
    return sorted(
        combined,
        key=lambda a: (
            0 if a["desktop_id"] == "ubruckhaus.settings-manager" else (1 if a.get("subtitle", "").startswith("Maprisma") else 2),
            a["name"].casefold(),
        ),
    )


def _strip_desktop_ext(text: str) -> str:
    return text[:-8] if text.endswith(".desktop") else text


def _command_executable(tokens: list[str]) -> str:
    """Return the executable token from a parsed command, skipping known launch wrappers."""
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        base = os.path.basename(tok)
        if base == "env":
            i += 1
            while i < n:
                if tokens[i] == "--":
                    i += 1
                    break
                if tokens[i] in ("-u", "--unset", "-C", "--chdir", "-a", "--argv0"):
                    i += 2
                    continue
                if tokens[i] in ("-i", "--ignore-environment", "-0", "--null", "-v", "--debug"):
                    i += 1
                    continue
                if tokens[i].startswith("-"):
                    return ""  # Complex env option (e.g. -S/--split-string): do not guess executable
                if "=" in tokens[i]:
                    i += 1
                    continue
                break
            continue
        if base in ("uwsm-app", "uwsm"):
            i += 1
            if base == "uwsm" and i < n and tokens[i] == "app":
                i += 1
            while i < n:
                if tokens[i] == "--":
                    i += 1
                    break
                if tokens[i] in ("-t", "-s", "-a", "-d", "-T"):
                    i += 2
                    continue
                if tokens[i].startswith("-"):
                    i += 1
                    continue
                break
            continue
        if "=" in tok and not tok.startswith("/") and not tok.startswith("./"):
            i += 1
            continue
        return tok
    return tokens[0] if tokens else ""


def shortcuts_for_app(
    items: list[dict] | tuple[dict, ...],
    app: dict,
    *,
    is_maprisma: bool = False,
    include_disabled: bool = False,
) -> list[dict]:
    """Return active shortcuts (or disabled ones when `include_disabled=True`) matching `app`."""
    desktop_path = str(app.get("path") or app.get("desktop") or app.get("desktop_path") or "").strip()
    desktop_id = str(app.get("id") or app.get("desktop_id") or "").strip()
    app_key = str(app.get("key") or "").strip()
    app_icon = str(app.get("icon") or "").strip()
    program = str(app.get("program") or "").strip()
    exec_str = str(app.get("exec") or "").strip()
    file_path = str(app.get("file") or "").strip()
    name = str(app.get("name") or "").strip().casefold()

    bare_id = _strip_desktop_ext(desktop_id) if desktop_id else (
        _strip_desktop_ext(app_key) if app_key and ":" not in app_key else ""
    )
    bare_id_cf = bare_id.casefold()
    maprisma_exe = ""
    maprisma_desktop_ids: set[str] = set()
    if is_maprisma:
        if app_key == "settings":
            maprisma_exe = "maprisma-settings"
            maprisma_desktop_ids.add("com.maprisma.manager")
        elif app_key and ":" not in app_key:
            maprisma_exe = f"maprisma-{app_key}"
            maprisma_desktop_ids.add(f"com.maprisma.{app_key}".casefold())
        if app_icon:
            maprisma_desktop_ids.add(_strip_desktop_ext(os.path.basename(app_icon)).casefold())

    matched: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        etype = str(item.get("entry_type") or "")
        if not include_disabled and etype == "disabled":
            continue
        kind = str(item.get("action_kind") or "")
        val = str(item.get("action_value") or "").strip()
        hit = False

        if kind == "launch" and val:
            base_val = os.path.basename(val)
            idx = val.find(".desktop:")
            target_path = val[: idx + 8] if idx >= 0 else val
            target_base = os.path.basename(target_path)
            target_bare_cf = _strip_desktop_ext(target_base).casefold()
            if desktop_path and target_path == desktop_path:
                hit = True
            elif file_path and val == file_path:
                hit = True
            elif program and val == program:
                hit = True
            elif bare_id_cf and target_bare_cf == bare_id_cf:
                hit = True
            elif desktop_id and (base_val == desktop_id or base_val.startswith(desktop_id + ":")):
                hit = True
            elif is_maprisma and target_bare_cf in maprisma_desktop_ids:
                hit = True
        elif kind == "command" and val:
            try:
                tokens = shlex.split(val)
            except ValueError:
                tokens = [t.strip("'\"") for t in val.split()]
            first = _command_executable(tokens)
            if is_maprisma and app_key == "settings" and "--page" in tokens:
                hit = False
            elif exec_str and val == exec_str:
                hit = True
            elif file_path and (val == file_path or first == file_path):
                hit = True
            elif program and (val == program or first == program):
                hit = True
            elif is_maprisma and maprisma_exe:
                if first and os.path.basename(first) == maprisma_exe:
                    hit = True

        if hit:
            matched.append(item)
    return matched


# --- Undo buffer ---------------------------------------------------------------------------------

class UndoBuffer:
    def __init__(self, limit: int = 20) -> None:
        self._stack: list[tuple[dict, str]] = []
        self._limit = max(1, int(limit))

    def record(self, before_state: dict, label_text: str) -> None:
        self._stack.append((copy.deepcopy(before_state), str(label_text)))
        if len(self._stack) > self._limit:
            self._stack.pop(0)

    def can_undo(self) -> bool:
        return bool(self._stack)

    def peek_label(self) -> str:
        return self._stack[-1][1] if self._stack else ""

    def pop(self) -> tuple[dict, str] | None:
        return self._stack.pop() if self._stack else None
