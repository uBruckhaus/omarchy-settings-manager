"""Resolve filesystem ownership once per lsblk snapshot. No GTK dependencies."""

from collections import defaultdict
from pathlib import Path
import re


def btrfs_members(uuid):
    """Only combine verified kernel members, never unrelated clones with the same UUID."""
    if not re.fullmatch(r"[a-fA-F0-9-]{36}", uuid):
        return set()
    try:
        root = Path("/sys/fs/btrfs") / uuid / "devices"
        return {(device / "dev").read_text().strip() for device in root.iterdir()}
    except OSError:
        return set()


def thin_volume(device):
    """Thin LVs depend on a device-mapper thin pool. Do not imply physical free bytes."""
    if not re.fullmatch(r"[0-9]+:[0-9]+", device):
        return False
    try:
        slaves = Path("/sys/dev/block") / device / "slaves"
        for slave in slaves.iterdir():
            name = slave / "dm" / "name"
            if name.is_file() and name.read_text().strip().endswith("-tpool"):
                return True
    except OSError:
        return True
    return False


def complete_layout(children, limit, capacity):
    if not 0 < len(children) <= limit:
        return False
    ranges = []
    for part in children:
        if not isinstance(part, dict) or part.get("type") != "part":
            return False
        try:
            size = int(part["size"])
            if size <= 0:
                return False
            if part.get("start") is not None:
                start = int(part["start"]) * 512
                if start < 0 or start + size > capacity:
                    return False
                ranges.append((start, start + size))
        except (ValueError, KeyError, TypeError):
            return False
    ranges.sort()
    return (not ranges or len(ranges) == len(children)) and all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:]))


def usage(readings):
    used = sum(r[0] for r in readings)
    available = sum(r[1] for r in readings)
    return dict(
        used=used,
        available=available,
        percent=round(100 * used / (used + available)) if used + available else None,
        low=[mp for u, a, mp in readings if u >= 9 * a],
    )


def summarize(drives):
    members = {}
    filesystems = defaultdict(list)
    for index, drive in enumerate(drives):
        drive.update(
            pools=[],
            system=False,
            partial=drive.get("incomplete", False) or any(s["kind"] == "unallocated" for s in drive["segments"]),
        )
        for part in drive["partitions"]:
            key = part["device"]
            uuid = part["uuid"]
            if part["fstype"] == "btrfs":
                if uuid not in members:
                    members[uuid] = btrfs_members(uuid)
                if key in members[uuid] and len(members[uuid]) > 1:
                    key = "btrfs:" + uuid
            part["fs_key"] = key
            filesystems[key].append((index, part))

    local = defaultdict(list)
    for key, entries in filesystems.items():
        parents = sorted({idx for idx, p in entries})
        mounts = [p for _, p in entries if p["mountpoint"].startswith("/")]
        paths = [p["mountpoint"] for p in mounts]
        readings = {(p["used_bytes"], p["avail_bytes"]) for p in mounts if p["measured"]}
        # Conflicting readings (e.g. distinct subvolume quotas) cannot be added.
        sample = []
        thin = any(p.get("logical") for _, p in entries) and thin_volume(key)
        sizes = {p["fs_size"] for p in mounts if p["fs_size"]}
        if not thin and len(sizes) <= 1 and len(readings) == 1 and all(p["measured"] for p in mounts):
            used, available = readings.pop()
            sample = [(used, available, "/" if "/" in paths else paths[0])]
        shared = len(parents) > 1 or key.startswith("btrfs:")
        if not shared and len(sizes) == 1 and max(sizes) > max(p["size_bytes"] for p in mounts):
            sample = []
        if shared:
            pool = dict(key=key, names=[drives[i]["name"] for i in parents], **usage(sample))
        for idx in parents:
            drive = drives[idx]
            drive["system"] |= "/" in paths
            drive["partial"] |= not sample or shared
            if shared:
                drive["pools"].append(pool)
            else:
                local[idx].extend(sample)
        for _, p in entries:
            p["shared"] = shared
    for idx, drive in enumerate(drives):
        drive["usage"] = usage(local[idx])
    drives.sort(key=lambda d: (not d["system"], d["removable"]))
