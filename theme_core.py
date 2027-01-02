"""Settings Manager: Omarchy themes backend for the Theme page (list, preview images, apply).

Standard library only, no GTK. Themes are read the way Omarchy 4.5 lists them
(`omarchy-theme-list`): the folders in ~/.config/omarchy/themes (a user copy wins) and in
$OMARCHY_PATH/themes (read only, never written). Applying runs `omarchy-theme-set <slug>` (without
its background step and its background thumbnail pass) and `omarchy-theme-bg-set` with a checked private copy of the wallpaper through
`plugins_core.run`, only on the user's click (see apply_theme). Theme Manager's favourites, hidden themes and
preview settings are read (never written) when it has them.

Every name that goes into an argv matches SLUG_RE. Files are read with O_NOFOLLOW, O_NONBLOCK,
a regular-file check and a byte cap, and only when their real path stays inside the theme folders
(a link pointing elsewhere is refused).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import sys
import tomllib
import zlib
from pathlib import Path

import plugins_core as core

OMARCHY_PATH = Path(os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy")
SYSTEM_THEMES = OMARCHY_PATH / "themes"
USER_THEMES = Path.home() / ".config/omarchy/themes"
USER_BACKGROUNDS = Path.home() / ".config/omarchy/backgrounds"
STATE_CURRENT = Path.home() / ".local/state/omarchy/current"
# Omarchy's remembered wallpaper per theme (omarchy-theme-set writes <theme> = path on each switch).
THEME_BACKGROUND_STATE = Path.home() / ".local/state/omarchy/theme-backgrounds"
# Checked copies of the wallpapers Apply hands to the shell (0700 folders, 0600 files): the desktop
# shows such a copy, never the theme's file itself. The one in use and the newest are kept.
WALLPAPER_SNAPSHOTS = Path.home() / ".local/state/omarchy/settings-manager/wallpapers"
# omarchy-theme-set ends every switch by warming its background picker's thumbnails:
# omarchy-theme-bg-cache → omarchy-menu-images --cache-only, which runs vipsthumbnail /
# ffmpegthumbnailer on every file in the new theme's backgrounds folders (picked or not, unchecked).
# Apply puts do-nothing stand-ins for exactly these two commands first on the PATH omarchy-theme-set
# and everything it starts get (0700 folder, 0700 files, rewritten on each Apply), so that pass
# decodes nothing. Omarchy's own background picker still builds its thumbnails when you open it.
APPLY_BIN = Path.home() / ".local/state/omarchy/settings-manager/apply-bin"
NO_THUMBNAIL_COMMANDS = ("omarchy-theme-bg-cache", "omarchy-menu-images")
NO_THUMBNAIL_SCRIPT = (b"#!/bin/sh\n# Settings Manager: a theme applied from its Theme page skips Omarchy's\n"
                       b"# background thumbnail pass (only the checked wallpaper copy reaches the desktop).\nexit 0\n")
THEME_MANAGER_DIR = Path.home() / ".config/omarchy/theme-manager"
THEME_MANAGER_ID = "ubruckhaus.theme-manager"

# A theme's folder name: what `omarchy theme set` takes after lowercasing (so lower case only),
# one path element, never starting with a dot or a dash.
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_+.-]{0,79}$")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
# Only still images whose header is checked here are decoded (GIF/BMP and animations are not
# shown: an animation's frames are all decoded, and the header alone can't bound them).
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
PREVIEW_NAMES = ("preview.png", "preview.jpg", "preview.jpeg", "preview.webp")
SWATCH_KEYS = ("background", "foreground", "accent", "red", "green", "yellow", "blue", "magenta", "cyan")
# Older themes name their colours color0…color15 only.
_ANSI_FALLBACK = {"red": "color1", "green": "color2", "yellow": "color3", "blue": "color4",
                  "magenta": "color5", "cyan": "color6", "accent": "color4"}

MAX_THEMES = 400            # folders looked at per themes directory
MAX_DIR_ENTRIES = 2000      # entries looked at in one backgrounds/theme folder
MAX_WALLPAPERS = 60         # wallpapers listed per theme
MAX_COLORS_BYTES = 64 * 1024
MAX_STATE_BYTES = 256 * 1024
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_IMAGE_SIDE = 16384
MAX_IMAGE_PIXELS = 64_000_000     # ~256 MiB RGBA while a loader decodes before it scales (8K fits)
MAX_IMAGE_WALK = 100_000          # segments/chunks walked in one image
MAX_JPEG_STUFFING = 4_000_000     # 0xFF bytes skipped inside a JPEG's image data
MAX_JPEG_SCANS = 64               # scans (SOS) in one JPEG; progressive ones use about a dozen
THUMB_MAX_SIDE = 2048             # largest decode size a page may ask for
MAX_WALLPAPER_EXTRA = 2 * 1024 * 1024  # metadata/trailing bytes a wallpaper handed to the shell may carry
THUMB_MEMORY = 2 * 1024 ** 3      # address space of one decoder process
THUMB_CPU_SECONDS = 20
THUMB_TIMEOUT = 25.0
APPLY_TIMEOUT = 180.0


# --- names -------------------------------------------------------------------------------------

def valid_slug(value) -> bool:
    return isinstance(value, str) and bool(SLUG_RE.match(value)) and ".." not in value


def display_name(slug: str) -> str:
    """Omarchy's rule (omarchy-theme-list): upper case after the start and every dash, dashes to
    spaces (`retro-82` → `Retro 82`)."""
    return re.sub(r"(^|-)([a-z])", lambda m: m.group(1) + m.group(2).upper(), slug).replace("-", " ")


def slug_of(name: str) -> str:
    """The folder name for a theme name as `omarchy theme set` makes it (lower case, dashes)."""
    return re.sub(r"<[^>]+>", "", str(name)).strip().lower().replace(" ", "-")


# --- safe reading ------------------------------------------------------------------------------

def _real(path: Path) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return ""


def _opened_path(fd: int) -> str:
    """The real path of an open descriptor (Linux /proc), or '' when it can't be told."""
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return ""


def trusted_roots() -> list[str]:
    roots = []
    for base in (USER_THEMES, SYSTEM_THEMES, USER_BACKGROUNDS):
        real = _real(base)
        if real and real not in roots:
            roots.append(real)
    return roots


