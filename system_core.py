"""Settings Manager: zero-privilege user system backend (Sound, Bluetooth, Power, Applications, About).

Standard library only, no GTK. Every external tool runs through `plugins_core.run` (argument list,
no shell, timeout and output cap). User configuration files are read with `O_NONBLOCK` + `S_ISREG`
+ byte caps and written atomically via `tempfile.mkstemp`, `os.fchmod`, flush + fsync, `os.replace`,
refusing symlinks.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import socket
import stat
import tempfile
from pathlib import Path

import plugins_core as core
import storage_usage

# Configurable paths (overridable in tests)
SHELL_JSON = Path.home() / ".config/omarchy/shell.json"
STAY_AWAKE_FILE = Path.home() / ".local/state/omarchy/indicators/stay-awake"
IDLE_DEFAULT_SCREENSAVER = 150   # the shell's defaults (omarchy.idle Service.qml)
IDLE_DEFAULT_LOCK = 300
AUTOSTART_DIR = Path.home() / ".config/autostart"
OMARCHY_VERSION_FILE = Path.home() / ".local/share/omarchy/version"
DMI_DIR = Path("/sys/devices/virtual/dmi/id")
PROC_CPUINFO = Path("/proc/cpuinfo")
PROC_MEMINFO = Path("/proc/meminfo")
OS_RELEASE_FILE = Path("/etc/os-release")
HOSTNAME_FILE = Path("/etc/hostname")
MAX_BT_DEVICES = 200   # devices parsed from one bluetoothctl listing
MAX_BT_NEARBY = 100    # nearby devices shown / paired devices queried with `info`


def _default_app_dirs() -> list[Path]:
    dirs: list[Path] = [Path.home() / ".local/share/applications"]
    raw_xdg = os.environ.get("XDG_DATA_DIRS", "")
    xdg_parts = [p for p in raw_xdg.split(":") if p.startswith("/")]
    if not xdg_parts:
        xdg_parts = ["/usr/local/share", "/usr/share"]
    for base in xdg_parts:
        candidate = Path(base) / "applications"
        if candidate not in dirs:
            dirs.append(candidate)
    return dirs


APP_DIRS: list[Path] = _default_app_dirs()

POWER_PROFILES = ("power-saver", "balanced", "performance")
MAX_IDLE_SECONDS = 86400
MAX_DESKTOP_BYTES = 64 * 1024
MAX_CONFIG_BYTES = 256 * 1024
MAX_SHELL_JSON_BYTES = 1024 * 1024
MAX_PACTL_NAME = 256

DEFAULT_CATEGORIES: list[tuple[str, str, tuple[str, ...]]] = [
    ("web", "Web browser", ("x-scheme-handler/http", "x-scheme-handler/https", "text/html")),
    ("files", "File manager", ("inode/directory",)),
    ("mail", "Mail", ("x-scheme-handler/mailto",)),
    ("music", "Music", ("audio/mpeg", "audio/flac")),
    ("video", "Video", ("video/mp4", "video/x-matroska")),
    ("photos", "Photos", ("image/png", "image/jpeg")),
    ("calendar", "Calendar", ("text/calendar",)),
    ("editor", "Text editor", ("text/plain",)),
]

_CATEGORIES_BY_KEY = {key: (label, mimes) for key, label, mimes in DEFAULT_CATEGORIES}

MAC_RE = re.compile(r"\A([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\Z")
DESKTOP_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,200}\.desktop\Z")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_VOL_PCT_RE = re.compile(r"(\d+)%")
_BT_DEVICE_RE = re.compile(r"^Device\s+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})(?:\s+(.*))?$")
_BT_KV_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 /_-]*):\s*(.*)$")
_BT_BATTERY_RE = re.compile(r"\((\d+)\)")
_PROFILE_LINE_RE = re.compile(r"^\s*(\*?)\s*([a-z][a-z0-9-]*):\s*$")


# --- validation & safe I/O -----------------------------------------------------------------------

def valid_mac(mac: str) -> bool:
    """True when `mac` is a strict colon-separated 6-octet hex Bluetooth address."""
    return isinstance(mac, str) and bool(MAC_RE.match(mac))


def valid_desktop_id(desktop_id: str) -> bool:
    """True when `desktop_id` is a safe `.desktop` filename without path traversal."""
    return (
        isinstance(desktop_id, str)
        and bool(DESKTOP_ID_RE.match(desktop_id))
        and ".." not in desktop_id
        and "/" not in desktop_id
        and "\\" not in desktop_id
    )


def _valid_pactl_name(name: str) -> bool:
    """Non-empty, <= 256 chars, no control chars or leading/trailing whitespace."""
    if not isinstance(name, str) or not name or len(name) > MAX_PACTL_NAME:
        return False
    if name != name.strip():
        return False
    return all(ord(ch) >= 0x20 and ord(ch) != 0x7F and ch.isprintable() for ch in name)


def _clamp_volume(percent) -> int | None:
    """Return volume clamped to 0..150, or None when `percent` is not a finite number."""
    if isinstance(percent, bool) or not isinstance(percent, (int, float)):
        return None
    if isinstance(percent, float) and not math.isfinite(percent):
        return None
    return max(0, min(150, int(round(percent))))


def _clean_text(value, limit: int = 256) -> str:
    """Sanitize untrusted single-line display text: printable chars only, bounded length."""
    if not isinstance(value, str):
        return ""
    stripped = _ANSI_RE.sub("", value)
    cleaned = "".join(ch if ch.isprintable() else " " for ch in stripped)
    return " ".join(cleaned.split())[:limit]


def _err_text(result: core.Result) -> str:
    """First meaningful error line from a failed command Result."""
    for raw in (result.err, result.out):
        for line in (raw or "").splitlines():
            line = _clean_text(line, 240)
            if line:
                return line
    if result.code is None:
        return "command failed"
    return f"exit {result.code}"


def _read_text_file(path: Path, max_bytes: int = MAX_CONFIG_BYTES, *, nofollow: bool = False) -> str | None:
    """Read a regular file safely with O_NONBLOCK, S_ISREG check, and a hard byte cap."""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK
    if nofollow:
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        return None
    if len(data) > max_bytes:
        return None
    return data.decode("utf-8", "replace")


def _check_own_dir(dfd: int) -> None:
    """The directory open on ``dfd`` belongs to this user and nobody else can write into it."""
    st = os.fstat(dfd)
    if st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise OSError("refusing a directory that is not yours or that others can write to")


def _atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    """Atomically write UTF-8 text under a pinned parent dir_fd, refusing symlinks.

    The parent must be a real directory owned by this user that nobody else can write to, so no
    other user can swap the target or the temp file between the checks and the replace."""
    parent = path.parent
    if parent.is_symlink():
        raise OSError("refusing symlink directory")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dfd = os.open(str(parent), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    mode = (mode & 0o644) or 0o600
    encoded = content.encode("utf-8")
    tmp_name = ""
    fd = -1
    try:
        _check_own_dir(dfd)
        try:
            st = os.lstat(path.name, dir_fd=dfd)
        except FileNotFoundError:
            st = None
        if st is not None and (stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode)):
            raise OSError("refusing to overwrite symlink or non-regular file")

        for _attempt in range(20):
            candidate = f".{path.name}.{os.getpid()}.{os.urandom(6).hex()}.tmp"
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    mode,
                    dir_fd=dfd,
                )
                tmp_name = candidate
                break
            except FileExistsError:
                continue
        else:
            raise OSError("no free temporary name")

        os.fchmod(fd, mode)
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write")
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1

        try:
            st_after = os.lstat(path.name, dir_fd=dfd)
        except FileNotFoundError:
            st_after = None
        if st_after is not None and (stat.S_ISLNK(st_after.st_mode) or not stat.S_ISREG(st_after.st_mode)):
            raise OSError("refusing to overwrite symlink or non-regular file")
        os.replace(tmp_name, path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        tmp_name = ""
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
        try:
            os.close(dfd)
        except OSError:
            pass


# --- 1. Sound (PipeWire / PulseAudio via pactl) --------------------------------------------------

def _parse_volume_percent(volume) -> int:
    """Average channel percentage from a `pactl -f json` volume object."""
    if not isinstance(volume, dict) or not volume:
        return 0
    total = 0
    count = 0
    for channel in volume.values():
        if not isinstance(channel, dict):
            continue
        match = _VOL_PCT_RE.search(str(channel.get("value_percent", "")))
        if match:
            total += int(match.group(1))
            count += 1
    return round(total / count) if count else 0


def _pactl_json(args: list[str], timeout: float = 8.0) -> tuple[bool, object, str]:
    res = core.run(["pactl", "-f", "json", *args], timeout=timeout)
    if not res.ok:
        return False, None, _err_text(res)
    try:
        data = json.loads(res.out)
    except (ValueError, RecursionError):
        return False, None, "pactl returned invalid JSON"
    return True, data, ""


def read_sound() -> dict:
    """Query sinks, non-monitor sources, sink-inputs, cards, and defaults via `pactl`."""
    empty = {
        "ok": False,
        "error": "",
        "default_sink": "",
        "default_source": "",
        "sinks": [],
        "sources": [],
        "streams": [],
        "cards": [],
    }
    ok_sinks, raw_sinks, err = _pactl_json(["list", "sinks"])
    if not ok_sinks or not isinstance(raw_sinks, list):
        empty["error"] = err or "failed to list sinks"
        return empty

    ok_sources, raw_sources, _ = _pactl_json(["list", "sources"])
    ok_inputs, raw_inputs, _ = _pactl_json(["list", "sink-inputs"])
    ok_cards, raw_cards, _ = _pactl_json(["list", "cards"])

    def_sink_res = core.run(["pactl", "get-default-sink"], timeout=8)
    def_src_res = core.run(["pactl", "get-default-source"], timeout=8)
    default_sink = def_sink_res.out.strip() if def_sink_res.ok else ""
    default_source = def_src_res.out.strip() if def_src_res.ok else ""

    sinks: list[dict] = []
    for item in raw_sinks:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        sinks.append({
            "name": name,
            "description": _clean_text(item.get("description") or name, 256),
            "volume": _parse_volume_percent(item.get("volume")),
            "muted": item.get("mute") is True,
            "active": name == default_sink,
        })

    sources: list[dict] = []
    for item in raw_sources if ok_sources and isinstance(raw_sources, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        monitor_of = item.get("monitor_source")
        if name.endswith(".monitor") or (isinstance(monitor_of, str) and monitor_of.strip()):
            continue
        sources.append({
            "name": name,
            "description": _clean_text(item.get("description") or name, 256),
            "volume": _parse_volume_percent(item.get("volume")),
            "muted": item.get("mute") is True,
            "active": name == default_source,
        })

    streams: list[dict] = []
    for item in raw_inputs if ok_inputs and isinstance(raw_inputs, list) else []:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0:
            continue
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        app = _clean_text(props.get("application.name") or props.get("media.name") or f"#{idx}", 160)
        media = _clean_text(props.get("media.name") or app, 160)
        streams.append({
            "id": idx,
            "name": media,
            "app": app,
            "volume": _parse_volume_percent(item.get("volume")),
            "muted": item.get("mute") is True,
        })

    cards: list[dict] = []
    for item in raw_cards if ok_cards and isinstance(raw_cards, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        raw_profiles = item.get("profiles") if isinstance(item.get("profiles"), dict) else {}
        profiles = []
        for pname, pinfo in raw_profiles.items():
            if not isinstance(pname, str) or not pname:
                continue
            pdesc = pinfo.get("description") if isinstance(pinfo, dict) else None
            profiles.append({
                "name": pname,
                "description": _clean_text(pdesc or pname, 256),
            })
        cards.append({
            "name": name,
            "description": _clean_text(props.get("device.description") or name, 256),
            "active_profile": item.get("active_profile") if isinstance(item.get("active_profile"), str) else "",
            "profiles": profiles,
        })

    return {
        "ok": True,
        "error": "",
        "default_sink": default_sink,
        "default_source": default_source,
        "sinks": sinks,
        "sources": sources,
        "streams": streams,
        "cards": cards,
    }


def _pactl_mutate(argv: list[str], timeout: float = 8.0) -> tuple[bool, str]:
    res = core.run(["pactl", "--", *argv], timeout=timeout)
    return (True, "") if res.ok else (False, _err_text(res))


def set_sink_volume(name: str, percent: int) -> tuple[bool, str]:
    if not _valid_pactl_name(name):
        return False, "invalid sink name"
    pct = _clamp_volume(percent)
    if pct is None:
        return False, "invalid volume"
    return _pactl_mutate(["set-sink-volume", name, f"{pct}%"])


def set_sink_mute(name: str, muted: bool) -> tuple[bool, str]:
    if not _valid_pactl_name(name):
        return False, "invalid sink name"
    if not isinstance(muted, bool):
        return False, "invalid mute value"
    return _pactl_mutate(["set-sink-mute", name, "1" if muted else "0"])


def set_default_sink(name: str) -> tuple[bool, str]:
    if not _valid_pactl_name(name):
        return False, "invalid sink name"
    return _pactl_mutate(["set-default-sink", name])


def set_source_volume(name: str, percent: int) -> tuple[bool, str]:
    if not _valid_pactl_name(name):
        return False, "invalid source name"
    pct = _clamp_volume(percent)
    if pct is None:
        return False, "invalid volume"
    return _pactl_mutate(["set-source-volume", name, f"{pct}%"])


def set_source_mute(name: str, muted: bool) -> tuple[bool, str]:
    if not _valid_pactl_name(name):
        return False, "invalid source name"
    if not isinstance(muted, bool):
        return False, "invalid mute value"
    return _pactl_mutate(["set-source-mute", name, "1" if muted else "0"])


def set_default_source(name: str) -> tuple[bool, str]:
    if not _valid_pactl_name(name):
        return False, "invalid source name"
    return _pactl_mutate(["set-default-source", name])


def set_stream_volume(stream_id: int, percent: int) -> tuple[bool, str]:
    if isinstance(stream_id, bool) or not isinstance(stream_id, int) or stream_id < 0:
        return False, "invalid stream id"
    pct = _clamp_volume(percent)
    if pct is None:
        return False, "invalid volume"
    return _pactl_mutate(["set-sink-input-volume", str(stream_id), f"{pct}%"])


def set_stream_mute(stream_id: int, muted: bool) -> tuple[bool, str]:
    if isinstance(stream_id, bool) or not isinstance(stream_id, int) or stream_id < 0:
        return False, "invalid stream id"
    if not isinstance(muted, bool):
        return False, "invalid mute value"
    return _pactl_mutate(["set-sink-input-mute", str(stream_id), "1" if muted else "0"])


def set_card_profile(card: str, profile: str) -> tuple[bool, str]:
    if not _valid_pactl_name(card) or not _valid_pactl_name(profile):
        return False, "invalid card or profile"
    return _pactl_mutate(["set-card-profile", card, profile])


# --- 2. Bluetooth (bluetoothctl) -----------------------------------------------------------------

def _parse_bt_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = _ANSI_RE.sub("", raw)
        match = _BT_KV_RE.match(line)
        if match:
            key = match.group(1).strip()
            val = match.group(2).strip()
            out.setdefault(key, val)
    return out


def _parse_bt_devices(text: str) -> list[tuple[str, str]]:
    """At most MAX_BT_DEVICES devices: nearby advertisers can fill BlueZ's list with thousands."""
    devices: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        if len(devices) >= MAX_BT_DEVICES:
            break
        line = _ANSI_RE.sub("", raw).strip()
        match = _BT_DEVICE_RE.match(line)
        if not match:
            continue
        mac = match.group(1)
        if not valid_mac(mac):
            continue
        key = mac.upper()
        if key in seen:
            continue
        seen.add(key)
        name = _clean_text(match.group(2) or "", 160)
        devices.append((mac, name))
    return devices


