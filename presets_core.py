"""Workspace Presets backend for Omarchy Settings Manager.

Pure Python standard library (zero GTK imports). Manages workspace window limits,
Hyprland tiling layout presets, split ratios, and App Presets in the shared
``~/.config/omarchy/theme-manager/workspaces.json`` format used by Theme Manager
and the Workspace Presets plugin (``ubruckhaus.simple-tile``).

Security invariants:
- Bounded, symlink-refusing regular-file I/O (O_NOFOLLOW, O_NONBLOCK, S_ISREG,
  owner check, 512 KiB store cap, atomic O_EXCL + fsync + os.replace writes).
- Fixed Lua templates only for ``hyprctl eval`` — only validated integers (1..10),
  validated hex window addresses (^0x[0-9a-f]{1,16}$), whitelisted preset/mode
  names, and bounded doubles (0.20..0.80) ever enter Lua code.
- App Presets match and launch strictly via installed ``.desktop`` files through
  ``uwsm-app -- <desktop_path>`` or ``gio launch <desktop_path>``. Process
  command lines are never read, stored, or executed.
- Autostart approvals default to False on every new save and are stored as a
  separate owner-only (0600) snapshot in
  ``${XDG_STATE_HOME:-~/.local/state}/ubruckhaus.simple-tile/autostart.json``
  (shared with Workspace Presets and Theme Manager login autostart).
"""

from __future__ import annotations

import copy
import fcntl
import json
import math
import os
import re
import shutil
import stat
import time
from contextlib import contextmanager
from pathlib import Path

import plugins_core as core

# --- Paths & constants ---------------------------------------------------------------------------

WP_PLUGIN_ID = "ubruckhaus.simple-tile"
TM_PLUGIN_ID = "ubruckhaus.theme-manager"

STORE_DIR = Path.home() / ".config/omarchy/theme-manager"
STORE_FILE = STORE_DIR / "workspaces.json"
_DEFAULT_AUTOSTART_FILE = Path.home() / ".local/state" / WP_PLUGIN_ID / "autostart.json"
AUTOSTART_DIR = _DEFAULT_AUTOSTART_FILE.parent
AUTOSTART_FILE = _DEFAULT_AUTOSTART_FILE
OMARCHY_MODES_DIR = Path.home() / ".local/state/omarchy/workspace-layouts"

STORE_MAX_BYTES = 512 * 1024
AUTOSTART_MAX_BYTES = 512 * 1024
DESKTOP_FILE_MAX = 256 * 1024
DESKTOP_FILES_MAX = 4000
DESKTOP_SCAN_MAX = 20000          # directory entries looked at per applications folder
MODE_FILE_MAX = 4096

MIN_WS = 1
MAX_WS = 10
SHOWN_WORKSPACES = tuple(range(MIN_WS, MAX_WS + 1))
MIN_CAP = 1
MAX_CAP = 4
MAX_SLOTS = 32
MAX_SAVED = 16

SPLIT_MIN = 0.20
SPLIT_MAX = 0.80
COLUMNS_SPLIT_MAX = 0.60

LAYOUT_PRESETS = (
    "side-by-side",
    "stacked",
    "master-left",
    "master-right",
    "columns",
    "grid",
    "floating",
    "scrolling",
    "none",
)
TILING_PRESETS = (
    "side-by-side",
    "stacked",
    "master-left",
    "master-right",
    "columns",
    "grid",
    "none",
)
FREE_PRESETS = ("floating", "scrolling")
OMARCHY_MODES = ("dwindle", "scrolling", "floating")
SPLIT_PRESETS = ("master-left", "master-right", "side-by-side", "stacked", "columns")

TILING_BY_CAP = {
    2: ("side-by-side", "stacked"),
    3: ("columns", "master-left", "master-right"),
    4: ("columns", "master-left", "master-right", "grid"),
}
BUILTIN_DEFAULT = {
    1: "none",
    2: "side-by-side",
    3: "master-left",
    4: "grid",
}

STORE_KEYS = (
    "active",
    "maxWindows",
    "workspaceCaps",
    "workspaceAutoPresets",
    "defaultAutoPresets",
    "workspaceModes",
    "workspaceLayouts",
    "workspaceSplits",
    "defaultSplit",
    "autoMoveOnRestore",
)

HEX_ADDR_RE = re.compile(r"\A0x[0-9a-f]{1,16}\Z")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

FLOAT_TAG = "workspace-presets-floating"
FLOAT_WIDTH = 0.6
FLOAT_HEIGHT = 0.7
FLOAT_CASCADE = 32

LOCK_SECONDS = 30.0
HYPR_TIMEOUT = 3.0
GIO_LAUNCH_TIMEOUT = 15.0

_APP_TEXT_KEYS = ("name", "class", "icon", "desktop_id", "desktop_path")
_WINDOW_TEXT_KEYS = ("address", "class", "title", "initialClass")


# --- Validation helpers --------------------------------------------------------------------------

def valid_ws(ws: object) -> bool:
    return type(ws) is int and MIN_WS <= ws <= MAX_WS


def valid_cap(cap: object) -> bool:
    return type(cap) is int and MIN_CAP <= cap <= MAX_CAP


def valid_preset(preset: object) -> bool:
    return isinstance(preset, str) and preset in LAYOUT_PRESETS


def normalize_addr(value: object) -> str:
    """Validate and normalize a Hyprland hex window address (``^0x[0-9a-f]{1,16}$``)."""
    if not isinstance(value, str):
        raise ValueError("invalid window address")
    addr = value.lower()
    if not HEX_ADDR_RE.fullmatch(addr):
        raise ValueError("invalid window address")
    return addr


def valid_addr(value: object) -> bool:
    try:
        normalize_addr(value)
        return True
    except ValueError:
        return False


