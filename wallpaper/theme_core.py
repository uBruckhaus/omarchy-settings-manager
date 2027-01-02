from __future__ import annotations

import contextlib
import errno
import fcntl
import io
import json
import os
import signal
import stat
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from i18n import _, N_


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}
# Phone photos (HEIC/HEIF) are converted to JPEG on import with libheif's
# `heif-dec`; wallpaper tools cannot show them directly.
HEIF_EXTS = {".heic", ".heif"}
HEIF_DECODER_MAX_MEMORY = 2 * 1024 * 1024 * 1024   # address space for heif-dec
MAX_BACKGROUND_BYTES = 50 * 1024 * 1024   # one wallpaper, whatever its source
MAX_COMMAND_OUTPUT_BYTES = 1024 * 1024    # anything read from a subprocess
MAX_PASTE_TEXT_BYTES = 4096               # text pasted into a search field
MAX_FIELD_CHARS = 200                     # longest text a search field holds
# Decoded size, checked from the image header before anything is decoded: a
# small, highly compressed file can still declare a huge canvas, and GTK's
# loaders allocate the full canvas (every frame for animations) up front.
MAX_IMAGE_SIDE = 16384
MAX_IMAGE_PIXELS = 64_000_000             # width × height × frames, ~256 MiB RGBA
# PNG metadata: Qt's PNG reader (the shell's background renderer) inflates and
# keeps every text chunk before it allocates pixels, so repeated compressed
# chunks are a memory bomb that the pixel cap does not see. zlib expands at
# most ~1032:1, so 32 KiB of compressed metadata stays under ~33 MiB.
PNG_MAX_TEXT_CHUNKS = 32
PNG_MAX_COMPRESSED_METADATA = 32 * 1024   # zTXt + compressed iTXt + iCCP, in file bytes
PNG_MAX_CHUNKS = 1_000_000                # walk budget; chunks are skipped by length
# Kept when an imported PNG is stored: pixels, palette and colour handling only.
PNG_KEEP_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM",
                   b"sRGB", b"iCCP", b"sBIT", b"bKGD", b"pHYs"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PREVIEW_NAMES = ("preview.png", "preview.jpg", "preview.jpeg",
                 "preview.webp", "preview.gif", "preview.bmp")

# A slug is what a directory is called: one path element, no control
# characters. Omarchy's own rule (omarchy-theme-install) allows `_ . +` after
# the first character, which is never `.` or `-`, so `.` and `..` cannot pass.
SLUG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._+-]*$")

# Characters that are useless in a wallpaper file name and dangerous on some
# filesystems. Everything else (spaces, unicode) stays.
_UNSAFE_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f<>\"'|:*?\\/]")


@dataclass(frozen=True)
class Roots:
    user_themes: Path        # ~/.config/omarchy/themes
    system_themes: Path      # $OMARCHY_PATH/themes (usually /usr/share/omarchy/themes)
    user_backgrounds: Path   # ~/.config/omarchy/backgrounds/<theme>/ (per-theme user wallpapers)
    state_current: Path      # ~/.local/state/omarchy/current
    # Freedesktop trash. Refuse deletion if unavailable.
    trash: Path | None = None


def default_roots() -> Roots:
    omarchy_path = Path(os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy")
    home = Path.home()
    return Roots(
        user_themes=home / ".config/omarchy/themes",
        system_themes=omarchy_path / "themes",
        user_backgrounds=home / ".config/omarchy/backgrounds",
        state_current=home / ".local/state/omarchy/current",
        trash=Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "Trash",
    )


def hidden_file() -> Path:
    return Path.home() / ".config/omarchy/theme-manager/hidden.json"


@dataclass(frozen=True)
class ThemeInfo:
    slug: str
    name: str
    path: Path
    scope: str            # "user" or "system"
    current: bool
    preview: str | None   # absolute path of the preview image, or None


@dataclass(frozen=True)
class WallpaperInfo:
    path: Path
    name: str
    source: str           # "user" (per-theme folder) or "theme" (shipped with the theme)
    deletable: bool
    hidden: bool = False
    # Why it cannot be deleted (shown in the menu); "" when it can.
    locked_reason: str = ""


# --- names -----------------------------------------------------------------

def display_name(slug: str) -> str:
    """Omarchy's own rule (omarchy-theme-list): capitalise the first letter
    of the slug and after every dash, then swap dashes for spaces.

    `japan-night` -> `Japan Night`, `retro-82` -> `Retro 82`.
    """
    def cap(match: re.Match) -> str:
        return match.group(1) + match.group(2).upper()
    return re.sub(r"(^|-)([a-z])", cap, slug).replace("-", " ")


def plain_text(text: str, limit: int = 300) -> str:
    """Text with no markup or control characters, for notifications.

    Browser pages and file names are untrusted: notification daemons render
    markup, so `<img src=...>` must never reach them.
    """
    text = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in str(text))
    return re.sub(r"[<>&]", "", text)[:limit]


# --- discovery ---------------------------------------------------------------

def current_theme(roots: Roots | None = None) -> str:
    roots = roots or default_roots()
    try:
        slug = read_small(roots.state_current / "theme.name").strip()
    except OSError:
        return ""
    return slug if SLUG_RE.match(slug) else ""


def preview_of(theme_dir: Path) -> str | None:
    """The first preview image of a theme, case-insensitively, like the switcher."""
    try:
        entries = {entry.name.lower(): entry for entry in theme_dir.iterdir()}
    except OSError:
        return None
    for name in PREVIEW_NAMES:
        entry = entries.get(name)
        if entry is not None and entry.is_file():
            return str(entry)
    return None


