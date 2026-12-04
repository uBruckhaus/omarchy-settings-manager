"""The Maprisma app releases Settings Manager installs: an exact tag, file and SHA-256 per app,
reviewed with this version of the plugin (as the Maprisma plugin's install-appimage pins its build).

Install never takes a release from GitHub's answer: GitHub's releases are mutable, so "latest", or a
file replaced in a release, could otherwise install code nobody reviewed. A newer release reaches
Settings Manager only with a new plugin version that pins it (tools: tests/test_release_pins.py checks
the format). Updates of installed apps go through Maprisma Settings or Maprisma Launcher.
"""

from __future__ import annotations

import platform

# repo: (tag, {machine: (AppImage file name, SHA-256, size in bytes)})
RELEASE_PINS: dict[str, tuple[str, dict[str, tuple[str, str, int]]]] = {
    "maprisma/maprisma": ("v2.2.1", {
        "x86_64": ("Maprisma-2.2.1-x86_64.AppImage",
                   "7986e464789ca507ae75f9149178f99901c1447f1b8112788f173e7ebdc9d576", 59087352)}),
    "maprisma/settings": ("v0.16.2", {
        "x86_64": ("Maprisma-Settings-0.16.2-x86_64.AppImage",
                   "0a8ed76bc7ca00b56eb4f38d1498d651862a2676ccd8e5678637d3f328e67ecc", 27527672)}),
    "maprisma/launcher": ("v0.5.4", {
        "x86_64": ("Maprisma-Launcher-0.5.4-x86_64.AppImage",
                   "eff3f44966a103bb2057d73fda4be91176351af1ee79ac276692a78e690e4d15", 15727096)}),
    "maprisma/theme": ("v0.8.4", {
        "x86_64": ("Maprisma-Theme-0.8.4-x86_64.AppImage",
                   "b590820e7ea9c6badc1cc5547450f35b9f522026503ebf6e2b556ce6a5a81d02", 27421176)}),
    "maprisma/playground": ("v0.4.5", {
        "x86_64": ("Maprisma-Playground-0.4.5-x86_64.AppImage",
                   "ca05ceb0028f10b370e3adaa7726cce9c27f97c55822ed917ab8d59a00a4753d", 26405368)}),
}

_MACHINES = {"x86_64": "x86_64", "AMD64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}


def pinned_release(repo: str, arch: str | None = None) -> dict | None:
    """The pinned release of `repo` for this machine, in parse_release's shape
    ({tag, version, page, appimage: {name, url, sha256, size}, pinned: True}), or None."""
    pin = RELEASE_PINS.get(repo)
    machine = _MACHINES.get(arch or platform.machine())
    if pin is None or machine is None:
        return None
    tag, files = pin
    image = files.get(machine)
    if image is None:
        return None
    name, sha256, size = image
    return {"tag": tag, "version": tag.lstrip("v"), "page": f"https://github.com/{repo}/releases/tag/{tag}",
            "appimage": {"name": name, "url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
                         "sha256": sha256, "size": size},
            "pinned": True}


def pinned_tag(repo: str) -> dict | None:
    """The pinned release of `repo` named by its tag only, for any machine (appimage None when this
    machine has no pinned file): what the Apps page shows as the release it offers. None when unpinned."""
    pin = RELEASE_PINS.get(repo)
    if pin is None:
        return None
    full = pinned_release(repo)
    if full is not None:
        return full
    tag = pin[0]
    return {"tag": tag, "version": tag.lstrip("v"), "page": f"https://github.com/{repo}/releases/tag/{tag}",
            "appimage": None, "pinned": True}