def _parse_bt_battery(raw: str) -> int | None:
    if not raw:
        return None
    match = _BT_BATTERY_RE.search(raw)
    text = match.group(1) if match else raw.strip()
    if text.isdigit():
        val = int(text)
        if 0 <= val <= 100:
            return val
    return None


def read_bluetooth() -> dict:
    """Query Bluetooth adapter state and paired devices via `bluetoothctl`."""
    show = core.run(["bluetoothctl", "show"], timeout=10)
    if show.code is None:
        return {
            "ok": False,
            "error": _err_text(show),
            "available": False,
            "powered": False,
            "discovering": False,
            "adapter": "",
            "paired": [],
        }

    combined = f"{show.out}\n{show.err}".lower()
    if not show.ok:
        if "no default controller" in combined:
            return {
                "ok": True,
                "error": "",
                "available": False,
                "powered": False,
                "discovering": False,
                "adapter": "",
                "paired": [],
            }
        return {
            "ok": False,
            "error": _err_text(show),
            "available": False,
            "powered": False,
            "discovering": False,
            "adapter": "",
            "paired": [],
        }

    available = "Controller" in show.out
    if not available:
        return {
            "ok": True,
            "error": "",
            "available": False,
            "powered": False,
            "discovering": False,
            "adapter": "",
            "paired": [],
        }

    adapter_info = _parse_bt_kv(show.out)
    powered = adapter_info.get("Powered", "").lower() == "yes"
    discovering = adapter_info.get("Discovering", "").lower() == "yes"
    adapter_name = _clean_text(adapter_info.get("Alias") or adapter_info.get("Name") or "", 160)

    paired_res = core.run(["bluetoothctl", "devices", "Paired"], timeout=10)
    paired_list = _parse_bt_devices(paired_res.out) if paired_res.ok else []

    paired: list[dict] = []
    for mac, fallback_name in paired_list[:MAX_BT_NEARBY]:
        info_res = core.run(["bluetoothctl", "--", "info", mac], timeout=10)
        info = _parse_bt_kv(info_res.out) if info_res.ok else {}
        paired.append({
            "mac": mac,
            "name": _clean_text(info.get("Alias") or info.get("Name") or fallback_name or mac, 160),
            "connected": info.get("Connected", "").lower() == "yes",
            "paired": info.get("Paired", "yes").lower() == "yes",
            "trusted": info.get("Trusted", "").lower() == "yes",
            "icon": _clean_text(info.get("Icon", ""), 64),
            "battery": _parse_bt_battery(info.get("Battery Percentage", "")),
        })

    return {
        "ok": True,
        "error": "",
        "available": True,
        "powered": powered,
        "discovering": discovering,
        "adapter": adapter_name,
        "paired": paired,
    }


