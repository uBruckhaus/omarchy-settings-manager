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
    "maprisma/maprisma": ("v2.2.13", {
        "x86_64": ("Maprisma-2.2.13-x86_64.AppImage",
                   "ab07b21cf6cca44e33bebc3206e11321c195fc8eecfee67342b84778a3f33648", 59382264)}),
    "maprisma/settings": ("v0.16.6", {
        "x86_64": ("Maprisma-Settings-0.16.6-x86_64.AppImage",
                   "9c170d3b5d1a8494e9fa3a65fde77fd23645f215a04e8f6ee0a3ab3f27a991a9", 27548152)}),
    "maprisma/launcher": ("v0.5.8", {
        "x86_64": ("Maprisma-Launcher-0.5.8-x86_64.AppImage",
                   "9f8331744b164d4b65ca958721e2ed9091fd2eaf8aa329b04f783d3abfd0c361", 15759864)}),
    "maprisma/theme": ("v0.8.8", {
        "x86_64": ("Maprisma-Theme-0.8.8-x86_64.AppImage",
                   "f300d48545439d1ac248e44c6b6c7ab6795b745df807c4c8d270aa5017ea947e", 27421176)}),
    "maprisma/playground": ("v0.4.8", {
        "x86_64": ("Maprisma-Playground-0.4.8-x86_64.AppImage",
                   "c83848d3c5939f0044a5b351bb5e6a03a166196745d0db3cd8f64bd81287a9a9", 26397176)}),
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
