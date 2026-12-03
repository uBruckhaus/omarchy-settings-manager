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
    "maprisma/maprisma": ("v2.2.0", {
        "x86_64": ("Maprisma-2.2.0-x86_64.AppImage",
                   "847c61d2a34c04137e65f95d90e0911fff2de3d7822bce8db62c5be393cdb9b8", 59152888)}),
    "maprisma/settings": ("v0.16.0", {
        "x86_64": ("Maprisma-Settings-0.16.0-x86_64.AppImage",
                   "51166d23a7c2773eb8c7f14c809186c3c1d4de5b6379fd5bae050856b83e0b61", 27515384)}),
    "maprisma/launcher": ("v0.5.3", {
        "x86_64": ("Maprisma-Launcher-0.5.3-x86_64.AppImage",
                   "58c764fbf041f4daf80798199e0f0ec3bf613019658a74b8af7d05425e5823de", 15727096)}),
    "maprisma/theme": ("v0.8.3", {
        "x86_64": ("Maprisma-Theme-0.8.3-x86_64.AppImage",
                   "38676d5e4c909621284d408d2459c54ae8caeb04083fcc7fbc497496840afccb", 27392504)}),
    "maprisma/playground": ("v0.4.3", {
        "x86_64": ("Maprisma-Playground-0.4.3-x86_64.AppImage",
                   "f4f4a8ba08fac9bb0faa3f48dc8f6f2f24822d1f94d810eca5b0450e96d56a56", 26442232)}),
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