def inside_roots(path: Path, roots: list[str] | None = None) -> bool:
    """True when the real path (links resolved) lies inside one of the theme folders."""
    real = _real(path)
    if not real:
        return False
    for root in trusted_roots() if roots is None else roots:
        if real == root or real.startswith(root.rstrip("/") + "/"):
            return True
    return False


def read_bytes(path: Path, max_bytes: int, roots: list[str] | None = None) -> bytes | None:
    """A regular file's bytes, or None: missing, a link as the last element, a FIFO/device, over
    max_bytes, or (with roots) a real path outside them."""
    if roots is not None and not inside_roots(path, roots):
        return None
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW)
    except (OSError, ValueError):
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        # The file actually opened (a folder swapped for a link after the check above would lead
        # elsewhere) must lie inside the roots too; /proc/self/fd/<fd> is already canonical.
        if roots is not None:
            opened = _opened_path(fd)
            if not opened or not any(opened == root or opened.startswith(root.rstrip("/") + "/") for root in roots):
                return None
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, min(1 << 20, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                return None
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_image(path: str | Path, max_bytes: int = MAX_IMAGE_BYTES) -> bytes | None:
    """An image file of a theme (preview or wallpaper) for the GTK side to decode."""
    path = Path(path)
    if path.suffix.lower() not in IMAGE_EXTS:
        return None
    return read_bytes(path, max_bytes, trusted_roots())


# --- image headers ------------------------------------------------------------------------------
#
# gdk-pixbuf 2.44 decodes through glycin, which reads EXIF in the calling process and (2.2.x)
# aborts it on some camera EXIF; the loaders also allocate the declared canvas before scaling. So
# images are decoded in a short-lived child process (`decode_thumbnail`: memory, CPU and time
# limits; an abort costs only that picture), and only bytes that passed `safe_image` are decoded: a
# JPEG, PNG or still WebP within the size caps, walked to the end, its metadata (EXIF, XMP, ICC,
# text) removed so such pictures still show.

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"}
_JPEG_DROP = {0xE1, 0xE2, 0xED, 0xFE}           # APP1 EXIF/XMP, APP2 ICC, APP13 Photoshop, COM
_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
# The sized segments a still JPEG has: SOFn, DHT, DAC, SOS, DQT, DRI, APPn, COM. Any other marker
# (0xFF00, reserved ones, DNL/DHP/EXP, JPGn) is refused: a decoder skips such bytes as extraneous
# and would read markers hidden in what this walk took for one segment's body.
_JPEG_SEGMENTS = _JPEG_SOF | {0xC4, 0xCC, 0xDA, 0xDB, 0xDD, 0xFE} | set(range(0xE0, 0xF0))
_WEBP_DROP = {b"EXIF", b"XMP ", b"ICCP"}
_WEBP_IMAGE = {b"VP8X", b"VP8 ", b"VP8L", b"ALPH"}
_PNG_ANIMATION = {b"acTL", b"fcTL", b"fdAT"}
_PNG_ZLIB = {b"zTXt", b"iCCP"}                 # keyword, NUL, method byte, zlib stream
_PNG_MAX_PALETTE = 768                         # PLTE and tRNS: at most 256 RGB entries


class _Extra:
    """Counts a picture's metadata (all but the image itself, trailing bytes included) the way the
    shell's loader sees it: zlib-compressed metadata at its inflated size. limit None = no count."""

    def __init__(self, limit: int | None):
        self.left = limit

    def take(self, count: int):
        if self.left is None:
            return
        self.left -= count
        if self.left < 0:
            raise ValueError("too much metadata")

    def inflated(self, payload: bytes):
        if self.left is None:
            return
        stream = zlib.decompressobj()
        try:
            out = stream.decompress(payload, self.left + 1)
        except zlib.error as exc:
            raise ValueError("bad zlib data") from exc
        # the larger of raw and inflated: neither a bomb nor a long run of empty deflate blocks
        # (or padding after the stream's end) gets past the count
        self.take(max(len(payload), len(out) + len(stream.unused_data)))
        if not stream.eof:
            raise ValueError("zlib data ends early")

    def png_chunk(self, kind: bytes, body: bytes):
        """A PNG chunk the image doesn't need: 12 bytes of framing plus its body, inflated."""
        if self.left is None:
            return
        self.take(12)
        nul, start = body.find(b"\0"), None
        if kind in _PNG_ZLIB:
            if nul < 0:
                raise ValueError("short compressed PNG chunk")
            start = nul + 2
        elif kind == b"iTXt" and nul >= 0 and body[nul + 1:nul + 2] == b"\x01":
            # keyword NUL, flag 1, method, language NUL, translated keyword NUL, zlib text
            lang = body.find(b"\0", nul + 3)
            translated = body.find(b"\0", lang + 1) if lang >= 0 else -1
            if translated < 0:
                raise ValueError("short iTXt")
            start = translated + 1
        if start is None:
            self.take(len(body))
            return
        self.take(start)
        self.inflated(body[start:])


def _size_ok(width: int, height: int) -> bool:
    return 0 < width <= MAX_IMAGE_SIDE and 0 < height <= MAX_IMAGE_SIDE and width * height <= MAX_IMAGE_PIXELS


def _clean_png(data: bytes, extra: _Extra) -> tuple[bytes, int, int]:
    """Walks every chunk to IEND by the chunk spec (IHDR of 13 bytes first and once, PLTE and tRNS
    at most 768 bytes, once each and before the image data, at least one IDAT, an empty IEND)."""
    out, pos, size, steps, idat, seen = [PNG_SIGNATURE], 8, None, 0, False, set()
    while True:
        steps += 1
        if steps > MAX_IMAGE_WALK or pos + 12 > len(data):
            raise ValueError("PNG ends early")
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise ValueError("PNG chunk runs past the end")
        if steps == 1:
            if kind != b"IHDR" or length != 13:
                raise ValueError("PNG without IHDR")
            size = (int.from_bytes(data[pos + 8:pos + 12], "big"), int.from_bytes(data[pos + 12:pos + 16], "big"))
        elif kind == b"IHDR":
            raise ValueError("second IHDR")
        if kind in (b"PLTE", b"tRNS") and (length > _PNG_MAX_PALETTE or idat or kind in seen):
            raise ValueError("bad palette chunk")
        if kind == b"IEND" and (length != 0 or not idat):
            raise ValueError("bad IEND")
        seen.add(kind)
        idat = idat or kind == b"IDAT"
        if kind in _PNG_ANIMATION:
            raise ValueError("animated PNG")
        if kind in _PNG_KEEP:
            out.append(data[pos:end])
        else:
            extra.png_chunk(kind, data[pos + 8:end - 4])
        pos = end
        if kind == b"IEND":
            extra.take(len(data) - end)
            return b"".join(out), size[0], size[1]


def _entropy_end(data: bytes, pos: int) -> int:
    """Where a JPEG scan's image data ends: the next 0xFF that starts a marker (0xFF00 is a
    stuffed byte, 0xFFD0–D7 restart markers belong to the data)."""
    for _ in range(MAX_JPEG_STUFFING):
        found = data.find(b"\xff", pos)
        if found < 0 or found + 1 >= len(data):
            raise ValueError("JPEG ends inside image data")
        follow = data[found + 1]
        if follow == 0x00 or 0xD0 <= follow <= 0xD7:
            pos = found + 2
            continue
        return found
    raise ValueError("too many stuffed bytes")


def _clean_jpeg(data: bytes, extra: _Extra) -> tuple[bytes, int, int]:
    """Walks every segment up to EOI, the scans' image data included (a progressive JPEG has
    several scans; metadata may follow any of them), keeping all but the dropped kinds."""
    out, pos, size, steps, scans = [data[:2]], 2, None, 0, 0
    while True:
        steps += 1
        if steps > MAX_IMAGE_WALK or pos + 2 > len(data) or data[pos] != 0xFF:
            raise ValueError("JPEG ends early")
        marker = data[pos + 1]
        if marker == 0xFF:                     # fill byte
            pos += 1
            continue
        if marker == 0xD9:                     # end of image
            if not scans or size is None:
                raise ValueError("JPEG without image data")
            out.append(b"\xff\xd9")
            extra.take(len(data) - pos - 2)
            return b"".join(out), size[0], size[1]
        if marker == 0xD8:
            raise ValueError("a second picture inside the JPEG")
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            out.append(data[pos:pos + 2])
            pos += 2
            continue
        if marker not in _JPEG_SEGMENTS:
            raise ValueError("unknown JPEG marker")
        if pos + 4 > len(data):
            raise ValueError("JPEG ends early")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise ValueError("JPEG segment runs past the end")
        if marker in _JPEG_SOF:
            if length < 8 or size is not None:   # precision, height, width, component count
                raise ValueError("short or second SOF")
            size = (int.from_bytes(data[pos + 7:pos + 9], "big"), int.from_bytes(data[pos + 5:pos + 7], "big"))
        if marker not in _JPEG_DROP:
            out.append(data[pos:end])
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:   # APPn and comments: metadata, kept or not
            extra.take(end - pos)
        pos = end
        if marker == 0xDA:                     # start of scan: its image data follows
            if size is None:
                raise ValueError("JPEG without SOF")
            scans += 1
            if scans > MAX_JPEG_SCANS:
                raise ValueError("too many JPEG scans")
            stop = _entropy_end(data, pos)
            out.append(data[pos:stop])
            pos = stop


def _clean_webp(data: bytes, extra: _Extra) -> tuple[bytes, int, int]:
    limit = 8 + int.from_bytes(data[4:8], "little")
    if limit > len(data) or limit < 20:
        raise ValueError("WebP ends before its declared size")
    extra.take(len(data) - limit)
    out, pos, steps, size, vp8x, frame, alph = bytearray(data[:12]), 12, 0, None, None, None, False
    while pos < limit:
        steps += 1
        if steps > MAX_IMAGE_WALK or pos + 8 > limit:
            raise ValueError("WebP ends inside a chunk")
        kind = data[pos:pos + 4]
        length = int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + length + (length & 1)
        if end > limit:
            raise ValueError("WebP chunk runs past the end")
        body = data[pos + 8:pos + 8 + length]
        if kind in (b"ANIM", b"ANMF"):
            raise ValueError("animated WebP")
        if kind == b"VP8X":
            if length != 10 or vp8x is not None or pos != 12:
                raise ValueError("bad or second VP8X")
            if body[0] & 0x02:
                raise ValueError("animated WebP")
            vp8x = len(out) + 8
            size = (int.from_bytes(body[4:7], "little") + 1, int.from_bytes(body[7:10], "little") + 1)
        elif kind == b"ALPH":
            if vp8x is None or frame is not None or alph:   # once, after VP8X, before the frame
                raise ValueError("stray WebP alpha chunk")
            alph = True
        elif kind in (b"VP8 ", b"VP8L"):
            if frame is not None:
                raise ValueError("second WebP frame")
            if kind == b"VP8 " and length >= 10 and not body[0] & 1 and body[3:6] == b"\x9d\x01\x2a":   # key frame
                frame = (int.from_bytes(body[6:8], "little") & 0x3FFF, int.from_bytes(body[8:10], "little") & 0x3FFF)
            elif kind == b"VP8L" and length >= 5 and body[0] == 0x2F:
                bits = int.from_bytes(body[1:5], "little")
                frame = ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            else:
                raise ValueError("bad WebP frame header")
            if size is not None and size != frame:
                raise ValueError("WebP canvas and frame sizes differ")
            size = frame
        if kind not in _WEBP_DROP:
            out += data[pos:end]
        if kind not in _WEBP_IMAGE:
            extra.take(end - pos)
        pos = end
    if frame is None:
        raise ValueError("WebP without a frame")
    if vp8x is not None:
        out[vp8x] &= ~(0x20 | 0x08 | 0x04) & 0xFF       # no ICC, EXIF, XMP
    out[4:8] = (len(out) - 8).to_bytes(4, "little")
    return bytes(out), size[0], size[1]


def safe_image(data: bytes | None, max_extra: int | None = None) -> tuple[bytes, int, int] | None:
    """(bytes without metadata, width, height) of a JPEG, PNG or still WebP within the size caps,
    or None (another format, malformed, animated, too big). With max_extra, also None when its
    metadata (compressed metadata inflated, trailing bytes included) is over max_extra bytes."""
    if not data:
        return None
    extra = _Extra(max_extra)
    try:
        if data[:8] == PNG_SIGNATURE:
            cleaned = _clean_png(data, extra)
        elif data[:3] == b"\xff\xd8\xff":
            cleaned = _clean_jpeg(data, extra)
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            cleaned = _clean_webp(data, extra)
        else:
            return None
    except (ValueError, IndexError, TypeError):
        return None
    return cleaned if _size_ok(cleaned[1], cleaned[2]) else None


def load_image(path: str | Path) -> tuple[bytes, int, int] | None:
    """A theme image read once (read_image) and checked (safe_image), ready for the decoder."""
    return safe_image(read_image(path))


def wallpaper_ok(path: str | Path) -> bool:
    """A wallpaper Apply may hand to the shared shell (omarchy-theme-bg-set): the same checks a
    preview passes before it is decoded (read_image: regular file in the theme folders, byte cap;
    safe_image: JPEG/PNG/still WebP walked to the end, side and pixel caps), and, because the shell
    gets the original bytes (as a private snapshot, _snapshot) and not the cleaned ones, at most
    MAX_WALLPAPER_EXTRA bytes of metadata
    (EXIF, XMP, ICC, APPn, text chunks, data after the end; zTXt/iTXt/iCCP at their inflated size)."""
    return safe_image(read_image(path), MAX_WALLPAPER_EXTRA) is not None


def image_key(path: str | Path) -> tuple | None:
    """(path, mtime_ns, size) for the thumbnail cache, or None when it isn't a regular file."""
    try:
        info = os.lstat(path)            # a link is never read (O_NOFOLLOW), so never listed either
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_IMAGE_BYTES:
        return None
    return (str(path), info.st_mtime_ns, info.st_size)


def _read_json(path: Path, default):
    import json
    data = read_bytes(path, MAX_STATE_BYTES)
    if data is None:
        return default
    try:
        value = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return default
    return value if isinstance(value, type(default)) else default


# --- one theme ---------------------------------------------------------------------------------

def _is_hex(value) -> bool:
    return isinstance(value, str) and bool(HEX_RE.match(value))


def read_colors(theme_dir: Path, roots: list[str] | None = None) -> dict:
    """The theme's colours.toml: {"mode": …, swatch key: "#rrggbb"} (bad values dropped)."""
    data = read_bytes(theme_dir / "colors.toml", MAX_COLORS_BYTES, trusted_roots() if roots is None else roots)
    if data is None:
        return {}
    try:
        table = tomllib.loads(data.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return {}
    out: dict = {}
    for key in SWATCH_KEYS:
        value = table.get(key)
        if not _is_hex(value):
            value = table.get(_ANSI_FALLBACK.get(key, ""))
        if _is_hex(value):
            out[key] = value[:7].lower()
    mode = table.get("mode")
    if mode in ("light", "dark"):
        out["mode"] = mode
    return out


def luminance(hex_color: str) -> float:
    try:
        r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except (ValueError, IndexError, TypeError):
        return 0.0
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def theme_mode(theme_dir: Path, colors: dict) -> str:
    """'light' or 'dark': colors.toml's `mode`, else an (older) light.mode marker, else the
    background's brightness."""
    if colors.get("mode") in ("light", "dark"):
        return colors["mode"]
    try:
        if stat.S_ISREG(os.lstat(theme_dir / "light.mode").st_mode):
            return "light"
    except OSError:
        pass
    background = colors.get("background")
    return "light" if background and luminance(background) > 0.5 else "dark"


def _entries(directory: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(directory) as it:
            out = []
            for entry in it:
                out.append(entry)
                if len(out) >= MAX_DIR_ENTRIES:
                    break
            return out
    except (OSError, ValueError):
        return []


def _usable_image(entry_path: Path, roots: list[str]) -> bool:
    try:
        if not stat.S_ISREG(os.lstat(entry_path).st_mode):     # links refused, as read_bytes does
            return False
    except OSError:
        return False
    return inside_roots(entry_path, roots)


def find_preview(theme_dir: Path, roots: list[str] | None = None) -> str | None:
    """The theme's preview image (case-insensitive name, as the switcher finds it)."""
    roots = trusted_roots() if roots is None else roots
    names = {entry.name.lower(): entry for entry in _entries(theme_dir)}
    for wanted in PREVIEW_NAMES:
        entry = names.get(wanted)
        if entry is not None and _usable_image(Path(entry.path), roots):
            return entry.path
    return None


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def list_wallpapers(slug: str, theme_dirs: list[Path], roots: list[str] | None = None,
                    *, requested_name: str = "") -> list[str]:
    """The wallpapers Omarchy cycles for a theme (videos left out): ~/.config/omarchy/backgrounds/
    <slug>/ and each theme folder's backgrounds/ (user copy first); one per file name."""
    roots = trusted_roots() if roots is None else roots
    hidden = _read_json(THEME_MANAGER_DIR / "hidden-wallpapers.json", {}).get(slug)
    hidden = {n for n in hidden if isinstance(n, str)} if isinstance(hidden, list) else set()
    added = USER_BACKGROUNDS / slug
    found: dict[str, str] = {}
    for directory in [USER_BACKGROUNDS / slug, *(d / "backgrounds" for d in theme_dirs)]:
        if len(found) >= MAX_WALLPAPERS:
            break
        for entry in sorted(_entries(directory), key=lambda e: e.name):
            name = entry.name
            # The gallery is capped, but an explicit pick from Wallpaper may be
            # farther down the directory. Keep the same duplicate and safety checks.
            if requested_name and name.casefold() != requested_name.casefold():
                continue
            if name.startswith(".") or not name.lower().endswith(IMAGE_EXTS) or _has_control(name):
                continue
            if directory != added and (name in hidden or (added / ".hidden" / name).is_file()):
                continue
            if name.casefold() in found or not _usable_image(Path(entry.path), roots):
                continue
            found[name.casefold()] = entry.path
            if len(found) >= MAX_WALLPAPERS:
                break
    return sorted(found.values(), key=lambda p: os.path.basename(p))


# --- all themes --------------------------------------------------------------------------------

def theme_folders() -> dict[str, list[tuple[str, Path]]]:
    """{slug: [(scope, folder), …]} user copy first, then the stock one."""
    out: dict[str, list[tuple[str, Path]]] = {}
    for scope, base in (("user", USER_THEMES), ("system", SYSTEM_THEMES)):
        entries = sorted(_entries(base), key=lambda e: e.name)[:MAX_THEMES]
        for entry in entries:
            if not valid_slug(entry.name):
                continue
            try:
                if not entry.is_dir():        # follows a link, as Omarchy does; drops broken ones
                    continue
            except OSError:
                continue
            out.setdefault(entry.name, []).append((scope, Path(entry.path)))
    return out


def current_slug() -> str:
    """The theme in use: ~/.local/state/omarchy/current/theme.name, else `omarchy theme current`."""
    data = read_bytes(STATE_CURRENT / "theme.name", 256)
    if data is not None:
        slug = data.decode("utf-8", "replace").strip()
        if valid_slug(slug):
            return slug
    if shutil.which("omarchy-theme-current") is None:
        return ""
    result = core.run(["omarchy-theme-current"], timeout=10, max_bytes=4096)
    if result.ok:
        slug = slug_of(result.out.strip().splitlines()[0] if result.out.strip() else "")
        # It prints "Unknown" without a theme.name; only a theme that exists counts.
        if valid_slug(slug) and slug in theme_folders():
            return slug
    return ""


def theme_manager_state() -> dict:
    """Theme Manager's favourites, hidden themes and preview settings (read only)."""
    favorites = [s for s in _read_json(THEME_MANAGER_DIR / "favorites.json", []) if valid_slug(s)][:200]
    hidden = [s for s in _read_json(THEME_MANAGER_DIR / "hidden.json", []) if valid_slug(s)][:1000]
    settings = _read_json(THEME_MANAGER_DIR / "settings.json", {})
    delay = settings.get("preview_flip_delay")
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not 0 <= delay <= 60:
        delay = 2
    return {
        "favorites": favorites,
        "hidden": hidden,
        "flip": settings.get("preview_flip_3d") is not False,
        "auto_rotate": settings.get("preview_big_auto_rotate") is not False,
        "delay": float(delay),
    }


def current_background_name() -> str:
    """Base name of the active desktop wallpaper (`~/.local/state/omarchy/current/background`), or ''."""
    link = STATE_CURRENT / "background"
    try:
        info = os.lstat(link)
    except OSError:
        return ""
    if not (stat.S_ISLNK(info.st_mode) or stat.S_ISREG(info.st_mode)):
        return ""
    target = _real(link)
    if not target:
        return ""
    try:
        if not stat.S_ISREG(os.stat(target).st_mode):
            return ""
    except OSError:
        return ""
    roots = list(trusted_roots())
    snapshots = _real(WALLPAPER_SNAPSHOTS)
    if snapshots:
        roots.append(snapshots)
    staged_theme = STATE_CURRENT / "theme"
    try:
        if stat.S_ISDIR(os.lstat(staged_theme).st_mode):
            real_staged = _real(staged_theme)
            if real_staged:
                roots.append(real_staged)
    except OSError:
        pass
    if not inside_roots(Path(target), roots):
        return ""
    name = os.path.basename(target)
    if not name or name.startswith(".") or _has_control(name) or not name.lower().endswith(IMAGE_EXTS):
        return ""
    return name


def can_apply() -> bool:
    """Apply runs omarchy-theme-set without its background step and then omarchy-theme-bg-set with a
    checked copy of the wallpaper, so it needs both."""
    return shutil.which("omarchy-theme-set") is not None and shutil.which("omarchy-theme-bg-set") is not None


def can_set_wallpaper() -> bool:
    return shutil.which("omarchy-theme-bg-set") is not None


def list_themes() -> dict:
    """Everything the page shows: {"themes": […], "current": slug, "can_apply": bool,
    "can_set_wallpaper": bool, "theme_manager": bool, "flip": bool, "auto_rotate": bool,
    "delay": seconds}."""
    roots = trusted_roots()
    current = current_slug()
    active_bg = current_background_name()
    tm = theme_manager_state()
    favorites, hidden = set(tm["favorites"]), set(tm["hidden"])
    themes = []
    for slug, folders in theme_folders().items():
        # A folder that is a link out of the theme folders is listed (Omarchy applies it) but
        # nothing is read through it.
        readable = [folder for _scope, folder in folders if inside_roots(folder, roots)]
        colors: dict = {}
        preview = None
        for folder in readable:
            colors = colors or read_colors(folder, roots)
            preview = preview or find_preview(folder, roots)
        main = readable[0] if readable else folders[0][1]
        walls = list_wallpapers(slug, readable, roots) if readable else []
        pinned = next((w for w in walls if os.path.basename(w) == active_bg), None) if (slug == current and active_bg) else None
        themes.append({
            "slug": slug,
            "name": display_name(slug),
            "scope": folders[0][0],
            "dir": str(folders[0][1]),
            "linked": not readable,
            "preview": preview,
            "wallpapers": walls,
            "pinned_wallpaper": pinned,
            "colors": {k: v for k, v in colors.items() if k != "mode"},
            "mode": theme_mode(main, colors) if readable else "dark",
            "current": slug == current,
            "favorite": slug in favorites,
            "hidden": slug in hidden and slug != current,
        })
    themes.sort(key=lambda t: (not t["favorite"], t["name"].casefold()))
    return {
        "themes": themes,
        "current": current,
        "can_apply": can_apply(),
        "can_set_wallpaper": can_set_wallpaper(),
        "theme_manager": theme_manager_toggle() is not None,
        "flip": tm["flip"],
        "auto_rotate": tm["auto_rotate"],
        "delay": tm["delay"],
    }


# --- actions -----------------------------------------------------------------------------------

def _short(text: str, limit: int = 240) -> str:
    for line in (text or "").splitlines():
        line = "".join(ch for ch in line if ch.isprintable()).strip()
        if line:
            return line[:limit]
    return ""


def _resolve_theme_wallpaper(slug: str, wallpaper: str) -> str | None:
    """Resolve `wallpaper` strictly against the theme's own verified regular wallpaper files
    and return its canonical real path."""
    if not valid_slug(slug) or not isinstance(wallpaper, str) or not wallpaper.startswith("/") or _has_control(wallpaper):
        return None
    roots = trusted_roots()
    folders = theme_folders().get(slug)
    if not folders:
        return None
    readable = [folder for _scope, folder in folders if inside_roots(folder, roots)]
    if not readable:
        return None
    for candidate in list_wallpapers(slug, readable, roots, requested_name=os.path.basename(wallpaper)):
        if candidate == wallpaper and _usable_image(Path(candidate), roots):
            real = _real(Path(candidate))
            if not real or not real.startswith("/") or _has_control(real):
                return None
            if not _usable_image(Path(real), roots):
                return None
            return real
    return None


def _run_error(result: core.Result) -> str:
    reason = _short(result.err) or _short(result.out)
    if result.code is None and not reason:
        return "command failed"
    return reason or f"exit {result.code}"


SNAPSHOT_DIR_RE = re.compile(r"^[0-9a-f]{16}$")
KEEP_SNAPSHOTS = 3        # newest snapshots kept besides the one on the desktop


def _shown_snapshot() -> str:
    """The snapshot folder the desktop's background link points into, or ''."""
    root = _real(WALLPAPER_SNAPSHOTS)
    shown = _real(STATE_CURRENT / "background")
    if not root or not shown.startswith(root.rstrip("/") + "/"):
        return ""
    return shown[len(root.rstrip("/")) + 1:].split("/", 1)[0]


def _prune_snapshots(dfd: int, keep: str) -> None:
    """Remove our snapshot folders except `keep` (the wallpaper the desktop shows now) and the
    newest few (the shell repoints the link only once its transition is done)."""
    try:
        names = [n for n in os.listdir(dfd)[:MAX_DIR_ENTRIES] if SNAPSHOT_DIR_RE.match(n)]
    except OSError:
        return

    def age(name):
        try:
            return os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mtime_ns
        except OSError:
            return 0

    for name in sorted(names, key=age, reverse=True)[KEEP_SNAPSHOTS:]:
        if name == keep:
            continue
        try:
            sub = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
        except OSError:
            continue
        try:
            for inner in os.listdir(sub)[:16]:
                try:
                    os.unlink(inner, dir_fd=sub)
                except OSError:
                    pass
        finally:
            os.close(sub)
        try:
            os.rmdir(name, dir_fd=dfd)
        except OSError:
            pass


def _write_snapshot(name: str, data: bytes) -> str:
    """`data` in a fresh 0600 file `<WALLPAPER_SNAPSHOTS>/<random>/<name>` (0700 folders, O_EXCL,
    never through a link, fsync); a new folder each time, so the shell never mistakes it for the
    picture it shows. Older snapshots go, except the one on the desktop."""
    dfd = core.private_dir_fd(WALLPAPER_SNAPSHOTS)
    folder = ""
    try:
        os.fchmod(dfd, 0o700)
        _prune_snapshots(dfd, _shown_snapshot())
        for _attempt in range(20):
            folder = os.urandom(8).hex()
            try:
                os.mkdir(folder, 0o700, dir_fd=dfd)
                break
            except FileExistsError:
                folder = ""
        if not folder:
            raise OSError("no free snapshot name")
        sub = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=sub)
            try:
                view = memoryview(data)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("write failed")
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
        except BaseException:
            try:
                os.unlink(name, dir_fd=sub)
            except OSError:
                pass
            os.close(sub)
            os.rmdir(folder, dir_fd=dfd)
            raise
        os.close(sub)
    finally:
        os.close(dfd)
    return str(WALLPAPER_SNAPSHOTS / folder / name)


def _snapshot(target: str) -> tuple[str | None, str]:
    """(snapshot path, "") for a resolved theme wallpaper, else (None, error). The file is read once
    (read_image: no link followed, a regular file inside the theme folders, byte cap), exactly those
    bytes are checked (safe_image with the metadata cap, as wallpaper_ok) and written to a private
    snapshot. Only the snapshot ever reaches the shell; the original is not opened again, so a file
    swapped, grown or relinked after the check can't get there."""
    data = read_image(target)
    if safe_image(data, MAX_WALLPAPER_EXTRA) is None:
        return None, "wallpaper is too large or not a supported image"
    try:
        return _write_snapshot(os.path.basename(target), data), ""
    except OSError:
        return None, "could not keep a checked copy of the wallpaper"


def _checked_wallpaper(slug: str, wallpaper: str) -> tuple[str | None, str]:
    """(snapshot path, "") for a wallpaper of the theme that passes the checks, else (None, error)."""
    target = _resolve_theme_wallpaper(slug, wallpaper)
    if target is None:
        return None, "wallpaper not found"
    return _snapshot(target)


def _default_wallpaper(slug: str) -> tuple[str | None, str]:
    """A snapshot of the wallpaper the theme starts with when none was picked: the one Omarchy
    remembers for it (by file name), else the first of its wallpapers that passes the checks."""
    roots = trusted_roots()
    readable = [folder for _scope, folder in theme_folders().get(slug, []) if inside_roots(folder, roots)]
    walls = list_wallpapers(slug, readable, roots) if readable else []
    data = read_bytes(THEME_BACKGROUND_STATE / slug, 4096)
    remembered = os.path.basename(data.decode("utf-8", "replace").strip()) if data else ""
    walls.sort(key=lambda w: os.path.basename(w) != remembered)
    for wall in walls:
        target = _resolve_theme_wallpaper(slug, wall)
        if target is not None:
            snapshot, _error = _snapshot(target)
            if snapshot is not None:
                return snapshot, ""
    return None, "the theme has no wallpaper that passes the image checks"


def set_wallpaper(slug: str, wallpaper: str) -> dict:
    """`omarchy-theme-bg-set <snapshot>` for a checked wallpaper of the active theme (only on click)."""
    if not valid_slug(slug):
        return {"ok": False, "error": "invalid theme name"}
    if slug != current_slug():
        return {"ok": False, "error": "theme is not active"}
    if not can_set_wallpaper():
        return {"ok": False, "error": "omarchy-theme-bg-set: not found"}
    target, error = _checked_wallpaper(slug, wallpaper)
    if target is None:
        return {"ok": False, "error": error}
    result = core.run(["omarchy-theme-bg-set", target], timeout=30, max_bytes=64 * 1024)
    if result.ok:
        return {"ok": True, "error": ""}
    return {"ok": False, "error": _run_error(result)}


def _file_id(path: Path) -> tuple | None:
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    return (info.st_dev, info.st_ino) if stat.S_ISREG(info.st_mode) else None


def _point_background(target: str, expect: tuple | None = None) -> bool:
    """Point Omarchy's background link (~/.local/state/omarchy/current/background) at `target`,
    atomically (a new link renamed over it); with `expect`, only when the link would lead to that
    very file (_file_id). The shell reads the link only when it (re)loads a picture."""
    link = STATE_CURRENT / "background"
    tmp = STATE_CURRENT / f".background.{os.urandom(6).hex()}.tmp"
    try:
        os.symlink(target, tmp)
        if expect is None or _file_id(tmp) == expect:
            os.replace(tmp, link)
            return True
    except OSError:
        pass
    try:
        os.unlink(tmp)
    except OSError:
        pass
    return False


def _theme_name_on_disk() -> str:
    """theme.name as omarchy-theme-set reads it (any one path element), or ''."""
    data = read_bytes(STATE_CURRENT / "theme.name", 256)
    name = data.decode("utf-8", "replace").strip() if data else ""
    if not name or "/" in name or name in (".", "..") or _has_control(name):
        return ""
    return name


def _write_theme_background_state(theme: str, value: bytes | None) -> None:
    """Put Omarchy's remembered wallpaper of `theme` back to `value` (None: no entry)."""
    path = THEME_BACKGROUND_STATE / theme
    if value is None:
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    tmp = THEME_BACKGROUND_STATE / f".{theme}.{os.urandom(6).hex()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    except OSError:
        return
    try:
        try:
            view = memoryview(value)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _no_thumbnail_path() -> str | None:
    """APPLY_BIN with fresh do-nothing NO_THUMBNAIL_COMMANDS in it (each written to a new 0700 file,
    never through a link, then renamed over the old one), or None when that fails. The folder is
    kept: omarchy-theme-set leaves its retints, the thumbnail pass among them, running after it
    returns, and they must still find the stand-ins then."""
    try:
        dfd = core.private_dir_fd(APPLY_BIN)
    except OSError:
        return None
    try:
        os.fchmod(dfd, 0o700)
        for name in NO_THUMBNAIL_COMMANDS:
            tmp = f".{name}.{os.urandom(6).hex()}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o700, dir_fd=dfd)
            try:
                try:
                    if os.write(fd, NO_THUMBNAIL_SCRIPT) != len(NO_THUMBNAIL_SCRIPT):
                        raise OSError("short write")
                    os.fchmod(fd, 0o700)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except OSError:
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
                raise
    except OSError:
        return None
    finally:
        os.close(dfd)
    return str(APPLY_BIN)


def switch_with_look(slug, wallpaper):
    """Fonts and effects follow both Apply and Undo. Keep Undo available on partial success."""
    result = apply_theme(slug, wallpaper)
    if result.get("ok"):
        from wallpaper import theme_looks
        try:
            if theme_looks.theme_core.current_theme() == slug:
                theme_looks.apply_look(slug)
                result["look_pending"] = bool(theme_looks.pending(slug))
        except (OSError, ValueError, RuntimeError):
            result["look_pending"] = True
    return result


def apply_theme(slug: str, wallpaper: str | None = None) -> dict:
    """Apply a theme with a checked wallpaper (only on click). Called directly, not through the
    `omarchy` dispatcher: it routes by the longest matching command name, so `omarchy theme set
    gnome` would run omarchy-theme-set-gnome instead of applying a theme.

    No picture reaches the shell unchecked during the switch:
    1. The wallpaper (the one picked, else the theme's start wallpaper) is read once, checked and
       copied to a private snapshot (_snapshot); one that fails is refused before anything changes.
    2. Omarchy's background link is pointed at the snapshot, so whatever (re)reads it while the
       theme folder is swapped (the shell's recovery of a vanished picture, the lock screen) gets
       the checked copy, not a picture of the new theme.
    3. `omarchy-theme-set <slug>` runs with OMARCHY_THEME_SKIP_BACKGROUND=1: it chooses no
       background (neither the remembered one nor the theme's first), takes no transition copy and
       leaves the link alone; the shell gets only the colours.
       It also runs with APPLY_BIN first on its PATH (_no_thumbnail_path): its closing thumbnail
       pass (omarchy-theme-bg-cache → omarchy-menu-images --cache-only, which would decode every
       file in the theme's backgrounds folders, picked or not) finds do-nothing stand-ins there,
       so no unchecked picture is decoded either. Without them Apply is refused before anything
       changes.
    4. `omarchy-theme-bg-set <snapshot>` shows the checked copy.
    omarchy-theme-set remembers the previous theme's wallpaper from the link; since the link now
    names the snapshot, that entry is put back to the picture the theme really showed."""
    if not valid_slug(slug):
        return {"ok": False, "error": "invalid theme name"}
    if slug not in theme_folders():
        return {"ok": False, "error": "theme not found"}
    if shutil.which("omarchy-theme-set") is None:
        return {"ok": False, "error": "omarchy-theme-set: not found"}
    if not can_set_wallpaper():
        return {"ok": False, "error": "omarchy-theme-bg-set: not found"}
    quiet_bin = _no_thumbnail_path()
    if quiet_bin is None:
        return {"ok": False, "error": "could not prepare the theme switch without thumbnails"}
    if wallpaper is not None:
        snapshot, error = _checked_wallpaper(slug, wallpaper)
    else:
        snapshot, error = _default_wallpaper(slug)
    if snapshot is None:
        return {"ok": False, "error": error}

    link = STATE_CURRENT / "background"
    try:
        old_link = os.readlink(link)
    except OSError:
        old_link = None
    old_id = _file_id(link)
    previous = _theme_name_on_disk()
    remembered = None
    if previous:
        remembered = read_bytes(THEME_BACKGROUND_STATE / previous, 4096)
        if old_id is not None and _real(link):
            remembered = (_real(link) + "\n").encode()     # what omarchy-theme-set would remember
    if not _point_background(snapshot):
        return {"ok": False, "error": "could not point the background at the checked wallpaper"}

    result = core.run(["omarchy-theme-set", slug], timeout=APPLY_TIMEOUT, max_bytes=256 * 1024,
                      env={"OMARCHY_THEME_SKIP_BACKGROUND": "1",
                           "PATH": quiet_bin + os.pathsep + (os.environ.get("PATH") or os.defpath)})
    if previous and read_bytes(THEME_BACKGROUND_STATE / previous, 4096) == (_real(Path(snapshot)) + "\n").encode():
        _write_theme_background_state(previous, remembered)
    if not result.ok:
        # Back to the picture shown before, but only while it is still that very file (a theme
        # swapped in meanwhile may have put another picture under the same name).
        if old_link is not None and old_id is not None and _real(link) == _real(Path(snapshot)):
            _point_background(old_link, expect=old_id)
        return {"ok": False, "error": _run_error(result)}
    bg = core.run(["omarchy-theme-bg-set", snapshot], timeout=30, max_bytes=64 * 1024)
    if not bg.ok:
        return {"ok": False, "error": _run_error(bg)}
    return {"ok": True, "error": ""}


def theme_manager_toggle() -> Path | None:
    """Theme Manager's own toggle script (what its bar icon runs), when it is installed: a regular,
    executable file of this user directly in the plugin's folder, not a link."""
    folder = core.installed_folders().get(THEME_MANAGER_ID)
    if folder is None:
        return None
    script = Path(folder) / "theme-toggle"
    try:
        info = os.lstat(script)
    except OSError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not info.st_mode & stat.S_IXUSR
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        return None
    if os.path.dirname(_real(script)) != _real(folder):
        return None
    try:
        folder_info = os.stat(_real(folder))
    except OSError:
        return None
    if folder_info.st_uid != os.getuid() or folder_info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return None
    return script


def _launch(argv: list, timeout: float = 2.0) -> tuple[bool, str]:
    """Detached start of a window (shared: plugins_core.launch)."""
    return core.launch(argv, timeout)


def open_theme_manager() -> dict:
    """Show Theme Manager's window the way its bar icon does: its own toggle script, started
    detached (it starts the window in the background, or signals the running one, and returns)."""
    script = theme_manager_toggle()
    if script is None:
        return {"ok": False, "error": "Theme Manager is not installed"}
    ok, error = _launch([str(script)])
    return {"ok": ok, "error": error}


# --- thumbnails (decoded in a child process) ----------------------------------------------------

def _scaled(width: int, height: int, want_w: int, want_h: int) -> tuple[int, int]:
    """The size to decode at: covering want_w × want_h, never bigger than the image, and never
    more than twice the wanted size on either side (a panorama doesn't stay huge)."""
    scale = min(1.0, max(want_w / width, want_h / height), 2 * want_w / width, 2 * want_h / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


def decode_thumbnail(path: str | Path, want_w: int, want_h: int, *, gallery=False) -> dict | None:
    """The image at path decoded and scaled in a child process: {"width", "height", "alpha",
    "pixels"} (tightly packed RGB or RGBA rows), or None. The child has its own address-space and
    CPU limits and a timeout, so a decoder that aborts, loops or balloons costs only this picture."""
    path = str(path)
    if (not os.path.isabs(path) or "\x00" in path or not isinstance(want_w, int) or not isinstance(want_h, int)
            or not 1 <= want_w <= THUMB_MAX_SIDE or not 1 <= want_h <= THUMB_MAX_SIDE):
        return None
    limit = 2 * want_w * 2 * want_h * 4 * 4 // 3 + 4096
    mode = "--gallery-thumbnail" if gallery else "--thumbnail"
    result = core.run([sys.executable, "-E", "-s", str(Path(__file__).resolve()), mode, "--",
                       path, str(want_w), str(want_h)], timeout=THUMB_TIMEOUT, max_bytes=limit)
    if not result.ok:
        return None
    header, _sep, body = result.out.partition("\n")
    try:
        info = json.loads(header)
        width, height, channels = int(info["width"]), int(info["height"]), int(info["channels"])
        pixels = base64.b64decode(body.strip(), validate=True)
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if (channels not in (3, 4) or not 0 < width <= 2 * want_w or not 0 < height <= 2 * want_h
            or len(pixels) != width * height * channels):
        return None
    return {"width": width, "height": height, "alpha": channels == 4, "pixels": pixels}


def _thumbnail_main(args: list[str]) -> int:
    """Child side of decode_thumbnail: limits first, then read + check (load_image), decode at the
    scaled size, write a JSON header line and the base64 pixels."""
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (THUMB_MEMORY, THUMB_MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (THUMB_CPU_SECONDS, THUMB_CPU_SECONDS))
    try:
        path, want_w, want_h = args[0], int(args[1]), int(args[2])
    except (IndexError, ValueError):
        return 2
    if sys.argv[1:2] == ["--gallery-thumbnail"]:
        import theme_market
        from wallpaper import theme_core as gallery, wallpaper_search, web_images
        # Resolve the user-selected cache base, never a link inside the cache.
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        roots = trusted_roots()
        base = _real(cache)
        if base:
            for directory in (wallpaper_search.cache_dir(), web_images.cache_dir(), theme_market.cache_dir()):
                roots.append(str(Path(base) / directory.relative_to(cache)))
        if not inside_roots(Path(path), roots) or Path(path).is_symlink():
            return 3
        return _send_pixels(gallery.scaled_pixbuf(path, want_w, want_h))
    checked = load_image(path)
    if checked is None:
        return 3
    data, width, height = checked
    target = _scaled(width, height, want_w, want_h)
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    loader = GdkPixbuf.PixbufLoader()
    agreed = []

    def prepared(ld, w, h):
        agreed.append((w, h) == (width, height))   # the decoder must agree with the checked header
        ld.set_size(*(target if agreed[-1] else (1, 1)))

    loader.connect("size-prepared", prepared)
    try:
        try:
            loader.write(data)
        finally:
            loader.close()
        pixbuf = loader.get_pixbuf()
    except (GLib.Error, TypeError):
        return 4
    if pixbuf is None or agreed != [True]:
        return 4
    return _send_pixels(pixbuf)


def _send_pixels(pixbuf) -> int:
    if pixbuf is None:
        return 4
    w, h, n, stride = pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_n_channels(), pixbuf.get_rowstride()
    if n not in (3, 4) or pixbuf.get_bits_per_sample() != 8:
        return 4
    raw = pixbuf.get_pixels()
    rows = b"".join(raw[r * stride:r * stride + w * n] for r in range(h))
    sys.stdout.write(json.dumps({"width": w, "height": h, "channels": n}) + "\n")
    sys.stdout.write(base64.b64encode(rows).decode("ascii"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    if sys.argv[1:3] in (["--thumbnail", "--"], ["--gallery-thumbnail", "--"]):
        sys.exit(_thumbnail_main(sys.argv[3:]))
    sys.exit(2)
