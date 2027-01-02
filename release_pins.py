"""The Maprisma app releases Settings Manager installs: an exact tag, file and SHA-256 per app,
reviewed with this version of the plugin (as the Maprisma plugin's install-appimage pins its build).

Install never takes a release from GitHub's answer: GitHub's releases are mutable, so "latest", or a
file replaced in a release, could otherwise install code nobody reviewed. A newer release reaches
Settings Manager only with a new plugin version that pins it (tools: tests/test_release_pins.py checks
the format). Direct updates use these same reviewed files.
"""

from __future__ import annotations

import platform

# repo: (tag, {machine: (AppImage file name, SHA-256, size in bytes)})
RELEASE_PINS: dict[str, tuple[str, dict[str, tuple[str, str, int]]]] = {
    "maprisma/maprisma": ("v2.3.3", {
        "x86_64": ("Maprisma-2.3.3-x86_64.AppImage",
                   "dfc081de76db73e9fcfbeae7301ba1f9c519c9ba8485b134cd1dab50c1da5133", 60303864)}),
    "maprisma/settings": ("v0.21.1", {
        "x86_64": ("Maprisma-Settings-0.21.1-x86_64.AppImage",
                   "b6ce3a93c4c7536568932120f5b4d2ff636ada4043826f284b5be29b89312b31", 27335160)}),
    "maprisma/launcher": ("v0.5.15", {
        "x86_64": ("Maprisma-Launcher-0.5.15-x86_64.AppImage",
                   "bbc570bee14ca4a022fc70eb2ef1763c3f59f1611cdddc616f26ed2b26420812", 16071160)}),
    "maprisma/theme": ("v0.8.14", {
        "x86_64": ("Maprisma-Theme-0.8.14-x86_64.AppImage",
                   "9e464ec566ec3e24cec47d265b5ff743490bbb5759dd5e085a26bd0037dfe0e2", 26667512)}),
    "maprisma/playground": ("v0.4.17", {
        "x86_64": ("Maprisma-Playground-0.4.17-x86_64.AppImage",
                   "a7e2b810f7cf6159d58d181adc8fc59309652e77ceabb3291f8e376b1d987e12", 25786872)}),
    "maprisma/chords": ("v1.7.26", {
        "x86_64": ("Maprisma-Chords-1.7.26-x86_64.AppImage",
                   "d37a7f9100b1ef076d50b4c3f3ed331f724db783634d6a80a954632bb357b759", 53262840)}),
    "maprisma/ai-monitor": ("v0.3.8", {
        "x86_64": ("Maprisma-AI-Journal-0.3.8-x86_64.AppImage",
                   "a2992f13c29229d57c016fc02bbb0f2dc2d6012d600ca5384fb4530b80c776a8", 24271352)}),
    "maprisma/control": ("v0.3.7", {
        "x86_64": ("Maprisma-Control-0.3.7-x86_64.AppImage",
                   "caac552d5c84c3ff243ad33c7a35be6abf7193e49d5f163c3e8c4983cab383cb", 12397048)}),
    "maprisma/hue-lights": ("v0.5.7", {
        "x86_64": ("Maprisma-Lights-0.5.7-x86_64.AppImage",
                   "9962e84c7282cdb6a87556b35a369ccf1f9961ddb1f7e914b520803236469ec9", 12818936)}),
    "maprisma/narrator": ("v1.4.17", {
        "x86_64": ("Maprisma-Narrator-1.4.17-x86_64.AppImage",
                   "77ae0dc92a4363988b8ecd578c46c05df57d98e550f097bf0d6eca08a50eceae", 22686200)}),
    "maprisma/video-translator": ("v1.3.23", {
        "x86_64": ("Maprisma-Video-Translator-1.3.23-x86_64.AppImage",
                   "92a99c9469e1ee1f8e7dac575380b7b5babbf85cc6836499161361df89fb4b38", 28264952)}),
    "maprisma/dictation": ("v0.3.8", {
        "x86_64": ("Maprisma-Dictation-0.3.8-x86_64.AppImage",
                   "ac5b38805dba2e37e1d4134545b46d37b61ad0604a1e2069cb9d31a5d0ec91a4", 22657528)}),
    "maprisma/clipboard": ("v0.3.7", {
        "x86_64": ("Maprisma-Clipboard-0.3.7-x86_64.AppImage",
                   "c26bef234a4b2e2d8b30c995155118ea7f8ff8a12da4d53c4530b75d679f03e2", 12552696)}),
    "maprisma/notifier": ("v0.2.7", {
        "x86_64": ("Maprisma-Notifier-0.2.7-x86_64.AppImage",
                   "ff38ad39d393da47a854c9c1aca7bd0f447e0f0f15c3268510efb0f606fdd368", 12835320)}),
    "maprisma/wlan-monitor": ("v0.5.1", {
        "x86_64": ("Maprisma-WLAN-Monitor-0.5.1-x86_64.AppImage",
                   "49048d1417c4201a0765efc16d366d2843d01e0546dc503004bc5495d45aeb9d", 11581944)}),
    "maprisma/llm-monitor": ("v0.4.3", {
        "x86_64": ("Maprisma-LLM-Monitor-0.4.3-x86_64.AppImage",
                   "8e7d1a604afaae45ee9f32211b73e3506873aa33c54313bae71ae37f38e557a4", 11192824)}),
    "maprisma/mail": ("v0.11.15", {
        "x86_64": ("Maprisma-Mail-0.11.15-x86_64.AppImage",
                   "89118882bbc01c4b18ff32fd36410fc3b0f5d171f3da11f50d97261354892dc8", 19827192)}),
    "maprisma/bluetooth-monitor": ("v0.4.1", {
        "x86_64": ("Maprisma-Bluetooth-Monitor-0.4.1-x86_64.AppImage",
                   "96b6f406bffeae08158119aa907d1b86ea1d46c268980e5d41fe6e880d9349ff", 11491832)}),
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