def discover_themes(roots: Roots | None = None) -> list[ThemeInfo]:
    """All themes, user and system. A user copy wins over a system one with
    the same slug (that is how `omarchy theme dir` and the switcher behave).
    """
    roots = roots or default_roots()
    current = current_theme(roots)
    found: dict[str, ThemeInfo] = {}
    for scope, base in (("user", roots.user_themes), ("system", roots.system_themes)):
        try:
            entries = sorted(base.iterdir(), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            slug = entry.name
            if not SLUG_RE.fullmatch(slug) or slug in found:
                continue
            if not entry.is_dir():   # follows symlinks; drops broken ones
                continue
            found[slug] = ThemeInfo(
                slug=slug,
                name=display_name(slug),
                path=entry,
                scope=scope,
                current=slug == current,
                preview=preview_of(entry),
            )
    return sorted(found.values(), key=lambda t: t.name.casefold())


HOOK_MARKER = "# theme-manager: keeps hidden wallpapers out of the theme just applied"


def settings_file() -> Path:
    return Path.home() / ".config/omarchy/theme-manager/settings.json"


SMALL_FILE_MAX = 4 * 1024 * 1024    # settings, state and config files we read


def read_small(path, limit: int = SMALL_FILE_MAX, errors: str = "strict") -> str:
    """Text of a small regular file (a link to one is fine, e.g. a dotfiles
    setup), opened without blocking and checked on the open file: a FIFO,
    device or a file over `limit` bytes raises OSError and is never waited on
    or read whole."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise OSError(f"not a small regular file: {path}")
        data = os.read(fd, limit + 1)
        while len(data) <= limit:
            more = os.read(fd, limit + 1 - len(data))
            if not more:
                break
            data += more
        if len(data) > limit:
            raise OSError(f"file too large: {path}")
        return data.decode("utf-8", errors)
    except UnicodeDecodeError as error:
        raise OSError(str(error)) from None
    finally:
        os.close(fd)


def _load_settings(path: Path) -> dict:
    try:
        data = json.loads(read_small(path))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_held_locks = threading.local()


def flock_within(fd: int, seconds: float) -> None:
    """An exclusive flock, waited for at most `seconds`: TimeoutError (an
    OSError) when another process keeps it longer, so no helper hangs."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(errno.ETIMEDOUT, "a lock stayed taken", str(fd)) from None
            time.sleep(0.05)


SETTINGS_LOCK_SECONDS = 10.0


@contextlib.contextmanager
def file_lock(path: Path):
    """An exclusive `flock` on `path` (created 0600, never through a link),
    across processes. A thread that already holds it may take it again
    (a restore holds the settings lock while it switches the sync, which
    writes settings.json too)."""
    held = getattr(_held_locks, "paths", None)
    if held is None:
        held = _held_locks.paths = set()
    key = str(path)
    if key in held:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        flock_within(fd, SETTINGS_LOCK_SECONDS)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
    finally:
        os.close(fd)


def settings_lock(path: Path | None = None):
    path = path or settings_file()
    return file_lock(path.with_name(path.name + ".lock"))


def _update_settings(path: Path, **values) -> None:
    """Read, change and write settings.json under its lock, so two writers
    (the popup, the bar helper, the theme-set hook, a restore) never lose a change."""
    with settings_lock(path):
        data = _load_settings(path)
        data.update(values)
        _atomic_write(path, json.dumps(data, indent=2) + "\n", mode=0o600)


def sync_enabled(path: Path | None = None) -> bool:
    path = path or settings_file()
    value = _load_settings(path).get("sync_omarchy")
    if isinstance(value, bool):
        return value
    # Installs from before the setting existed already carry our hook: keep them on.
    try:
        return HOOK_MARKER in read_small(theme_set_hook_file())
    except OSError:
        return False


def theme_set_hook_file() -> Path:
    return Path.home() / ".config/omarchy/hooks/theme-set.d/90-theme-manager"


def _keep_private(path: Path, mode: int) -> int:
    """Never loosen an existing file's permissions: a rewrite gets at most the
    bits the file already had (an owner-private 0600 file stays 0600)."""
    try:
        st = os.stat(path)   # a symlinked config counts with its target's mode
    except OSError:
        return mode
    if not stat.S_ISREG(st.st_mode):
        return mode
    return mode & st.st_mode & 0o777


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    mode = _keep_private(path, mode)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            mode = 0o644
    mode = _keep_private(path, mode)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- wallpapers ----------------------------------------------------------------

def _validate_slug(slug: str) -> str:
    slug = str(slug).strip()
    if not slug or slug in (".", "..") or not SLUG_RE.match(slug):
        raise ValueError(f"invalid theme slug: {slug!r}")
    return slug


def _sanitize_name(name: str) -> str:
    """A safe file name from untrusted input: one element, no control
    characters, no path separators, always an image extension or rejected."""
    name = Path(str(name)).name  # never a path
    if not name or name in (".", ".."):
        name = "image"
    name = _UNSAFE_NAME_CHARS.sub("_", name).strip().strip(".")
    if not name:
        name = "image"
    return name


def _is_image_name(name: str) -> bool:
    return Path(name).suffix.lower() in IMAGE_EXTS


def _unique_dest(roots: Roots, slug: str, name: str) -> Path:
    dest_dir = roots.user_backgrounds / slug
    if dest_dir.is_symlink():
        raise PermissionError(str(dest_dir))
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / name
    stem, ext = os.path.splitext(name)
    counter = 2
    while candidate.exists() or candidate.is_symlink():
        candidate = dest_dir / f"{stem}-{counter}{ext}"
        counter += 1
    return candidate


def _open_regular(path, flags):
    fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(str(path))
    return fd


def _copy_bounded(source: Path, dest: Path) -> None:
    """Byte-wise copy with a hard size cap; the partial file is removed on
    any violation, so a growing or crafted file cannot exhaust disk here."""
    total = 0
    # O_EXCL | O_NOFOLLOW: never write through a link planted at the target.
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, "wb") as dst, open(source, "rb", opener=_open_regular) as src:
            while chunk := src.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_BACKGROUND_BYTES:
                    raise ValueError(_("image too large (max 50 MiB)"))
                dst.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _require_sane_size(dest: Path) -> None:
    """Remove a just-stored image whose header declares a canvas too large to
    decode safely, and say why. A PNG first loses its text and other
    metadata chunks (rewritten in place, on our own copy)."""
    try:
        with open(dest, "rb") as handle:
            if handle.read(8) == PNG_SIGNATURE:
                handle.seek(0)
                data = handle.read(MAX_BACKGROUND_BYTES + 1)
                if len(data) > MAX_BACKGROUND_BYTES:
                    raise ValueError(_("image too large (max 50 MiB)"))
                clean = strip_png_metadata(data)
                if clean != data:
                    _replace_bytes(dest, clean)
    except (OSError, ValueError):
        dest.unlink(missing_ok=True)
        raise
    problem = image_size_problem(dest)
    if problem:
        dest.unlink(missing_ok=True)
        raise ValueError(problem)


def _replace_bytes(dest: Path, data: bytes) -> None:
    """Atomically replace our own stored file with `data`."""
    fd, tmp = tempfile.mkstemp(prefix=".tm-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def add_background_file(roots: Roots | None, slug: str, source: str | Path) -> Path:
    """Copy one image file into the theme's per-theme user background folder
    (`~/.config/omarchy/backgrounds/<slug>/`), which Omarchy merges with the
    theme's own backgrounds. Works for system themes, too."""
    roots = roots or default_roots()
    slug = _validate_slug(slug)
    source = Path(source)
    if not source.is_file():
        raise FileNotFoundError(f"not a file: {source}")
    if source.suffix.lower() in HEIF_EXTS:
        return _add_heif_file(roots, slug, source)
    if not _is_image_name(source.name):
        raise ValueError(_("not an image: {0}").format(source.name))
    if source.stat().st_size > MAX_BACKGROUND_BYTES:
        raise ValueError(_("image too large (max 50 MiB)"))
    dest = _unique_dest(roots, slug, _sanitize_name(source.name))
    _copy_bounded(source, dest)
    _require_sane_size(dest)   # checked on our copy, so the source cannot change after
    return dest


def _add_heif_file(roots: Roots, slug: str, source: Path) -> Path:
    """Convert a HEIC/HEIF photo to JPEG in a private temporary directory,
    then copy it in like any other image."""
    if source.stat().st_size > MAX_BACKGROUND_BYTES:
        raise ValueError(_("image too large (max 50 MiB)"))
    decoder = shutil.which("heif-dec")
    limiter = shutil.which("prlimit")
    if decoder is None or limiter is None:
        raise ValueError(_("HEIC photos need libheif (heif-dec) installed"))
    with tempfile.TemporaryDirectory(prefix="theme-manager-heif-") as tmp:
        # Work on a private copy, so the file checked is the file decoded.
        private = Path(tmp) / "source.heic"
        _copy_bounded(source, private)
        problem = heif_size_problem(private)
        if problem:
            raise ValueError(problem)
        converted = Path(tmp) / "image.jpg"
        # Declared sizes are checked above; prlimit is the backstop. --as caps
        # the decoder's memory (a 64 MP tiled photo needs about 1.3 GiB of
        # address space), --fsize every file it writes.
        _out, ok = read_bounded_output([limiter, f"--as={HEIF_DECODER_MAX_MEMORY}",
                                     f"--fsize={MAX_BACKGROUND_BYTES}", "--",
                                     decoder, "--quiet", "--quality", "92",
                                     str(private), str(converted)],
                                    max_bytes=65536, timeout=60.0)
        if not ok or not converted.is_file():
            raise ValueError(_("could not convert {0}").format(source.name))
        stem = _sanitize_name(source.stem) or "image"
        dest = _unique_dest(roots, slug, f"{stem}.jpg")
        _copy_bounded(converted, dest)
        _require_sane_size(dest)
    return dest


def add_background_bytes(roots: Roots | None, slug: str, data: bytes,
                         name: str = "image.png") -> Path:
    """Store image bytes (e.g. from the Wayland clipboard) the same way."""
    roots = roots or default_roots()
    slug = _validate_slug(slug)
    data = bytes(data)
    if not data:
        raise ValueError(_("empty image data"))
    if len(data) > MAX_BACKGROUND_BYTES:
        raise ValueError(_("image too large (max 50 MiB)"))
    name = _sanitize_name(name)
    if not _is_image_name(name):
        raise ValueError(_("not an image: {0}").format(name))
    if data[:8] == PNG_SIGNATURE:
        data = strip_png_metadata(data)
    check_image_size(data)
    dest = _unique_dest(roots, slug, name)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return dest


_MIME_EXTS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/x-bmp": ".bmp",
}


