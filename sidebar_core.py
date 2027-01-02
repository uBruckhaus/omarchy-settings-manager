"""Settings Manager: the sidebar's groups (no GTK; tested in tests/test_sidebar_core.py).

As Maprisma Settings (flutter_app/lib/home.dart, `NavGroup` and `Sidebar`): the sidebar is a list
of group cards, each `{name, topic, collapsed, pages}`. The default groups go by topic (as KDE's
System Settings, macOS and Windows group theirs), Settings last on its own in a group without a
name. A built-in group shows its topic's name in the window's language while the user hasn't
named it; a group the user renamed keeps that name. An older flat `sidebar_order` (pages with
"---" separators) turns into groups: each separator starts a new one.

Every change makes a new list (the old one is never changed), so the window can compare, save
and redraw it."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

from i18n import _

SEPARATOR = "---"
NAME_LIMIT = 40
MAX_GROUPS = 25        # more groups than pages make no sense; keeps settings.json small

DEFAULT_WIDTH = 280      # the narrowest default (as Maprisma Settings); wider when a name needs it
MIN_WIDTH = 180
MAX_WIDTH = 480
PAGE_ROOM = 408          # what a page keeps next to the sidebar before the sidebar gets narrower

# The default groups: (topic, pages). A page no topic lists goes into System.
TOPICS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("apps", ("home", "system_apps", "apps", "plugins", "applications", "notifications", "shortcuts")),
    ("network", ("network", "bluetooth")),
    ("look", ("appearance", "theme", "wallpaper", "presets", "bar")),
    ("devices", ("displays", "sound", "input")),
    ("ai", ("ai", "voice")),
    ("system", ("power", "optimize", "time", "storage", "about")),
    ("", ("settings",)),
)

# A group's symbol: a built-in group's by its topic, a group the user made a folder. None of them
# is a page's symbol too: every symbol in the sidebar is its own (tests check it).
GROUP_ICONS = {
    "apps": "focus-windows-symbolic",
    "network": "network-workgroup-symbolic",
    "look": "color-select-symbolic",
    "devices": "computer-symbolic",
    "ai": "applications-science-symbolic",
    "system": "applications-system-symbolic",
    "": "folder-symbolic",
}
NEW_GROUP_ICON = "folder-new-symbolic"

_ids = itertools.count(1)


# Everyday preset keeps core daily and Day-1 Omarchy pages visible and hides power-user pages.
EVERYDAY_PAGES: frozenset[str] = frozenset({
    "home", "system_apps", "apps", "applications", "shortcuts", "network", "bluetooth",
    "appearance", "theme", "wallpaper", "displays", "sound", "input", "power", "time", "storage", "about", "settings",
})


@dataclass
class Group:
    """A group of the sidebar. `id` only tells groups apart while the window runs (not saved)."""
    name: str = ""
    topic: str = ""
    collapsed: bool = False
    hidden: bool = False
    pages: list[str] = field(default_factory=list)
    id: int = field(default_factory=lambda: next(_ids))

    def copy(self, **changes) -> "Group":
        values = {"name": self.name, "topic": self.topic, "collapsed": self.collapsed,
                  "hidden": self.hidden, "pages": list(self.pages), "id": self.id}
        values.update(changes)
        return Group(**values)

    @property
    def shown(self) -> str:
        """The name the sidebar shows ('' none: a grab bar instead of a heading)."""
        return self.name or topic_name(self.topic)

    def to_json(self) -> dict:
        out = {"name": self.name, "collapsed": self.collapsed, "pages": list(self.pages)}
        if self.topic:
            out["topic"] = self.topic
        if self.hidden:
            out["hidden"] = True
        return out


def topic_name(topic: str) -> str:
    """A built-in group's name in the window's language ('' for none)."""
    names = {
        "apps": _("Apps & Windows"),
        "network": _("Network"),
        "look": _("Appearance & Style"),
        "devices": _("Input & Output"),
        "ai": _("AI & Voice"),
        "system": _("System"),
    }
    return names.get(topic, "")


def group_icon(group: Group) -> str:
    return GROUP_ICONS.get(group.topic, GROUP_ICONS[""])


def clean_name(raw) -> str:
    """A group name as it is kept: text only (no control or line characters), trimmed, capped."""
    if not isinstance(raw, str):
        return ""
    return "".join(c for c in raw if c.isprintable()).strip()[:NAME_LIMIT]


def can_add(groups: list[Group]) -> bool:
    """Whether another group may be added (New group, Start a new group below)."""
    return len(groups) < MAX_GROUPS


def copy_all(groups: list[Group]) -> list[Group]:
    return [g.copy() for g in groups]


def default_groups(page_keys) -> list[Group]:
    known = list(page_keys)
    groups = [Group(topic=topic, pages=[p for p in pages if p in known]) for topic, pages in TOPICS]
    placed = {p for g in groups for p in g.pages}
    system = next(g for g in groups if g.topic == "system")
    system.pages.extend(p for p in known if p not in placed)
    return groups


def groups_from_order(order: list[str]) -> list[Group]:
    """A flat order's separators become group boundaries (an old `sidebar_order`)."""
    out = [Group()]
    for item in order:
        if item == SEPARATOR:
            out.append(Group())
        else:
            out[-1].pages.append(item)
    return [g for g in out if g.pages] or [Group()]


