"""phone_screen: the PC's screen on the phone, usable like a tablet (see jarvis/remote/screenshare.py)."""
from __future__ import annotations

from . import ToolError, registry


@registry.tool(
    "phone_screen",
    "Show this PC's screen on the user's phone and let them use it from there like a tablet / AnyDesk ('bilgisayarın "
    "ekranına bağlan', 'ekranı telefona aç', 'telefondan bilgisayarı kullanayım'). open = the phone app shows the "
    "screen (tap = click, long press = right click, two fingers = scroll / zoom, a keyboard); close = stop. Only the "
    "paired phone app can receive it.",
    {"action": {"type": "string", "enum": ["open", "close", "status"]}},
    ["action"])
def phone_screen(ctx, action: str) -> str:
    orch = ctx.extra.get("orch")
    srv = ctx.extra.get("remote")
    client = getattr(srv, "client", None)
    ss = getattr(orch, "screenshare", None)
    if action == "status":
        return "The phone is showing the PC's screen." if ss is not None else "Not sharing the screen."
    if action == "close":
        if ss is None:
            return "The screen isn't shared."
        orch._call(orch.stop_screenshare, "asked")
        return "Stopped showing the screen on the phone."
    if client is None:
        raise ToolError("The phone app isn't connected to this PC right now (open the Kav app on the phone first).")
    client.send_event(type="screen_open")         # the phone opens its screen view and asks for the frames
    return ("The PC's screen is opening on the phone. Tell the user briefly: tap = click, hold = right click, two "
            "fingers = scroll / zoom, ⌨ for typing, ✕ to close.")
