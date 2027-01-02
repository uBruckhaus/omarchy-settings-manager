from __future__ import annotations

import contextlib
import json
import os
import stat
from pathlib import Path

from . import theme_core
from i18n import _

SLIDESHOW_CHOICES = (0, 5, 10, 15, 30, 60, 120)   # minutes; 0 = off
MAX_WORKSPACE = 99


# --- files -------------------------------------------------------------------

def config_dir() -> Path:
    return theme_core.settings_file().parent


def workspace_file() -> Path:
    return config_dir() / "workspace-wallpapers.json"


def workspace_themes_file() -> Path:
    return config_dir() / "workspace-themes.json"


def remember_base_wallpaper(slug: str, path: Path) -> None:
    state = _read_json(state_file(), {})
    state["theme"] = theme_core._validate_slug(slug)
    state["base"] = str(path)
    _write_json(state_file(), state)


def state_file() -> Path:
    """Short-lived state (the background in use before a workspace took
    over, the last slideshow change). Losing it is harmless: it is a cache."""
    return Path.home() / ".cache/theme-manager/auto-state.json"


STATE_MAX = 4 * 1024 * 1024     # a settings or state file larger than this is not read


def _read_json(path: Path, default):
    """A JSON file of ours: a regular file (a dotfiles link to one is fine; a
    FIFO or device never), at most STATE_MAX bytes, opened without blocking;
    else the default."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return default
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > STATE_MAX:
            return default
        raw = os.read(fd, STATE_MAX + 1)
        if len(raw) > STATE_MAX:
            return default
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return default
    finally:
        os.close(fd)
    return data if isinstance(data, type(default)) else default


def _write_json(path: Path, data) -> None:
    theme_core._atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n", mode=0o600)


def _valid_slug(slug) -> bool:
    return isinstance(slug, str) and bool(theme_core.SLUG_RE.match(slug))


# A step that applies a theme takes seconds; one still waiting after this
# gives up (exit 1) instead of hanging the bar's helper queue.
AUTOMATION_LOCK_SECONDS = 60.0


@contextlib.contextmanager
def locked():
    """One automation step at a time: the bar widget exists once per
    monitor, so the same event can arrive twice."""
    path = state_file().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError(f"{path} is not a private lock file")
        theme_core.flock_within(fd, AUTOMATION_LOCK_SECONDS)   # never waits forever
        yield
    finally:
        os.close(fd)


# --- settings -------------------------------------------------------------------

def settings() -> dict:
    return theme_core._load_settings(theme_core.settings_file())


def update_settings(**values) -> None:
    theme_core._update_settings(theme_core.settings_file(), **values)


def workspace_wallpapers_enabled() -> bool:
    return settings().get("workspace_wallpapers") is True


def workspace_themes_enabled() -> bool:
    return settings().get("workspace_themes") is True


def slideshow_minutes() -> int:
    value = settings().get("slideshow_minutes")
    return value if isinstance(value, int) and not isinstance(value, bool) and value in SLIDESHOW_CHOICES else 0


def load_workspace_themes() -> dict[int, str]:
    raw = _read_json(workspace_themes_file(), {})
    return {int(ws): slug for ws, slug in raw.items()
            if isinstance(ws, str) and len(ws) <= 2 and ws.isdecimal() and 1 <= int(ws) <= MAX_WORKSPACE
            and _valid_slug(slug)}


def set_workspace_theme(workspace: int, slug: str | None) -> None:
    if not 1 <= int(workspace) <= MAX_WORKSPACE:
        raise ValueError(_("workspace out of range"))
    if slug is not None:
        slug = theme_core._validate_slug(slug)
        if slug not in {theme.slug for theme in theme_core.discover_themes()}:
            raise FileNotFoundError(slug)
    with locked():          # never between "Use on all workspaces" and its Undo
        mapping = load_workspace_themes()
        if slug is None:
            mapping.pop(int(workspace), None)
        else:
            mapping[int(workspace)] = slug
        _write_json(workspace_themes_file(), {str(ws): name for ws, name in sorted(mapping.items())})


def load_workspace_map() -> dict[str, dict[int, str]]:
    """{theme slug: {workspace id: wallpaper file name}}."""
    raw = _read_json(workspace_file(), {})
    out: dict[str, dict[int, str]] = {}
    for slug, assignments in raw.items():
        if not _valid_slug(slug) or not isinstance(assignments, dict):
            continue
        for ws, name in assignments.items():
            if isinstance(ws, str) and len(ws) <= 2 and ws.isdecimal() and 1 <= int(ws) <= MAX_WORKSPACE \
                    and isinstance(name, str) and theme_core._sanitize_name(name) == name and name:
                out.setdefault(slug, {})[int(ws)] = name
    return out


def save_workspace_map(mapping: dict[str, dict[int, str]]) -> None:
    _write_json(workspace_file(), {slug: {str(ws): name for ws, name in sorted(a.items())}
                                   for slug, a in mapping.items() if a})


def set_workspace_wallpaper(slug: str, workspace: int, name: str | None) -> None:
    """Show wallpaper `name` of theme `slug` on `workspace` (None: clear it)."""
    slug = theme_core._validate_slug(slug)
    if not 1 <= int(workspace) <= MAX_WORKSPACE:
        raise ValueError(_("workspace out of range"))
    mapping = load_workspace_map()
    assignments = mapping.setdefault(slug, {})
    if name is None:
        assignments.pop(int(workspace), None)
    else:
        if theme_core._sanitize_name(name) != name:
            raise ValueError(_("bad wallpaper name"))
        assignments[int(workspace)] = name
    save_workspace_map(mapping)


def clear_wallpaper_workspaces(slug: str, name: str) -> None:
    mapping = load_workspace_map()
    assignments = mapping.get(slug, {})
    for ws in [ws for ws, n in assignments.items() if n == name]:
        del assignments[ws]
    save_workspace_map(mapping)


def workspaces_of(slug: str, name: str, mapping: dict | None = None) -> list[int]:
    mapping = load_workspace_map() if mapping is None else mapping
    return sorted(ws for ws, n in mapping.get(slug, {}).items() if n == name)


def active_workspace() -> int | None:
    raw = theme_core._hyprland_query(b"j/activeworkspace")
    if raw is None:
        raw, ok = theme_core.read_bounded_output(["hyprctl", "activeworkspace", "-j"],
                                                 max_bytes=65536, timeout=1.0)
        if not ok:
            return None
    try:
        value = int(json.loads(raw)["id"])
    except (ValueError, KeyError, TypeError):
        return None
    return value if value >= 1 else None


# --- backgrounds -------------------------------------------------------------------

def current_theme_info():
    slug = theme_core.current_theme()
    return next((t for t in theme_core.discover_themes() if t.slug == slug), None)


def current_background() -> Path | None:
    try:
        return Path(os.readlink(theme_core.default_roots().state_current / "background"))
    except OSError:
        return None


def visible_wallpapers(theme) -> list[Path]:
    return [w.path for w in theme_core.list_backgrounds(None, theme) if not w.hidden]


def wallpaper_named(theme, name: str) -> Path | None:
    """The theme's visible wallpaper with this file name, if any: assignments
    never point anywhere else, and a hidden wallpaper is skipped."""
    return next((path for path in visible_wallpapers(theme) if path.name == name), None)


def _same_wallpaper(a: Path | None, b: Path | None) -> bool:
    """Omarchy's background link usually points at its staged copy of the
    theme (~/.local/state/omarchy/current/theme/backgrounds/), so the same
    wallpaper shows up under two paths: compare by file name."""
    return a is not None and b is not None and a.name == b.name


def _show(path: Path) -> bool:
    current = current_background()
    if _same_wallpaper(current, path) and current.exists():
        return True
    if theme_core.image_size_problem(path):
        return False   # never hand the shell an image it would have to decode at a huge size
    return theme_core.set_desktop_background(path)


def on_workspace(workspace: int) -> Path | None:
    """The focused workspace changed: show its wallpaper, or go back to the
    background in use before a workspace wallpaper took over."""
    if not workspace_wallpapers_enabled() or workspace < 1:
        return None
    theme = current_theme_info()
    if theme is None:
        return None
    assignments = load_workspace_map().get(theme.slug, {})
    state = _read_json(state_file(), {})
    if state.get("theme") != theme.slug:
        state = {key: state[key] for key in ("period", "slide_at") if key in state}
        state["theme"] = theme.slug   # a new theme brings its own background
    left = state.get("workspace")
    if not (isinstance(left, int) and left in assignments):
        # Leaving a workspace without its own wallpaper: remember what it showed.
        background = current_background()
        if background is not None:
            state["base"] = str(background)
    state["workspace"] = workspace
    target = wallpaper_named(theme, assignments[workspace]) if workspace in assignments else None
    if target is None:
        base = state.get("base")
        target = Path(base) if isinstance(base, str) and base and Path(base).is_file() else None
    _write_json(state_file(), state)
    if target is not None:
        return target if _show(target) else None
    return None


def step_background(direction: int) -> Path | None:
    """Next (+1) or previous (-1) visible wallpaper of the current theme. On
    a workspace with its own wallpaper, that workspace gets the new one."""
    theme = current_theme_info()
    if theme is None:
        return None
    wallpapers = visible_wallpapers(theme)
    if not wallpapers:
        return None
    current = current_background()
    index = next((i for i, path in enumerate(wallpapers) if _same_wallpaper(path, current)), -1)
    target = wallpapers[(index + direction) % len(wallpapers)] if index >= 0 or direction > 0 \
        else wallpapers[-1]
    if workspace_wallpapers_enabled():
        workspace = active_workspace()
        assignments = load_workspace_map().get(theme.slug, {})
        if workspace is not None and workspace in assignments:
            set_workspace_wallpaper(theme.slug, workspace, target.name)
        else:
            state = _read_json(state_file(), {})
            if state.get("theme") == theme.slug:
                state["base"] = str(target)
                _write_json(state_file(), state)
    return target if _show(target) else None