def merge_groups(saved, page_keys) -> list[Group]:
    """Saved groups made fit: unknown or doubled pages go, pages added since they were saved come
    in after the page they follow in `page_keys` (else at the start of the first group)."""
    keys = list(page_keys)
    if not isinstance(saved, list) or not saved:
        return default_groups(keys)
    known = set(keys)
    seen: set[str] = set()
    out: list[Group] = []
    for raw in saved:
        if len(out) >= MAX_GROUPS:
            break                  # the pages of groups past the cap come back below, as new pages
        if not isinstance(raw, dict):
            continue
        name = clean_name(raw.get("name"))
        topic = raw.get("topic") if isinstance(raw.get("topic"), str) else ""
        pages = []
        for page in raw.get("pages") if isinstance(raw.get("pages"), list) else ():
            if isinstance(page, str) and page in known and page not in seen:
                seen.add(page)
                pages.append(page)
        out.append(Group(name=name, topic=topic if topic in GROUP_ICONS else "",
                         collapsed=raw.get("collapsed") is True,
                         hidden=raw.get("hidden") is True, pages=pages))
    if not out:
        return default_groups(keys)
    for i, page in enumerate(keys):
        if page in seen:
            continue
        before = keys[i - 1] if i > 0 else None
        home = next((g for g in out if before in g.pages), None) if before else None
        if home is None:
            out[0].pages.insert(0, page)
        else:
            home.pages.insert(home.pages.index(before) + 1, page)
        seen.add(page)
    for group in out:
        if "settings" in group.pages:
            group.hidden = False
    return out


def to_json(groups: list[Group]) -> list[dict]:
    return [g.to_json() for g in groups]


def visible(groups: list[Group], hidden, include_hidden_groups: bool = False) -> list[Group]:
    """The groups as the sidebar shows them: pages `hidden(page)` says are hidden (and hidden
    groups unless `include_hidden_groups` is True or they contain `settings`) are left out."""
    return [g.copy(pages=[p for p in g.pages if not hidden(p)])
            for g in groups if include_hidden_groups or not g.hidden or "settings" in g.pages]


def with_hidden(shown: list[Group], old: list[Group], hidden) -> list[Group]:
    """`shown` (changed by the user) with hidden groups and hidden pages of `old` back in their
    place, so reordering/editing visible items never drops hidden ones."""
    nxt = copy_all(shown) or []
    shown_ids = {g.id for g in nxt}
    for gi, group in enumerate(old):
        if group.hidden and group.id not in shown_ids:
            nxt.insert(min(gi, len(nxt)), group.copy(pages=[]))
            shown_ids.add(group.id)
    if not nxt:
        nxt = [Group()]
    for group in old:
        for i, page in enumerate(group.pages):
            if any(page in g.pages for g in nxt):
                continue
            if not hidden(page) and not group.hidden:
                continue
            home = next((g for g in nxt if g.id == group.id), nxt[0])
            home.pages.insert(min(i, len(home.pages)), page)
    return nxt


def set_group_hidden(groups: list[Group], group: int, hidden: bool) -> list[Group]:
    nxt = copy_all(groups)
    if not (0 <= group < len(nxt)):
        return nxt
    if hidden and "settings" in nxt[group].pages:
        return nxt
    nxt[group] = nxt[group].copy(hidden=hidden)
    return nxt


def unhide_all_groups(groups: list[Group]) -> list[Group]:
    return [g.copy(hidden=False) for g in groups]


def clean_hidden_pages(raw, page_keys) -> list[str]:
    """Sanitize a saved `hidden_pages` list: known keys only, unique, never hiding `settings`."""
    if not isinstance(raw, list):
        return []
    known = set(page_keys)
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item in known and item != "settings" and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def clean_pinned_pages(raw, page_keys) -> list[str]:
    """Sanitize a saved `sidebar_pinned` list: known keys only, unique."""
    if not isinstance(raw, list):
        return []
    known = set(page_keys)
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item in known and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def toggled_pinned(pinned: list[str], page: str, page_keys) -> list[str]:
    """Toggle `page` in `pinned` (preserving order; appending if not pinned)."""
    clean = clean_pinned_pages(pinned, page_keys)
    if page in clean:
        return [p for p in clean if p != page]
    if page not in set(page_keys):
        return clean
    return [*clean, page]


