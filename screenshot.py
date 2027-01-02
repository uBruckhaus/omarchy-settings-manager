"""F12: a picture of Settings Manager's window, for telling what is wrong (as AI Playground's key).

The picture goes to ~/Pictures/Settings Manager/settings-manager-<date>-<time>.png (never over an
older one); a dialog then names the file and takes an optional note, written next to it as a .txt
with the picture's name. Settings › "F12 saves a screenshot" turns the key off. Nothing is uploaded
and no other program is started: the window draws itself into the picture (Gtk.WidgetPaintable)."""

from __future__ import annotations

import os
import time
from pathlib import Path

from gi.repository import Adw, Gdk, GLib, Gtk

from i18n import _

NOTE_LIMIT = 4000
PREFIX = "settings-manager"
FRAME_RETRIES = 50


def folder() -> Path:
    pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
    return Path(pictures or Path.home() / "Pictures") / "Settings Manager"


def private_folder(where: Path) -> int:
    """A handle on the screenshot folder: made 0700 when missing; only a real folder (not a link)
    owned by this user and not writable by others is used. The caller closes the handle."""
    where.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(where, 0o700)
    except FileExistsError:
        pass
    fd = os.open(where, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise PermissionError(f"{where} is not a private folder of yours")
    if info.st_mode & 0o077:
        os.fchmod(fd, 0o700)
    return fd


def _taken(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def free_name(fd: int, stamp: str) -> str:
    """settings-manager-<stamp>.png, or -2, -3 … when it or its note already exists."""
    name, n = f"{PREFIX}-{stamp}.png", 2
    while _taken(fd, name) or _taken(fd, name[:-4] + ".txt"):
        name = f"{PREFIX}-{stamp}-{n}.png"
        n += 1
    return name


def write_new(fd: int, name: str, data: bytes):
    """A new file in the folder (never through a link, never over an existing file); written
    completely or not left behind at all."""
    out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
    try:
        view = memoryview(data)
        while view:
            written = os.write(out, view)
            if written <= 0:
                raise OSError("the picture could not be written")
            view = view[written:]
        os.fsync(out)
    except BaseException:
        os.close(out)
        os.unlink(name, dir_fd=fd)
        raise
    os.close(out)


def save_note(picture: Path, text: str) -> Path | None:
    text = text.strip()[:NOTE_LIMIT]
    if not text:
        return None
    fd = private_folder(picture.parent)
    try:
        write_new(fd, picture.stem + ".txt", (text + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return picture.with_suffix(".txt")


def handle_key(app, window, keyval, state):
    # Allow screenshots of modal dialogs, but never stack the note prompt on itself.
    if (keyval != Gdk.KEY_F12 or state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK)
            or not app.settings["screenshot_key"]):
        return False
    if not getattr(window, "_taking_screenshot", False):
        window._taking_screenshot = True
        take(app, window, Gtk.WidgetPaintable.new(window))
    return True


def take(app, window, paintable, retries=FRAME_RETRIES) -> None:
    """The window as it is now into a PNG, then the dialog for a note (app: the SettingsManager)."""
    width, height = window.get_width(), window.get_height()
    if width <= 0 or height <= 0 or not window.get_mapped():
        window._taking_screenshot = False
        return
    try:
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is None and retries:
            # Keep the same paintable until GTK delivers a frame. Recreating it
            # during an animation can keep sampling an invalidated window.
            if retries == FRAME_RETRIES:
                window.queue_draw()
            GLib.timeout_add(50, take, app, window, paintable, retries - 1)
            return
        if node is None:
            raise OSError(_("The window drew nothing."))
        texture = window.get_renderer().render_texture(node, None)
        where = folder()
        fd = private_folder(where)
        try:
            name = free_name(fd, time.strftime("%Y%m%d-%H%M%S"))
            write_new(fd, name, texture.save_to_png_bytes().get_data())
        finally:
            os.close(fd)
        path = where / name
    except (OSError, GLib.Error, TypeError) as error:
        window._taking_screenshot = False
        app.toast(_("The screenshot could not be saved: {0}").format(getattr(error, "message", None) or error))
        return
    dialog = Adw.AlertDialog(heading=_("Screenshot saved"),
                             body=_("Saved as {0}").format(str(path).replace(str(Path.home()), "~", 1)))
    entry = Gtk.Entry(placeholder_text=_("What is wrong? (optional)"), activates_default=True, max_length=NOTE_LIMIT)
    dialog.set_extra_child(entry)
    app.guard(entry)                                # paste only through the bounded read
    dialog.add_response("done", _("Done"))
    dialog.set_default_response("done")
    dialog.set_close_response("done")

    def done(_dialog, _response):
        window._taking_screenshot = False
        try:
            save_note(path, entry.get_text())
        except OSError as error:
            app.toast(_("The note could not be saved: {0}").format(error.strerror or error))
    dialog.connect("response", done)
    dialog.present(window)
