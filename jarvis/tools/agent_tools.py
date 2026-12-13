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
    "for pure research with no clicking, start_background_task is cheaper. "
    "NIGHT missions: overnight=true when the user gives it for the night / while they sleep / 'yarın sabaha kadar' "
    "('yatıyorum, gece şunu araştır'): it runs quietly, never wakes or asks them, leaves anything needing their OK "
    "for the morning, and Kav gives the morning briefing (agent.morning_time, or when they first show up). Several "
    "night missions queue up. 'morning' = read out the briefing now ('gece ne yaptın?').",
    {"action": {"type": "string", "enum": ["start", "status", "pause", "resume", "stop", "morning"]},
     "mission": {"type": "string"},
     "overnight": {"type": "boolean", "description": "start: a night mission (quiet, morning briefing)"}},
    ["action"])
async def agent_mode(ctx, action: str, mission: str = "", overnight: bool = False):
    orch = ctx.extra.get("orch")
    if orch is None:
        raise ToolError("Agent mode isn't available.")
    m = ctx.extra.get("mission")
    if action == "start":
        if not mission.strip():
            raise ToolError("What's the mission?")
        busy = m is not None and m.status in ("running", "waiting", "paused", "starting")
        if overnight:
            n = orch.queue_night_mission(mission.strip())
            return (f"Night mission {'queued (#' + str(n) + ')' if n > 1 or busy else 'started'}. It runs quietly "
                    "and you'll give the briefing in the morning. Tell the user good night in one short sentence "
                    "and that the result will be ready in the morning.")
        if busy:
            raise ToolError(f"A mission is already running: {m.goal[:100]}. Stop it first or wait.")
        orch.start_mission(mission.strip())
        return ("Mission started in the background. Tell the user in one short sentence that you're on it and that "
                "you'll show the plan on the screen / phone and ask if you need anything.")
    if action == "morning":
        return orch.morning_briefing_text() or "No night mission results are waiting."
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