def bt_power(on: bool) -> tuple[bool, str]:
    if not isinstance(on, bool):
        return False, "invalid power state"
    res = core.run(["bluetoothctl", "power", "on" if on else "off"], timeout=10)
    return (True, "") if res.ok else (False, _err_text(res))


def bt_connect(mac: str) -> tuple[bool, str]:
    if not valid_mac(mac):
        return False, "invalid MAC address"
    res = core.run(["bluetoothctl", "--", "connect", mac], timeout=30)
    return (True, "") if res.ok else (False, _err_text(res))


def bt_disconnect(mac: str) -> tuple[bool, str]:
    if not valid_mac(mac):
        return False, "invalid MAC address"
    res = core.run(["bluetoothctl", "--", "disconnect", mac], timeout=15)
    return (True, "") if res.ok else (False, _err_text(res))


def bt_forget(mac: str) -> tuple[bool, str]:
    if not valid_mac(mac):
        return False, "invalid MAC address"
    res = core.run(["bluetoothctl", "--", "remove", mac], timeout=15)
    return (True, "") if res.ok else (False, _err_text(res))


def bt_scan(seconds: int = 6) -> dict:
    """Scan for nearby unpaired Bluetooth devices for `seconds` (clamped 2..30)."""
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
        return {"ok": False, "error": "invalid scan duration", "devices": []}
    sec = max(2, min(30, seconds))
    scan_res = core.run(["bluetoothctl", "--timeout", str(sec), "scan", "on"], timeout=sec + 10)
    if scan_res.code is None and "not found" in scan_res.err.lower():
        return {"ok": False, "error": _err_text(scan_res), "devices": []}

    paired_res = core.run(["bluetoothctl", "devices", "Paired"], timeout=10)
    paired_macs = {mac.upper() for mac, _ in _parse_bt_devices(paired_res.out)} if paired_res.ok else set()

    dev_res = core.run(["bluetoothctl", "devices"], timeout=10)
    if not dev_res.ok:
        return {"ok": False, "error": _err_text(dev_res), "devices": []}

    nearby: list[dict] = []
    for mac, name in _parse_bt_devices(dev_res.out):
        if mac.upper() in paired_macs:
            continue
        if not name or name.replace("-", ":").upper() == mac.upper():
            continue
        nearby.append({"mac": mac, "name": name})
        if len(nearby) >= MAX_BT_NEARBY:
            break
    return {"ok": True, "error": "", "devices": nearby}


def bt_pair(mac: str) -> tuple[bool, str]:
    """Pair, trust, and connect a Bluetooth device."""
    if not valid_mac(mac):
        return False, "invalid MAC address"
    for cmd, timeout in (("pair", 60), ("trust", 15), ("connect", 30)):
        res = core.run(["bluetoothctl", "--", cmd, mac], timeout=timeout)
        if not res.ok:
            return False, _err_text(res)
    return True, ""


# --- 3. Power (powerprofilesctl + the Omarchy shell's idle timers in shell.json) ---------------
#
# Since Omarchy 4.5 the shell's own idle service (omarchy.idle) replaces hypridle. It reads two
# timers in seconds from the "idle" object of ~/.config/omarchy/shell.json: "screensaver" and
# "lock"; 0 turns that step off, a missing or invalid value means the shell's default. The shell
# reloads shell.json on save. "Stay awake" is a state file switched by `omarchy toggle idle`.

def _idle_seconds(value, fallback: int) -> int:
    """The shell's IdleModel.secondsFromConfig: a finite number >= 0 (floored), else the default."""
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, str):
        try:
            value = float(value.strip()) if value.strip() else 0.0
        except ValueError:
            return fallback
    if value is None:
        value = 0
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return fallback
    return int(math.floor(value))


def _read_shell_json() -> tuple[str | None, dict | None]:
    """(raw text, parsed object) of shell.json; (None, None) when it is missing, a link or not an
    object; (text, None) when it is not valid JSON."""
    text = _read_text_file(SHELL_JSON, max_bytes=MAX_SHELL_JSON_BYTES, nofollow=True)
    if text is None:
        return None, None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return text, None
    return text, data if isinstance(data, dict) else None


