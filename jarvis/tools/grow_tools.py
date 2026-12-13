"""Kav adds abilities to itself (see jarvis/self_grow.py). Always asks the user before switching a skill on."""
from __future__ import annotations

import asyncio

from .. import self_grow as sg
from . import ToolError, registry


@registry.tool(
    "grow_myself",
    "Give Kav a NEW ability it doesn't have ('kendine X özelliği ekle', 'şunu yapabilmeni istiyorum', 'learn to "
    "...'): Claude writes a new skill, Kav tests it, the user sees what it does and what it may touch and approves "
    "it; then it works right away. Takes a few minutes: say so first. For something BROKEN use fix_myself instead; "
    "for a sequence of clicks the user can show, use routine.",
    {"request": {"type": "string", "description": "The ability, in the user's words with all details they gave"}},
    ["request"])
async def grow_myself(ctx, request: str):
    status = ctx.bus.status.emit
    status("Writing a new skill…")
    try:
        skill = await sg.propose(ctx.cfg, request, ctx.extra.get("language_name") or "English", on_status=status)
    except Exception as e:
        raise ToolError(f"Couldn't build it: {e}")
    finally:
        status("")
    if not skill.get("code"):
        return f"No skill made. {skill.get('explanation', '')}"
    # always asked (ctx.confirm never skips, whatever the mode)
    if not await ctx.confirm("Add this new skill to me?\n\n" + sg.describe(skill)):
        ctx.audit.write(tool="grow_myself", args={"skill": skill["name"]}, decision="denied")
        return f"The user said no; the skill wasn't added (the draft stays in {skill.get('path')})."
    ctx.audit.write(tool="grow_myself", args={"skill": skill["name"], "tools": skill["tools"]}, decision="approved")
    try:
        added = await asyncio.to_thread(sg.install, skill)
    except Exception as e:
        raise ToolError(f"The skill didn't load: {e}")
    orch = ctx.extra.get("orch")
    agent = getattr(orch, "agent", None)
    if agent is not None and hasattr(agent, "refresh_tools"):
        agent.refresh_tools()
    return (f"Skill '{skill['name']}' is on now (tools: {', '.join(added)}). Tell the user in one or two sentences "
            f"what they can say to use it.")


@registry.tool(
    "my_skills",
    "The abilities Kav added to itself with grow_myself: list them, or remove one.",
    {"action": {"type": "string", "enum": ["list", "remove"]}, "name": {"type": "string"}},
    ["action"])
async def my_skills(ctx, action: str, name: str = ""):
    if action == "list":
        m = sg.listing()
        return "\n".join(f"- {k} ({v['added']}): {v['explanation']} Tools: {', '.join(v['tools'])}"
                         for k, v in m.items()) or "No added skills yet."
    if not name.strip():
        raise ToolError("Which skill?")
    if not await ctx.confirm(f"Remove the skill '{name}'?"):
        return "Kept."
    ok = await asyncio.to_thread(sg.remove, name.strip())
    agent = getattr(ctx.extra.get("orch"), "agent", None)
    if ok and agent is not None and hasattr(agent, "refresh_tools"):
        agent.refresh_tools()
    return f"Removed '{name}' (a copy is kept in data/skills_removed)." if ok else f"No skill called '{name}'."
