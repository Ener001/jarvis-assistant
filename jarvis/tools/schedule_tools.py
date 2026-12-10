"""Tools: schedule WhatsApp calls and meetings for later, list and cancel them."""
from __future__ import annotations

from datetime import datetime

from ..scheduler import parse_when
from . import ToolError, registry


def _scheduler(ctx):
    s = ctx.extra.get("scheduler")
    if s is None:
        raise ToolError("Scheduling isn't available.")
    return s


@registry.tool(
    "schedule_whatsapp",
    "Schedule a WhatsApp call or meeting for a later time (Jarvis runs it from the user's PC then; the PC and "
    "Jarvis must be on). kind 'call': Jarvis calls and says `script` (optionally `song`), like whatsapp_call; "
    "several contacts = one group call. kind 'meeting': a group call the user talks in themselves; Jarvis only "
    "rings everyone in. `when` is local time on the user's PC, ISO 8601 like 2026-12-10T10:00 (work it out from "
    "the date/time in the user's message; if they name another time zone, include its offset, e.g. +01:00). "
    "invite_text, if given, is sent now as a WhatsApp message to each contact (for meetings: who, topic, when). "
    "The user approves everything now; it runs without asking again at that time.",
    {"kind": {"type": "string", "enum": ["call", "meeting"]},
     "when": {"type": "string", "description": "Local date and time, ISO 8601"},
     "contacts": {"type": "array", "items": {"type": "string"}},
     "script": {"type": "string", "description": "kind=call: exactly what Jarvis says on the call"},
     "song": {"type": "string", "description": "kind=call, optional: song to play (name, YouTube or Spotify link)"},
     "goal": {"type": "string", "description": "kind=call, optional: what the conversation should achieve "
                                               "and the user's limits (see whatsapp_call)"},
     "title": {"type": "string", "description": "Optional topic"},
     "invite_text": {"type": "string", "description": "Optional message sent now to each contact"}},
    ["kind", "when", "contacts"],
)
async def schedule_whatsapp(ctx, kind: str, when: str, contacts: list, script: str = "", song: str = "",
                            title: str = "", invite_text: str = "", goal: str = ""):
    import asyncio
    sched = _scheduler(ctx)
    try:
        dt = parse_when(when)
    except ValueError as e:
        raise ToolError(str(e))
    if dt <= datetime.now():
        raise ToolError(f"{dt:%Y-%m-%d %H:%M} is in the past (it's {datetime.now():%Y-%m-%d %H:%M} now).")
    contacts = [str(c).strip() for c in contacts if str(c).strip()]
    if not contacts:
        raise ToolError("Who should be called?")
    if kind == "call" and not script.strip():
        raise ToolError("A scheduled call needs a script: what should Jarvis say?")

    what = "WhatsApp meeting (group call, you talk)" if kind == "meeting" else "WhatsApp call"
    lines = [f"Schedule a {what}{f' – {title}' if title else ''}",
             f"When: {dt:%A %d %B %Y, %H:%M}", f"With: {', '.join(contacts)}"]
    if kind == "call":
        lines.append(f"Saying: “{script}”")
        if song:
            lines.append(f"Then playing: {song}")
        if goal:
            lines.append(f"Goal of the conversation: {goal}")
    if invite_text.strip():
        lines.append(f"Send this WhatsApp message now to each of them:\n“{invite_text.strip()}”")
    lines.append("At that time it runs without asking again.")
    # Always ask (like whatsapp_call), whatever safety.never_ask says
    if not await ctx.confirm("\n".join(lines)):
        return "The user declined."

    sent, failed = [], []
    if invite_text.strip():
        from .whatsapp import _resolve_contact, send_message
        for c in contacts:
            try:
                ctx.bus.status.emit(f"Sending the invitation to {c}…")
                sent.append(await asyncio.to_thread(send_message, _resolve_contact(ctx, c), invite_text.strip()))
            except Exception as e:
                failed.append(f"{c} ({e})")
        ctx.bus.status.emit("")
        ctx.audit.write(tool="schedule_whatsapp", args={"invite_to": sent, "text": invite_text}, decision="approved")

    job = sched.add({"kind": kind, "when": dt.isoformat(timespec="minutes"), "contacts": contacts,
                     "script": script, "song": song, "title": title, "goal": goal})
    out = f"Scheduled (id {job['id']}): {what} with {', '.join(contacts)} on {dt:%A %d %B, %H:%M}."
    if sent:
        out += f" Invitation sent to {', '.join(sent)}."
    if failed:
        out += f" Couldn't send the invitation to: {'; '.join(failed)}."
    return out


def _describe(j: dict) -> str:
    if j["kind"] in ("timer", "alarm", "reminder"):
        left = (datetime.fromisoformat(j["when"]) - datetime.now()).total_seconds()
        soon = f" (in {int(left // 60)} min {int(left % 60)} s)" if 0 < left < 6 * 3600 else ""
        rep = f", repeats {j['repeat']}" if j.get("repeat") not in (None, "", "none") else ""
        return f"- id {j['id']}: {j['kind']} {j['when']}{soon}{rep}{' – ' + j['label'] if j.get('label') else ''}"
    return (f"- id {j['id']}: {j['kind']} {j['when']} with {', '.join(j['contacts'])}"
            f"{' – ' + j['title'] if j.get('title') else ''}"
            f"{' – says: ' + j['script'][:80] if j.get('script') else ''}")


@registry.tool("list_scheduled", "List what's scheduled: timers, alarms, reminders, WhatsApp calls and meetings "
                                 "(with time left for timers).", {})
def list_scheduled(ctx):
    jobs = _scheduler(ctx).upcoming()
    if not jobs:
        return "Nothing scheduled."
    return "\n".join(_describe(j) for j in jobs)


@registry.tool("cancel_scheduled", "Cancel a timer, alarm, reminder, scheduled call or meeting by its id (see "
                                   "list_scheduled). For 'cancel all timers' call it once per id.",
               {"id": {"type": "string"}}, ["id"])
def cancel_scheduled(ctx, id: str):
    job = _scheduler(ctx).cancel(id)
    if job is None:
        raise ToolError(f"No scheduled job with id {id}.")
    return "Cancelled: " + _describe(job)[2:]
