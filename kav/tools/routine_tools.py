"""routine: record what the user does once, turn it into a routine, run it now or on a schedule."""
from __future__ import annotations

import asyncio
import json
import time

from .. import routines as rt
from . import ToolError, registry


@registry.tool(
    "routine",
    "Show-once routines. 'record': start watching what the user does on the PC (they say 'izle, sana göstereyim' / "
    "'watch me do this'); tell them to do the task once and say 'tamam, bitti' / 'kaydı durdur' at the end. "
    "'stop': end the recording and turn it into a routine (give it a `name`, and `hint`: what the user said it's "
    "for); then read the steps back briefly and offer to run it now or schedule it. 'run': carry out a saved "
    "routine now (returns its steps for you to do with your tools). 'schedule': run it at `when` (ISO local time) "
    "with `repeat` (none / daily / weekdays / weekly). 'list' / 'show' / 'delete'. Password fields and banking / "
    "login windows are never recorded.",
    {"action": {"type": "string", "enum": ["record", "stop", "cancel", "run", "schedule", "list", "show", "delete"]},
     "name": {"type": "string"},
     "hint": {"type": "string", "description": "stop: what the routine is for, in the user's words"},
     "inputs": {"type": "object", "description": "run: values for the routine's inputs"},
     "when": {"type": "string"},
     "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekly"]}},
    ["action"])
async def routine(ctx, action: str, name: str = "", hint: str = "", inputs: dict | None = None, when: str = "",
                  repeat: str = "none"):
    orch = ctx.extra.get("orch")
    rec: rt.Recorder | None = ctx.extra.get("recorder")
    if action == "record":
        if rec is not None and rec.active:
            return "Already recording."
        rcfg = ctx.cfg.get("routines") or {}

        def timed_out(r):
            if orch is not None:
                orch._call(orch._speak_note, "Kayıt süresi doldu; 'kaydı durdur' de, rutine çevireyim."
                           if str(ctx.cfg.get("language_mode", "tr")) == "tr" else
                           "Recording time is up; say 'stop recording' and I'll make it a routine.")
        rec = rt.Recorder(float(rcfg.get("max_min", 10)), timed_out).start()
        ctx.extra["recorder"] = rec
        ctx.bus.status.emit("⏺ Recording what you do…")
        return ("Recording started. Tell the user in one sentence: do the task once, normally, then say 'tamam, "
                "bitti'. (Passwords and banking / login windows are skipped.)")
    if action in ("stop", "cancel"):
        if rec is None:
            return "Nothing is being recorded."
        events = await asyncio.to_thread(rec.stop)
        ctx.extra["recorder"] = None
        ctx.bus.status.emit("")
        if action == "cancel":
            return "Recording thrown away."
        steps = [e for e in events if e["step"] != "window"]
        if len(steps) < 2:
            return "Hardly anything was recorded (fewer than 2 actions). Ask the user to try again."
        rt.DIR.mkdir(parents=True, exist_ok=True)
        (rt.DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(events, ensure_ascii=False, indent=1),
                                                                       encoding="utf-8")
        ctx.bus.status.emit("Turning it into a routine…")
        try:
            r = await asyncio.to_thread(rt.make_recipe, events, name, hint, ctx.cfg)
        except Exception as e:
            raise ToolError(f"Couldn't turn the recording into a routine: {e}")
        finally:
            ctx.bus.status.emit("")
        items = [x for x in rt.load() if x["name"].lower() != r["name"].lower()] + [r]
        rt.save(items)
        return (f"Saved routine '{r['name']}': {r.get('summary', '')}\nSteps:\n" +
                "\n".join(f"{i + 1}. {s}" for i, s in enumerate(r["steps"])) +
                (f"\nInputs: {r['inputs']}" if r.get("inputs") else "") +
                (f"\nSeems meant for: {r['schedule_hint']}" if r.get("schedule_hint") else "") +
                "\nTell the user briefly (don't read every step unless there are few) and offer: run it now, or "
                "schedule it.")
    if action == "list":
        items = rt.load()
        return "\n".join(f"- {r['name']}: {r.get('summary', '')} ({len(r['steps'])} steps)" for r in items) or \
            "No routines yet. Say 'izle, sana göstereyim' to teach one."
    r = rt.find(name) if name.strip() else None
    if r is None:
        raise ToolError(f"No routine called '{name}'. Use list.")
    if action == "show":
        return json.dumps({k: r[k] for k in ("name", "summary", "inputs", "steps", "needs_ok") if k in r},
                          ensure_ascii=False, indent=1)
    if action == "delete":
        rt.save([x for x in rt.load() if x["name"] != r["name"]])
        return f"Deleted routine '{r['name']}'."
    if action == "run":
        return rt.instructions(r, inputs)
    if action == "schedule":
        sched = ctx.extra.get("scheduler")
        if sched is None:
            raise ToolError("Scheduling isn't available.")
        from ..scheduler import parse_when
        try:
            w = parse_when(when)
        except ValueError as e:
            raise ToolError(str(e))
        job = sched.add({"kind": "routine", "when": w.isoformat(timespec="minutes"), "routine": r["name"],
                         "repeat": repeat or "none", "contacts": [], "label": r["name"]})
        return f"Routine '{r['name']}' will run at {w:%a %d %b %H:%M}" + \
            (f", repeating {repeat}" if repeat not in ("", "none") else "") + f" (job {job['id']})."
    raise ToolError(f"Unknown action {action}")