def preset_hidden_pages(preset: str, page_keys) -> list[str]:
    """Return `hidden_pages` for a named sidebar preset ('everyday' or 'power')."""
    if preset == "everyday":
        return [p for p in page_keys if p not in EVERYDAY_PAGES and p != "settings"]
    return []


def moved_group(groups: list[Group], src: int, dst: int) -> list[Group]:
    """The group at `src` moved to `dst` (its index after the move)."""
    nxt = copy_all(groups)
    if not (0 <= src < len(nxt)):
        return nxt
    group = nxt.pop(src)
    nxt.insert(max(0, min(dst, len(nxt))), group)
    return nxt


def moved_page(groups: list[Group], page: str, group: int, index: int) -> list[Group]:
    """`page` put into group `group` before the page at `index` (as counted before the move; the
    group's length: at its end)."""
    nxt = copy_all(groups)
    if not (0 <= group < len(nxt)):
        return nxt
    for gi, g in enumerate(nxt):
        if page in g.pages:
            at = g.pages.index(page)
            g.pages.pop(at)
            if gi == group and at < index:
                index -= 1
    if page == "settings":
        nxt[group].hidden = False
    target = nxt[group].pages
    target.insert(max(0, min(index, len(target))), page)
    return nxt


def with_new_group(groups: list[Group], name: str, page: str | None = None) -> list[Group]:
    """A new group at the end (named `name`, may be ''), with `page` moved into it."""
    nxt = copy_all(groups)
    if not can_add(nxt):
        return nxt
    if page is not None:
        for g in nxt:
            if page in g.pages:
                g.pages.remove(page)
    return [*nxt, Group(name=clean_name(name), pages=[page] if page is not None else [])]


def split(groups: list[Group], group: int, index: int) -> list[Group]:
    """The pages after `index` in group `group` go into a new group without a name below it."""
    nxt = copy_all(groups)
    if not (0 <= group < len(nxt)) or not (0 <= index < len(nxt[group].pages) - 1) or not can_add(nxt):
        return nxt
    rest = nxt[group].pages[index + 1:]
    del nxt[group].pages[index + 1:]
    nxt.insert(group + 1, Group(pages=rest))
    return nxt


def deleted(groups: list[Group], group: int) -> list[Group]:
    """Group `group` goes; its pages move to the end of the group above (the first one: to the
    start of the group below). The last group left only loses its name."""
    nxt = copy_all(groups)
    if not (0 <= group < len(nxt)):
        return nxt
    gone = nxt.pop(group)
    if not nxt:
        return [gone.copy(name="", topic="")]
    if group > 0:
        nxt[group - 1].pages.extend(gone.pages)
    else:
        nxt[0].pages[0:0] = gone.pages
    if "settings" in gone.pages:
        nxt[max(0, group - 1)].hidden = False
    return nxt


def renamed(groups: list[Group], group: int, name: str) -> list[Group]:
    """Group `group` named `name`; '' (or its own topic's name) gives a built-in group its
    translated topic name back."""
    nxt = copy_all(groups)
    if not (0 <= group < len(nxt)):
        return nxt
    name = clean_name(name)
    g = nxt[group]
    nxt[group] = g.copy(name="" if g.topic and name == topic_name(g.topic) else name)
    return nxt


def toggled(groups: list[Group], group: int) -> list[Group]:
    nxt = copy_all(groups)
    if not (0 <= group < len(nxt)):
        return nxt
    nxt[group] = nxt[group].copy(collapsed=not nxt[group].collapsed)
    return nxt


def index_of(groups: list[Group], gid) -> int | None:
    """Where the group with id `gid` is now (None: gone). Menus and drops name a group by its id,
    so a change in between can't make them act on another group."""
    return next((i for i, g in enumerate(groups) if g.id == gid), None)


def label(groups: list[Group], i: int) -> str:
    """A group's name as the user sees it (a group without one by its place)."""
    return groups[i].shown or _("Group {0}").format(i + 1)


def flat_pages(groups: list[Group]) -> list[str]:
    return [p for g in groups for p in g.pages]


def saved_width(raw) -> int | None:
    """A width the user dragged (None: not set, the sidebar fits its names)."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return None
    return clamp_width(raw)


def fitting_width(need: int) -> int:
    """The width without one the user dragged: DEFAULT_WIDTH, or wider (up to MAX_WIDTH) when a
    name needs it (another language, a larger text size, a long group name)."""
    return max(DEFAULT_WIDTH, min(MAX_WIDTH, need))


def clamp_width(raw) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return DEFAULT_WIDTH
    return int(max(MIN_WIDTH, min(MAX_WIDTH, raw)))


def effective_width(wanted: int, window_width: int) -> int:
    """The width the sidebar gets beside a page: as the user wanted it, but a page keeps
    PAGE_ROOM next to it (never under MIN_WIDTH)."""
    if window_width <= 0:
        return clamp_width(wanted)
    return max(MIN_WIDTH, min(clamp_width(wanted), window_width - PAGE_ROOM))