def clean_split(value: object) -> float | None:
    """Validate a split ratio in 0.20..0.80, rounded to 2 decimal places."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or not (SPLIT_MIN <= fval <= SPLIT_MAX):
        return None
    return round(fval, 2)


def _ws_key(key: object) -> str | None:
    if isinstance(key, bool):
        return None
    if isinstance(key, int):
        ws = key
    elif isinstance(key, str) and key.isascii() and key.isdigit() and len(key) <= 3:
        ws = int(key)
    else:
        return None
    return str(ws) if MIN_WS <= ws <= MAX_WS else None


def _clean_text(value: object, limit: int = 256) -> str | None:
    if not isinstance(value, str) or "\x00" in value:
        return None
    cleaned = _CTRL_RE.sub(" ", value).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit]
    return cleaned


def _valid_pair(value: object) -> bool:
    if not isinstance(value, list) or len(value) != 2:
        return False
    for v in value:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        if not math.isfinite(float(v)) or abs(float(v)) >= 100000:
            return False
    return True


def valid_desktop_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 255
        and "/" not in value
        and "\\" not in value
        and "\x00" not in value
        and not value.startswith(".")
        and ".." not in value
    )


def _clean_app(app: object) -> dict | None:
    """Clean a saved app record. Saved command lines (``argv``) are always stripped."""
    if not isinstance(app, dict):
        return None
    out: dict = {}
    for key in _APP_TEXT_KEYS:
        raw = app.get(key)
        if raw is None:
            continue
        cleaned = _clean_text(raw, 512 if key == "desktop_path" else 256)
        if cleaned is not None and cleaned:
            if key == "desktop_id" and not valid_desktop_id(cleaned):
                continue
            if key == "desktop_path" and not os.path.isabs(cleaned):
                continue
            out[key] = cleaned
    return out if out else None


def _clean_window(window: object) -> dict | None:
    if not isinstance(window, dict):
        return None
    if not (_valid_pair(window.get("at")) and _valid_pair(window.get("size"))):
        return None
    if min(window["size"]) <= 0:
        return None
    out: dict = {}
    for key in _WINDOW_TEXT_KEYS:
        raw = window.get(key)
        if raw is None:
            continue
        if key == "address":
            if valid_addr(raw):
                out["address"] = normalize_addr(raw)
        else:
            cleaned = _clean_text(raw, 256)
            if cleaned is not None and cleaned:
                out[key] = cleaned
    out["at"] = [int(round(float(v))) for v in window["at"]]
    out["size"] = [int(round(float(v))) for v in window["size"]]
    if isinstance(window.get("floating"), bool):
        out["floating"] = window["floating"]
    app = _clean_app(window.get("app"))
    if app:
        out["app"] = app
    return out


def _clean_layout(layout: object) -> dict | None:
    if not isinstance(layout, dict):
        return None
    out: dict = {}
    if layout.get("mode") == "manual":
        out["mode"] = "manual"
    for key in ("saveApps", "autostart"):
        if isinstance(layout.get(key), bool):
            out[key] = layout[key]
    for key, cleaner in (("apps", _clean_app), ("windows", _clean_window)):
        items = layout.get(key)
        if isinstance(items, list):
            out[key] = [item for item in (cleaner(x) for x in items[:MAX_SLOTS]) if item is not None]
    count = layout.get("count")
    if type(count) is int and 0 <= count <= 1000:
        out["count"] = count
    saved_at = layout.get("savedAt")
    if not isinstance(saved_at, bool) and isinstance(saved_at, (int, float)) and math.isfinite(float(saved_at)) and saved_at >= 0:
        out["savedAt"] = int(saved_at)
    preset = layout.get("preset")
    if valid_preset(preset):
        out["preset"] = preset
    return out


def clean_store(data: object) -> dict:
    """Validate and clean a ``workspaces.json`` dict, dropping any invalid or unknown keys."""
    if not isinstance(data, dict):
        return {}
    out: dict = {}
    for key in ("active", "autoMoveOnRestore"):
        if isinstance(data.get(key), bool):
            out[key] = data[key]
    if valid_cap(data.get("maxWindows")):
        out["maxWindows"] = data["maxWindows"]

    def _per_ws(key: str, validator):
        raw = data.get(key)
        if isinstance(raw, dict):
            cleaned: dict = {}
            for k, v in raw.items():
                ws = _ws_key(k)
                val = validator(v)
                if ws is not None and val is not None:
                    cleaned[ws] = val
            out[key] = cleaned

    _per_ws("workspaceCaps", lambda v: v if valid_cap(v) else None)
    _per_ws("workspaceAutoPresets", lambda v: v if valid_preset(v) else None)
    _per_ws("workspaceModes", lambda v: v if v in ("auto", "manual") else None)
    _per_ws("workspaceLayouts", _clean_layout)
    _per_ws("workspaceSplits", clean_split)

    default_split = clean_split(data.get("defaultSplit"))
    if default_split is not None:
        out["defaultSplit"] = default_split

    raw_defaults = data.get("defaultAutoPresets")
    if isinstance(raw_defaults, dict):
        cleaned_defaults: dict = {}
        for k, v in raw_defaults.items():
            if not isinstance(k, bool) and str(k) in ("1", "2", "3", "4") and valid_preset(v):
                cleaned_defaults[str(k)] = v
        out["defaultAutoPresets"] = cleaned_defaults

    for ws, layout in (out.get("workspaceLayouts") or {}).items():
        if layout.get("mode") == "manual" and ws not in (out.get("workspaceModes") or {}):
            out.setdefault("workspaceModes", {})[ws] = "manual"

    return out


# --- Safe bounded file I/O & locking -------------------------------------------------------------

def _read_regular_json(path: Path, max_bytes: int, *, require_private: bool = False) -> tuple[bool, object]:
    """Read a regular, non-symlink, user-owned JSON file without blocking on FIFOs.

    Returns ``(ok, data)`` where ``ok=False`` on any safety or parse failure.
    """
    try:
        parent_st = os.lstat(path.parent)
    except OSError:
        return False, None
    if stat.S_ISLNK(parent_st.st_mode) or not stat.S_ISDIR(parent_st.st_mode):
        return False, None
    if parent_st.st_uid != os.getuid():
        return False, None
    if require_private and (parent_st.st_mode & 0o077):
        return False, None
    if parent_st.st_mode & 0o022:
        return False, None

    try:
        fd = os.open(
            str(path),
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        )
    except OSError:
        return False, None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return False, None
        if require_private and (st.st_mode & 0o077):
            return False, None
        if st.st_size > max_bytes:
            return False, None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return False, None
            chunks.append(chunk)
    except OSError:
        return False, None
    finally:
        os.close(fd)

    try:
        return True, json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False, None


def _open_verified_dir_fd(folder: Path, *, mode: int = 0o700, require_private: bool = False) -> int:
    """Create (if absent) and open a verified, non-symlink user-owned directory fd."""
    if folder.is_symlink():
        raise OSError(f"Refusing symlink directory: {folder}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(folder, mode)
    except FileExistsError:
        pass
    dfd = os.open(str(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(dfd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise PermissionError(f"Unsafe directory ownership: {folder}")
        if st.st_mode & 0o022:
            raise PermissionError(f"Directory writable by group or others: {folder}")
        if require_private and (st.st_mode & 0o077):
            os.fchmod(dfd, 0o700)
            st = os.fstat(dfd)
            if st.st_mode & 0o077:
                raise PermissionError(f"Could not restrict directory permissions: {folder}")
    except BaseException:
        os.close(dfd)
        raise
    return dfd


def _verify_target_not_symlink(dfd: int, name: str) -> None:
    try:
        st = os.lstat(name, dir_fd=dfd)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        raise OSError(f"Refusing symlink target: {name}")
    if not stat.S_ISREG(st.st_mode):
        raise OSError(f"Refusing non-regular target: {name}")
    if st.st_uid != os.getuid():
        raise PermissionError(f"Target not owned by current user: {name}")


def _atomic_write_json(
    path: Path,
    data: object,
    max_bytes: int,
    *,
    file_mode: int = 0o600,
    dir_mode: int = 0o700,
    require_private_dir: bool = False,
) -> None:
    """Write JSON atomically via dir_fd + O_EXCL temp + fsync + os.replace; refuse symlinks."""
    raw = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError(f"JSON payload exceeds {max_bytes} bytes")
    dfd = _open_verified_dir_fd(path.parent, mode=dir_mode, require_private=require_private_dir)
    try:
        _verify_target_not_symlink(dfd, path.name)
        tmp = ""
        fd = -1
        for _ in range(20):
            candidate = f".{path.name}.{os.urandom(6).hex()}.tmp"
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    file_mode,
                    dir_fd=dfd,
                )
                tmp = candidate
                break
            except FileExistsError:
                continue
        if fd < 0:
            raise OSError("Could not allocate temporary file")
        try:
            os.fchmod(fd, file_mode)
            view = memoryview(raw)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("Short write")
                view = view[written:]
            os.fsync(fd)
            os.close(fd)
            fd = -1
            _verify_target_not_symlink(dfd, path.name)
            os.replace(tmp, path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp:
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
            raise
    finally:
        os.close(dfd)


def _runtime_fallback() -> Path:
    """The /tmp folder shared with Theme Manager & Workspace Presets when XDG_RUNTIME_DIR is unusable."""
    return Path(f"/tmp/omarchy-simple-tile-{os.getuid()}")


def get_runtime_dir() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isabs(runtime):         # a relative value is ignored (XDG spec)
        rpath = Path(runtime)
        try:
            st = os.lstat(rpath)
            if (
                not stat.S_ISLNK(st.st_mode)
                and stat.S_ISDIR(st.st_mode)
                and st.st_uid == os.getuid()
                and (st.st_mode & 0o022) == 0
            ):
                return rpath
        except OSError:
            pass
    fallback = _runtime_fallback()
    try:
        os.mkdir(fallback, 0o700)
    except FileExistsError:
        pass    # made earlier, or just now by a concurrent caller: checked below like any other
    st = os.lstat(fallback)
    if (
        stat.S_ISLNK(st.st_mode)
        or not stat.S_ISDIR(st.st_mode)
        or st.st_uid != os.getuid()
        or (st.st_mode & 0o077) != 0
    ):
        raise RuntimeError(f"Unsafe runtime directory: {fallback}")
    return fallback


@contextmanager
def runtime_lock():
    """Shared exclusive flock compatible with Theme Manager & Workspace Presets."""
    rdir = get_runtime_dir()
    lock_path = rdir / "omarchy-simple-tile.lock"
    try:
        st = os.lstat(lock_path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(f"Unsafe lock file: {lock_path}")
    except FileNotFoundError:
        pass
    fd = os.open(
        str(lock_path),
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(f"Unsafe opened lock file: {lock_path}")
        deadline = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for workspace presets lock") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


# --- Plugin detection & store read/write ---------------------------------------------------------

def _shell_config() -> dict:
    reader = getattr(core, "read_shell_config", None) or core.shell_config
    data = reader()
    return data if isinstance(data, dict) else {}


def detect_plugins(config: dict | None = None) -> dict:
    """Detect Workspace Presets (``ubruckhaus.simple-tile``) and Theme Manager presence."""
    folders = core.installed_folders()
    cfg = _shell_config() if config is None else config
    layout = core.bar_layout(cfg)
    wp_places = core.places_of(layout, WP_PLUGIN_ID)
    wp_entry = None
    if wp_places:
        section, idx = wp_places[0]
        for item in layout.get(section, []):
            if item["index"] == idx and item["id"] == WP_PLUGIN_ID:
                wp_entry = {"section": section, "index": idx, "settings": dict(item.get("settings") or {})}
                break
    tm_installed = TM_PLUGIN_ID in folders
    return {
        "wp_installed": WP_PLUGIN_ID in folders,
        "wp_on_bar": bool(wp_places),
        "wp_place": wp_places[0] if wp_places else None,
        "wp_entry": wp_entry,
        "tm_installed": tm_installed,
    }


def open_workspace_presets() -> dict:
    res = core.open_plugin(WP_PLUGIN_ID)
    return {"ok": res.ok, "error": "" if res.ok else (res.text() or "Could not open Workspace Presets")}


def open_theme_manager() -> dict:
    import theme_core
    return theme_core.open_theme_manager()


def load_store(*, config: dict | None = None) -> dict:
    """Load cleaned workspace preset settings.

    When ``ubruckhaus.simple-tile`` is active on the bar, its bar entry is the
    live source of truth (matching Theme Manager's convention); otherwise reads
    ``~/.config/omarchy/theme-manager/workspaces.json``.
    """
    info = detect_plugins(config=config)
    entry = info.get("wp_entry")
    if entry is not None:
        settings = dict(entry.get("settings") or {})
        cleaned = clean_store(settings)
        cleaned["active"] = settings.get("active", True) is True
        return cleaned
    ok, raw = _read_regular_json(STORE_FILE, STORE_MAX_BYTES)
    if not ok or not isinstance(raw, dict):
        return {}
    return clean_store(raw)


def save_store(store: dict, *, sync_bar: bool = True) -> dict:
    """Clean and atomically write ``workspaces.json``; sync to bar widget if on the bar."""
    cleaned = clean_store(store)
    # The bar is authoritative when present. Keep the file unchanged on IPC failure
    # and compensate completed bar writes if a later key or the file write fails.
    applied = []
    try:
        if sync_bar:
            _sync_to_wp_bar_entry(cleaned, applied)
        _atomic_write_json(STORE_FILE, cleaned, STORE_MAX_BYTES, file_mode=0o600, dir_mode=0o700)
    except (OSError, ValueError, RuntimeError) as error:
        failed = []
        for args in reversed(applied):
            try:
                restored = core.set_setting(*args)
                if not restored.ok:
                    failed.append(args[1])
            except (OSError, ValueError, RuntimeError):
                failed.append(args[1])
        if failed:
            raise RuntimeError(f"{error} (rollback failed: {', '.join(failed)})") from error
        raise
    return cleaned


def _sync_to_wp_bar_entry(cleaned: dict, applied=None) -> None:
    """When Workspace Presets is on the bar, push changed and removed keys via setBarWidget."""
    entry = detect_plugins().get("wp_entry")
    if entry is None:
        return
    section = entry["section"]
    index = entry["index"]
    current = entry.get("settings") or {}
    for key in STORE_KEYS:
        if cleaned.get(key) == current.get(key):
            continue
        result = core.set_setting(WP_PLUGIN_ID, key, cleaned.get(key), section, index)
        if not result.ok:
            raise RuntimeError(result.text() or f"setBarWidget failed ({key})")
        if applied is not None:
            applied.append((WP_PLUGIN_ID, key, current.get(key), section, index))


# --- Autostart approval snapshots (owner-only 0600) ----------------------------------------------

def autostart_path() -> Path:
    """Shared autostart approvals path: ``${XDG_STATE_HOME:-~/.local/state}/ubruckhaus.simple-tile/autostart.json``."""
    if AUTOSTART_FILE != _DEFAULT_AUTOSTART_FILE:
        return AUTOSTART_FILE
    state_home = core.xdg_home("XDG_STATE_HOME", Path.home() / ".local/state")   # a relative value is ignored
    return state_home / WP_PLUGIN_ID / "autostart.json"


def snapshot_of(layout: object) -> dict | None:
    """Cleaned, argv-free snapshot of a workspace App Preset for autostart approval (max ``MAX_SAVED``)."""
    cleaned = _clean_layout(layout)
    if not cleaned:
        return None
    apps = (cleaned.get("apps") or [])[:MAX_SAVED]
    windows = (cleaned.get("windows") or [])[:MAX_SAVED]
    if not apps and not windows:
        return None
    out: dict = {"apps": apps, "windows": windows}
    if isinstance(cleaned.get("saveApps"), bool):
        out["saveApps"] = cleaned["saveApps"]
    return copy.deepcopy(out)


def load_autostart_snapshots() -> dict[str, dict]:
    ok, data = _read_regular_json(autostart_path(), AUTOSTART_MAX_BYTES, require_private=True)
    if not ok or not isinstance(data, dict):
        return {}
    out: dict[str, dict] = {}
    for k, v in data.items():
        ws = _ws_key(k)
        snap = snapshot_of(v)
        if ws is not None and snap is not None:
            out[ws] = snap
    return out


def save_autostart_snapshots(snapshots: dict[str, dict]) -> None:
    cleaned: dict[str, dict] = {}
    for k, v in (snapshots or {}).items():
        ws = _ws_key(k)
        snap = snapshot_of(v)
        if ws is not None and snap is not None:
            cleaned[ws] = snap
    _atomic_write_json(
        autostart_path(),
        cleaned,
        AUTOSTART_MAX_BYTES,
        file_mode=0o600,
        dir_mode=0o700,
        require_private_dir=True,
    )


class StaleLayoutError(RuntimeError):
    """Raised when a workspace App Preset changed on disk before approval."""


def autostart_approved(store: dict, ws: int, snapshots: dict[str, dict] | None = None) -> bool:
    """Return True only when ``ws`` has ``autostart=True`` and matches an approved snapshot."""
    if not autostart_on(store, ws):
        return False
    snap = snapshot_of(layout_for(store, ws))
    if snap is None:
        return False
    approved = load_autostart_snapshots() if snapshots is None else snapshots
    return approved.get(str(ws)) == snap


def verify_autostart_snapshot(store: dict, ws: int, expected_snapshot: dict | None) -> dict:
    """Verify that ``store``'s layout for ``ws`` still matches ``expected_snapshot``.

    Fails closed (raises ``StaleLayoutError``) if the layout is missing, has no
    displayed saved apps, or differs from the snapshot the user reviewed.
    """
    expected = snapshot_of(expected_snapshot)
    if expected is None or expected.get("saveApps") is False or not expected.get("apps"):
        raise StaleLayoutError("No saved apps to approve.")
    current = snapshot_of(layout_for(store, ws))
    if current is None or current != expected:
        raise StaleLayoutError("Saved apps changed before approval.")
    return expected


def approve_autostart(ws: int, enabled: bool, confirmed_layout: dict | None = None) -> bool:
    """Record or revoke the owner-only approved autostart snapshot for ``ws``."""
    if not valid_ws(ws):
        raise ValueError("invalid workspace id")
    snapshots = load_autostart_snapshots()
    snap = snapshot_of(confirmed_layout) if enabled else None
    if snap is not None:
        snapshots[str(ws)] = snap
    else:
        snapshots.pop(str(ws), None)
    save_autostart_snapshots(snapshots)
    return str(ws) in snapshots


def reconcile_autostart_flags(store: dict, snapshots: dict[str, dict] | None = None) -> dict:
    """Ensure ``autostart=True`` only remains set when it matches an approved snapshot.

    Never auto-approves on undo or external restore: any mismatch forces ``autostart=False``.
    """
    cleaned = clean_store(store)
    approved = load_autostart_snapshots() if snapshots is None else snapshots
    layouts = cleaned.get("workspaceLayouts")
    if isinstance(layouts, dict):
        for ws_str, layout in list(layouts.items()):
            if isinstance(layout, dict) and layout.get("autostart") is True:
                snap = snapshot_of(layout)
                if snap is None or approved.get(ws_str) != snap:
                    layouts[ws_str] = dict(layout, autostart=False)
    return cleaned


# --- Pure state queries & mutations --------------------------------------------------------------

def _map(store: dict, key: str) -> dict:
    value = store.get(key)
    if not isinstance(value, dict):
        value = {}
        store[key] = value
    return value


def is_active(store: dict) -> bool:
    return store.get("active") is True


def global_cap(store: dict) -> int:
    cap = store.get("maxWindows", 2)
    return cap if valid_cap(cap) else 2


def has_custom_cap(store: dict, ws: int) -> bool:
    if not valid_ws(ws):
        return False
    val = (store.get("workspaceCaps") or {}).get(str(ws))
    return valid_cap(val)


def layout_for(store: dict, ws: int) -> dict | None:
    if not valid_ws(ws):
        return None
    val = (store.get("workspaceLayouts") or {}).get(str(ws))
    return val if isinstance(val, dict) else None


def is_manual(store: dict, ws: int) -> bool:
    if not valid_ws(ws):
        return False
    mode = (store.get("workspaceModes") or {}).get(str(ws))
    if mode in ("manual", "auto"):
        return mode == "manual"
    layout = layout_for(store, ws)
    return bool(layout and layout.get("mode") == "manual")


def saved_windows(store: dict, ws: int) -> list[dict]:
    layout = layout_for(store, ws)
    return list(layout.get("windows") or []) if layout else []


def saved_apps(store: dict, ws: int) -> list[dict]:
    layout = layout_for(store, ws)
    if not layout or layout.get("saveApps") is False:
        return []
    return list(layout.get("apps") or [])


def has_saved_layout(store: dict, ws: int) -> bool:
    layout = layout_for(store, ws)
    return bool(layout and (layout.get("windows") or layout.get("apps")))


def autostart_on(store: dict, ws: int) -> bool:
    layout = layout_for(store, ws)
    return bool(layout and layout.get("autostart") is True)


def auto_move_on_restore(store: dict) -> bool:
    return store.get("autoMoveOnRestore") is True


def effective_cap(store: dict, ws: int) -> int:
    if ws <= 0:
        return global_cap(store)
    if has_custom_cap(store, ws):
        return store["workspaceCaps"][str(ws)]
    if is_manual(store, ws):
        count = len(saved_windows(store, ws))
        if valid_cap(count):
            return count
    return global_cap(store)


def default_preset_for(store: dict, cap: int) -> str:
    saved = (store.get("defaultAutoPresets") or {}).get(str(cap))
    return saved if valid_preset(saved) else BUILTIN_DEFAULT.get(cap, "side-by-side")


def own_preset(store: dict, ws: int) -> str | None:
    if not valid_ws(ws):
        return None
    val = (store.get("workspaceAutoPresets") or {}).get(str(ws))
    return val if valid_preset(val) else None


def has_custom_preset(store: dict, ws: int) -> bool:
    return not is_manual(store, ws) and own_preset(store, ws) is not None


def omarchy_free_mode(modes: dict | None, ws: int) -> str:
    if not isinstance(modes, dict):
        return ""
    mode = modes.get(str(ws)) or modes.get(ws)
    return mode if mode in FREE_PRESETS else ""


def preset_for(store: dict, ws: int, modes: dict | None = None) -> str:
    """Effective layout preset for workspace ``ws`` (or global default for ``ws == 0``)."""
    if ws <= 0:
        return default_preset_for(store, global_cap(store))
    if is_manual(store, ws):
        return ""
    own = own_preset(store, ws)
    if own and own != "none":
        return own
    free = omarchy_free_mode(modes, ws)
    if free:
        return free
    if own:
        return own
    return default_preset_for(store, effective_cap(store, ws))


def preset_compatible(preset: str, cap: int) -> bool:
    """Whether ``preset`` is compatible with window limit ``cap``."""
    if not valid_preset(preset):
        return False
    if preset in ("none", "floating", "scrolling"):
        return True
    return preset in TILING_BY_CAP.get(cap, ())


def split_range(preset: str) -> tuple[float, float]:
    return (SPLIT_MIN, COLUMNS_SPLIT_MAX) if preset == "columns" else (SPLIT_MIN, SPLIT_MAX)


def has_divider(preset: str, cap: int) -> bool:
    if preset == "columns":
        return cap == 3
    return preset in SPLIT_PRESETS and cap >= 2 and preset_compatible(preset, cap)


def split_for(store: dict, ws: int) -> float | None:
    own = (store.get("workspaceSplits") or {}).get(str(ws)) if valid_ws(ws) else None
    val = own if own is not None else store.get("defaultSplit")
    return clean_split(val)


def _to_auto(store: dict, ws: int, keep_cap: bool = True) -> bool:
    if is_manual(store, ws):
        if keep_cap and not has_custom_cap(store, ws):
            _map(store, "workspaceCaps")[str(ws)] = effective_cap(store, ws)
        _map(store, "workspaceModes")[str(ws)] = "auto"
        return True
    return False


def set_active(store: dict, active: bool) -> None:
    store["active"] = bool(active)


def set_auto_move_on_restore(store: dict, enabled: bool) -> None:
    store["autoMoveOnRestore"] = bool(enabled)


def set_global_cap(store: dict, cap: int) -> None:
    if valid_cap(cap):
        store["maxWindows"] = cap


def set_default_preset(store: dict, cap: int, preset: str) -> None:
    if valid_cap(cap) and valid_preset(preset):
        _map(store, "defaultAutoPresets")[str(cap)] = preset


def set_cap(store: dict, ws: int, cap: int, modes: dict | None = None) -> tuple | None:
    if not valid_cap(cap):
        return None
    if ws <= 0:
        set_global_cap(store, cap)
        return None
    if not valid_ws(ws):
        return None
    cur = preset_for(store, ws, modes)
    was_free_or_native = cur in ("none",) + FREE_PRESETS
    was_manual = _to_auto(store, ws, keep_cap=False)
    _map(store, "workspaceCaps")[str(ws)] = cap
    own = own_preset(store, ws)
    if was_free_or_native or (own and not preset_compatible(own, cap)):
        target_preset = default_preset_for(store, cap)
        if own is not None:
            _map(store, "workspaceAutoPresets")[str(ws)] = target_preset
        return ("apply", ws, target_preset)
    if was_manual:
        target_preset = preset_for(store, ws, modes) or default_preset_for(store, cap)
        return ("apply", ws, target_preset)
    target_preset = preset_for(store, ws, modes)
    return ("apply", ws, target_preset) if target_preset else None


def reset_cap(store: dict, ws: int, modes: dict | None = None) -> tuple | None:
    if not valid_ws(ws):
        return None
    _to_auto(store, ws, keep_cap=False)
    _map(store, "workspaceCaps").pop(str(ws), None)
    cap = effective_cap(store, ws)
    own = own_preset(store, ws)
    if own and not preset_compatible(own, cap):
        _map(store, "workspaceAutoPresets").pop(str(ws), None)
    preset = preset_for(store, ws, modes)
    return ("apply", ws, preset) if preset else None


def set_preset(store: dict, ws: int, preset: str) -> tuple | None:
    if not valid_preset(preset):
        return None
    if ws <= 0:
        set_default_preset(store, global_cap(store), preset)
        return ("apply_all",)
    if not valid_ws(ws):
        return None
    _map(store, "workspaceAutoPresets")[str(ws)] = preset
    _to_auto(store, ws)
    return ("apply", ws, preset)


def remove_preset(store: dict, ws: int) -> tuple | None:
    if not valid_ws(ws):
        return None
    _map(store, "workspaceAutoPresets").pop(str(ws), None)
    _to_auto(store, ws)
    return ("apply", ws, default_preset_for(store, effective_cap(store, ws)))


def toggle_preset(store: dict, ws: int, preset: str, modes: dict | None = None) -> tuple | None:
    if not valid_preset(preset):
        return None
    if ws <= 0:
        return set_preset(store, 0, preset)
    if not is_manual(store, ws) and has_custom_preset(store, ws) and own_preset(store, ws) == preset:
        return remove_preset(store, ws)
    return set_preset(store, ws, preset)


def set_split(store: dict, ws: int, value: float | None) -> tuple | None:
    preset = preset_for(store, ws)
    if value is not None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return None
        low, high = split_range(preset)
        clamped = round(min(high, max(low, float(value))), 2)
    else:
        clamped = None
    if ws <= 0:
        if clamped is None:
            store.pop("defaultSplit", None)
        else:
            store["defaultSplit"] = clamped
        return ("apply_all",)
    if not valid_ws(ws):
        return None
    if clamped is None:
        _map(store, "workspaceSplits").pop(str(ws), None)
    else:
        _map(store, "workspaceSplits")[str(ws)] = clamped
    return ("apply", ws, preset) if preset in SPLIT_PRESETS and not is_manual(store, ws) else None


def reset_workspace(store: dict, ws: int) -> tuple | None:
    if not valid_ws(ws):
        return None
    for key in ("workspaceCaps", "workspaceAutoPresets", "workspaceSplits"):
        _map(store, key).pop(str(ws), None)
    if layout_for(store, ws):
        _map(store, "workspaceModes")[str(ws)] = "auto"
    else:
        _map(store, "workspaceModes").pop(str(ws), None)
    return ("apply", ws, default_preset_for(store, global_cap(store)))


def reset_all(store: dict) -> tuple:
    store["workspaceCaps"] = {}
    store["workspaceAutoPresets"] = {}
    store["workspaceSplits"] = {}
    store.pop("defaultSplit", None)
    modes = {k: v for k, v in (store.get("workspaceModes") or {}).items() if v != "manual"}
    for ws in list(store.get("workspaceLayouts") or {}):
        modes[ws] = "auto"
    store["workspaceModes"] = modes
    return ("apply_all",)


def remove_all_presets(store: dict) -> tuple:
    store["workspaceAutoPresets"] = {str(ws): "none" for ws in SHOWN_WORKSPACES}
    modes = {k: v for k, v in (store.get("workspaceModes") or {}).items() if v != "manual"}
    for ws in list(store.get("workspaceLayouts") or {}):
        modes[ws] = "auto"
    store["workspaceModes"] = modes
    return ("remove_all",)


def clear_everything(store: dict) -> tuple:
    for key in ("workspaceCaps", "workspaceAutoPresets", "workspaceModes", "workspaceLayouts", "workspaceSplits"):
        store[key] = {}
    store.pop("defaultSplit", None)
    store["defaultAutoPresets"] = {str(cap): "none" for cap in range(MIN_CAP, MAX_CAP + 1)}
    return ("remove_all",)


def save_capture(store: dict, ws: int, capture: dict) -> None:
    if not valid_ws(ws) or not isinstance(capture, dict):
        return
    existing = layout_for(store, ws) or {}
    apps = [a for a in (_clean_app(x) for x in (capture.get("apps") or [])[:MAX_SLOTS]) if a]
    windows = [w for w in (_clean_window(x) for x in (capture.get("windows") or [])[:MAX_SLOTS]) if w]
    _map(store, "workspaceLayouts")[str(ws)] = {
        "mode": "manual",
        "saveApps": existing.get("saveApps", True) is not False,
        "autostart": False,  # Always defaults to False on new save
        "apps": apps,
        "windows": windows,
        "count": len(windows) or len(apps),
        "savedAt": int(time.time() * 1000),
    }
    _map(store, "workspaceModes")[str(ws)] = "manual"


def use_app_preset(store: dict, ws: int) -> tuple | None:
    if not valid_ws(ws) or not layout_for(store, ws):
        return None
    _map(store, "workspaceModes")[str(ws)] = "manual"
    return ("apply", ws, "none")


def _app_matches_window(window: dict, app: dict) -> bool:
    saved = window.get("app") if isinstance(window.get("app"), dict) else window
    w_cls = str(window.get("class") or saved.get("class") or "").casefold()
    a_cls = str(app.get("class") or "").casefold()
    if w_cls and a_cls:
        return w_cls == a_cls
    for key in ("desktop_id", "desktop_path"):
        if saved.get(key) and app.get(key):
            return saved[key] == app[key]
    return False


def verify_layout_snapshot(store: dict, ws: int, expected_snapshot: dict | None) -> dict:
    """Verify that ``store``'s saved layout for ``ws`` still matches ``expected_snapshot``."""
    expected = snapshot_of(expected_snapshot)
    if expected is None:
        raise StaleLayoutError("Saved preset changed before editing.")
    current = snapshot_of(layout_for(store, ws))
    if current is None or current != expected:
        raise StaleLayoutError("Saved preset changed before editing.")
    return expected


def verify_app_at(
    store: dict,
    ws: int,
    index: int,
    *,
    expected_app: dict | None = None,
    expected_snapshot: dict | None = None,
) -> None:
    """Verify ``ws``'s saved layout and the app at ``index`` match what was displayed."""
    if not valid_ws(ws):
        raise StaleLayoutError("Saved apps changed before removal.")
    layout = layout_for(store, ws)
    if not layout:
        raise StaleLayoutError("Saved apps changed before removal.")
    if expected_snapshot is not None:
        verify_layout_snapshot(store, ws, expected_snapshot)
    apps = list(layout.get("apps") or [])
    if not (0 <= index < len(apps)):
        raise StaleLayoutError("Saved apps changed before removal.")
    if expected_app is not None:
        cleaned_expected = _clean_app(expected_app)
        cleaned_current = _clean_app(apps[index])
        if cleaned_expected is None or cleaned_current != cleaned_expected:
            raise StaleLayoutError("Saved apps changed before removal.")


def remove_app(
    store: dict,
    ws: int,
    index: int,
    *,
    expected_app: dict | None = None,
    expected_snapshot: dict | None = None,
) -> None:
    if expected_app is not None or expected_snapshot is not None:
        verify_app_at(store, ws, index, expected_app=expected_app, expected_snapshot=expected_snapshot)
    if not valid_ws(ws):
        return
    layout = layout_for(store, ws)
    if not layout:
        return
    apps = list(layout.get("apps") or [])
    if not (0 <= index < len(apps)):
        return
    removed = apps.pop(index)
    # Any edit to the saved app list clears autostart until explicitly re-approved.
    updated = dict(layout, apps=apps, autostart=False)
    if isinstance(layout.get("windows"), list):
        updated["windows"] = [w for w in layout["windows"] if not _app_matches_window(w, removed)]
        updated["count"] = len(updated["windows"])
    else:
        updated["count"] = len(apps)
    _map(store, "workspaceLayouts")[str(ws)] = updated


def remove_app_preset(store: dict, ws: int) -> tuple | None:
    if not valid_ws(ws):
        return None
    _map(store, "workspaceLayouts").pop(str(ws), None)
    _map(store, "workspaceModes").pop(str(ws), None)
    preset = own_preset(store, ws) or default_preset_for(store, effective_cap(store, ws))
    return ("apply", ws, preset or "none")


def remove_all_app_presets(store: dict) -> tuple | None:
    manual = [ws for ws in SHOWN_WORKSPACES if is_manual(store, ws)]
    store["workspaceLayouts"] = {}
    store["workspaceModes"] = {
        k: v for k, v in (store.get("workspaceModes") or {}).items() if v != "manual"
    }
    if not manual:
        return None
    return ("apply_many", [(ws, preset_for(store, ws) or "none") for ws in manual])


def set_autostart(store: dict, ws: int, enabled: bool) -> bool:
    """Update autostart flag on ``store`` in memory. Returns new boolean state."""
    if not valid_ws(ws):
        return False
    layout = layout_for(store, ws)
    if not layout or not (layout.get("apps") or layout.get("windows")):
        return False
    updated = dict(layout, autostart=bool(enabled))
    _map(store, "workspaceLayouts")[str(ws)] = updated
    return bool(enabled)


def list_app_presets(store: dict, snapshots: dict[str, dict] | None = None) -> list[dict]:
    """Summary of all saved App Presets across workspaces 1..10."""
    out: list[dict] = []
    for ws in SHOWN_WORKSPACES:
        layout = layout_for(store, ws)
        if not layout or not (layout.get("apps") or layout.get("windows")):
            continue
        out.append({
            "workspace": ws,
            "active": is_manual(store, ws),
            "autostart": autostart_on(store, ws) if snapshots is None else autostart_approved(store, ws, snapshots),
            "apps": saved_apps(store, ws),
            "windows": saved_windows(store, ws),
            "count": len(saved_windows(store, ws)) or len(saved_apps(store, ws)),
        })
    return out


# --- 1-step in-memory Undo buffer ----------------------------------------------------------------

_UNDO_SCALAR_KEYS = ("active", "autoMoveOnRestore", "maxWindows", "defaultSplit")
_UNDO_MAP_KEYS = (
    "workspaceCaps",
    "workspaceAutoPresets",
    "workspaceModes",
    "workspaceLayouts",
    "workspaceSplits",
    "defaultAutoPresets",
)
_MISSING = object()


def apply_scoped_undo(fresh: dict, before: dict, after: dict) -> dict:
    """Undo only the keys/workspaces changed between ``before`` and ``after``.

    Refuses with ``StaleLayoutError`` if any key or workspace touched by the
    undone action has changed in ``fresh`` since ``after`` was saved. Unrelated
    changes made in ``fresh`` to other keys or workspaces are preserved.
    """
    cur = clean_store(fresh)
    prev = clean_store(before)
    post = clean_store(after)

    scalar_changes: list[tuple[str, object, object]] = []
    for key in _UNDO_SCALAR_KEYS:
        b_val = prev.get(key, _MISSING)
        a_val = post.get(key, _MISSING)
        if b_val != a_val:
            scalar_changes.append((key, b_val, a_val))

    map_changes: list[tuple[str, str, object, object]] = []
    for mkey in _UNDO_MAP_KEYS:
        b_map = prev.get(mkey) if isinstance(prev.get(mkey), dict) else {}
        a_map = post.get(mkey) if isinstance(post.get(mkey), dict) else {}
        for sk in sorted(set(b_map) | set(a_map)):
            b_val = b_map.get(sk, _MISSING)
            a_val = a_map.get(sk, _MISSING)
            if b_val != a_val:
                map_changes.append((mkey, sk, b_val, a_val))

    for key, _b_val, a_val in scalar_changes:
        if cur.get(key, _MISSING) != a_val:
            raise StaleLayoutError("Presets changed externally; cannot safely undo.")
    for mkey, sk, _b_val, a_val in map_changes:
        c_map = cur.get(mkey) if isinstance(cur.get(mkey), dict) else {}
        if c_map.get(sk, _MISSING) != a_val:
            raise StaleLayoutError("Presets changed externally; cannot safely undo.")

    merged = copy.deepcopy(cur)
    for key, b_val, _a_val in scalar_changes:
        if b_val is _MISSING:
            merged.pop(key, None)
        else:
            merged[key] = copy.deepcopy(b_val)
    for mkey, sk, b_val, _a_val in map_changes:
        target = merged.setdefault(mkey, {})
        if not isinstance(target, dict):
            target = {}
            merged[mkey] = target
        if b_val is _MISSING:
            target.pop(sk, None)
        else:
            target[sk] = copy.deepcopy(b_val)
    return clean_store(merged)


_UNDO_GLOBAL_LIVE_KEYS = ("maxWindows", "defaultSplit", "defaultAutoPresets")
_UNDO_WS_LIVE_MAPS = ("workspaceCaps", "workspaceAutoPresets", "workspaceModes", "workspaceSplits")


def undo_live_workspaces(before: dict, after: dict) -> list[int]:
    """Workspaces whose live layout an Undo of ``before`` → ``after`` must re-apply.

    Mirrors :func:`apply_scoped_undo`: a per-workspace change re-applies only
    that workspace; only a change of a global layout setting re-applies all of
    them. Saved App Preset contents, ``active`` and ``autoMoveOnRestore`` never
    touch the live layout (except a change of a workspace's manual mode), just
    as the original actions did not.
    """
    prev = clean_store(before)
    post = clean_store(after)
    if any(prev.get(k, _MISSING) != post.get(k, _MISSING) for k in _UNDO_GLOBAL_LIVE_KEYS):
        return list(SHOWN_WORKSPACES)
    touched: set[int] = set()
    for mkey in _UNDO_WS_LIVE_MAPS:
        b_map = prev.get(mkey) if isinstance(prev.get(mkey), dict) else {}
        a_map = post.get(mkey) if isinstance(post.get(mkey), dict) else {}
        for sk in set(b_map) | set(a_map):
            if b_map.get(sk, _MISSING) != a_map.get(sk, _MISSING):
                try:
                    touched.add(int(sk))
                except (TypeError, ValueError):
                    pass
    for ws in SHOWN_WORKSPACES:
        if is_manual(prev, ws) != is_manual(post, ws):
            touched.add(ws)
    return [ws for ws in SHOWN_WORKSPACES if ws in touched]


class UndoBuffer:
    """1-step undo snapshot in memory for the Presets UI (stores before + after for scoped undo)."""

    def __init__(self) -> None:
        self._before: dict | None = None
        self._after: dict | None = None
        self._label: str = ""

    def record(self, before_store: dict, label: str = "", *, after_store: dict | None = None) -> None:
        self._before = copy.deepcopy(clean_store(before_store))
        self._after = copy.deepcopy(clean_store(after_store)) if after_store is not None else None
        self._label = str(label)

    @property
    def available(self) -> bool:
        return self._before is not None

    @property
    def label(self) -> str:
        return self._label

    def pop_entry(self) -> tuple[dict, dict | None, str] | None:
        if self._before is None:
            return None
        before = copy.deepcopy(self._before)
        after = copy.deepcopy(self._after) if self._after is not None else None
        lbl = self._label
        self._before = None
        self._after = None
        self._label = ""
        return before, after, lbl

    def pop(self) -> dict | None:
        entry = self.pop_entry()
        return entry[0] if entry is not None else None

    def clear(self) -> None:
        self._before = None
        self._after = None
        self._label = ""


# --- Pure layout preview geometry (0..1 coords for Cairo) ----------------------------------------

GAP = 0.035
SAVED_INSET = 0.04


def preset_rects(preset: str, cap: int, split: float | None = None) -> list[tuple[float, float, float, float]]:
    """Return normalized ``(x, y, w, h)`` rectangles in ``0..1`` for Cairo preview drawing."""
    g = GAP
    half = (1.0 - 3 * g) / 2.0
    ratio = clean_split(split)
    first = (1.0 - 3 * g) * (ratio if ratio is not None else 0.5)
    second = (1.0 - 3 * g) - first

    def column(x: float, w: float, n: int) -> list[tuple[float, float, float, float]]:
        h = (1.0 - (n + 1) * g) / n
        return [(x, g + i * (h + g), w, h) for i in range(n)]

    if cap <= 1 and preset not in ("none", "floating", "scrolling"):
        return [(g, g, 1.0 - 2 * g, 1.0 - 2 * g)]
    if preset == "side-by-side":
        return [(g, g, first, 1.0 - 2 * g), (2 * g + first, g, second, 1.0 - 2 * g)]
    if preset == "stacked":
        return [(g, g, 1.0 - 2 * g, first), (g, 2 * g + first, 1.0 - 2 * g, second)]
    if preset in ("master-left", "master-right"):
        rest = column(0.0, second, max(1, cap - 1))
        if preset == "master-left":
            return [(g, g, first, 1.0 - 2 * g)] + [(2 * g + first, y, w, h) for _x, y, w, h in rest]
        return [(g, y, w, h) for _x, y, w, h in rest] + [(2 * g + second, g, first, 1.0 - 2 * g)]
    if preset == "columns":
        n = max(2, min(cap, MAX_CAP))
        if n == 3 and ratio is not None:
            part = 1.0 - 4 * g
            mid = part * min(ratio, COLUMNS_SPLIT_MAX)
            side = (part - mid) / 2.0
            return [
                (g, g, side, 1.0 - 2 * g),
                (2 * g + side, g, mid, 1.0 - 2 * g),
                (3 * g + side + mid, g, side, 1.0 - 2 * g),
            ]
        w = (1.0 - (n + 1) * g) / n
        return [(g + i * (w + g), g, w, 1.0 - 2 * g) for i in range(n)]
    if preset == "grid":
        return [
            (g, g, half, half),
            (2 * g + half, g, half, half),
            (g, 2 * g + half, half, half),
            (2 * g + half, 2 * g + half, half, half),
        ]
    if preset == "floating":
        return [
            (0.08, 0.12, 0.50, 0.50),
            (0.30, 0.28, 0.50, 0.50),
            (0.50, 0.08, 0.42, 0.42),
        ]
    if preset == "scrolling":
        return [
            (g, g, 0.42, 1.0 - 2 * g),
            (2 * g + 0.42, g, 0.42, 1.0 - 2 * g),
            (3 * g + 0.84, g, 0.42, 1.0 - 2 * g),
        ]
    # "none" (Native Hyprland dwindle split)
    return [
        (g, g, half, 1.0 - 2 * g),
        (2 * g + half, g, half, half),
        (2 * g + half, 2 * g + half, half, half),
    ]


def window_rects(windows: list[dict]) -> list[tuple[float, float, float, float]]:
    """Scale saved App Preset windows into ``0..1`` coordinates for Cairo preview."""
    boxes = []
    for w in windows or []:
        if isinstance(w, dict) and _valid_pair(w.get("at")) and _valid_pair(w.get("size")) and min(w["size"]) > 0:
            boxes.append((w["at"], w["size"]))
    if not boxes:
        return []
    min_x = min(at[0] for at, _s in boxes)
    min_y = min(at[1] for at, _s in boxes)
    width = max(1.0, max(at[0] + s[0] for at, s in boxes) - min_x)
    height = max(1.0, max(at[1] + s[1] for at, s in boxes) - min_y)
    scale = 1.0 - 2.0 * SAVED_INSET
    return [
        (
            SAVED_INSET + (at[0] - min_x) / width * scale,
            SAVED_INSET + (at[1] - min_y) / height * scale,
            max(0.02, s[0] / width * scale - 0.015),
            max(0.02, s[1] / height * scale - 0.015),
        )
        for at, s in boxes
    ]


# --- Live Hyprland queries & Omarchy workspace modes ---------------------------------------------

def _hypr_json(args: list[str], timeout: float = HYPR_TIMEOUT) -> tuple[bool, object, str]:
    res = core.run(["hyprctl", "-j", *args], timeout=timeout)
    if not res.ok:
        return False, None, res.text() or f"hyprctl {' '.join(args)} failed"
    try:
        return True, json.loads(res.out), ""
    except (ValueError, RecursionError):
        return False, None, "Invalid JSON from hyprctl"


def _hypr_eval(lua: str, timeout: float = HYPR_TIMEOUT) -> core.Result:
    return core.run(["hyprctl", "eval", lua], timeout=timeout)


def _ws_id(client: object, default=None):
    """The integer workspace id of a hyprctl client, or ``default`` when the client, its workspace
    entry or the id has another type (a malformed reply never raises here or downstream)."""
    workspace = client.get("workspace") if isinstance(client, dict) else None
    wid = workspace.get("id") if isinstance(workspace, dict) else None
    return wid if type(wid) is int else default


def _is_tiled(client: dict) -> bool:
    ws = _ws_id(client, 0)
    return (
        valid_ws(ws)
        and bool(client.get("mapped", False))
        and not bool(client.get("floating", False))
        and not bool(client.get("fullscreen", 0))
        and not bool(client.get("hidden", False))
    )


def omarchy_modes_supported() -> bool:
    return shutil.which("omarchy-hyprland-workspace-layout-current") is not None


def _read_mode_file(path: Path, key: str) -> str | None:
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > MODE_FILE_MAX:
            return None
        text = os.read(fd, MODE_FILE_MAX).decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        os.close(fd)
    match = re.search(rf'\b{re.escape(key)}\s*=\s*"([a-z]+)"', text)
    return match.group(1) if match else None


def omarchy_default_mode() -> str:
    mode = _read_mode_file(OMARCHY_MODES_DIR / "default.lua", "default")
    if not mode:
        ok, data, _err = _hypr_json(["getoption", "general.layout"])
        if ok and isinstance(data, dict):
            mode = data.get("str")
    return mode if mode in OMARCHY_MODES else "dwindle"


def omarchy_workspace_modes(ws_ids=SHOWN_WORKSPACES) -> dict[str, str]:
    if not omarchy_modes_supported():
        return {}
    default = omarchy_default_mode()
    modes: dict[str, str] = {}
    for ws in ws_ids:
        if valid_ws(ws):
            mode = _read_mode_file(OMARCHY_MODES_DIR / f"{ws}.lua", "mode")
            modes[str(ws)] = mode if mode in OMARCHY_MODES else default
    return modes


def _write_all(fd: int, raw: bytes) -> None:
    """os.write until every byte is written (a short write continues; none at all is an error)."""
    view = memoryview(raw)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("Short write")
        view = view[written:]


def _set_omarchy_mode(ws: int, mode: str, *, dry_run: bool = False) -> bool:
    """Set a workspace's Omarchy tiling mode; False (not an exception) when its file can't be written."""
    try:
        return _set_omarchy_mode_unchecked(ws, mode, dry_run=dry_run)
    except OSError:
        return False


def _set_omarchy_mode_unchecked(ws: int, mode: str, *, dry_run: bool = False) -> bool:
    if not valid_ws(ws) or mode not in OMARCHY_MODES:
        raise ValueError("invalid workspace mode")
    if not omarchy_modes_supported():
        return False
    if dry_run:
        return True
    res = _hypr_eval(f'o.workspace_mode({{ workspace = "{ws}", mode = "{mode}" }})')
    if not res.ok or "error" in (res.out + res.err).lower():
        return False
    dfd = _open_verified_dir_fd(OMARCHY_MODES_DIR, mode=0o755)
    try:
        fname = f"{ws}.lua"
        _verify_target_not_symlink(dfd, fname)
        if mode == omarchy_default_mode():
            try:
                os.unlink(fname, dir_fd=dfd)
            except FileNotFoundError:
                pass
        else:
            raw = f'o.workspace_mode({{ workspace = "{ws}", mode = "{mode}" }})\n'.encode("utf-8")
            tmp = f".{ws}.{os.urandom(6).hex()}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dfd)
            try:
                _write_all(fd, raw)
                os.fsync(fd)
                os.close(fd)
                fd = -1
                os.replace(tmp, fname, src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                if fd >= 0:
                    os.close(fd)
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
                raise
    finally:
        os.close(dfd)
    for target in ("omarchy.workspaces", "omarchy.dock"):
        core.run(["omarchy-shell", "-q", target, "refresh"], timeout=HYPR_TIMEOUT)
    return True


def read_live_state() -> dict:
    """Query live Hyprland workspaces, clients, active workspace, and Omarchy modes."""
    ok_ws, ws_data, err_ws = _hypr_json(["workspaces"])
    ok_cl, cl_data, err_cl = _hypr_json(["clients"])
    ok_act, act_data, _err_act = _hypr_json(["activeworkspace"])
    workspaces = ws_data if ok_ws and isinstance(ws_data, list) else []
    clients = cl_data if ok_cl and isinstance(cl_data, list) else []
    active_ws = None
    if ok_act and isinstance(act_data, dict):
        aid = act_data.get("id")
        if valid_ws(aid):
            active_ws = aid
    modes_supported = omarchy_modes_supported()
    modes = omarchy_workspace_modes(SHOWN_WORKSPACES) if modes_supported else {}
    # Count mapped windows per workspace 1..10
    ws_counts: dict[int, int] = {}
    for c in clients:
        if isinstance(c, dict) and c.get("mapped") and not c.get("hidden"):
            wid = _ws_id(c)
            if valid_ws(wid):
                ws_counts[wid] = ws_counts.get(wid, 0) + 1
    return {
        "ok": ok_ws and ok_cl,
        "error": "" if (ok_ws and ok_cl) else (err_ws or err_cl or "Hyprland not reachable"),
        "workspaces": workspaces,
        "clients": clients,
        "active_ws": active_ws,
        "window_counts": ws_counts,
        "omarchy_modes": modes,
        "omarchy_modes_supported": modes_supported,
    }


# --- Fixed Lua generation & live preset application ----------------------------------------------

MAX_MONITOR_PX = 65536             # hyprctl geometry outside these ranges is not used
MAX_MONITOR_POS = 1_000_000
MAX_MONITOR_SCALE = 10.0


def _hypr_num(value: object, low: float, high: float) -> float | None:
    """A finite number (not a bool) in low..high from hyprctl JSON, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and low <= number <= high else None


def _hypr_pair(value: object) -> tuple[float, float]:
    """A client's `at`/`size` as two finite numbers; (0, 0) when hyprctl sent something else."""
    return (float(value[0]), float(value[1])) if _valid_pair(value) else (0.0, 0.0)


def _valid_monitor(monitor: object) -> bool:
    return (isinstance(monitor, dict) and _hypr_num(monitor.get("width"), 1, MAX_MONITOR_PX) is not None
            and _hypr_num(monitor.get("height"), 1, MAX_MONITOR_PX) is not None)


def _usable_client(client: object) -> bool:
    """A hyprctl client whose fields build_preset_lua reads have the expected types."""
    return (isinstance(client, dict) and isinstance(client.get("workspace") or {}, dict)
            and isinstance(client.get("tags") or [], list))


def _floating_geometry(monitor: dict, index: int) -> tuple[int, int, int, int]:
    """Centered floating box on `monitor` (checked by _valid_monitor); every hyprctl number is
    range-checked, so the result is four bounded ints."""
    scale = _hypr_num(monitor.get("scale"), 0.1, MAX_MONITOR_SCALE) or 1.0
    reserved = list(monitor.get("reserved") or []) if isinstance(monitor.get("reserved"), list) else []
    reserved += [0, 0, 0, 0]
    left, top, right, bottom = [int(_hypr_num(v, 0, MAX_MONITOR_PX) or 0) for v in reserved[:4]]
    width = float(monitor["width"]) / scale - left - right
    height = float(monitor["height"]) / scale - top - bottom
    w = max(200, round(width * FLOAT_WIDTH))
    h = max(160, round(height * FLOAT_HEIGHT))
    step = FLOAT_CASCADE * (index % 6)
    mx = int(_hypr_num(monitor.get("x"), -MAX_MONITOR_POS, MAX_MONITOR_POS) or 0)
    my = int(_hypr_num(monitor.get("y"), -MAX_MONITOR_POS, MAX_MONITOR_POS) or 0)
    x = mx + left + round((width - w) / 2) - FLOAT_CASCADE * 2 + step
    y = my + top + round((height - h) / 2) - FLOAT_CASCADE * 2 + step
    return int(w), int(h), int(x), int(y)


def build_preset_lua(
    ws: int,
    preset: str,
    cap: int = 2,
    split: float | None = None,
    *,
    clients: list[dict] | None = None,
    original_ws: int | None = None,
    monitors: list[dict] | None = None,
    use_omarchy_modes: bool = False,
) -> list[str]:
    """Generate the deterministic list of fixed Lua snippets to apply ``preset`` on ``ws``.

    Pure function: only validated ints, validated hex addresses, whitelisted preset names,
    and formatted finite doubles enter the returned Lua code. hyprctl's monitor and client
    geometry is type- and range-checked first (malformed entries are skipped or read as 0).
    """
    if not valid_ws(ws):
        raise ValueError("invalid workspace id")
    if not valid_preset(preset):
        raise ValueError(f"invalid preset: {preset}")
    if not valid_cap(cap):
        raise ValueError("invalid window cap")
    ratio = clean_split(split)
    if original_ws is not None and not valid_ws(original_ws):
        original_ws = None

    all_clients = [c for c in (clients or []) if _usable_client(c)]
    lua_cmds: list[str] = []

    def _unfloat_cmds() -> list[str]:
        cmds: list[str] = []
        for c in all_clients:
            if (
                _ws_id(c) == ws
                and c.get("floating")
                and FLOAT_TAG in (c.get("tags") or [])
                and valid_addr(c.get("address"))
            ):
                addr = normalize_addr(c["address"])
                cmds.append(f'hl.dispatch(hl.dsp.window.float({{window="address:{addr}", action="off"}}))')
                cmds.append(f'hl.dispatch(hl.dsp.window.tag({{window="address:{addr}", tag="-{FLOAT_TAG}"}}))')
        return cmds

    if preset == "scrolling":
        lua_cmds.extend(_unfloat_cmds())
        if use_omarchy_modes:
            lua_cmds.append(f'o.workspace_mode({{ workspace = "{ws}", mode = "scrolling" }})')
        else:
            lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "scrolling" }})')
        return lua_cmds

    if preset == "floating":
        if use_omarchy_modes:
            lua_cmds.append(f'o.workspace_mode({{ workspace = "{ws}", mode = "floating" }})')
            return lua_cmds
        already = sum(
            1 for c in all_clients
            if _ws_id(c) == ws and c.get("floating")
        )
        by_id = {
            m["id"]: m for m in (monitors or [])
            if _valid_monitor(m) and isinstance(m.get("id"), int) and not isinstance(m.get("id"), bool)
        }
        tiled = [c for c in all_clients if _ws_id(c) == ws and _is_tiled(c)]
        for idx, c in enumerate(tiled):
            if not valid_addr(c.get("address")):
                continue
            addr = normalize_addr(c["address"])
            lua_cmds.append(f'hl.dispatch(hl.dsp.window.float({{window="address:{addr}", action="on"}}))')
            lua_cmds.append(f'hl.dispatch(hl.dsp.window.tag({{window="address:{addr}", tag="+{FLOAT_TAG}"}}))')
            mon_id = c.get("monitor")
            mon = by_id.get(mon_id) if isinstance(mon_id, int) and not isinstance(mon_id, bool) else None
            if mon:
                w, h, x, y = _floating_geometry(mon, already + idx)
                lua_cmds.append(f'hl.dispatch(hl.dsp.window.resize({{window="address:{addr}", x={w}, y={h}, relative=false}}))')
                lua_cmds.append(f'hl.dispatch(hl.dsp.window.move({{window="address:{addr}", x={x}, y={y}, relative=false}}))')
        return lua_cmds

    # Tiling presets & "none"
    unfloated = _unfloat_cmds()
    lua_cmds.extend(unfloated)
    ws_clients = [c for c in all_clients if _ws_id(c) == ws and _is_tiled(c)]
    if unfloated:
        floated_addrs = {
            normalize_addr(c["address"]) for c in all_clients
            if FLOAT_TAG in (c.get("tags") or []) and valid_addr(c.get("address"))
        }
        for c in all_clients:
            if (
                valid_addr(c.get("address"))
                and normalize_addr(c["address"]) in floated_addrs
                and _ws_id(c) == ws
                and c.get("mapped")
                and not c.get("fullscreen")
                and not c.get("hidden")
            ):
                ws_clients.append(dict(c, floating=False))

    if preset == "none":
        lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')
        return lua_cmds

    if preset == "columns":
        if len(ws_clients) >= 4 or (len(ws_clients) < 2 and cap == 4):
            lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')
        else:
            lua_cmds.append(
                f'hl.workspace_rule({{ workspace = "{ws}", layout = "master", layout_opts = {{ orientation = "center" }} }})'
            )
    elif preset == "master-left":
        lua_cmds.append(
            f'hl.workspace_rule({{ workspace = "{ws}", layout = "master", layout_opts = {{ orientation = "left" }} }})'
        )
    elif preset == "master-right":
        lua_cmds.append(
            f'hl.workspace_rule({{ workspace = "{ws}", layout = "master", layout_opts = {{ orientation = "right" }} }})'
        )
    else:  # side-by-side, stacked, grid
        lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')

    if not ws_clients:
        return lua_cmds

    need_focus_switch = original_ws is not None and original_ws != ws
    if need_focus_switch:
        lua_cmds.append(f"hl.dispatch(hl.dsp.focus({{ workspace = {ws} }}))")

    n = len(ws_clients)
    if n == 2:
        if preset in ("side-by-side", "stacked", "columns"):
            lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')
            c1, c2 = ws_clients[0], ws_clients[1]
            at1, at2 = _hypr_pair(c1.get("at")), _hypr_pair(c2.get("at"))
            dx = abs(at1[0] - at2[0])
            dy = abs(at1[1] - at2[1])
            if preset in ("side-by-side", "columns") and not (dx > dy):
                lua_cmds.append('hl.dispatch(hl.dsp.layout("togglesplit"))')
            elif preset == "stacked" and not (dy > dx):
                lua_cmds.append('hl.dispatch(hl.dsp.layout("togglesplit"))')
        elif preset == "master-left":
            lua_cmds.append('for _ = 1, 3 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationleft"))')
        elif preset == "master-right":
            lua_cmds.append('for _ = 1, 3 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationright"))')
    elif n == 3:
        if preset == "columns":
            lua_cmds.append(
                f'hl.workspace_rule({{ workspace = "{ws}", layout = "master", layout_opts = {{ orientation = "center" }} }})'
            )
            lua_cmds.append('for _ = 1, 4 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationcenter"))')
        elif preset == "master-left":
            lua_cmds.append('for _ = 1, 4 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationleft"))')
        elif preset == "master-right":
            lua_cmds.append('for _ = 1, 4 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationright"))')
        elif preset == "grid":
            lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')
    elif n >= 4:
        if preset == "columns":
            lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')
            stacked = [c for c in ws_clients if _hypr_pair(c.get("size"))[1] < 900]
            if stacked:
                seen_x: list[float] = []
                for s in stacked:
                    sx = _hypr_pair(s.get("at"))[0]
                    if not any(abs(sx - px) < 30 for px in seen_x):
                        seen_x.append(sx)
                        if valid_addr(s.get("address")):
                            addr = normalize_addr(s["address"])
                            lua_cmds.append(
                                f'(function() local w = hl.get_window("address:{addr}"); '
                                'if w then hl.dispatch(hl.dsp.focus({ window = w })); '
                                'pcall(function() hl.dispatch(hl.dsp.layout("togglesplit")) end) end end)()'
                            )
            else:
                lua_cmds.append('pcall(function() hl.dispatch(hl.dsp.layout("togglesplit")) end)')
        elif preset == "master-left":
            lua_cmds.append('for _ = 1, 4 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationleft"))')
        elif preset == "master-right":
            lua_cmds.append('for _ = 1, 4 do pcall(function() hl.dispatch(hl.dsp.layout("removemaster")) end) end')
            lua_cmds.append('hl.dispatch(hl.dsp.layout("orientationright"))')
        elif preset == "grid":
            lua_cmds.append(f'hl.workspace_rule({{ workspace = "{ws}", layout = "dwindle" }})')

    # Apply split ratio when supported by Hyprland layout
    if preset in ("master-left", "master-right") and n >= 2:
        mfact = ratio if ratio is not None else 0.50
        lua_cmds.append(f'hl.dispatch(hl.dsp.layout("mfact exact {mfact:.2f}"))')
    elif preset == "columns" and cap == 3 and n == 3:
        mfact = min(ratio, COLUMNS_SPLIT_MAX) if ratio is not None else 0.33
        lua_cmds.append(f'hl.dispatch(hl.dsp.layout("mfact exact {mfact:.2f}"))')
    elif preset in ("side-by-side", "stacked") and n == 2:
        sratio = 2.0 * (ratio if ratio is not None else 0.50)
        lua_cmds.append(f'hl.dispatch(hl.dsp.layout("splitratio {sratio:.2f} exact"))')

    if need_focus_switch:
        lua_cmds.append(f"hl.dispatch(hl.dsp.focus({{ workspace = {original_ws} }}))")

    return lua_cmds


