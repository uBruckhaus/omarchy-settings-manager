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
    "maprisma/maprisma": ("v2.2.2", {
        "x86_64": ("Maprisma-2.2.2-x86_64.AppImage",
                   "d833ca338c5758eb0fe70751c12dadd0e52eeb51dc05452084755bf50438e3ac", 59091448)}),
    "maprisma/settings": ("v0.16.3", {
        "x86_64": ("Maprisma-Settings-0.16.3-x86_64.AppImage",
                   "05a32758e2b2ef493f04041839919eefc68763e61a9dba1adba98c1182ccdfb8", 27531768)}),
    "maprisma/launcher": ("v0.5.5", {
        "x86_64": ("Maprisma-Launcher-0.5.5-x86_64.AppImage",
                   "4d3a7cbbce3bc6d006eaf84695f1d4ff913951810add7af848d7392c0636be6b", 15731192)}),
    "maprisma/theme": ("v0.8.5", {
        "x86_64": ("Maprisma-Theme-0.8.5-x86_64.AppImage",
                   "d67ee38be2d2b0a5114da74440456f0b7e5f42239c44d960832327b4e044a9e8", 27396600)}),
    "maprisma/playground": ("v0.4.6", {
        "x86_64": ("Maprisma-Playground-0.4.6-x86_64.AppImage",
                   "193d01341aa71851dce1ad2f4eb8ccf3d0011b8fe792cd1434b7b4e0ec69a6b9", 26405368)}),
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