def extension_for_mime(mime: str) -> str | None:
    """File extension for a clipboard image type, or None if unsupported
    (e.g. SVG, which is not a wallpaper format)."""
    return _MIME_EXTS.get(str(mime).split(";", 1)[0].strip().lower())


HIDDEN_DIR = ".hidden"   # added wallpapers are hidden by moving them here

LOCK_SYSTEM = N_("Ships with a system theme (owned by root, restored by updates): hide it instead")
LOCK_GIT = N_("Part of a theme installed from git; deleting would break `omarchy theme update`: hide it instead")


def hidden_wallpapers_file() -> Path:
    return Path.home() / ".config/omarchy/theme-manager/hidden-wallpapers.json"


def load_hidden_wallpapers(path: Path | None = None) -> dict[str, set[str]]:
    """{theme slug: {file name, ...}} of shipped wallpapers hidden by the user."""
    path = path or hidden_wallpapers_file()
    try:
        data = json.loads(read_small(path))
    except (OSError, ValueError):
        return {}
    out: dict[str, set[str]] = {}
    if isinstance(data, dict):
        for slug, names in data.items():
            if isinstance(slug, str) and SLUG_RE.match(slug) and isinstance(names, list):
                clean = {n for n in names if isinstance(n, str) and n == _sanitize_name(n)}
                if clean:
                    out[slug] = clean
    return out


def save_hidden_wallpapers(hidden: dict[str, set[str]], path: Path | None = None) -> None:
    path = path or hidden_wallpapers_file()
    data = {slug: sorted(names) for slug, names in sorted(hidden.items()) if names}
    _atomic_write(path, json.dumps(data, indent=2) + "\n", mode=0o600)


def theme_from_git(theme_dir: Path) -> bool:
    """Omarchy's own rule (omarchy-theme-set): a real directory with .git."""
    return not theme_dir.is_symlink() and (theme_dir / ".git").is_dir()


def _theme_sources(roots: Roots, theme: ThemeInfo) -> list[tuple[Path, str]]:
    """Directories whose backgrounds Omarchy merges for a theme, highest
    priority first, with the lock reason for files in each ("" = deletable).
    `omarchy theme set` copies the system theme, then overlays the user one."""
    sources = []
    user_dir = roots.user_themes / theme.slug
    if user_dir.is_dir() and user_dir.resolve().is_relative_to(roots.user_themes.resolve()):
        sources.append((user_dir / "backgrounds", _(LOCK_GIT) if theme_from_git(user_dir) else ""))
    system_dir = roots.system_themes / theme.slug
    if system_dir.is_dir() and system_dir.resolve().is_relative_to(roots.system_themes.resolve()):
        sources.append((system_dir / "backgrounds", _(LOCK_SYSTEM)))
    return sources


def _images(directory: Path) -> list[Path]:
    if directory.is_symlink():
        return []
    try:
        entries = sorted(directory.iterdir(), key=lambda e: e.name.casefold())
    except OSError:
        return []
    return [e for e in entries if not e.is_symlink() and e.is_file() and e.suffix.lower() in IMAGE_EXTS
            and e.name.isprintable()]


def list_backgrounds(roots: Roots | None, theme: ThemeInfo,
                     hidden: dict[str, set[str]] | None = None) -> list[WallpaperInfo]:
    """The wallpaper set Omarchy shows for a theme, plus the hidden ones
    (marked). A user file with the same name as a shipped one shadows it."""
    roots = roots or default_roots()
    hidden_names = (load_hidden_wallpapers() if hidden is None else hidden).get(theme.slug, set())
    merged: dict[str, WallpaperInfo] = {}
    added = roots.user_backgrounds / _validate_slug(theme.slug)
    if added.is_symlink():
        raise PermissionError(str(added))
    for entry in _images(added):
        merged[entry.name.casefold()] = WallpaperInfo(entry, entry.name, "user", True)
    for entry in _images(added / HIDDEN_DIR):
        merged.setdefault(entry.name.casefold(),
                          WallpaperInfo(entry, entry.name, "user", True, hidden=True))
    for directory, lock in _theme_sources(roots, theme):
        for entry in _images(directory):
            merged.setdefault(entry.name.casefold(), WallpaperInfo(
                entry, entry.name, "theme", not lock,
                hidden=entry.name in hidden_names, locked_reason=lock))
    return sorted(merged.values(), key=lambda w: w.name.casefold())


def set_wallpaper_hidden(roots: Roots | None, theme: ThemeInfo,
                         wallpaper: WallpaperInfo, hide: bool) -> None:
    """Hide or unhide one wallpaper, for Omarchy's pickers too.

    Added wallpapers move into `<backgrounds>/<slug>/.hidden/`, which Omarchy
    does not scan. Shipped ones are recorded in hidden-wallpapers.json and
    left untouched (they may be root-owned); `sync_current_theme()` keeps them
    out of the copy Omarchy reads. The last visible wallpaper cannot be hidden:
    Omarchy would have no background for the theme."""
    roots = roots or default_roots()
    slug = _validate_slug(theme.slug)
    if hide and wallpaper.hidden == hide:
        return
    if hide:
        visible = [w for w in list_backgrounds(roots, theme) if not w.hidden]
        if len(visible) <= 1:
            raise ValueError(_("this is the theme's last visible wallpaper"))
    if wallpaper.source == "user":
        base = (roots.user_backgrounds / slug).resolve()
        src = Path(wallpaper.path)
        if src.is_symlink() or not src.parent.resolve().is_relative_to(base):
            raise PermissionError(_("not one of your added wallpapers"))
        dest_dir = base / HIDDEN_DIR if hide else base
        if dest_dir.is_symlink():
            raise PermissionError(str(dest_dir))
        dest_dir.mkdir(mode=0o700, exist_ok=True)
        dest = dest_dir / _sanitize_name(src.name)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(_("{0} already exists there").format(dest.name))
        os.rename(src, dest)
        return
    hidden = load_hidden_wallpapers()
    names = hidden.setdefault(slug, set())
    (names.add if hide else names.discard)(wallpaper.name)
    save_hidden_wallpapers(hidden)