def apply_preset(ws: int, preset: str, cap: int = 2, split: float | None = None, *, dry_run: bool = False) -> dict:
    """Apply ``preset`` live to Hyprland workspace ``ws``."""
    if not valid_ws(ws):
        return {"ok": False, "error": "invalid workspace id", "commands": []}
    if not valid_preset(preset):
        return {"ok": False, "error": f"invalid preset: {preset}", "commands": []}
    if not valid_cap(cap):
        cap = 2
    ratio = clean_split(split)

    ok_cl, cl_data, err_cl = _hypr_json(["clients"])
    clients = cl_data if ok_cl and isinstance(cl_data, list) else []
    ok_act, act_data, _ = _hypr_json(["activeworkspace"])
    original_ws = act_data.get("id") if ok_act and isinstance(act_data, dict) and valid_ws(act_data.get("id")) else None
    monitors: list[dict] = []
    modes_supported = omarchy_modes_supported()

    if preset in FREE_PRESETS and modes_supported:
        cmds = build_preset_lua(ws, preset, cap, ratio, clients=clients, use_omarchy_modes=True)
        if not dry_run:
            # Unfloat any tagged windows before switching mode
            for cmd in cmds[:-1]:
                _hypr_eval(cmd)
            if not _set_omarchy_mode(ws, preset):
                return {"ok": False, "error": f"Could not set Omarchy workspace mode to {preset}", "commands": cmds}
        return {"ok": True, "workspace": ws, "preset": preset, "commands": cmds}

    if preset not in FREE_PRESETS and modes_supported:
        current_mode = omarchy_workspace_modes([ws]).get(str(ws))
        if current_mode in FREE_PRESETS and not dry_run:
            _set_omarchy_mode(ws, "dwindle")
            ok_cl2, cl_data2, _ = _hypr_json(["clients"])
            if ok_cl2 and isinstance(cl_data2, list):
                clients = cl_data2

    if preset == "floating" and not modes_supported:
        ok_m, m_data, _ = _hypr_json(["monitors"])
        if ok_m and isinstance(m_data, list):
            monitors = m_data

    cmds = build_preset_lua(
        ws,
        preset,
        cap,
        ratio,
        clients=clients,
        original_ws=original_ws,
        monitors=monitors,
        use_omarchy_modes=False,
    )
    if dry_run:
        return {"ok": True, "workspace": ws, "preset": preset, "commands": cmds}

    if not ok_cl and not cmds:
        return {"ok": False, "error": err_cl or "Hyprland not reachable", "commands": []}

    errors: list[str] = []
    for cmd in cmds:
        res = _hypr_eval(cmd)
        if not res.ok:
            errors.append(res.text() or "hyprctl eval failed")
    return {
        "ok": not errors,
        "workspace": ws,
        "preset": preset,
        "commands": cmds,
        "error": "; ".join(errors[:3]),
    }


