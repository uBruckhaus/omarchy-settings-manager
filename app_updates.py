"""Install reviewed Maprisma builds in the user's existing Linux install location."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time

import apps_core as apps
from i18n import _
import plugins_core as core
import release_pins


class Cancelled(Exception):
    pass


def _check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled()


def _download(image, dest, progress, cancel):
    """Use curl's HTTPS-only redirect handling and an exact byte limit."""
    argv = ["curl", "-q", "--fail", "--silent", "--location", "--max-redirs", "5",
            "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "15",
            "--max-time", "300", "--max-filesize", str(image["size"]), "-o", str(dest), "--", image["url"]]
    deadline = time.monotonic() + 310
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            while proc.poll() is None:
                _check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise ValueError(_("Download failed"))
                size = dest.stat().st_size if dest.exists() else 0
                progress(_("Downloading…"), min(size / image["size"], 1))
                cancel.wait(0.2)
            if proc.returncode:
                raise ValueError(_("Download failed"))
        finally:
            if proc.poll() is None:
                proc.kill()


def _verify(path, image):
    if apps._private(path, stat.S_ISREG) and path.stat().st_size == image["size"]:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == image["sha256"]:
                return
    raise ValueError(_("The download does not match the reviewed release."))


def _validate_bundle(folder, entry, version):
    binary = entry["bins"][0]
    required = [binary, "lib/libapp.so", "lib/libflutter_linux_gtk.so"]
    if entry["key"] == "mail":
        required.extend(["bin/omamail", "bin/maprisma-mail-mcp"])
    if (apps._tarball_version(folder) != version
            or not all(apps._private(folder / name, stat.S_ISREG) for name in required)
            or not all(os.access(folder / name, os.X_OK) for name in required if not name.startswith("lib/"))):
        raise ValueError(_("The release is incompatible with this installation."))


def _extract(image, entry, version):
    # Only the verified Type 2 runtime is invoked, in extraction mode. Never start AppRun.
    root = image.parent
    subprocess.run([str(image), "--appimage-extract"], cwd=root,
                   env={"HOME": str(root), "PATH": "/usr/bin:/bin"}, timeout=60, check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    usr = root / "squashfs-root/usr"
    folder = usr / "lib" / entry["lib"]
    _validate_bundle(folder, entry, version)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        src = usr / "share" / entry["lib"] / name
        if apps._private(src, stat.S_ISREG):
            target = folder / "share" / entry["lib"]
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target / name)
    return folder


def _current(entry, app):
    """Resolve the target again, solely from our catalog and the live filesystem."""
    actual = apps.detect_maprisma(entry, {}, {}, {"exes": set(), "args": set()})
    field = "folder" if app["how"] == "tarball" else "file"
    if (not actual or actual["how"] != app["how"] or actual["version"] != app["version"]
            or not actual[field] or app.get(field) != actual[field]):
        raise ValueError(_("Installation changed. Check for updates again."))
    target = Path(actual[field])
    if app["how"] == "tarball":
        if not actual["program"] or target.parent not in (apps.LOCAL_LIB, apps.LOCAL_OPT):
            raise ValueError(_("The release is incompatible with this installation."))
    elif (target.parent != apps.APPLICATIONS or not apps._private(target.parent, stat.S_ISDIR)
          or not apps._private(target, stat.S_ISREG)):
        raise ValueError(_("The release is incompatible with this installation."))
    return target


def _exchange(left, right):
    # GNU mv uses renameat2(RENAME_EXCHANGE). No gap in which launchers point nowhere.
    result = core.run(["/usr/bin/mv", "--no-copy", "--exchange", "-T", "--", str(left), str(right)])
    if not result.ok:
        raise OSError(result.text() or _("Update failed"))


def _activate(target, replacement, entry, version, image, bundle):
    # Keep the old build outside temporary storage even if post-install checks fail.
    dest = target.parent / image["name"]
    existing = not bundle and apps._lstat(dest) is not None
    if existing:
        _verify(dest, image)
        if not os.access(dest, os.X_OK):
            raise ValueError(_("The release is incompatible with this installation."))
    backup_dir = Path(tempfile.mkdtemp(prefix=".previous-" + entry["key"] + "-", dir=target.parent))
    backup = backup_dir / target.name
    if bundle:
        replacement.rename(backup)
    else:
        # Keep launchers pointing at the old versioned filename working after the upgrade.
        backup.symlink_to(dest.name)
        if not existing:
            os.link(replacement, dest)  # refuses to overwrite an existing destination
    try:
        _exchange(target, backup)
    except OSError:
        if not bundle and not existing and backup.is_symlink() and dest.samefile(replacement):
            dest.unlink()
        raise
    try:
        if bundle:
            _validate_bundle(target, entry, version)
        elif not target.samefile(dest):
            raise ValueError(_("Update failed"))
        else:
            _verify(dest, image)
    except (OSError, ValueError):
        _exchange(target, backup)
        if not bundle and not existing and dest.samefile(replacement):
            dest.unlink()
        raise
    return backup


def install(app, progress, cancel):
    """Run on a worker thread. A successful return is the location of the previous build."""
    entry = next((e for e in apps.CATALOG if e["key"] == app.get("key") and e["repo"] == app.get("repo")), None)
    if not entry or app.get("how") not in ("tarball", "appimage"):
        raise ValueError(_("The release is incompatible with this installation."))
    release = release_pins.pinned_release(entry["repo"])
    image = apps.reviewed_image(entry["repo"])
    if not release or not image or not apps.newer(release["version"], app.get("version") or ""):
        raise ValueError(_("Installation changed. Check for updates again."))
    version = release["version"]
    target = _current(entry, app)
    original = target.stat()
    bundle = app["how"] == "tarball"
    _check_cancel(cancel)
    with tempfile.TemporaryDirectory(prefix=".settings-update-", dir=target.parent) as tmp:
        download = Path(tmp) / image["name"]
        _download(image, download, progress, cancel)
        _check_cancel(cancel)
        progress(_("Verifying download…"), None)
        _verify(download, image)
        download.chmod(0o755)
        replacement = download
        if bundle:
            progress(_("Preparing update…"), None)
            replacement = _extract(download, entry, version)
        # Never kill a running app or a helper with unsent work. The user can cancel this wait.
        while apps._is_running(apps.running_processes(), str(target), str(target) if bundle else ""):
            progress(_("Close {0} to finish installing.").format(entry["name"]), None)
            if cancel.wait(1):
                raise Cancelled()
        _check_cancel(cancel)
        if not os.path.samestat(original, _current(entry, app).stat()):
            raise ValueError(_("Installation changed. Check for updates again."))
        _check_cancel(cancel)
        progress(_("Installing…"), 1)
        return _activate(target, replacement, entry, version, image, bundle)