def staged_backgrounds(roots: Roots) -> Path:
    """Omarchy's per-user copy of the current theme's backgrounds."""
    return roots.state_current / "theme" / "backgrounds"


def sync_current_theme(roots: Roots | None = None,
                       set_background=None, hidden_override: dict | None = None) -> list[str]:
    """Make Omarchy's copy of the *current* theme match the hidden list:
    remove hidden wallpapers from it, restore unhidden ones, and move the
    desktop off a hidden wallpaper. Returns the names removed.

    Safe by construction: only regular files directly inside the staging
    directory (a real, user-owned directory Omarchy rebuilds on every theme
    switch) are removed or created; originals are never touched."""
    roots = roots or default_roots()
    slug = current_theme(roots)
    staged = staged_backgrounds(roots)
    if not slug or staged.parent.is_symlink() or staged.is_symlink() or not staged.is_dir() or staged.stat().st_uid != os.getuid():
        return []
    hidden = (load_hidden_wallpapers() if hidden_override is None else hidden_override).get(slug, set())
    removed = []
    for entry in _images(staged):
        if entry.name in hidden and not entry.is_symlink():
            entry.unlink()
            removed.append(entry.name)
    theme = next((t for t in discover_themes(roots) if t.slug == slug), None)
    if theme is not None:
        present = {e.name for e in _images(staged)}
        # Lowest priority first, so the user theme's file wins like in Omarchy.
        for directory, _lock in reversed(_theme_sources(roots, theme)):
            for entry in _images(directory):
                if entry.name not in hidden and entry.name not in present:
                    dest = staged / entry.name
                    if not dest.exists() and not dest.is_symlink():
                        _copy_bounded(entry, dest)
    _leave_hidden_background(roots, slug, staged, set_background)
    return removed


def _leave_hidden_background(roots: Roots, slug: str, staged: Path, set_background) -> None:
    link = roots.state_current / "background"
    try:
        target = Path(os.readlink(link))
    except OSError:
        return
    if target.exists():
        return
    # Like omarchy-theme-bg-next: added wallpapers and the theme copy, sorted.
    candidates = sorted([*_images(roots.user_backgrounds / slug), *_images(staged)], key=str)
    if candidates:
        (set_background or set_desktop_background)(candidates[0])


def set_desktop_background(path: Path) -> bool:
    """Through Omarchy's own command (argv, no shell). The shell decodes the
    image, so it gets the same checks as a preview."""
    if image_size_problem(path):
        return False
    _, ok = read_bounded_output(["omarchy-theme-bg-set", str(path)], max_bytes=65536, timeout=10.0)
    return ok


def show_background(path: Path) -> bool:
    """Show an image on the desktop for a moment (a preview) without making
    it the background: Omarchy's background link is left alone, so
    `restore_background()` brings the real one back. Images that declare
    a huge canvas are refused: the shell would decode them in full."""
    if image_size_problem(path):
        return False
    _, ok = read_bounded_output(["omarchy-shell", "-q", "background", "set", str(path)],
                                max_bytes=65536, timeout=5.0)
    return ok


def restore_background(roots: Roots | None = None) -> bool:
    """Back from a preview to the background Omarchy's link points at."""
    roots = roots or default_roots()
    try:
        target = (roots.state_current / "background").resolve(strict=True)
    except OSError:
        return False
    return show_background(target)


def remove_wallpaper(roots: Roots | None, path: str | Path,
                     receipt: list | None = None) -> Path:
    """Delete one wallpaper file: into the trash when `roots.trash` is set
    (the TrashReceipt is appended to `receipt`, for undo).

    Allowed only inside `~/.config/omarchy/backgrounds/<slug>/` or a *user*
    theme's `backgrounds/` directory; system theme wallpapers are refused.
    Symlinks are refused.
    """
    roots = roots or default_roots()
    target = Path(path)
    if target.is_symlink() or target.is_dir():
        raise PermissionError(_("refusing to remove a directory"))
    if not target.exists() and not target.is_symlink():
        raise FileNotFoundError(str(target))

    try:
        parent_real = target.parent.resolve()
    except OSError as error:
        raise PermissionError(_("cannot resolve the wallpaper path")) from error

    user_bg = roots.user_backgrounds.resolve()
    if parent_real.is_relative_to(user_bg):
        _discard(roots, target, receipt)
        return target

    user_themes = roots.user_themes.resolve()
    if parent_real.is_relative_to(user_themes):
        parts = parent_real.relative_to(user_themes).parts
        if len(parts) >= 2 and parts[1] == "backgrounds":
            if theme_from_git(user_themes / parts[0]):
                raise PermissionError(_(LOCK_GIT))
            _discard(roots, target, receipt)
            return target

    raise PermissionError(_(LOCK_SYSTEM))


# --- trash ---------------------------------------------------------------------
#
# Deletes go to the freedesktop trash (the same one the file manager uses), so
# a wallpaper or theme deleted by mistake can be restored: right away with
# Undo in the popup, later from the file manager's trash.

@dataclass(frozen=True)
class TrashReceipt:
    original: Path   # where the file or folder was
    trashed: Path    # where it is now (Trash/files/<name>)
    info: Path       # its Trash/info/<name>.trashinfo


def _private_trash_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise PermissionError(f"{path} is not a private trash directory")
    return path