def apply_all(store: dict, *, dry_run: bool = False, workspaces=None) -> dict:
    """Apply configured layout presets to the non-manual workspaces (1..10).

    ``workspaces`` limits the live change to those workspace ids (``None`` = all).
    """
    cleaned = clean_store(store)
    wanted = SHOWN_WORKSPACES if workspaces is None else [w for w in SHOWN_WORKSPACES if w in set(workspaces)]
    modes = omarchy_workspace_modes(wanted) if omarchy_modes_supported() and wanted else {}
    applied: list[dict] = []
    errors: list[str] = []
    for ws in wanted:
        if is_manual(cleaned, ws):
            continue
        cap = effective_cap(cleaned, ws)
        preset = preset_for(cleaned, ws, modes)
        ratio = split_for(cleaned, ws)
        res = apply_preset(ws, preset, cap, ratio, dry_run=dry_run)
        applied.append({"workspace": ws, "preset": preset, "ok": res["ok"]})
        if not res["ok"] and res.get("error"):
            errors.append(f"WS {ws}: {res['error']}")
    return {"ok": not errors, "applied": applied, "error": "; ".join(errors[:3])}


# --- Installed desktop launchers (strict App Presets capture & launch) ---------------------------

def desktop_directories() -> list[Path]:
    candidates = [
        Path.home() / ".local/share/applications",
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
        Path.home() / ".local/share/flatpak/exports/share/applications",
        Path("/var/lib/flatpak/exports/share/applications"),
    ]
    return [d for d in candidates if d.is_dir()]


