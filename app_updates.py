"""Install reviewed Maprisma builds in the user's existing Linux install location."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import select
import shutil
import signal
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


def _role(proc, target, bundle, entry):
    """Match this user's actual executable in this install, never a name or command line alone."""
    if proc.stat().st_uid != os.getuid():
        return None
    exe = Path(os.readlink(proc / "exe"))
    # Mail may keep synchronizing after its window is gone. It is not a separate launcher.
    programs = (*entry["bins"], "bin/omamail") if entry["key"] == "mail" else entry["bins"]
    if bundle:
        return next((name for name in programs if exe == target / name), None)
    if exe.name in entry["bins"] or (entry["key"] == "mail" and exe.name == "omamail"):
        # AppImages run inside temporary mounts. Verify both mount and source image.
        with (proc / "environ").open("rb") as env:
            fields = env.read(1024 * 1024).split(b"\0")
        if b"APPIMAGE=" + os.fsencode(target) in fields:
            root = next((os.fsdecode(f[7:]) for f in fields if f.startswith(b"APPDIR=/")), "")
            if root and Path(root) in exe.parents:
                return exe.name
    return None


def _processes(target, bundle, entry):
    for proc in apps.PROC.iterdir():
        if proc.name.isdigit():
            try:
                role = _role(proc, target, bundle, entry)
                if role:
                    yield proc, role
            except OSError:
                continue  # another user, or already gone


def _stop_running(target, bundle, entry, confirm, check_target, cancel, restart):
    """Pin each process across confirmation. A new copy never inherits a previous one's consent."""
    with ExitStack() as stack:
        handles = []
        for proc, role in _processes(target, bundle, entry):
            try:
                fd = os.pidfd_open(int(proc.name))
                stack.callback(os.close, fd)
                if _role(proc, target, bundle, entry) == role:
                    handles.append((proc, role, fd))
            except (FileNotFoundError, ProcessLookupError):
                continue
        if not handles:
            return
        if not confirm():
            raise Cancelled()
        _check_cancel(cancel)
        check_target()
        poll = select.poll()
        for _proc, _role_name, fd in handles:
            poll.register(fd, select.POLLIN)
        pending = {fd for _, _, fd in handles}
        for sig, timeout in ((signal.SIGTERM, 5), (signal.SIGKILL, 2)):
            for proc, role, fd in handles:
                try:
                    if fd in pending and _role(proc, target, bundle, entry) == role:
                        signal.pidfd_send_signal(fd, sig)
                        if role in entry["bins"]:
                            restart.add(role)
                except (FileNotFoundError, ProcessLookupError):
                    continue
            deadline = time.monotonic() + timeout
            while pending and time.monotonic() < deadline:
                for fd, _event in poll.poll(max(0, int((deadline - time.monotonic()) * 1000))):
                    pending.remove(fd)
                    poll.unregister(fd)
            if not pending:
                return
        raise OSError(_("Could not stop {0}.").format(entry["name"]))


def _restart(target, bundle, programs):
    # Launch only programs that were stopped, once each. AppImages have one entry point.
    paths = [target / name for name in sorted(programs)] if bundle else [target]
    ok = True
    for path in paths:
        try:
            if not apps.launch(apps.open_argv({"program": str(path)}))[0]:
                ok = False
        except OSError:
            ok = False
    return ok


class RestartFailed(Exception):
    """The update succeeded, but the desktop launcher failed."""

    def __init__(self, backup, name):
        super().__init__(_("Open {0} manually.").format(name))
        self.backup = backup


def install(app, progress, cancel, *, confirm_stop=None):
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

        def check_target():
            if not os.path.samestat(original, _current(entry, app).stat()):
                raise ValueError(_("Installation changed. Check for updates again."))

        _check_cancel(cancel)
        check_target()
        real = target.resolve(strict=True)
        restart = set()
        try:
            if confirm_stop:
                _stop_running(real, bundle, entry, confirm_stop, check_target, cancel, restart)
            # Never signal an unknown helper or an instance launched after confirmation.
            deadline = time.monotonic() + 5
            # A directory argument (for example in a file manager) isn't a running bundle.
            while (apps._is_running(apps.running_processes(), "" if bundle else str(real), str(real) if bundle else "")
                   or (not bundle and any(_processes(real, bundle, entry)))):
                if restart:
                    if time.monotonic() > deadline:
                        raise OSError(_("Could not stop {0}.").format(entry["name"]))
                    time.sleep(0.1)
                    continue
                progress(_("Close {0} to finish installing.").format(entry["name"]), None)
                if cancel.wait(1):
                    raise Cancelled()
            _check_cancel(cancel)
            check_target()
            progress(_("Installing…"), 1)
            backup = _activate(target, replacement, entry, version, image, bundle)
        except Exception as error:
            # After a failed exchange, reopen only the same, restored installation.
            if restart and target.exists() and os.path.samestat(original, target.stat()):
                restart.difference_update(role for _, role in _processes(real, bundle, entry))
                if restart and not _restart(target, bundle, restart):
                    raise OSError(f"{error} " + _("Open {0} manually.").format(entry["name"])) from error
            raise
        if restart:
            progress(_("Restarting {0}…").format(entry["name"]), 1)
            if not _restart(target, bundle, restart):
                raise RestartFailed(backup, entry["name"])
        return backup