def move_to_trash(trash: Path, target: Path) -> TrashReceipt:
    """Move `target` (a file, or a directory as a whole) into the trash
    following the freedesktop.org spec: the .trashinfo is claimed first with
    O_EXCL, then the item is renamed next to it. Raises OSError (EXDEV) when
    the trash is on another filesystem; nothing is moved then."""
    files = _private_trash_dir(trash / "files")
    info_dir = _private_trash_dir(trash / "info")
    original = Path(os.path.abspath(target))
    base = _sanitize_name(original.name) or "item"
    stem, dot, ext = base.partition(".") if not original.is_dir() else (base, "", "")
    for n in range(1, 1000):
        name = base if n == 1 else f"{stem}.{n}{dot}{ext}"
        info = info_dir / f"{name}.trashinfo"
        try:
            fd = os.open(info, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            continue
        dest = files / name
        if dest.exists() or dest.is_symlink():
            os.close(fd)
            info.unlink(missing_ok=True)
            continue
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write("[Trash Info]\n"
                             f"Path={urllib.parse.quote(str(original))}\n"
                             f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
            os.rename(original, dest)
        except BaseException:
            info.unlink(missing_ok=True)
            raise
        return TrashReceipt(original, dest, info)
    raise OSError(_("the trash has too many items with this name"))


def restore_from_trash(receipt: TrashReceipt) -> Path:
    """Undo move_to_trash: the item goes back where it was, if that place
    is still free."""
    if receipt.original.exists() or receipt.original.is_symlink():
        raise FileExistsError(_("{0} exists again; restore it from the trash by hand").format(receipt.original.name))
    if not receipt.trashed.exists() and not receipt.trashed.is_symlink():
        raise FileNotFoundError(_("{0} is no longer in the trash").format(receipt.trashed.name))
    receipt.original.parent.mkdir(parents=True, exist_ok=True)
    os.rename(receipt.trashed, receipt.original)
    receipt.info.unlink(missing_ok=True)
    return receipt.original


def _discard(roots: Roots, target: Path, receipt: list | None) -> None:
    # Keep deletion reversible even when the trash is on another filesystem.
    if roots.trash is None or target.is_symlink():
        raise PermissionError(str(target))
    done = move_to_trash(roots.trash, target)
    if receipt is not None:
        receipt.append(done)


# --- bounded subprocess ----------------------------------------------------------

def read_bounded_output(argv: list[str], max_bytes: int = MAX_COMMAND_OUTPUT_BYTES,
                        timeout: float = 10.0, env: dict | None = None,
                        own_group: bool = False) -> tuple[bytes, bool]:
    """Run argv (no shell) and read stdout with a hard byte cap and deadline.

    Returns ``(output, ok)``; ``ok`` is True only when the command exited 0
    without exceeding the cap or the timeout. A hostile or misbehaving
    command can therefore never exhaust memory or hang the popup.
    """
    try:
        proc = subprocess.Popen(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=own_group)
    except (OSError, ValueError):
        return b"", False

    def stop():
        # own_group: the whole group while the leader is not reaped yet (its pid, the group id,
        # cannot belong to anyone else then); else the program alone.
        if own_group:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                return
            except OSError:
                pass
        proc.kill()

    chunks: list[bytes] = []
    total = 0
    truncated = False
    read_error = False

    def reader() -> None:
        nonlocal total, truncated, read_error
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    truncated = True
                    break
                chunks.append(chunk)
        except (OSError, ValueError):
            read_error = True

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        stop()
        thread.join(2.0)
        truncated = True
    elif truncated:
        stop()        # over the cap: don't wait for a writer blocked on a full pipe
    try:
        returncode = proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        stop()
        returncode = proc.wait()
    ok = returncode == 0 and not truncated and not read_error
    if not thread.is_alive():
        proc.stdout.close()
    return b"".join(chunks)[:max_bytes], ok


def fetch_https(url: str, max_bytes: int, timeout: float = 15.0) -> bytes | None:
    """GET through curl: HTTPS only, no redirects, size- and time-bounded.
    Callers decide which URLs are allowed; this never follows one elsewhere."""
    if not url.startswith("https://"):
        raise ValueError(f"not an https URL: {url!r}")
    data, ok = read_bounded_output(
        ["curl", "--disable", "--silent", "--fail", "--proto", "=https", "--max-redirs", "0",
         "--max-time", str(int(timeout)), "--max-filesize", str(max_bytes), "--", url],
        max_bytes=max_bytes, timeout=timeout + 2)
    return data if ok and data else None


def is_image_data(data: bytes) -> bool:
    """WebP, PNG or JPEG by magic bytes."""
    return (data[:4] == b"RIFF" and data[8:12] == b"WEBP") or data[:8] == b"\x89PNG\r\n\x1a\n" \
        or data[:3] == b"\xff\xd8\xff"


def image_extension(data: bytes) -> str | None:
    """Wallpaper file extension for image bytes by magic, else None."""
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:2] == b"BM":
        return ".bmp"
    return None


def _image_header_size(handle) -> tuple[int, int, int] | None:
    """``(width, height, frames)`` from an image header, reading only header
    and chunk/segment lengths, never pixel data. None if the format is not
    one we show or the header is malformed."""
    head = handle.read(32)
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        if head[12:16] != b"IHDR":
            return None
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big"), 1
    if head[:3] == b"\xff\xd8\xff":
        return _jpeg_size(handle)
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return _gif_size(handle, head)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return _webp_size(handle)
    if head[:2] == b"BM" and len(head) >= 26:
        if int.from_bytes(head[14:18], "little") == 12:   # OS/2 core header
            return int.from_bytes(head[18:20], "little"), int.from_bytes(head[20:22], "little"), 1
        width = int.from_bytes(head[18:22], "little", signed=True)
        height = int.from_bytes(head[22:26], "little", signed=True)
        return abs(width), abs(height), 1   # negative height = top-down rows
    return None


def _jpeg_size(handle) -> tuple[int, int, int] | None:
    handle.seek(2)
    for _ in range(10000):   # segments are walked by length, never scanned
        byte = handle.read(1)
        if byte != b"\xff":
            return None
        marker = handle.read(1)
        while marker == b"\xff":   # fill bytes
            marker = handle.read(1)
        if not marker:
            return None
        code = marker[0]
        if code == 0x01 or 0xD0 <= code <= 0xD7:   # no length field
            continue
        if code in (0xD9, 0xDA):   # end of image / start of scan before any frame header
            return None
        length = int.from_bytes(handle.read(2), "big")
        if length < 2:
            return None
        if 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
            data = handle.read(5)
            if len(data) < 5:
                return None
            return int.from_bytes(data[3:5], "big"), int.from_bytes(data[1:3], "big"), 1
        handle.seek(length - 2, io.SEEK_CUR)
    return None


def _gif_size(handle, head: bytes) -> tuple[int, int, int] | None:
    """Canvas size and frame count. Frames are counted by walking block
    lengths; a frame larger than the canvas grows the reported size."""
    width = int.from_bytes(head[6:8], "little")
    height = int.from_bytes(head[8:10], "little")
    pos = 13
    if head[10] & 0x80:
        pos += 3 << ((head[10] & 0x07) + 1)
    handle.seek(pos)
    frames = 0

    def skip_sub_blocks() -> bool:
        while True:
            size = handle.read(1)
            if not size:
                return False
            if size[0] == 0:
                return True
            handle.seek(size[0], io.SEEK_CUR)

    while True:
        block = handle.read(1)
        if block == b"\x2c":   # image descriptor
            desc = handle.read(9)
            if len(desc) < 9:
                break
            frames += 1
            width = max(width, int.from_bytes(desc[0:2], "little") + int.from_bytes(desc[4:6], "little"))
            height = max(height, int.from_bytes(desc[2:4], "little") + int.from_bytes(desc[6:8], "little"))
            if desc[8] & 0x80:
                handle.seek(3 << ((desc[8] & 0x07) + 1), io.SEEK_CUR)
            handle.read(1)   # LZW minimum code size
            if not skip_sub_blocks():
                break
            if width * height * frames > MAX_IMAGE_PIXELS:
                break   # already over budget, no need to walk the rest
        elif block == b"\x21":   # extension
            handle.read(1)
            if not skip_sub_blocks():
                break
        else:   # trailer, EOF or garbage
            break
    return (width, height, frames) if frames else None


def _webp_size(handle) -> tuple[int, int, int] | None:
    handle.seek(12)
    size = None
    frames = 0
    for _ in range(100000):
        header = handle.read(8)
        if len(header) < 8:
            break
        kind, length = header[:4], int.from_bytes(header[4:8], "little")
        data = handle.read(min(length, 10))
        if kind == b"VP8X" and len(data) >= 10:
            size = (1 + int.from_bytes(data[4:7], "little"), 1 + int.from_bytes(data[7:10], "little"))
        elif kind == b"VP8 " and len(data) >= 10 and size is None:
            size = (int.from_bytes(data[6:8], "little") & 0x3FFF,
                    int.from_bytes(data[8:10], "little") & 0x3FFF)
        elif kind == b"VP8L" and len(data) >= 5 and size is None:
            bits = int.from_bytes(data[1:5], "little")
            size = (1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF))
        elif kind == b"ANMF":
            frames += 1
            if size and size[0] * size[1] * frames > MAX_IMAGE_PIXELS:
                break
        handle.seek(length + (length & 1) - len(data), io.SEEK_CUR)
    return (size[0], size[1], max(frames, 1)) if size else None


