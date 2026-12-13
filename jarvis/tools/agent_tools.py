"""agent_mode: hand Kav a whole mission (see jarvis/agent.py)."""
from __future__ import annotations

from . import ToolError, registry


@registry.tool(
    "agent_mode",
    "Agent mode: give Kav a whole multi-step MISSION it carries out on its own in the background, start to finish: "
    "on websites (search, compare, fill forms, find tickets / appointments / products), in files and apps. "
    "'Şu siteden cuma akşamı 2 kişilik sinema bileti bul', 'belediyeden randevu al', 'en iyi 3 kulaklığı "
    "karşılaştırıp tablo yap', 'bu formu benim bilgilerimle doldur'. It shows its plan live, asks the user when "
    "needed, always asks before sending / paying / booking / submitting, and leaves passwords, codes and card "
    "details to the user. The user can keep talking to you meanwhile. start (with the full mission in the user's "
    "words + any details they gave), status, pause, resume, stop. For a quick one-step thing, just do it yourself; "
    "for pure research with no clicking, start_background_task is cheaper.",
    {"action": {"type": "string", "enum": ["start", "status", "pause", "resume", "stop"]},
     "mission": {"type": "string"}},
    ["action"])
async def agent_mode(ctx, action: str, mission: str = ""):
    orch = ctx.extra.get("orch")
    if orch is None:
        raise ToolError("Agent mode isn't available.")
    m = ctx.extra.get("mission")
    if action == "start":
        if not mission.strip():
            raise ToolError("What's the mission?")
        if m is not None and m.status in ("running", "waiting", "paused", "starting"):
            raise ToolError(f"A mission is already running: {m.goal[:100]}. Stop it first or wait.")
        orch.start_mission(mission.strip())
        return ("Mission started in the background. Tell the user in one short sentence that you're on it and that "
                "you'll show the plan on the screen / phone and ask if you need anything.")
    if m is None:
        return "No mission is running."
    if action == "status":
        return m.summary()
    if action == "pause":
        m.pause()
        return "Paused. (resume to go on.)"
    if action == "resume":
        m.resume()
        return "Going on."
    if action == "stop":
        m.stop()
        return "Mission stopped."
    raise ToolError(f"Unknown action {action}")
