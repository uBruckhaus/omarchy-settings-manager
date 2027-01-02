"""Bounded file lists and browser image streams. Drops are always copies."""
from gi.repository import Gdk, Gio, GLib

from i18n import _
from . import library, theme_core

IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp")


def drop_source_kind(drop) -> tuple[str, str] | None:
    """What to read from a drop: ("files", "text/uri-list"), ("bytes", mime)
    or ("text", "text/plain…"); None if nothing usable is offered."""
    mimes = list(drop.get_formats().get_mime_types() or [])
    if "text/uri-list" in mimes:
        return "files", "text/uri-list"
    for mime in mimes:
        base = mime.split(";", 1)[0].strip().lower()
        if base in IMAGE_MIMES or (base == "application/octet-stream"
                                   and theme_core.offered_file_name(mime)):
            return "bytes", mime
    for mime in ("text/plain;charset=utf-8", "text/plain"):
        if mime in mimes:
            return "text", mime
    return None


def read_drop(drop, slug, action, toast):
    kind = drop_source_kind(drop)
    if not kind:
        return False
    what, mime = kind
    binary = what == "bytes"
    limit = theme_core.MAX_BACKGROUND_BYTES if binary else 1024 * 1024
    cancel = Gio.Cancellable()
    data = bytearray()

    def finish(ok):
        if cancel.is_cancelled():
            return
        if timer[0]:
            GLib.source_remove(timer[0])
        cancel.cancel()
        drop.finish(Gdk.DragAction.COPY if ok else 0)
        if not ok:
            toast(_("Nothing added"))
            return
        if binary:
            name = theme_core.offered_file_name(mime) or "dropped-image"
            action(lambda: theme_core.add_background_data(None, slug, bytes(data), name).name)
        else:
            action(lambda: library.add_files(slug, theme_core.parse_file_list(
                data.decode("utf-8", "replace"), limit=library.MAX_FILES)))

    def read(source, result):
        if cancel.is_cancelled():
            return
        try:
            if source is drop:
                stream, _mime = drop.read_finish(result)
            else:
                stream = source
                chunk = stream.read_bytes_finish(result).get_data()
                if not chunk:
                    finish(True)
                    return
                data.extend(chunk)
                if len(data) > limit:
                    finish(False)
                    return
            stream.read_bytes_async(1024 * 1024, GLib.PRIORITY_DEFAULT, cancel, read)
        except GLib.Error:
            finish(False)

    def expired():
        timer[0] = 0
        finish(False)
        return False

    timer = [GLib.timeout_add_seconds(30 if binary else 5, expired)]
    drop.read_async([mime], GLib.PRIORITY_DEFAULT, cancel, read)
    return True
