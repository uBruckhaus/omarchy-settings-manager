"""Opt-in updates for the installed Settings Manager. Never update a development tree."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

import plugins_core as core
from i18n import _

HERE = Path(__file__).resolve().parent
ORIGIN = "https://github.com/uBruckhaus/omarchy-settings-manager"
SCHEDULES = ("off", "startup", "daily", "weekly")
REF = "refs/settings-manager/latest"


def preferences(data: dict) -> dict:
    schedule = data.get("self_update_schedule")
    opted_in = schedule in SCHEDULES[1:] and data.get("self_auto_update") is True
    if schedule not in SCHEDULES:
        schedule = "startup" if data.get("check_updates", True) is not False else "off"
    last = data.get("self_last_checked")
    return {"self_update_schedule": schedule,
            "self_auto_update": opted_in,
            "self_last_checked": last if type(last) is int and 0 < last < 2**33 else 0}


def due(schedule: str, last: int, now: int, startup: bool) -> bool:
    if schedule == "startup":
        return startup
    days = {"daily": 1, "weekly": 7}.get(schedule)
    return bool(days and (not last or last > now or now - last >= days * 86400))


@dataclass(frozen=True)
class Check:
    status: str
    head: str = ""
    target: str = ""
    version: str = ""


def _git(*args: str) -> core.Result:
    return core.run([*core.GIT, "-C", str(HERE), *args], timeout=45 if args[0] == "fetch" else 15)


def _read(*args: str) -> str:
    result = _git(*args)
    return result.out.strip() if result.ok else ""


def _eligible() -> bool:
    folder = core.PLUGINS_DIR / core.OWN_ID
    return (folder.resolve() == HERE and not folder.is_symlink() and (folder / ".git").is_dir()
            and not (folder / ".git").is_symlink()
            and _read("symbolic-ref", "--short", "HEAD") == "main"
            and _read("remote", "get-url", "origin").lower().removesuffix(".git") == ORIGIN.lower())


def _clean() -> bool:
    # Avoid invoking a configured content filter during a routine startup check.
    for args in (("diff-index", "--cached", "--quiet", "HEAD", "--"),
                 ("diff-files", "--name-only", "--"), ("ls-files", "--others", "--exclude-standard")):
        result = _git(*args)
        if not result.ok or result.out:
            return False
    return True


def _version(rev: str) -> str:
    try:
        data = json.loads(_read("show", rev + ":manifest.json"))
    except (ValueError, RecursionError):
        return ""
    if not isinstance(data, dict) or data.get("id") != core.OWN_ID:
        return ""
    version = data.get("version")
    return version if isinstance(version, str) and re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8}){2}", version) else ""


def check() -> Check:
    if not _eligible() or not _clean():
        return Check("local")
    head = _read("rev-parse", "HEAD")
    if not head or not _git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                             "--no-write-fetch-head", "origin", "+refs/heads/main:" + REF).ok:
        return Check("failed")
    target = _read("rev-parse", "--verify", REF + "^{commit}")
    if not target:
        return Check("failed")
    if head == target:
        return Check("current")
    ancestry = _git("merge-base", "--is-ancestor", head, target)
    if not ancestry.ok:
        return Check("local" if ancestry.code == 1 else "failed")
    current, incoming = _version(head), _version(target)
    if not current or not incoming:
        return Check("failed")
    if tuple(map(int, incoming.split("."))) <= tuple(map(int, current.split("."))):
        return Check("current")
    return Check("available", head, target, incoming)


def install(candidate: Check) -> core.Result:
    """Apply exactly the checked commit. Mirror Omarchy validation without a second fetch."""
    if (candidate.status != "available" or not _eligible() or not _clean()
            or _read("rev-parse", "HEAD") != candidate.head
            or _read("rev-parse", "--verify", REF + "^{commit}") != candidate.target):
        return core.Result(1, err=_("Installation changed. Check for updates again."))
    result = _git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", candidate.target)
    if not result.ok:
        return result
    result = core.run(["omarchy-plugin-validate", str(HERE)], timeout=30)
    if not result.ok:
        # Never discard edits made while validation was running.
        if _read("rev-parse", "HEAD") == candidate.target and _clean():
            rollback = _git("reset", "--keep", candidate.head)
            if rollback.ok:
                return result
        return core.Result(1, err=result.text() + "\n" + _("Could not restore the previous version."))
    core.shell_call("rescanPlugins")
    return result