HEIF_MAX_META_BYTES = 4 * 1024 * 1024      # the 'meta' box holds item info, not pixels


def _bmff_boxes(data: bytes, start: int = 0, end: int | None = None):
    """``(type, payload_start, payload_end)`` for each ISO-BMFF box in
    data[start:end]; stops at the first malformed length."""
    end = len(data) if end is None else end
    pos = start
    for _ in range(10000):
        if pos + 8 > end:
            return
        size = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > end:
                return
            size, header = int.from_bytes(data[pos + 8:pos + 16], "big"), 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos + header, pos + size
        pos += size


def _heif_meta(handle) -> bytes | None:
    """The top-level 'meta' box payload, read with a size cap."""
    handle.seek(0)
    for _ in range(64):
        header = handle.read(8)
        if len(header) < 8:
            return None
        size, kind = int.from_bytes(header[:4], "big"), header[4:8]
        offset = 8
        if size == 1:
            size, offset = int.from_bytes(handle.read(8), "big"), 16
        if kind == b"meta":
            if not offset < size <= HEIF_MAX_META_BYTES + offset:
                return None
            data = handle.read(size - offset)
            return data if len(data) == size - offset else None
        if size < offset:   # size 0 ("to end of file") or malformed, before any meta
            return None
        handle.seek(size - offset, io.SEEK_CUR)
    return None


def heif_size_problem(path) -> str | None:
    """Why a HEIC/HEIF file must not be handed to the decoder, or None.

    Reads only the 'meta' box: every image spatial extent ('ispe') and the
    output canvas of every grid item (from 'idat' or the file via 'iloc').
    The largest one must fit the decoded-image budget, so a small file
    declaring a huge (tiled) canvas never reaches libheif. Overlay canvases
    are not supported and are refused."""
    try:
        with open(path, "rb") as handle:
            meta = _heif_meta(handle)
            if meta is None or len(meta) < 4:
                return _("not a readable HEIC/HEIF photo")
            boxes = {}
            for kind, a, b in _bmff_boxes(meta, 4):   # meta is a FullBox
                boxes.setdefault(kind, (a, b))
            sizes = []
            if b"iprp" in boxes:
                for kind, a, b in _bmff_boxes(meta, *boxes[b"iprp"]):
                    if kind == b"ipco":
                        for prop, pa, pb in _bmff_boxes(meta, a, b):
                            if prop == b"ispe" and pb - pa >= 12:
                                sizes.append((int.from_bytes(meta[pa + 4:pa + 8], "big"),
                                              int.from_bytes(meta[pa + 8:pa + 12], "big")))
            if not sizes:
                return _("HEIC/HEIF photo declares no image size")
            types = _heif_item_types(meta, boxes.get(b"iinf"))
            if b"iovl" in types.values():
                return _("HEIC/HEIF overlay images are not supported")
            grids = [item for item, kind in types.items() if kind == b"grid"]
            if grids:
                for item, data in _heif_item_data(handle, meta, boxes, grids).items():
                    if data is None or len(data) < 8:
                        return _("unreadable HEIC/HEIF grid")
                    if data[1] & 1:   # 32-bit output size
                        if len(data) < 12:
                            return _("unreadable HEIC/HEIF grid")
                        sizes.append((int.from_bytes(data[4:8], "big"), int.from_bytes(data[8:12], "big")))
                    else:
                        sizes.append((int.from_bytes(data[4:6], "big"), int.from_bytes(data[6:8], "big")))
    except (OSError, ValueError, IndexError):
        return _("not a readable HEIC/HEIF photo")
    for width, height in sizes:
        if not width or not height:
            return _("image has no size")
        if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
            return _("image too large to convert ({0}×{1})").format(width, height)
    return None


def _heif_item_types(meta: bytes, iinf) -> dict[int, bytes]:
    """item ID → item type from 'iinf' (infe version 2/3 entries)."""
    types = {}
    if iinf is None:
        return types
    a, b = iinf
    version = meta[a]
    first = a + 4 + (2 if version == 0 else 4)   # FullBox header + entry count
    for kind, ea, eb in _bmff_boxes(meta, first, b):
        if kind != b"infe" or eb - ea < 4:
            continue
        infe_version = meta[ea]
        if infe_version == 2 and eb - ea >= 12:
            types[int.from_bytes(meta[ea + 4:ea + 6], "big")] = meta[ea + 8:ea + 12]
        elif infe_version == 3 and eb - ea >= 14:
            types[int.from_bytes(meta[ea + 4:ea + 8], "big")] = meta[ea + 10:ea + 14]
    return types


def _heif_item_data(handle, meta: bytes, boxes: dict, items: list[int]) -> dict[int, bytes | None]:
    """The first 12 bytes of each item's data, located through 'iloc'."""
    out = {item: None for item in items}
    if b"iloc" not in boxes:
        return out
    a, b = boxes[b"iloc"]
    version = meta[a]
    pos = a + 4
    offset_size, length_size = meta[pos] >> 4, meta[pos] & 15
    base_size, index_size = meta[pos + 1] >> 4, (meta[pos + 1] & 15) if version in (1, 2) else 0
    pos += 2

    def take(n: int) -> int:
        nonlocal pos
        if pos + n > b:
            raise ValueError(_("truncated iloc"))
        value = int.from_bytes(meta[pos:pos + n], "big")
        pos += n
        return value

    count = take(2 if version < 2 else 4)
    idat = boxes.get(b"idat")
    for _n in range(min(count, 65535)):
        item = take(2 if version < 2 else 4)
        method = take(2) & 15 if version in (1, 2) else 0
        take(2)   # data reference index
        base = take(base_size)
        extents = take(2)
        first = None
        for e in range(extents):
            if index_size:
                take(index_size)
            extent_offset = take(offset_size)
            take(length_size)
            if e == 0:
                first = base + extent_offset
        if item not in out or first is None:
            continue
        if method == 1 and idat is not None:      # inside the meta box
            start = idat[0] + first
            out[item] = meta[start:min(start + 12, idat[1])]
        elif method == 0:                          # file offset
            handle.seek(first)
            out[item] = handle.read(12)
    return out


def _png_chunks(data: bytes):
    """``(type, start, end)`` of each PNG chunk (end includes the CRC), up to
    and including IEND. Raises ValueError for a damaged chunk list."""
    pos, count = 8, 0
    while True:
        count += 1
        if count > PNG_MAX_CHUNKS or pos + 8 > len(data):
            raise ValueError(_("damaged PNG"))
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = bytes(data[pos + 4:pos + 8])
        end = pos + 12 + length
        if length > 0x7FFFFFFF or end > len(data):
            raise ValueError(_("damaged PNG"))
        yield kind, pos, end
        if kind == b"IEND":
            return
        pos = end


def _png_metadata_problem(handle) -> str | None:
    """Why a PNG's metadata chunks must not reach a decoder, or None. Walks
    chunk headers by length (seeking past the data); reads only the two
    bytes that say whether an iTXt chunk is compressed."""
    handle.seek(8)
    texts = compressed = chunks = 0
    while True:
        chunks += 1
        if chunks > PNG_MAX_CHUNKS:
            return _("PNG has too many chunks")
        head = handle.read(8)
        if len(head) < 8:
            return _("damaged PNG")
        length, kind = int.from_bytes(head[:4], "big"), head[4:]
        if length > 0x7FFFFFFF:
            return _("damaged PNG")
        start = handle.tell()
        if kind in (b"tEXt", b"zTXt", b"iTXt"):
            texts += 1
            if kind == b"zTXt":
                compressed += length
            elif kind == b"iTXt":
                keyword = handle.read(min(length, 81))
                nul = keyword.find(b"\x00")
                if nul >= 0 and nul + 1 < len(keyword) and keyword[nul + 1] == 1:
                    compressed += length
        elif kind == b"iCCP":
            compressed += length
        if texts > PNG_MAX_TEXT_CHUNKS:
            return _("PNG has too many text chunks")
        if compressed > PNG_MAX_COMPRESSED_METADATA:
            return _("PNG has too much compressed metadata")
        if kind == b"IEND":
            return None
        handle.seek(start + length + 4)


