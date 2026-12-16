"""pc_health: how the PC is doing, cleaning up space, and closing a program that hogs it."""
from __future__ import annotations

import asyncio

import psutil

from .. import health
from . import ToolError, registry

ITEMS = ["temp", "recycle_bin", "old_downloads"]


@registry.tool(
    "pc_health",
    "The PC's health: 'check' = disks (space and drive health), memory and CPU hogs, uptime, a pending Windows "
    "restart, battery, and how much could be cleaned. 'cleanup' = free space: temporary files older than a day, "
    "emptying the recycle bin (permanent), and big Downloads untouched for `days` (moved to the recycle bin). "
    "Always asks the user first, showing what goes and how big. 'end_process' = close a program that hogs the PC "
    "(asks first; unsaved work in it is lost). Kav also watches in the background and speaks up about problems.",
    {"action": {"type": "string", "enum": ["check", "cleanup", "end_process"]},
     "items": {"type": "array", "items": {"type": "string", "enum": ITEMS},
               "description": "cleanup: what to clean (default temp + recycle_bin)"},
     "days": {"type": "integer", "description": "cleanup old_downloads: untouched for this many days (default 90)"},
     "process": {"type": "string", "description": "end_process: program name (e.g. chrome) or PID"}},
    ["action"])
async def pc_health(ctx, action: str, items: list | None = None, days: int = 90, process: str = ""):
    if action == "check":
        return await asyncio.to_thread(health.report)
    if action == "cleanup":
        want = [i for i in (items or ["temp", "recycle_bin"]) if i in ITEMS]
        plan = await asyncio.to_thread(health.cleanup_plan, want, int(days or 90))
        plan = {k: v for k, v in plan.items() if v["files"]}
        if not plan:
            return "Nothing to clean there."
        label = {"temp": "Temporary files older than a day (deleted)",
                 "recycle_bin": "Empty the recycle bin (PERMANENT, can't be undone)",
                 "old_downloads": f"Big files in Downloads untouched for {days}+ days (to the recycle bin)"}
        text = "\n".join(f"• {label[k]}: {health.gb(v['bytes'])}, {v['files']} files" +
                         (": " + ", ".join(v["list"]) if v.get("list") else "") for k, v in plan.items())
        # asked every time, whatever safety.never_ask says: this deletes the user's files
        if not await ctx.confirm(f"Free up space on this PC?\n{text}"):
            ctx.audit.write(tool="pc_health", args={"cleanup": list(plan)}, decision="denied")
            return "The user didn't want the clean-up."
        freed = await asyncio.to_thread(health.clean, plan)
        ctx.audit.write(tool="pc_health", args={"cleanup": list(plan)}, decision="approved",
                        result={k: health.gb(v) for k, v in freed.items()})
        return "Cleaned: " + ", ".join(f"{k.replace('_', ' ')} {health.gb(v)}" for k, v in freed.items()) + \
            f". Total {health.gb(sum(freed.values()))} freed. (Files in use were skipped.)"
    if action == "end_process":
        if not process.strip():
            raise ToolError("Say which program.")
        p = process.strip().lower()
        procs = [x for x in psutil.process_iter(["name", "pid", "memory_info"])
                 if str(x.info["pid"]) == p or (x.info["name"] or "").lower() in (p, p + ".exe")]
        if not procs:
            raise ToolError(f"No running program called {process}.")
        name = procs[0].info["name"]
        if name.lower() in health.NEVER_END:
            raise ToolError(f"{name} is part of Windows (or the antivirus); closing it isn't safe.")
        mb = sum(x.info["memory_info"].rss for x in procs if x.info["memory_info"]) / 2**20
        if not await ctx.confirm(f"Close {name} ({len(procs)} process{'es' if len(procs) > 1 else ''}, {mb:.0f} MB)? "
                                 "Unsaved work in it is lost."):
            return "The user didn't want to close it."
        for x in procs:
            try:
                x.terminate()
            except psutil.Error:
                pass
        gone, alive = await asyncio.to_thread(psutil.wait_procs, procs, 5)
        for x in alive:
            try:
                x.kill()
            except psutil.Error:
                pass
        ctx.audit.write(tool="pc_health", args={"end_process": name}, decision="approved")
        return f"Closed {name}."
    raise ToolError(f"Unknown action {action}")