def _read_desktop_text(path: Path) -> str | None:
    """Read an installed ``.desktop`` file safely without blocking.

    ``O_NOFOLLOW`` is intentionally omitted because Flatpak exports under
    ``.../flatpak/exports/share/applications`` are symlinks to the exported
    ``.desktop`` targets. Opening with ``O_NONBLOCK`` and verifying
    ``stat.S_ISREG(os.fstat(fd).st_mode)`` and ``st_size <= DESKTOP_FILE_MAX``
    on the opened file descriptor guarantees that FIFOs, devices, and oversized
    targets (including after a swap race) are never read.
    """
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
        fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > DESKTOP_FILE_MAX:
            return None
        data = os.read(fd, DESKTOP_FILE_MAX + 1)
        if len(data) > DESKTOP_FILE_MAX:
            return None
        return data.decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _desktop_files_in(directory: Path) -> list[Path]:
    """The *.desktop files directly in `directory`, sorted; at most DESKTOP_SCAN_MAX directory
    entries are looked at and the first DESKTOP_FILES_MAX names (sorted) kept, so a huge folder is
    never listed and sorted whole (as shortcuts_core._desktop_files_in)."""
    names: list[str] = []
    try:
        with os.scandir(directory) as it:
            for count, entry in enumerate(it):
                if count >= DESKTOP_SCAN_MAX:
                    break
                if entry.name.endswith(".desktop") and not entry.name.startswith("."):   # as glob did
                    names.append(entry.name)
    except (OSError, ValueError):
        return []
    return [directory / name for name in sorted(names)[:DESKTOP_FILES_MAX]]


