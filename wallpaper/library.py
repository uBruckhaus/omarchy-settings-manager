"""Operations shared by the library, web results and wallpaper menus."""
from __future__ import annotations

import threading

import plugins_core
import theme_core as themes
from i18n import _
from . import theme_ai as ai, theme_auto as auto, theme_core as core
from . import theme_custom, wallpaper_search as wallhaven, web_images

MAX_FILES = 10


def load(slug):
    choices = [t for t in core.discover_themes() if themes.valid_slug(t.slug) and themes.inside_roots(t.path)]
    current = next((t for t in choices if t.current), None)
    theme = next((t for t in choices if t.slug == slug), current or next(iter(choices), None))
    files = core.list_backgrounds(None, theme) if theme else []
    settings = auto.settings()
    return dict(choices=choices, theme=theme, files=files, current=auto.current_background(),
                workspaces=auto.load_workspace_map().get(theme.slug, {}) if theme else {},
                assignments=auto.load_workspace_themes(), settings=settings,
                helpers=ai.ready_helpers() if settings.get("ask_ai") is True else [],
                running=bool(plugins_core.places_of(plugins_core.bar_layout(plugins_core.shell_config()),
                                                    themes.THEME_MANAGER_ID)))


def add_files(slug, paths):
    added, errors = [], []
    for path in paths[:MAX_FILES]:
        try:
            added.append(core.add_background_file(None, slug, path))
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
    if not added:
        raise ValueError(errors[0] if errors else _("Nothing added"))
    return ", ".join(p.name for p in added) + (" · " + errors[0] if errors else "")


def paste(slug):
    image = core.clipboard_image()
    if image:
        return core.add_background_data(None, slug, image[1], "pasted-image").name
    return add_files(slug, core.clipboard_files())


def change(theme, item, *, delete=False):
    """Recheck the file and its protection before acting on an old tile."""
    files = core.list_backgrounds(None, theme)
    if item not in files:
        raise FileNotFoundError(item.name)
    receipts = []
    if delete:
        if not item.deletable:
            raise PermissionError(item.locked_reason)
        core.remove_wallpaper(None, item.path, receipt=receipts)
    else:
        core.set_wallpaper_hidden(None, theme, item, not item.hidden)
    if core.current_theme() == theme.slug:
        if core.sync_enabled():
            core.sync_current_theme()
        # A checked copy can still exist even after its original was hidden.
        active = auto.current_background()
        if active and active.name == item.name and (delete or not item.hidden):
            for other in auto.visible_wallpapers(theme):
                if core.set_desktop_background(other):
                    break
    return receipts


def apply(theme, item):
    if item.hidden or item not in core.list_backgrounds(None, theme):
        raise FileNotFoundError(item.name)
    if core.current_theme() != theme.slug:
        result = themes.switch_with_look(theme.slug, str(item.path))
        if not result["ok"]:
            raise ValueError(result["error"])
        if result.get("look_pending"):
            return _("Could not apply all font and effect settings.")
    elif not core.set_desktop_background(item.path):
        raise ValueError(_("Could not set background"))
    return item.name


def assign(theme, item, selected, original):
    """Only update workspaces whose checkboxes changed."""
    if item is None:
        for ws in sorted(selected ^ original):
            auto.set_workspace_theme(ws, theme.slug if ws in selected else None)
        if selected:
            auto.update_settings(workspace_themes=True)
        return
    with auto.locked():
        mapping = auto.load_workspace_map()
        group = mapping.setdefault(theme.slug, {})
        for ws in original - selected:
            if group.get(ws) == item.name:
                del group[ws]
        group.update({ws: item.name for ws in selected})
        auto.save_workspace_map(mapping)
        if selected:
            auto.update_settings(workspace_wallpapers=True)
        focused = auto.active_workspace()
        if focused and theme.slug == core.current_theme():
            auto.on_workspace(focused)


def web_source(item):
    return web_images if isinstance(item, web_images.WebPicture) else wallhaven


def web_path(item, thumb=False):
    if isinstance(item, web_images.WebPicture):
        return web_images.get(item.url)
    return wallhaven.fetch_thumb(item) if thumb else wallhaven.fetch_preview(item)


def download(theme, item, use):
    source = web_source(item)
    if source.already_added(None, theme.slug, item):
        name = (web_images.file_name_of(item.url, web_images.get(item.url))
                if source is web_images else item.file_name)
    else:
        name = source.download(None, theme.slug, item).name
    if use:
        wall = next((w for w in core.list_backgrounds(None, theme) if w.name == name), None)
        if wall is None or wall.hidden:
            raise ValueError(_("{0} is already in this theme").format(name))
        return apply(theme, wall)
    return name


class Search:
    """Buffer unused results so changing batch size never skips pictures."""

    def __init__(self, query, images=()):
        self.query = query
        self.pending = list(images)
        self.page = 1
        self.last = 1 if query else 0
        self.seen = {image.id for image in images}

    @property
    def more(self):
        return bool(self.pending) or self.page <= self.last

    def take(self, count):
        if len(self.pending) < count and self.page <= self.last:
            try:
                results, self.last = wallhaven.search(self.query, self.page)
            except OSError:
                if not self.pending:
                    raise
            else:
                self.page += 1
                for item in results:
                    if item.id not in self.seen:
                        self.pending.append(item)
                        self.seen.add(item.id)
        batch, self.pending = self.pending[:count], self.pending[count:]
        return batch


def ask(theme, helper, words, count, seen, rejected, *, run_id=None):
    settings = auto.settings()
    if settings.get("ask_ai") is not True:
        raise ValueError(_("Ask AI"))
    try:
        return ai.ask_wallpapers(helper, words, theme.name, theme_custom.load_palette(theme).colors,
                                 rejected, web=ai.searches_web(helper, settings), count=count, seen=seen, run_id=run_id)
    finally:
        ai.release_local()


class Preview:
    """Serialize desktop IPC. A slow web fetch must never outlive a key release."""

    def __init__(self):
        self.lock = threading.Lock()
        self.token = None
        self.shown = False

    def show(self, token, item):
        path = item.path if isinstance(item, core.WallpaperInfo) else web_path(item)
        with self.lock:
            if token is not self.token:
                return False
            if not path or not core.show_background(path):
                raise ValueError(_("Could not set background"))
            self.shown = True
            return True

    def restore(self):
        with self.lock:
            if self.token is None and self.shown:
                self.shown = False
                core.restore_background()