def stay_awake_enabled() -> bool:
    return STAY_AWAKE_FILE.exists()


def read_batteries(root=Path("/sys/class/power_supply")):
    """System batteries only. Compare full and design capacity in matching units."""
    try:
        supplies = sorted(root.iterdir())
    except OSError:
        return []
    result = []
    for supply in supplies:
        text = _read_text_file(supply / "uevent", 16384) or ""
        fields = dict(re.findall(r"^POWER_SUPPLY_(\w+)=(.*)$", text, re.MULTILINE))
        if fields.get("TYPE") != "Battery" or fields.get("SCOPE") == "Device" or fields.get("PRESENT") == "0":
            continue
        numbers = {k: int(v) for k, v in fields.items() if re.fullmatch(r"[0-9]{1,18}", v)}
        values = {}
        if numbers.get("CAPACITY", 101) <= 100:
            values["charge"] = numbers["CAPACITY"]
        if numbers.get("CYCLE_COUNT", 1000000) < 1000000:
            values["cycles"] = numbers["CYCLE_COUNT"]
        for unit in ("ENERGY", "CHARGE"):
            full = numbers.get(unit + "_FULL")
            design = numbers.get(unit + "_FULL_DESIGN")
            if full is not None and design and design > 0:
                values["health"] = min(100, (100 * full + design // 2) // design)
                break
        if values:
            result.append(values)
    return result


def read_power() -> dict:
    """Read power profiles (`powerprofilesctl`), the shell's idle timers (`SHELL_JSON`) and Stay awake."""
    profiles: list[str] = []
    active_profile = ""

    list_res = core.run(["powerprofilesctl", "list"], timeout=8)
    if list_res.ok:
        for line in list_res.out.splitlines():
            match = _PROFILE_LINE_RE.match(line)
            if not match:
                continue
            name = match.group(2)
            if name in POWER_PROFILES and name not in profiles:
                profiles.append(name)
            if match.group(1) == "*" and name in POWER_PROFILES:
                active_profile = name

    get_res = core.run(["powerprofilesctl", "get"], timeout=8)
    if get_res.ok:
        got = get_res.out.strip()
        if got in POWER_PROFILES:
            active_profile = got
            if got not in profiles:
                profiles.append(got)

    profiles_available = bool(profiles) or bool(active_profile)

    idle = {"screensaver": IDLE_DEFAULT_SCREENSAVER, "lock": IDLE_DEFAULT_LOCK}
    _text, config = _read_shell_json()
    idle_available = config is not None
    if config is not None:
        section = config.get("idle")
        if isinstance(section, dict):
            idle["screensaver"] = _idle_seconds(section.get("screensaver", IDLE_DEFAULT_SCREENSAVER), IDLE_DEFAULT_SCREENSAVER)
            idle["lock"] = _idle_seconds(section.get("lock", IDLE_DEFAULT_LOCK), IDLE_DEFAULT_LOCK)

    batteries = read_batteries()
    return {
        "ok": profiles_available or idle_available or bool(batteries),
        "batteries": batteries,
        "profiles_available": profiles_available,
        "active_profile": active_profile,
        "profiles": profiles,
        "idle_available": idle_available,
        "idle_path": str(SHELL_JSON),
        "idle": idle,
        "stay_awake": stay_awake_enabled(),
    }


def set_power_profile(profile: str) -> tuple[bool, str]:
    """Set the active power profile via `powerprofilesctl set <profile>`."""
    if not isinstance(profile, str) or profile not in POWER_PROFILES:
        return False, "invalid power profile"
    res = core.run(["powerprofilesctl", "set", profile], timeout=10)
    return (True, "") if res.ok else (False, _err_text(res))


def _valid_timeout_arg(val) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= MAX_IDLE_SECONDS


def save_idle_timeouts(screensaver_s: int, lock_s: int) -> tuple[bool, str]:
    """Set `idle.screensaver` and `idle.lock` (seconds, 0 = off) in shell.json, keeping every other
    key and its order. Refuses links and files that changed while we were writing."""
    for key, val in (("screensaver", screensaver_s), ("lock", lock_s)):
        if not _valid_timeout_arg(val):
            return False, f"invalid {key} timeout (must be 0..{MAX_IDLE_SECONDS})"
    if SHELL_JSON.parent.is_symlink() or SHELL_JSON.is_symlink():
        return False, "refusing symlink shell.json"

    text, config = _read_shell_json()
    if text is None:
        return False, "shell.json is not readable"
    if config is None:
        return False, "shell.json is not valid JSON; fix it first"

    section = config.get("idle")
    if not isinstance(section, dict):
        section = {}
    section["screensaver"] = screensaver_s
    section["lock"] = lock_s
    config["idle"] = section
    updated = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    if updated == text:
        return True, ""

    try:
        mode = (stat.S_IMODE(os.lstat(SHELL_JSON).st_mode) & 0o644) or 0o644
    except OSError as exc:
        return False, str(exc)
    if _read_text_file(SHELL_JSON, max_bytes=MAX_SHELL_JSON_BYTES, nofollow=True) != text:
        return False, "shell.json changed meanwhile; try again"
    try:
        _atomic_write_text(SHELL_JSON, updated, mode=mode)
    except OSError as exc:
        return False, str(exc)
    return True, ""


def set_stay_awake(enabled: bool) -> tuple[bool, str]:
    """Switch Omarchy's Stay awake (idle off) via `omarchy toggle idle stay-awake|allow-idle`."""
    if not isinstance(enabled, bool):
        return False, "invalid value"
    res = core.run(["omarchy", "toggle", "idle", "stay-awake" if enabled else "allow-idle"], timeout=10)
    return (True, "") if res.ok else (False, _err_text(res))


# --- 4. Applications (xdg-mime + ~/.config/autostart) --------------------------------------------

def _parse_desktop_entry(text: str) -> dict[str, str]:
    """Parse non-localized keys inside the `[Desktop Entry]` group."""
    out: dict[str, str] = {}
    in_entry = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
            continue
        if not in_entry or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not key or "[" in key:
            continue
        out.setdefault(key, val.strip())
    return out


def _scan_installed_apps() -> dict[str, dict]:
    """Scan `.desktop` files across `APP_DIRS` (first dir wins per XDG precedence)."""
    apps: dict[str, dict] = {}
    for base in APP_DIRS:
        if not isinstance(base, Path):
            base = Path(base)
        if not base.is_dir():
            continue
        for root, _dirs, files in os.walk(base, followlinks=False):
            root_path = Path(root)
            for fname in sorted(files):
                if not fname.endswith(".desktop"):
                    continue
                full = root_path / fname
                try:
                    rel = full.relative_to(base).as_posix()
                except ValueError:
                    continue
                desktop_id = rel.replace("/", "-")
                if desktop_id in apps or not valid_desktop_id(desktop_id):
                    continue
                text = _read_text_file(full, max_bytes=MAX_DESKTOP_BYTES)
                if text is None:
                    continue
                entry = _parse_desktop_entry(text)
                if not entry:
                    continue
                entry_type = entry.get("Type")
                if entry_type and entry_type != "Application":
                    continue
                if entry.get("NoDisplay", "").lower() == "true" or entry.get("Hidden", "").lower() == "true":
                    continue
                mimes = [m.strip() for m in entry.get("MimeType", "").split(";") if m.strip()]
                apps[desktop_id] = {
                    "id": desktop_id,
                    "name": _clean_text(entry.get("Name") or desktop_id, 120),
                    "comment": _clean_text(entry.get("Comment") or "", 240),
                    "icon": _clean_text(entry.get("Icon") or "", 120),
                    "exec": _clean_text(entry.get("Exec") or "", 256),
                    "mimes": mimes,
                    "path": full,
                }
    return apps


def read_applications() -> dict:
    """Read default apps per category (`xdg-mime`), candidate apps, and user autostart entries."""
    installed = _scan_installed_apps()

    defaults: list[dict] = []
    xdg_available = False
    for key, label, mimes in DEFAULT_CATEGORIES:
        res = core.run(["xdg-mime", "query", "default", mimes[0]], timeout=8)
        if res.code is not None:
            xdg_available = True
        raw_default = res.out.strip() if res.ok else ""
        current = raw_default if valid_desktop_id(raw_default) else ""
        mime_set = set(mimes)
        candidates = [
            {"id": a["id"], "name": a["name"], "icon": a["icon"]}
            for a in installed.values()
            if mime_set.intersection(a["mimes"])
        ]
        candidates.sort(key=lambda a: (a["name"].casefold(), a["id"]))
        defaults.append({
            "key": key,
            "label": label,
            "mimes": list(mimes),
            "current": current,
            "current_name": installed[current]["name"] if current in installed else current,
            "apps": candidates,
        })

    autostart: list[dict] = []
    autostart_ids: set[str] = set()
    if AUTOSTART_DIR.exists() and not AUTOSTART_DIR.is_symlink() and AUTOSTART_DIR.is_dir():
        try:
            names = sorted(os.listdir(AUTOSTART_DIR))
        except OSError:
            names = []
        for fname in names:
            if not valid_desktop_id(fname):
                continue
            path = AUTOSTART_DIR / fname
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            text = _read_text_file(path, max_bytes=MAX_DESKTOP_BYTES, nofollow=True)
            if text is None:
                continue
            entry = _parse_desktop_entry(text)
            enabled = (
                entry.get("Hidden", "").lower() != "true"
                and entry.get("X-GNOME-Autostart-enabled", "").lower() != "false"
            )
            autostart_ids.add(fname)
            autostart.append({
                "id": fname,
                "name": _clean_text(entry.get("Name") or fname, 120),
                "comment": _clean_text(entry.get("Comment") or "", 240),
                "icon": _clean_text(entry.get("Icon") or "", 120),
                "enabled": enabled,
                "removable": True,
            })
    autostart.sort(key=lambda e: (e["name"].casefold(), e["id"]))

    installable = [
        {"id": a["id"], "name": a["name"], "comment": a["comment"], "icon": a["icon"]}
        for a in installed.values()
        if a["id"] not in autostart_ids
    ]
    installable.sort(key=lambda a: (a["name"].casefold(), a["id"]))

    return {
        "ok": True,
        "xdg_mime_available": xdg_available,
        "defaults": defaults,
        "autostart": autostart,
        "installable": installable,
    }


def set_default_app(category: str, desktop_id: str) -> tuple[bool, str]:
    """Assign `desktop_id` as the default handler for all MIME types of `category`."""
    if not isinstance(category, str) or category not in _CATEGORIES_BY_KEY:
        return False, "invalid category"
    if not valid_desktop_id(desktop_id):
        return False, "invalid desktop id"
    _label, mimes = _CATEGORIES_BY_KEY[category]
    res = core.run(["xdg-mime", "default", desktop_id, *mimes], timeout=15)
    return (True, "") if res.ok else (False, _err_text(res))


def _rewrite_desktop_hidden(text: str, enabled: bool) -> str | None:
    """Set or clear `Hidden=true` inside `[Desktop Entry]`. Returns None if header missing."""
    lines = text.splitlines()
    out: list[str] = []
    in_entry = False
    found_entry = False
    wrote_hidden = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            if in_entry and not enabled and not wrote_hidden:
                out.append("Hidden=true")
                wrote_hidden = True
            in_entry = stripped == "[Desktop Entry]"
            if in_entry:
                found_entry = True
            out.append(line)
            continue
        if in_entry and "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0].strip()
            if key in ("Hidden", "X-GNOME-Autostart-enabled"):
                if not enabled and not wrote_hidden and key == "Hidden":
                    out.append("Hidden=true")
                    wrote_hidden = True
                continue
        out.append(line)

    if not found_entry:
        return None
    if in_entry and not enabled and not wrote_hidden:
        while out and not out[-1].strip():
            out.pop()
        out.append("Hidden=true")
    return "\n".join(out) + "\n"


def toggle_autostart(desktop_id: str, enabled: bool) -> tuple[bool, str]:
    """Enable or disable a user autostart entry by clearing/setting `Hidden=true` atomically."""
    if not valid_desktop_id(desktop_id):
        return False, "invalid desktop id"
    if not isinstance(enabled, bool):
        return False, "invalid enabled flag"
    if AUTOSTART_DIR.is_symlink() or not AUTOSTART_DIR.is_dir():
        return False, "invalid autostart directory"

    target = AUTOSTART_DIR / desktop_id
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return False, "autostart entry not found"
    except OSError as exc:
        return False, str(exc)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False, "refusing symlink or non-regular autostart file"

    text = _read_text_file(target, max_bytes=MAX_DESKTOP_BYTES, nofollow=True)
    if text is None:
        return False, "autostart entry is not readable"

    updated = _rewrite_desktop_hidden(text, enabled)
    if updated is None:
        return False, "invalid desktop entry"

    try:
        _atomic_write_text(target, updated, mode=0o644)
    except OSError as exc:
        return False, str(exc)
    return True, ""


def add_autostart(desktop_id: str) -> tuple[bool, str]:
    """Copy a validated installed `.desktop` file into `AUTOSTART_DIR` (without `Hidden=true`)."""
    if not valid_desktop_id(desktop_id):
        return False, "invalid desktop id"
    if AUTOSTART_DIR.is_symlink():
        return False, "refusing symlink autostart directory"

    installed = _scan_installed_apps()
    app = installed.get(desktop_id)
    if app is None:
        return False, "application not found"

    src_text = _read_text_file(app["path"], max_bytes=MAX_DESKTOP_BYTES)
    if src_text is None:
        return False, "application desktop file is not readable"

    cleaned = _rewrite_desktop_hidden(src_text, enabled=True)
    if cleaned is None:
        return False, "invalid desktop entry"

    try:
        AUTOSTART_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        dfd = os.open(str(AUTOSTART_DIR), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        return False, str(exc)
    fd = -1
    created = False
    try:
        _check_own_dir(dfd)
        try:
            fd = os.open(
                desktop_id,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o644,
                dir_fd=dfd,
            )
            created = True
        except FileExistsError:
            try:
                st = os.lstat(desktop_id, dir_fd=dfd)
            except OSError as exc:
                return False, str(exc)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                return False, "refusing symlink or non-regular target"
            return False, "already in autostart"
        os.fchmod(fd, 0o644)
        view = memoryview(cleaned.encode("utf-8"))
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write")
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        created = False
        return True, ""
    except OSError as exc:
        return False, str(exc)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if created:
            try:
                os.unlink(desktop_id, dir_fd=dfd)
            except OSError:
                pass
        try:
            os.close(dfd)
        except OSError:
            pass


def remove_autostart(desktop_id: str) -> tuple[bool, str]:
    """Safely remove a regular `.desktop` file from `AUTOSTART_DIR`, refusing symlinks."""
    if not valid_desktop_id(desktop_id):
        return False, "invalid desktop id"
    if AUTOSTART_DIR.is_symlink():
        return False, "refusing symlink autostart directory"

    try:
        dfd = os.open(str(AUTOSTART_DIR), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        return False, str(exc)
    try:
        _check_own_dir(dfd)
        try:
            st = os.lstat(desktop_id, dir_fd=dfd)
        except FileNotFoundError:
            return False, "autostart entry not found"
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False, "refusing symlink or non-regular autostart file"
        os.unlink(desktop_id, dir_fd=dfd)
    except OSError as exc:
        return False, str(exc)
    finally:
        os.close(dfd)
    return True, ""


# --- 5. About (read-only) ------------------------------------------------------------------------

def _format_disk_size(num_bytes: int) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024


def _gpu_name(line: str) -> str:
    text = line.split(": ", 1)[1] if ": " in line else line
    brackets = re.findall(r"\[([^\]]+)\]", text)
    if len(brackets) >= 2:
        name = brackets[-1]
    else:
        name = re.sub(r"\s*\(rev [^)]*\)$", "", text).strip()
    vendor = ""
    if "AMD" in text:
        vendor = "AMD "
    elif "NVIDIA" in text:
        vendor = "NVIDIA "
    elif "Intel" in text:
        vendor = "Intel "
    if vendor and not name.startswith(vendor.strip()):
        name = f"{vendor}{name}"
    return _clean_text(name, 160)


def _read_dmi_field(name: str) -> str:
    text = _read_text_file(DMI_DIR / name, max_bytes=4096)
    return _clean_text(text or "", 120)


def _hardware_model() -> str:
    vendor = _read_dmi_field("sys_vendor")
    product = _read_dmi_field("product_name")
    parts = [p for p in (vendor, product) if p and "to be filled" not in p.lower()]
    model = " ".join(parts)
    if not model or re.search(r"MS-\d|System Product Name|Default string", model):
        board_parts = [
            p for p in (_read_dmi_field("board_vendor"), _read_dmi_field("board_name"))
            if p and "to be filled" not in p.lower()
        ]
        if board_parts:
            model = " ".join(board_parts)
    return model


def _read_cpu() -> str:
    text = _read_text_file(PROC_CPUINFO, max_bytes=512 * 1024) or ""
    model_match = re.search(r"^model name\s*:\s*(.+)$", text, re.MULTILINE)
    model = _clean_text(model_match.group(1), 160) if model_match else ""
    cores = len(re.findall(r"^processor\s*:", text, re.MULTILINE))
    if not model:
        return f"{cores} cores" if cores else ""
    return f"{model} × {cores}" if cores > 1 else model


def _read_memory() -> str:
    text = _read_text_file(PROC_MEMINFO, max_bytes=64 * 1024) or ""
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB", text, re.MULTILINE)
    if not match:
        return ""
    gib = int(match.group(1)) / 1048576.0
    return f"{gib:.1f} GiB"


def _read_gpus() -> str:
    res = core.run(["lspci"], timeout=8)
    if not res.ok:
        return ""
    gpus = [
        _gpu_name(line)
        for line in res.out.splitlines()
        if re.search(r"VGA compatible controller|3D controller|Display controller", line)
    ]
    return ", ".join(g for g in gpus if g)


def _read_os_pretty() -> str:
    text = _read_text_file(OS_RELEASE_FILE, max_bytes=16 * 1024) or ""
    match = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', text, re.MULTILINE)
    return _clean_text(match.group(1), 160) if match else ""


def _read_omarchy_version() -> str:
    text = _read_text_file(OMARCHY_VERSION_FILE, max_bytes=1024)
    if text and text.strip():
        return _clean_text(text.strip().splitlines()[0], 80)
    res = core.run(["omarchy", "--version"], timeout=5)
    if res.ok and res.out.strip():
        return _clean_text(res.out.strip().splitlines()[0], 80)
    return ""


def _read_hyprland_version() -> str:
    res = core.run(["hyprctl", "version", "-j"], timeout=5)
    if not res.ok:
        return ""
    try:
        data = json.loads(res.out)
    except (ValueError, RecursionError):
        return ""
    if not isinstance(data, dict):
        return ""
    ver = data.get("tag") or data.get("version") or data.get("branch") or ""
    return _clean_text(str(ver), 80)


def system_space():
    st = os.statvfs("/")
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    free = st.f_bavail * st.f_frsize
    total = used + free
    if total <= 0 or min(used, free) < 0:
        raise OSError("Invalid filesystem size")
    return total, free, used * 100 / total


def read_about() -> dict:
    """Collect read-only hardware and system facts as `{"rows": [{"key", "label", "value"}]}`."""
    hostname = _clean_text(_read_text_file(HOSTNAME_FILE, max_bytes=1024) or "", 120)
    if not hostname:
        try:
            hostname = _clean_text(socket.gethostname(), 120)
        except OSError:
            hostname = ""

    try:
        total, free, pct = system_space()
        disk_total = f"{_format_disk_size(total - free)} / {_format_disk_size(total)} ({pct:.0f}%)"
    except OSError:
        disk_total = ""

    uname = os.uname()
    desktop = _clean_text(os.environ.get("XDG_CURRENT_DESKTOP", ""), 80)
    session = _clean_text(os.environ.get("XDG_SESSION_TYPE", ""), 40)

    candidates = [
        ("hostname", "Hostname", hostname),
        ("model", "Hardware model", _hardware_model()),
        ("cpu", "Processor", _read_cpu()),
        ("memory", "Memory", _read_memory()),
        ("graphics", "Graphics", _read_gpus()),
        ("disk", "Disk capacity", disk_total),
        ("os", "Operating system", _read_os_pretty()),
        ("omarchy", "Omarchy", _read_omarchy_version()),
        ("hyprland", "Hyprland", _read_hyprland_version()),
        ("kernel", "Kernel", _clean_text(uname.release, 120)),
        ("arch", "Architecture", _clean_text(uname.machine, 64)),
        ("desktop", "Desktop", desktop),
        ("session", "Session", session),
    ]
    rows = [{"key": key, "label": label, "value": value} for key, label, value in candidates if value]
    return {"rows": rows}


PROC_MOUNTS = Path("/proc/mounts")
ETC_FSTAB = Path("/etc/fstab")


def _parse_int(raw) -> int:
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return 0


def _parse_meminfo(text: str) -> dict:
    vals: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)\s+kB", line)
        if m:
            vals[m.group(1)] = int(m.group(2)) * 1024
    total = vals.get("MemTotal", 0)
    avail = vals.get("MemAvailable", vals.get("MemFree", 0))
    used = max(0, total - avail) if total else 0
    swap_total = vals.get("SwapTotal", 0)
    swap_free = vals.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free) if swap_total else 0
    return {
        "total_bytes": total,
        "used_bytes": used,
        "avail_bytes": avail,
        "use_pct": int(round(used * 100 / total)) if total else 0,
        "swap_total_bytes": swap_total,
        "swap_used_bytes": swap_used,
        "swap_pct": int(round(swap_used * 100 / swap_total)) if swap_total else 0,
    }


def _parse_mounts_options(text: str) -> dict[str, dict]:
    """Map mountpoint -> {'fstype': str, 'compress': str, 'readonly': bool}."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        mp = parts[1].replace("\\040", " ")
        fstype = parts[2]
        opts = parts[3].split(",")
        compress = ""
        for o in opts:
            if o.startswith("compress=") or o.startswith("compress-force="):
                compress = o.split("=", 1)[1].split(":", 1)[0]
                break
        out[mp] = {
            "fstype": fstype,
            "compress": compress,
            "readonly": "ro" in opts,
        }
    return out


def _parse_fstab_mounts(text: str) -> set[str]:
    mounts: set[str] = set()
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) >= 2:
            mounts.add(parts[1].replace("\\040", " "))
    return mounts


def _collect_leaf_nodes(node: dict, encrypted: bool = False) -> list[tuple[dict, bool]]:
    enc = encrypted or (node.get("fstype") == "crypto_LUKS") or (node.get("type") == "crypt")
    children = [c for c in (node.get("children") or ()) if isinstance(c, dict)]
    if not children:
        return [(node, enc)]
    out: list[tuple[dict, bool]] = []
    for child in children:
        out.extend(_collect_leaf_nodes(child, enc))
    return out


MAX_DRIVES = 32
MAX_PARTITIONS_PER_DRIVE = 64
MAX_MOUNTPOINTS_PER_PART = 32


def _mount_ids() -> dict[str, tuple[int, str]]:
    """Include bind mounts. Mount IDs change when a path or a device number is reused."""
    text = _read_text_file(Path("/proc/self/mountinfo"), max_bytes=2 * 1024 * 1024)
    result = {}
    for line in (text or "").splitlines():
        fields = line.split()
        if len(fields) >= 6 and fields[0].isdigit():
            path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            result[path] = (int(fields[0]), fields[2])
    return result


def _mount_st_dev(path: str, record=None, fstype="") -> int | None:
    if not path or not path.startswith("/"):
        return None
    try:
        if record or os.path.ismount(path):
            dev = int(os.stat(path).st_dev)
            # Btrfs reports an anonymous device for each subvolume. Its st_dev and
            # mountinfo identity must each stay stable, but need not equal each other.
            if not record or fstype == "btrfs" or record[1] == f"{os.major(dev)}:{os.minor(dev)}":
                return dev
    except OSError:
        return None
    return None


def verify_mount_path(path: str, expected_dev: int | None = None, record=None) -> bool:
    """Revalidate that *path* is still a mounted directory on the expected device before opening."""
    if not path or not path.startswith("/") or not isinstance(expected_dev, int) or isinstance(expected_dev, bool):
        return False
    try:
        if record is not None and _mount_ids().get(path) != record:
            return False
        if not (os.path.isdir(path) and (record or os.path.ismount(path))):
            return False
        if int(os.stat(path).st_dev) != expected_dev:
            return False
    except OSError:
        return False
    return True


def _resolve_partition_volumes(node: dict, mounts_info: dict[str, dict], fstab_mounts: set[str]) -> tuple[dict, list[dict]]:
    """Return (physical_bar_segment, list_of_leaf_volumes) preserving branched stacks (e.g. LUKS+LVM)."""
    leaves = _collect_leaf_nodes(node)
    phys_size = _parse_int(node.get("size"))
    part_name = _clean_text(str(node.get("name") or ""), 40)
    part_label = _clean_text(str(node.get("partlabel") or ""), 80)
    node_fstype = _clean_text(str(node.get("fstype") or ""), 40)
    has_children = bool([c for c in (node.get("children") or ()) if isinstance(c, dict)])
    volumes: list[dict] = []
    seg_mountpoints: list[str] = []
    seen_mountpoints: set[str] = set()
    seg_mount_devs: dict[str, int] = {}
    mount_dev_cache: dict[str, int | None] = {}
    max_pct: int | None = None
    total_used = 0
    total_avail = 0
    total_fs = 0
    leaves_with_usage = 0
    any_encrypted = (node_fstype == "crypto_LUKS") or (node.get("type") == "crypt")
    any_fstab = False
    all_readonly = True
    seg_label = _clean_text(str(node.get("label") or ""), 80)
    seg_fstype = node_fstype
    seg_compress = ""

    for leaf, enc in leaves:
        leaf_size = _parse_int(leaf.get("size")) or phys_size
        used_b = _parse_int(leaf.get("fsused"))
        avail_b = _parse_int(leaf.get("fsavail"))
        measured = all(str(leaf.get(k)).isascii() and str(leaf.get(k)).isdigit()
                       for k in ("fsused", "fsavail")) and used_b + avail_b > 0
        if measured:
            pct = int(round(used_b * 100 / (used_b + avail_b)))
        else:
            pct = None
        # Support multi-mount filesystems (e.g. Btrfs subvolumes mounted at / and /home) via MOUNTPOINTS
        # while staying backward-compatible with singular mountpoint. Bounded to MAX_MOUNTPOINTS_PER_PART.
        mps_raw = leaf.get("mountpoints")
        mps: list[str] = []
        if isinstance(mps_raw, list):
            leaf_seen: set[str] = set()
            for m in mps_raw:
                if isinstance(m, str) and m and m not in leaf_seen:
                    leaf_seen.add(m)
                    mps.append(m)
                    if len(mps) >= MAX_MOUNTPOINTS_PER_PART:
                        break
        if not mps:
            mp_single = str(leaf.get("mountpoint") or "")
            mps = [mp_single] if mp_single else [""]

        fstype = _clean_text(str(leaf.get("fstype") or node.get("fstype") or ""), 40)
        label = _clean_text(str(leaf.get("label") or node.get("label") or ""), 80)
        vol_name = _clean_text(str(leaf.get("name") or part_name), 40)
        if not seg_label and label:
            seg_label = label
        if fstype and (not seg_fstype or seg_fstype == "crypto_LUKS"):
            seg_fstype = fstype
        if enc:
            any_encrypted = True
        if pct is not None:
            leaves_with_usage += 1
            max_pct = pct if max_pct is None else max(max_pct, pct)
            total_used += used_b
            total_avail += avail_b
            total_fs += (used_b + avail_b) if (used_b + avail_b) > 0 else leaf_size
        for mp_raw in mps:
            minfo = mounts_info.get(mp_raw, {})
            compress = str(minfo.get("compress") or "")
            ro = bool(node.get("ro")) or bool(leaf.get("ro")) or bool(minfo.get("readonly"))
            is_fstab = bool(mp_raw and mp_raw in fstab_mounts)
            if mp_raw in mount_dev_cache:
                mdev = mount_dev_cache[mp_raw]
            elif mp_raw and len(mount_dev_cache) < MAX_MOUNTPOINTS_PER_PART:
                mdev = _mount_st_dev(mp_raw, minfo.get("record"), fstype)
                mount_dev_cache[mp_raw] = mdev
            else:
                mdev = None
            if not seg_compress and compress:
                seg_compress = compress
            if not ro:
                all_readonly = False
            if is_fstab:
                any_fstab = True
            if mp_raw and mp_raw not in seen_mountpoints and len(seg_mountpoints) < MAX_MOUNTPOINTS_PER_PART:
                seen_mountpoints.add(mp_raw)
                seg_mountpoints.append(mp_raw)
            if mp_raw and mdev is not None and mp_raw not in seg_mount_devs and len(seg_mount_devs) < MAX_MOUNTPOINTS_PER_PART:
                seg_mount_devs[mp_raw] = mdev
            if len(volumes) < MAX_PARTITIONS_PER_DRIVE:
                volumes.append({
                    "name": vol_name,
                    "device": str(leaf.get("maj:min") or leaf.get("kname") or vol_name),
                    "uuid": str(leaf.get("uuid") or ""),
                    "fs_size": _parse_int(leaf.get("fssize")),
                    "logical": leaf.get("type") == "lvm",
                    "measured": measured and fstype not in ("crypto_LUKS", "swap"),
                    "part_name": part_name,
                    "segment_id": part_name,
                    "label": label,
                    "partlabel": part_label,
                    "fstype": fstype,
                    "size_bytes": leaf_size,
                    "used_bytes": used_b,
                    "avail_bytes": avail_b,
                    "use_pct": pct,
                    "mountpoint": mp_raw,
                    "mount_dev": mdev,
                    "record": minfo.get("record"),
                    "encrypted": enc,
                    "compress": compress,
                    "readonly": ro,
                    "fstab": is_fstab,
                })

    if "/" in seen_mountpoints and seg_mountpoints[0] != "/":
        seg_mountpoints.remove("/")
        seg_mountpoints.insert(0, "/")

    all_leaves_have_usage = bool(leaves) and leaves_with_usage == len(leaves)
    if not all_leaves_have_usage:
        seg_pct = None
    elif len(leaves) > 1 and total_fs > 0:
        seg_pct = int(round(total_used * 100 / total_fs))
    else:
        seg_pct = max_pct
    locked = any_encrypted and not has_children and node_fstype == "crypto_LUKS"
    bar_seg = {
        "id": part_name,
        "kind": "partition",
        "name": part_name,
        "label": seg_label,
        "partlabel": part_label,
        "fstype": seg_fstype,
        "size_bytes": phys_size,
        "used_bytes": total_used if all_leaves_have_usage else None,
        "avail_bytes": total_avail if all_leaves_have_usage else None,
        "use_pct": seg_pct,
        "mountpoints": seg_mountpoints,
        "mount_devs": seg_mount_devs,
        "encrypted": any_encrypted,
        "locked": locked,
        "compress": seg_compress,
        "readonly": all_readonly if volumes else bool(node.get("ro")),
        "fstab": any_fstab,
    }
    return bar_seg, volumes


def _parse_lsblk_drives(raw_json: str, mounts_info: dict[str, dict], fstab_mounts: set[str]) -> list[dict]:
    try:
        data = json.loads(raw_json)
    except (ValueError, RecursionError):
        return []
    devs = data.get("blockdevices") if isinstance(data, dict) else None
    if not isinstance(devs, list):
        return []
    drives: list[dict] = []
    for dev in devs:
        if not isinstance(dev, dict):
            continue
        dtype = str(dev.get("type") or "")
        name = _clean_text(str(dev.get("name") or ""), 40)
        if dtype != "disk" or name.startswith(("zram", "loop", "ram")):
            continue
        children = dev.get("children") if isinstance(dev.get("children"), list) else []
        segments: list[dict] = []
        volumes: list[dict] = []
        incomplete = len(children) > MAX_PARTITIONS_PER_DRIVE
        for c in children[:MAX_PARTITIONS_PER_DRIVE]:
            if isinstance(c, dict):
                seg, vols = _resolve_partition_volumes(c, mounts_info, fstab_mounts)
                segments.append(seg)
                remaining = MAX_PARTITIONS_PER_DRIVE - len(volumes)
                incomplete |= len(vols) > remaining
                if remaining > 0:
                    volumes.extend(vols[:remaining])
        if not children and dev.get("fstype"):
            seg, vols = _resolve_partition_volumes(dev, mounts_info, fstab_mounts)
            seg["kind"] = "whole_disk"
            segments.append(seg)
            volumes.extend(vols)
        drive_size = _parse_int(dev.get("size"))
        all_physical_parts = storage_usage.complete_layout(children, MAX_PARTITIONS_PER_DRIVE, drive_size)
        allocated = sum(int(s.get("size_bytes") or 0) for s in segments)
        unallocated = drive_size - allocated
        if all_physical_parts and drive_size > 0 and unallocated >= 16 * 1024 * 1024:
            segments.append({
                "id": f"{name}:unallocated",
                "kind": "unallocated",
                "name": "",
                "label": "",
                "partlabel": "",
                "fstype": "",
                "size_bytes": unallocated,
                "used_bytes": None,
                "avail_bytes": None,
                "use_pct": None,
                "mountpoints": [],
                "encrypted": False,
                "locked": False,
                "compress": "",
                "readonly": False,
                "fstab": False,
            })
        drives.append({
            "name": name,
            "identity": (name, drive_size, _parse_int(dev.get("disk-seq"))) if _parse_int(dev.get("disk-seq")) else None,
            "incomplete": incomplete or bool(children and not all_physical_parts),
            "model": _clean_text(str(dev.get("model") or ""), 80),
            "transport": _clean_text(str(dev.get("tran") or ""), 20),
            "removable": bool(dev.get("rm")),
            "size_bytes": drive_size,
            "segments": segments,
            "partitions": volumes,
        })
        if len(drives) >= MAX_DRIVES:
            break
    storage_usage.summarize(drives)
    return drives


def read_storage_overview() -> dict:
    return {"drives": read_drives() or [], **read_system_details()}


def read_drives() -> list[dict] | None:
    mounts_text = _read_text_file(PROC_MOUNTS, max_bytes=128 * 1024) or ""
    fstab_text = _read_text_file(ETC_FSTAB, max_bytes=64 * 1024) or ""
    mounts_info = _parse_mounts_options(mounts_text)
    for path, record in _mount_ids().items():
        mounts_info.setdefault(path, {})["record"] = record
    fstab_mounts = _parse_fstab_mounts(fstab_text)

    columns = ("NAME,KNAME,SIZE,FSTYPE,FSUSED,FSAVAIL,FSUSE%,MOUNTPOINTS,LABEL,PARTLABEL,"
               "TYPE,RO,RM,TRAN,MODEL,MAJ:MIN,UUID,FSSIZE,START")
    res = core.run(["lsblk", "-J", "-b", "-o", columns + ",DISK-SEQ"], timeout=8)
    if not res.ok and "DISK-SEQ" in str(res.err):
        res = core.run(["lsblk", "-J", "-b", "-o", columns], timeout=8)
    if not res.ok:
        return None
    try:
        records = json.loads(res.out)
        if not isinstance(records, dict) or not isinstance(records.get("blockdevices"), list):
            return None
    except (ValueError, RecursionError):
        return None
    return _parse_lsblk_drives(res.out, mounts_info, fstab_mounts)


def read_system_details() -> dict:
    mem_text = _read_text_file(PROC_MEMINFO, max_bytes=64 * 1024) or ""
    uname = os.uname()
    pkg_count = ""
    pac = core.run(["pacman", "-Qq"], timeout=6)
    if pac.ok:
        pkg_count = str(len([l for l in pac.out.splitlines() if l.strip()]))

    audio_srv = "PipeWire" if shutil.which("pw-cli") else ("PulseAudio" if shutil.which("pactl") else "")
    net_srv = "NetworkManager" if shutil.which("nmcli") else ("iwd" if shutil.which("iwctl") else "")

    return {
        "hardware": {
            "model": _hardware_model(),
            "cpu": _read_cpu(),
            "graphics": _read_gpus(),
            "memory": _parse_meminfo(mem_text),
        },
        "software": {
            "os": _read_os_pretty(),
            "omarchy": _read_omarchy_version(),
            "hyprland": _read_hyprland_version(),
            "kernel": _clean_text(uname.release, 120),
            "arch": _clean_text(uname.machine, 64),
            "desktop": _clean_text(os.environ.get("XDG_CURRENT_DESKTOP", ""), 80),
            "session": _clean_text(os.environ.get("XDG_SESSION_TYPE", ""), 40),
            "packages": pkg_count,
            "audio": audio_srv,
            "network": net_srv,
        },
    }