def parse_desktop_files(dirs: list[Path] | None = None) -> list[dict]:
    """Scan installed ``.desktop`` files with bounded reads and file-count cap."""
    apps: list[dict] = []
    seen: set[str] = set()
    for directory in (desktop_directories() if dirs is None else dirs):
        for path in _desktop_files_in(directory):
            if path.name in seen:
                continue
            if len(seen) >= DESKTOP_FILES_MAX:
                return apps
            seen.add(path.name)
            text = _read_desktop_text(path)
            if text is None:
                continue
            values: dict[str, str] = {}
            section = ""
            for raw in text.splitlines():
                line = raw.strip()
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                elif section == "Desktop Entry" and "=" in line:
                    k, v = line.split("=", 1)
                    values.setdefault(k.strip(), v.strip())
            name = _clean_text(values.get("Name"), 120)
            exec_cmd = values.get("Exec", "")
            if not name or not exec_cmd:
                continue
            if values.get("NoDisplay", "").lower() in ("true", "1"):
                continue
            if not valid_desktop_id(path.stem):
                continue
            apps.append({
                "name": name,
                "exec": exec_cmd,
                "icon": _clean_text(values.get("Icon", ""), 120) or "",
                "desktop_path": str(path),
                "desktop_id": path.stem,
                "startup_class": _clean_text(values.get("StartupWMClass", ""), 120) or "",
            })
    return apps