def strip_png_metadata(data: bytes) -> bytes:
    """The PNG with only pixel, palette and colour chunks (`PNG_KEEP_CHUNKS`,
    at most one small iCCP); text, EXIF and unknown chunks are dropped, as is
    anything after IEND. Pixels are copied byte for byte, never decoded."""
    data = bytes(data)
    if data[:8] != PNG_SIGNATURE:
        raise ValueError(_("not a PNG"))
    out = [PNG_SIGNATURE]
    have_iccp = False
    for kind, start, end in _png_chunks(data):
        if kind not in PNG_KEEP_CHUNKS:
            continue
        if kind == b"iCCP":
            if have_iccp or end - start - 12 > PNG_MAX_COMPRESSED_METADATA:
                continue
            have_iccp = True
        out.append(data[start:end])
    return b"".join(out)


def image_size_problem(source) -> str | None:
    """Why an image must not be decoded, or None if its header declares a
    sane size (and, for a PNG, its metadata chunks are within budget).
    ``source`` is a path or image bytes. Only headers and block lengths are
    read, so this is cheap even for a crafted file."""
    try:
        if isinstance(source, (bytes, bytearray, memoryview)):
            handle = io.BytesIO(bytes(source))
            size = _image_header_size(handle)
            meta = _png_metadata_problem(handle) if size and bytes(source[:8]) == PNG_SIGNATURE else None
        else:
            # A regular file only, opened without blocking: a FIFO or device named as an
            # image (in a store, a backup, a launcher) is refused, never waited on.
            fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                return _("unreadable image")
            with os.fdopen(fd, "rb") as handle:
                size = _image_header_size(handle)
                handle.seek(0)
                png = handle.read(8) == PNG_SIGNATURE
                meta = _png_metadata_problem(handle) if size and png else None
    except (OSError, ValueError):
        return _("unreadable image")
    if meta:
        return meta
    if size is None:
        return _("not a supported image (JPG, PNG, WebP, GIF, BMP)")
    width, height, frames = size
    if not width or not height:
        return _("image has no size")
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height * frames > MAX_IMAGE_PIXELS:
        if frames > 1:
            return _("image too large to show ({0}×{1} × {2} frames)").format(width, height, frames)
        return _("image too large to show ({0}×{1})").format(width, height)
    return None


def check_image_size(source) -> None:
    """Raise ValueError if ``source`` (path or bytes) is not safe to decode."""
    problem = image_size_problem(source)
    if problem:
        raise ValueError(problem)


EXIF_WALK_LIMIT = 65536   # markers/chunks walked per image; real files have a few dozen


def _cut(data: bytes, drops: list[tuple[int, int]]) -> bytes | None:
    """``data`` without the byte ranges in ``drops`` (sorted, disjoint), or
    None when there is nothing to drop."""
    if not drops:
        return None
    out, pos = bytearray(), 0
    for start, end in drops:
        out += data[pos:start]
        pos = end
    out += data[pos:]
    return bytes(out)


def _without_jpeg_exif(data: bytes) -> bytes | None:
    """The JPEG without its APP1 Exif segments (also those between the scans
    of a progressive JPEG), or None if it has none. Raises ValueError on a
    malformed segment list or more than EXIF_WALK_LIMIT markers: such a file
    is not decoded at all, so an Exif segment before the damage can never
    reach glycin. Only the ranges to drop are kept, never one object per
    marker."""
    drops, pos, steps = [], 2, 0
    while pos < len(data):
        steps += 1
        if steps > EXIF_WALK_LIMIT or len(drops) > 64:
            raise ValueError("too many JPEG markers")
        if data[pos] != 0xFF:
            # Entropy-coded data after a start of scan: up to the next marker
            # (0xFF00 is a stuffed byte, 0xFFD0-D7 restart markers).
            nxt = pos
            while True:
                nxt = data.find(b"\xff", nxt)
                if nxt < 0 or nxt + 1 >= len(data):
                    raise ValueError("JPEG ends inside a scan")
                if data[nxt + 1] == 0x00 or 0xD0 <= data[nxt + 1] <= 0xD7:
                    nxt += 2
                    continue
                break
            pos = nxt
            continue
        if pos + 1 >= len(data):
            raise ValueError("JPEG ends inside a marker")
        code = data[pos + 1]
        if code == 0xFF:   # fill byte
            pos += 1
            continue
        if code == 0x01 or 0xD0 <= code <= 0xD7:
            pos += 2
            continue
        if code == 0xD9:   # end of image: anything after it is not parsed
            if drops:
                drops.append((pos + 2, len(data)))
            break
        if pos + 4 > len(data):
            raise ValueError("JPEG ends inside a segment header")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise ValueError("JPEG segment runs past the end")
        if code == 0xE1 and data[pos + 4:pos + 10] == b"Exif\0\0":
            drops.append((pos, end))
        pos = end
    return _cut(data, drops)


def _without_png_exif(data: bytes) -> bytes | None:
    """The PNG without its eXIf chunks, or None if it has none. Raises
    ValueError when a chunk runs past the end of the file or there are more
    than EXIF_WALK_LIMIT chunks."""
    drops, pos, steps = [], 8, 0
    while pos < len(data):
        steps += 1
        if steps > EXIF_WALK_LIMIT:
            raise ValueError("too many PNG chunks")
        if pos + 12 > len(data):
            raise ValueError("PNG ends inside a chunk header")
        end = pos + 12 + int.from_bytes(data[pos:pos + 4], "big")
        if end > len(data):
            raise ValueError("PNG chunk runs past the end")
        kind = data[pos + 4:pos + 8]
        if kind == b"eXIf":
            drops.append((pos, end))
        pos = end
        if kind == b"IEND":
            break
    return _cut(data, drops)


def _without_webp_exif(data: bytes) -> bytes | None:
    """The WebP without its EXIF chunks (and the VP8X 'has EXIF' flag), or
    None if it has none. Raises ValueError when the file ends before its
    declared RIFF size, a chunk runs past it, or there are more than
    EXIF_WALK_LIMIT chunks. Bytes after the RIFF are no chunks."""
    limit = 8 + int.from_bytes(data[4:8], "little")
    if limit > len(data):
        raise ValueError("WebP ends before its declared size")
    drops, pos, steps, vp8x = [], 12, 0, None
    while pos < limit:
        steps += 1
        if steps > EXIF_WALK_LIMIT:
            raise ValueError("too many WebP chunks")
        if pos + 8 > limit:
            raise ValueError("WebP ends inside a chunk header")
        length = int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + length + (length & 1)
        if end > limit:
            raise ValueError("WebP chunk runs past the end")
        kind = data[pos:pos + 4]
        if kind == b"EXIF":
            drops.append((pos, end))
        elif kind == b"VP8X" and length >= 1 and vp8x is None:
            vp8x = pos + 8
        pos = end
    if not drops:
        return None
    body = bytearray(_cut(data[:limit], drops))
    if vp8x is not None:
        removed = sum(end - start for start, end in drops if start < vp8x)
        body[vp8x - removed] &= ~0x08 & 0xFF
    body[4:8] = (len(body) - 8).to_bytes(4, "little")
    return bytes(body)


