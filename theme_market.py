"""Omarchy Theme Marketplace. Search its gallery and resolve the selected project's GitHub URL.

Only the official gallery and its preview CDN are queried while browsing. An explicit
confirmation is required in the UI before cloning a repository. Never run the site's command.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

import theme_core
from i18n import _
from wallpaper import theme_core as shared

SITE = "https://themes.omarchy.org"
CDN = "https://cdn.themes.omarchy.org/v1/previews/"
REPO = re.compile(r"https://github\.com/[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/([a-zA-Z0-9][a-zA-Z0-9._-]{0,99}?)(?:\.git)?")
REVISION = re.compile(r"[0-9a-f]{40}")
PAGE_LIMIT = 1024 * 1024


@dataclass
class Entry:
    name: str
    slug: str
    revision: str = ""
    artist: str = ""


class Gallery(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []
        self.more = False
        self.cards = False
        self.entry = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "data-cards" in a or a.get("data-gallery-target") == "grid":
            self.cards = True
        if not self.cards:
            return
        if a.get("data-gallery-target") == "more":
            self.more = a.get("data-last") == "false"
        if "data-theme-slug" in a:
            self.entry = None
            slug = a["data-theme-slug"]
            name = shared.plain_text(a.get("data-theme-name") or "", limit=80).strip()
            if name and theme_core.valid_slug(slug) and len(self.entries) < 60:
                self.entry = Entry(name, slug)
                self.entries.append(self.entry)
        if self.entry is None:
            return
        if tag == "img":
            prefix = CDN + self.entry.slug + "/"
            for src in (a.get("srcset") or a.get("src") or "").split(","):
                url = src.strip().partition(" ")[0]
                if url.startswith(prefix):
                    revision = url[len(prefix):].partition("/")[0]
                    if REVISION.fullmatch(revision):
                        self.entry.revision = revision
        if tag == "a" and (a.get("href") or "").startswith("/artists/"):
            self.entry.artist = shared.plain_text(a["href"][9:], limit=60)


def search(query: str, page: int = 1) -> tuple[list[Entry], bool]:
    url = SITE + "/?" + urlencode({"q": query.strip()[:120], "page": page})
    # This is the site's own Load more request. Without the header page N repeats pages 1…N.
    data, ok = shared.read_bounded_output(
        ["curl", "--disable", "--silent", "--fail", "--proto", "=https", "--max-time", "18",
         "--max-filesize", str(PAGE_LIMIT), "-H", "X-Gallery-Append: 1", "--", url],
        max_bytes=PAGE_LIMIT, timeout=20)
    parser = Gallery()
    if ok:
        parser.feed(data.decode("utf-8", "replace"))
        parser.close()
    if not parser.cards:
        raise OSError(_("Could not load themes from themes.omarchy.org."))
    return parser.entries, parser.more


def cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "settings-manager/theme-previews"


def preview(entry: Entry) -> Path | None:
    if not theme_core.valid_slug(entry.slug) or not REVISION.fullmatch(entry.revision):
        return None
    dest = cache_dir() / f"{entry.slug}-{entry.revision}.webp"
    if dest.is_file() and not dest.is_symlink():
        return dest
    data = shared.fetch_https(f"{CDN}{entry.slug}/{entry.revision}/480.webp", 2 * 1024 * 1024)
    if not data or not shared.is_image_data(data):
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    shared._atomic_write_bytes(dest, data, mode=0o600)
    return dest


def slug_for(repo: str) -> str:
    match = REPO.fullmatch(repo)
    if match:
        slug = match[1].lower().removeprefix("omarchy-").removesuffix("-theme")
        if theme_core.valid_slug(slug):
            return slug
    raise ValueError(_("not a GitHub theme repository: {0}").format(repo))


def repository(entry: Entry) -> str:
    if not theme_core.valid_slug(entry.slug):
        raise ValueError("Invalid theme")
    data = shared.fetch_https(f"{SITE}/themes/{entry.slug}", PAGE_LIMIT)
    if not data:
        raise OSError(_("Could not load themes from themes.omarchy.org."))
    match = re.search(r'data-copy-text-value="omarchy theme install ([^"]{1,200})"', data.decode("utf-8", "replace"))
    if not match:
        raise ValueError(_("No supported GitHub repository found."))
    slug_for(match[1])
    return match[1]


def install(repo: str) -> str:
    """Stage in a private folder on the destination filesystem. Keep .git so Omarchy
    recognises an installed theme and restricts which files it stages on Apply."""
    slug = slug_for(repo)
    dest = theme_core.USER_THEMES / slug
    if os.path.lexists(dest) or os.path.lexists(theme_core.SYSTEM_THEMES / slug):
        raise FileExistsError(_("a theme named “{0}” is already installed").format(slug))
    if shutil.which("omarchy-git-url-check"):
        _out, ok = shared.read_bounded_output(["omarchy-git-url-check", repo], max_bytes=65536, timeout=10)
        if not ok:
            raise ValueError(_("Omarchy refuses this repository URL: {0}").format(repo))
    dest.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "https"}
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".download-") as tmp:
        stage = Path(tmp) / "theme"
        _out, ok = shared.read_bounded_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "http.followRedirects=false",
             "clone", "--depth=1", "--quiet", "--", repo, str(stage)],
            max_bytes=65536, timeout=180, env=env, own_group=True)
        if not ok or not (stage / ".git").is_dir():
            raise OSError(_("git clone failed for {0}").format(repo))
        if not any((stage / f).is_file() and not (stage / f).is_symlink()
                   for f in ("colors.toml", "alacritty.toml")):
            raise ValueError(_("Missing theme colours."))
        # GNU mv -Tn refuses an existing directory, even an empty one created during the clone.
        _out, ok = shared.read_bounded_output(["mv", "-Tn", "--", str(stage), str(dest)],
                                          max_bytes=4096, timeout=10)
        if not ok or stage.exists():
            raise OSError(_("Could not install {0}").format(slug))
    return slug