def installed_launcher(app: dict, desktop_apps: list[dict] | None = None) -> str:
    """Resolve ``app`` strictly to an installed ``.desktop`` file path, or ``""``."""
    if not isinstance(app, dict):
        return ""
    records = parse_desktop_files() if desktop_apps is None else desktop_apps
    saved_path = app.get("desktop_path")
    if isinstance(saved_path, str) and saved_path:
        for rec in records:
            if rec["desktop_path"] == saved_path:
                return rec["desktop_path"]
    desktop_id = app.get("desktop_id") or (
        Path(saved_path).stem if isinstance(saved_path, str) and saved_path else ""
    )
    if valid_desktop_id(desktop_id):
        for rec in records:
            if rec["desktop_id"] == desktop_id:
                return rec["desktop_path"]
    return ""


def _resolve_app_for_client(client: dict, desktop_apps: list[dict]) -> dict:
    """Match a live Hyprland client strictly to an installed ``.desktop`` launcher.

    Never reads ``/proc/<pid>/cmdline`` or stores arbitrary argv.
    """
    cls = _clean_text(client.get("class", ""), 120) or ""
    icls = _clean_text(client.get("initialClass", ""), 120) or ""
    pid = client.get("pid", 0)

    # 1. StartupWMClass
    for app in desktop_apps:
        sc = app.get("startup_class", "")
        if sc and (sc.casefold() == cls.casefold() or (icls and sc.casefold() == icls.casefold())):
            return app

    # 2. desktop_id exact match
    for app in desktop_apps:
        did = app.get("desktop_id", "")
        if did and (did.casefold() == cls.casefold() or (icls and did.casefold() == icls.casefold())):
            return app

    # 3. Substring / webapp match (>= 4 chars)
    cls_lower = cls.casefold()
    if len(cls_lower) >= 4:
        for app in desktop_apps:
            did = app.get("desktop_id", "").casefold()
            name = app.get("name", "").casefold()
            exec_cmd = app.get("exec", "").casefold()
            if (len(did) >= 4 and did in cls_lower) or (len(name) >= 4 and name in cls_lower):
                return app
            if "omarchy-launch-webapp" in exec_cmd:
                parts = exec_cmd.split()
                if parts:
                    url_part = parts[-1].replace("https://", "").replace("http://", "").split("/")[0]
                    if len(url_part) >= 4 and (url_part in cls_lower or cls_lower in url_part):
                        return app

    # 4. /proc/<pid>/exe basename (ONLY for processes owned by current user)
    if type(pid) is int and pid > 0:
        try:
            proc_path = Path(f"/proc/{pid}")
            if os.stat(proc_path).st_uid == os.getuid():
                exe_name = Path(os.readlink(proc_path / "exe")).name.casefold()
                for app in desktop_apps:
                    if app.get("desktop_id", "").casefold() == exe_name:
                        return app
        except OSError:
            pass

    # 5. Unmatched: keep display/class metadata only, never a command line
    return {
        "name": cls.capitalize() if cls else "Application",
        "class": cls,
        "desktop_id": "",
        "desktop_path": "",
        "icon": "application-x-executable",
    }


