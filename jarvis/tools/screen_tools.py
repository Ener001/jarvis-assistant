"""Vision tools: take a screenshot, draw annotations on the real screen."""
from __future__ import annotations

from .. import screen
from . import ToolError, registry


@registry.tool(
    "capture_screen",
    "Take a screenshot so you can see what the user sees. 'active_window' = the window the user was using "
    "when they spoke; 'full_screen' = that whole monitor.",
    {"target": {"type": "string", "enum": ["active_window", "full_screen"]}})
def capture_screen(ctx, target: str = "active_window"):
    cap = screen.capture(target, ctx.fg_hwnd, ctx.cfg.screen.max_long_edge, ctx.cfg.screen.jpeg_quality)
    ctx.last_capture = cap
    return [cap.content_block(), {"type": "text", "text": cap.describe()}]


@registry.tool(
    "highlight_on_screen",
    "Draw labelled boxes on the user's real screen to point things out (e.g. the line with the bug, the "
    "button to press, numbered solution steps). Coordinates are pixels of the most recent screenshot "
    "(x, y = top-left). Replaces previous highlights. Keep labels short.",
    {"regions": {"type": "array", "items": {
        "type": "object",
        "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "width": {"type": "number"},
                       "height": {"type": "number"}, "label": {"type": "string"}},
        "required": ["x", "y", "width", "height"]}}},
    ["regions"])
def highlight_on_screen(ctx, regions: list[dict]) -> str:
    cap = ctx.last_capture
    if cap is None:
        raise ToolError("No screenshot yet; call capture_screen first.")
    mapped = []
    for i, r in enumerate(regions[:20]):
        try:
            x1, y1 = cap.to_physical(float(r["x"]), float(r["y"]))
            x2, y2 = cap.to_physical(float(r["x"]) + float(r["width"]), float(r["y"]) + float(r["height"]))
        except (KeyError, TypeError, ValueError):
            raise ToolError(f"region {i} needs numeric x, y, width, height")
        mapped.append({"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1, "label": str(r.get("label", ""))[:80],
                       "device": cap.monitor_device, "mon_x": cap.monitor_left, "mon_y": cap.monitor_top})
    ctx.bus.annotations.emit(mapped)
    return f"Highlighted {len(mapped)} region(s) on screen."


@registry.tool("clear_highlights", "Remove highlight boxes from the screen.", {})
def clear_highlights(ctx) -> str:
    ctx.bus.clear_annotations.emit()
    return "Cleared."
