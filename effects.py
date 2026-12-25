"""Allowlisted Hyprland overrides shared by the Appearance editor and Lua writer."""
from typing import NamedTuple

LAYOUTS = ("dwindle", "master", "scrolling")


class Effect(NamedTuple):
    group: str
    title: str
    kind: str
    low: float
    high: float

    def accepts(self, value):
        if self.kind == "toggle":
            return type(value) is bool
        if self.kind == "layout":
            return value in LAYOUTS
        return (type(value) is int or (self.kind == "percent" and type(value) is float)) and self.low <= value <= self.high


OPTIONS = {
    "general:gaps_in": Effect("Window spacing", "Space between windows (px)", "pixels", 0, 60),
    "general:gaps_out": Effect("Window spacing", "Space at screen edges (px)", "pixels", 0, 100),
    "decoration:rounding": Effect("Window spacing", "Corner radius (px)", "pixels", 0, 40),
    "general:resize_on_border": Effect("Window spacing", "Drag borders to resize", "toggle", 0, 0),
    "general:snap:enabled": Effect("Window snapping", "Snap floating windows to nearby edges", "toggle", 0, 0),
    "general:snap:window_gap": Effect("Window snapping", "Snap distance to other windows (px)", "pixels", 0, 80),
    "general:snap:monitor_gap": Effect("Window snapping", "Snap distance to screen edges (px)", "pixels", 0, 80),
    "general:snap:respect_gaps": Effect("Window snapping", "Keep gaps when snapping", "toggle", 0, 0),
    "general:layout": Effect("Tiling layout", "Arrange new windows", "layout", 0, 0),
    "dwindle:preserve_split": Effect("Tiling layout", "Dwindle · Keep split direction", "toggle", 0, 0),
    "dwindle:smart_split": Effect("Tiling layout", "Dwindle · Split toward the pointer", "toggle", 0, 0),
    "master:mfact": Effect("Tiling layout", "Master · Main window share (%)", "percent", 0.1, 0.9),
    "scrolling:column_width": Effect("Tiling layout", "Scrolling · Column width (%)", "percent", 0.1, 1.0),
    "decoration:active_opacity": Effect("Focus and opacity", "Active window opacity (%)", "percent", 0.3, 1.0),
    "decoration:inactive_opacity": Effect("Focus and opacity", "Other windows’ opacity (%)", "percent", 0.3, 1.0),
    "decoration:dim_inactive": Effect("Focus and opacity", "Darken inactive windows", "toggle", 0, 0),
    "decoration:dim_strength": Effect("Focus and opacity", "Dimming strength (%)", "percent", 0.0, 0.9),
    "decoration:blur:enabled": Effect("Background blur", "Blur behind transparent windows", "toggle", 0, 0),
    "decoration:blur:size": Effect("Background blur", "Blur radius (px)", "pixels", 1, 32),
    "decoration:blur:passes": Effect("Background blur", "Blur passes (more uses more GPU)", "pixels", 1, 5),
    "decoration:blur:popups": Effect("Background blur", "Blur behind pop-ups", "toggle", 0, 0),
    "decoration:shadow:enabled": Effect("Shadows and glow", "Draw shadows under windows", "toggle", 0, 0),
    "decoration:shadow:range": Effect("Shadows and glow", "Shadow reach (px)", "pixels", 1, 100),
    "decoration:glow:enabled": Effect("Shadows and glow", "Highlight window edges with a glow", "toggle", 0, 0),
    "decoration:glow:range": Effect("Shadows and glow", "Glow reach (px)", "pixels", 1, 100),
    "group:groupbar:enabled": Effect("Grouped windows", "Show a tab bar for window groups", "toggle", 0, 0),
    "group:groupbar:render_titles": Effect("Grouped windows", "Show window titles on tabs", "toggle", 0, 0),
    "group:groupbar:height": Effect("Grouped windows", "Tab height (px)", "pixels", 1, 60),
    "group:groupbar:rounding": Effect("Grouped windows", "Tab corner radius (px)", "pixels", 0, 30),
    "group:groupbar:gradients": Effect("Grouped windows", "Use colour gradients on tabs", "toggle", 0, 0),
}


def clean(raw):
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key, spec in OPTIONS.items() if spec.accepts(raw.get(key))}


def render(raw):
    for key, value in clean(raw).items():
        expr = f'"{value}"' if isinstance(value, str) else str(value).lower()
        for field in reversed(key.split(":")):
            expr = f"{{ {field} = {expr} }}"
        yield f"hl.config({expr})"