def without_exif(data: bytes) -> bytes | None:
    """``data`` with its EXIF block removed, or None if it carries none (or
    is not a JPEG, PNG or WebP). Raises ValueError on a JPEG, PNG or WebP
    whose structure cannot be walked to the end.

    glycin (gdk-pixbuf's image loader since 2.44) parses EXIF inside the
    calling process to read the orientation, and glycin 2.2.3 panics, i.e.
    aborts the whole popup, on some cameras' EXIF ("range start index …
    out of range"). The previews never use the orientation, so they are
    decoded without it."""
    if data[:3] == b"\xff\xd8\xff":
        return _without_jpeg_exif(data)
    if data[:8] == PNG_SIGNATURE:
        return _without_png_exif(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _without_webp_exif(data)
    return None


def read_image_bytes(path) -> bytes | None:
    """The bytes of the regular file ``path`` (at most MAX_BACKGROUND_BYTES),
    read through one descriptor opened without blocking, or None. Checking
    and decoding these same bytes leaves no window for the file to be
    swapped (for a bigger image, a FIFO or one with EXIF) in between."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except (OSError, TypeError, ValueError):
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks, size = [], 0
        while size <= MAX_BACKGROUND_BYTES:
            chunk = os.read(fd, min(1 << 20, MAX_BACKGROUND_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    return None if size > MAX_BACKGROUND_BYTES else b"".join(chunks)


def scaled_pixbuf(path, width: int, height: int):
    """``path`` decoded to fit width×height (aspect kept), or None if it is
    unsafe or cannot be decoded. The file is read once; its header is
    checked on those bytes (GTK's loaders allocate the declared canvas
    before scaling), an EXIF block is removed before glycin sees it (see
    ``without_exif``), and exactly the checked bytes are decoded."""
    data = read_image_bytes(path)
    if data is None or image_size_problem(data):
        return None
    try:
        data = without_exif(data) or data
    except ValueError:
        return None   # malformed: never handed to glycin with its EXIF
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    loader = GdkPixbuf.PixbufLoader()

    expected = _image_header_size(io.BytesIO(data))
    agreed = []

    def fit(_loader, w, h):
        agreed.append(bool(expected and (w, h) == expected[:2]))
        if not agreed[-1]:
            _loader.set_size(1, 1)
        elif w > 0 and h > 0:
            scale = min(width / w, height / h)
            _loader.set_size(max(1, round(w * scale)), max(1, round(h * scale)))

    loader.connect("size-prepared", fit)
    try:
        try:
            loader.write(data)
        finally:
            loader.close()
        return loader.get_pixbuf() if agreed and all(agreed) else None
    except (GLib.Error, TypeError):
        return None


def add_background_data(roots: Roots | None, slug: str, data: bytes,
                        name: str = "image") -> Path:
    """Store image bytes of unknown origin (e.g. dragged out of a browser).
    The type comes from the bytes, never from the offered name."""
    ext = image_extension(bytes(data[:16]))
    if ext is None:
        raise ValueError(_("not a supported image (JPG, PNG, WebP, GIF, BMP)"))
    stem = Path(_sanitize_name(name)).stem or "image"
    return add_background_bytes(roots, slug, data, name=stem + ext)


def offered_file_name(mime: str) -> str:
    """The name parameter of e.g. `application/octet-stream;name="x.jpg"`
    (how Chromium offers a dragged image's bytes), or ''."""
    match = re.search(r';\s*name="?([^";]{1,200})"?', str(mime))
    return Path(match.group(1)).name if match else ""


def launch_browser(url: str) -> bool:
    """Open a URL in the default browser (Omarchy's launcher, else xdg-open).
    Callers validate the URL first."""
    launcher = shutil.which("omarchy-launch-browser")
    argv = [launcher, url] if launcher else ["xdg-open", url]
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True


def clipboard_image(max_bytes: int = MAX_BACKGROUND_BYTES,
                    timeout: float = 8.0) -> tuple[str, bytes] | None:
    """``(mime, bytes)`` of the first image in the Wayland clipboard, else
    None. `wl-paste` output is bounded like any other subprocess output."""
    types_raw, _ = read_bounded_output(["wl-paste", "--list-types"],
                                       max_bytes=65536, timeout=3.0)
    mimes = [line.strip() for line in types_raw.decode("utf-8", "replace").splitlines()
             if line.strip()]
    for mime in mimes:
        if extension_for_mime(mime) is None:
            continue
        data, ok = read_bounded_output(["wl-paste", "--type", mime],
                                       max_bytes=max_bytes, timeout=timeout)
        if ok and data:
            return mime, data
    return None


# Clipboard types a file manager offers for copied files (Nautilus: Ctrl+C on
# a file). They carry references, not image bytes.
_FILE_LIST_MIMES = ("text/uri-list", "x-special/gnome-copied-files",
                    "text/plain;charset=utf-8", "text/plain")


def parse_file_list(text: str, limit: int | None = None) -> list[Path]:
    """Existing local files named in a uri-list, gnome-copied-files or plain
    text list: one ``file://`` URI or absolute path per line. Other URIs are
    ignored; nothing here is ever executed. Stops after `limit` files."""
    paths: list[Path] = []
    for line in (text or "").splitlines():
        if limit is not None and len(paths) >= limit:
            break
        token = line.strip()
        if not token or token.startswith("#") or token in ("copy", "cut"):
            continue
        if token.startswith("file://"):
            token = urllib.parse.unquote(urllib.parse.urlparse(token).path)
        elif not token.startswith("/"):
            continue  # http(s) and anything else: not a local file
        candidate = Path(token)
        if candidate.is_file():
            paths.append(candidate)
    return paths


def clipboard_files(timeout: float = 3.0) -> list[Path]:
    """Local files copied to the Wayland clipboard (e.g. Ctrl+C on an image
    in the file manager), in clipboard order; empty if there are none."""
    types_raw, _ = read_bounded_output(["wl-paste", "--list-types"],
                                       max_bytes=65536, timeout=timeout)
    offered = {line.strip() for line in types_raw.decode("utf-8", "replace").splitlines()}
    for mime in _FILE_LIST_MIMES:
        if mime not in offered:
            continue
        data, ok = read_bounded_output(["wl-paste", "--no-newline", "--type", mime],
                                       max_bytes=1048576, timeout=timeout)
        paths = parse_file_list(data.decode("utf-8", "replace")) if ok else []
        if paths:
            return paths
    return []


def _hyprland_socket() -> Path | None:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if not runtime or not re.fullmatch(r"[A-Za-z0-9_]{1,200}", signature):
        return None
    return Path(runtime) / "hypr" / signature / ".socket.sock"


def _hyprland_query(command: bytes, max_bytes: int = 4096, timeout: float = 0.5) -> bytes | None:
    """One request on Hyprland's IPC socket (what hyprctl uses), bounded in
    size and by one overall deadline; fast enough for every pointer motion."""
    path = _hyprland_socket()
    if path is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(path))
            sock.sendall(command)
            chunks, total = [], 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                sock.settimeout(remaining)
                chunk = sock.recv(4096)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
    except OSError:
        return None
    return b"".join(chunks)