def capture_workspace(ws: int, *, desktop_apps: list[dict] | None = None) -> dict:
    """Capture mapped windows on workspace ``ws`` matched against installed ``.desktop`` files."""
    if not valid_ws(ws):
        return {"ok": False, "error": "invalid workspace id", "apps": [], "windows": []}
    ok, clients_data, err = _hypr_json(["clients"])
    if not ok or not isinstance(clients_data, list):
        return {"ok": False, "error": err or "Could not query Hyprland clients", "apps": [], "windows": []}

    ws_clients = [
        c for c in clients_data
        if isinstance(c, dict)
        and _ws_id(c) == ws
        and c.get("mapped", False)
        and not c.get("hidden", False)
    ][:MAX_SLOTS]

    if not ws_clients:
        return {"ok": False, "error": "No open windows on this workspace", "apps": [], "windows": []}

    launchers = parse_desktop_files() if desktop_apps is None else desktop_apps
    apps: list[dict] = []
    windows: list[dict] = []
    seen_keys: set[str] = set()

    for c in ws_clients:
        if not valid_addr(c.get("address")):
            continue
        at = c.get("at")
        size = c.get("size")
        if not (_valid_pair(at) and _valid_pair(size) and min(size) > 0):
            continue
        resolved = _resolve_app_for_client(c, launchers)
        app_record = _clean_app({
            "name": resolved.get("name", ""),
            "class": resolved.get("class") or c.get("class", ""),
            "icon": resolved.get("icon", "application-x-executable"),
            "desktop_id": resolved.get("desktop_id", ""),
            "desktop_path": resolved.get("desktop_path", ""),
        }) or {"name": "Application", "class": _clean_text(c.get("class", ""), 120) or ""}

        win_record = {
            "address": normalize_addr(c["address"]),
            "class": _clean_text(c.get("class", ""), 120) or "",
            "initialClass": _clean_text(c.get("initialClass", ""), 120) or "",
            "title": _clean_text(c.get("title", ""), 200) or "",
            "at": [int(round(float(at[0]))), int(round(float(at[1])))],
            "size": [int(round(float(size[0]))), int(round(float(size[1])))],
            "floating": bool(c.get("floating", False)),
            "app": dict(app_record),
        }
        windows.append(win_record)

        app_key = app_record.get("desktop_id") or app_record.get("class") or app_record.get("name") or ""
        if app_key and app_key not in seen_keys:
            seen_keys.add(app_key)
            apps.append(app_record)

    return {
        "ok": True,
        "workspace": ws,
        "count": len(windows),
        "apps": apps,
        "windows": windows,
    }


# --- App Presets restore -------------------------------------------------------------------------

def _matches_live(saved: dict, client: dict) -> bool:
    saved_classes = {
        str(saved.get(k, "")).casefold()
        for k in ("class", "initialClass")
        if saved.get(k)
    }
    if isinstance(saved.get("app"), dict) and saved["app"].get("class"):
        saved_classes.add(str(saved["app"]["class"]).casefold())
    client_classes = {
        str(client.get(k, "")).casefold()
        for k in ("class", "initialClass")
        if client.get(k)
    }
    return bool(saved_classes & client_classes)


def launch_desktop_app(app: dict, *, desktop_apps: list[dict] | None = None) -> tuple[bool, str]:
    """Launch a saved app strictly from an installed ``.desktop`` file (never argv/shell).

    Falls back to ``gio launch`` only when ``uwsm-app`` is not installed, never
    after ``uwsm-app`` has already been invoked (prevents double-launching).
    """
    launcher = installed_launcher(app, desktop_apps=desktop_apps)
    if not launcher:
        return False, "no_launcher"
    if shutil.which("uwsm-app") is not None:
        ok, err = core.launch(["uwsm-app", "--", launcher], timeout=2.0)
        return (True, "") if ok else (False, err or "launch_failed")
    if shutil.which("gio") is not None:
        res = core.run(["gio", "launch", launcher], timeout=GIO_LAUNCH_TIMEOUT)
        return (True, "") if res.ok else (False, res.text() or "launch_failed")
    return False, "no_launcher_tool"


def _find_next_free_workspace(
    clients: list[dict],
    preferred_start: int,
    *,
    exclude_ws: int | None = None,
) -> int | None:
    occupied = {
        _ws_id(c)
        for c in clients
        if isinstance(c, dict) and c.get("mapped") and not c.get("hidden")
    }
    if exclude_ws is not None:
        occupied.add(exclude_ws)
    for w in range(max(MIN_WS, preferred_start), MAX_WS + 1):
        if w not in occupied:
            return w
    for w in range(MIN_WS, min(preferred_start, MAX_WS + 1)):
        if w not in occupied:
            return w
    return None


def _move_window_lua(address: str, target_ws: int, follow: bool = False) -> str:
    addr = normalize_addr(address)
    if not valid_ws(target_ws):
        raise ValueError("invalid target workspace")
    return (
        f'hl.dispatch(hl.dsp.window.move({{window="address:{addr}", '
        f'workspace="{target_ws}", follow={"true" if follow else "false"}}}))'
    )


def window_identity(client: object) -> str:
    """Stable identity of a live window: address + pid + class.

    Hyprland addresses are pointers and can be reused by a later window, so a
    confirmation must name the address together with the owning process and
    the window class that were shown to the user.
    """
    if not isinstance(client, dict) or not valid_addr(client.get("address")):
        return ""
    pid = client.get("pid")
    pid = pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else 0
    cls = _clean_text(client.get("class", ""), 120) or ""
    return f"{normalize_addr(client['address'])}|{pid}|{cls}"


def restore_workspace(
    ws: int,
    store: dict | None = None,
    *,
    conflict_action: str | None = None,
    confirmed_windows: list[str] | set[str] | tuple[str, ...] | None = None,
    confirmed_move_target: int | None = None,
    dry_run: bool = False,
    desktop_apps: list[dict] | None = None,
) -> dict:
    """Restore a saved App Preset on workspace ``ws`` using installed ``.desktop`` launchers.

    Other windows on ``ws`` are never closed: they are moved to a free
    workspace (``move``) or set floating (``keep``). ``confirmed_windows`` are
    the :func:`window_identity` values the user saw in the conflict dialog.
    """
    if not valid_ws(ws):
        return {"ok": False, "status": "error", "error": "invalid workspace id", "launched": [], "already_running": [], "failed": []}

    data = clean_store(load_store() if store is None else store)
    layout = layout_for(data, ws)
    if not layout:
        return {"ok": False, "status": "no_layout", "workspace": ws, "launched": [], "already_running": [], "failed": []}

    if conflict_action is None:
        conflict_action = "move" if auto_move_on_restore(data) else "ask"
    if conflict_action not in ("ask", "move", "keep"):
        return {"ok": False, "status": "error", "error": "invalid conflict action", "launched": [], "already_running": [], "failed": []}

    apps = saved_apps(data, ws)
    windows = saved_windows(data, ws)
    if "apps" in layout and layout.get("saveApps") is not False:
        windows = [w for w in windows if any(_matches_live(w, a) for a in apps)]
    slots = windows or apps
    if not slots:
        return {"ok": False, "status": "no_apps", "workspace": ws, "launched": [], "already_running": [], "failed": []}

    ok_cl, cl_data, err_cl = _hypr_json(["clients"])
    if not ok_cl or not isinstance(cl_data, list):
        return {"ok": False, "status": "error", "error": err_cl or "Hyprland not reachable", "launched": [], "already_running": [], "failed": []}
    clients = [c for c in cl_data if isinstance(c, dict)]

    ws_clients = [
        c for c in clients
        if c.get("mapped") and not c.get("hidden") and _ws_id(c) == ws
    ]
    matched_addrs: set[str] = set()
    for saved in slots:
        cands = [
            c for c in ws_clients
            if valid_addr(c.get("address"))
            and normalize_addr(c["address"]) not in matched_addrs
            and _matches_live(saved, c)
        ]
        if cands:
            matched_addrs.add(normalize_addr(cands[0]["address"]))

    extras = [
        c for c in ws_clients
        if valid_addr(c.get("address")) and normalize_addr(c["address"]) not in matched_addrs
    ]
    def _conflict_response(next_free: int | None, *, stale: bool = False) -> dict:
        resp = {
            "ok": False,
            "status": "conflict",
            "workspace": ws,
            "conflict_count": len(extras),
            "next_free_workspace": next_free,
            "conflicts": [
                {
                    "address": normalize_addr(c["address"]),
                    "identity": window_identity(c),
                    "title": _clean_text(c.get("title", ""), 160) or "",
                    "class": _clean_text(c.get("class", ""), 120) or "",
                }
                for c in extras
            ],
            "launched": [],
            "already_running": [],
            "failed": [],
        }
        if stale:
            resp["stale_conflicts"] = True
        return resp

    if extras and conflict_action == "ask":
        return _conflict_response(_find_next_free_workspace(clients, ws + 1, exclude_ws=ws))

    # Resolve conflicts if requested
    if extras:
        if confirmed_windows is not None:
            allowed = {w for w in confirmed_windows if isinstance(w, str) and w}
            current = {window_identity(c) for c in extras}
            if not current.issubset(allowed):
                return _conflict_response(_find_next_free_workspace(clients, ws + 1, exclude_ws=ws), stale=True)
        if conflict_action == "move":
            if confirmed_move_target is not None or confirmed_windows is not None:
                occupied = {
                    _ws_id(c)
                    for c in clients
                    if c.get("mapped") and not c.get("hidden") and valid_ws(_ws_id(c))
                }
                if (
                    confirmed_move_target is None
                    or not valid_ws(confirmed_move_target)
                    or confirmed_move_target == ws
                    or confirmed_move_target in occupied
                ):
                    return _conflict_response(
                        _find_next_free_workspace(clients, ws + 1, exclude_ws=ws),
                        stale=True,
                    )
                next_free: int | None = confirmed_move_target
            else:
                next_free = _find_next_free_workspace(clients, ws + 1, exclude_ws=ws)
            if next_free is None:
                return _conflict_response(None)
            if not dry_run:
                for c in extras:
                    _hypr_eval(_move_window_lua(c["address"], next_free, follow=False))
        elif conflict_action == "keep" and not dry_run:
            for c in extras:
                if not c.get("floating"):
                    addr = normalize_addr(c["address"])
                    _hypr_eval(f'hl.dispatch(hl.dsp.window.float({{window="address:{addr}", action="on"}}))')

    launchers = parse_desktop_files() if desktop_apps is None else desktop_apps
    used: set[str] = set()
    launched: list[str] = []
    already_running: list[str] = []
    failed: list[dict] = []

    if not dry_run:
        _hypr_eval(f"hl.dispatch(hl.dsp.focus({{ workspace = {ws} }}))")

    for saved in slots:
        app = (
            saved.get("app")
            if isinstance(saved.get("app"), dict)
            else next((a for a in apps if _matches_live(saved, a)), saved)
        )
        name = _clean_text(app.get("name") or saved.get("class") or "Application", 120) or "Application"
        existing = [
            c for c in ws_clients
            if valid_addr(c.get("address"))
            and normalize_addr(c["address"]) not in used
            and _matches_live(saved, c)
        ]
        if existing:
            used.add(normalize_addr(existing[0]["address"]))
            already_running.append(name)
            continue
        if layout.get("saveApps") is False:
            failed.append({"name": name, "reason": "app_launching_disabled"})
            continue
        launcher = installed_launcher(app, desktop_apps=launchers)
        if not launcher:
            failed.append({"name": name, "reason": "no_launcher"})
            continue
        if dry_run:
            launched.append(name)
            continue
        ok_launch, reason = launch_desktop_app(app, desktop_apps=launchers)
        if ok_launch:
            launched.append(name)
        else:
            failed.append({"name": name, "reason": reason})

    status = ("partial" if (launched or already_running) else "error") if failed else "ok"
    return {
        "ok": status == "ok",
        "status": status,
        "workspace": ws,
        "launched": launched,
        "already_running": already_running,
        "failed": failed,
    }
