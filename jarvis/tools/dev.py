"""Developer helpers: run a long command in the background and get told when it ends (or fails), watch a
running program until it exits, and git (status / diff / log / commit / push / pull).

Commands go through the same safety policy as run_powershell (block list, approval for changes). Output of a
command is data, shown to the user; it's never treated as instructions.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
import uuid

from ..safety import classify
from . import ToolError, registry
from .background import TASKS

log = logging.getLogger(__name__)
TAIL = 3000


def _shell_risk(args, ctx):
    return classify(args.get("command", ""), ctx.cfg.safety.shell_mode, ctx.cfg.safety.extra_blocked_patterns)


def _finish(ctx, tid: str, ok: bool, summary: str, result: str):
    t = TASKS[tid]
    t.update(status="done" if ok else "failed", summary=summary, result=result, finished=time.strftime("%H:%M"))
    done = ctx.extra.get("on_background_done")
    if done:
        done(dict(t, id=tid))


async def _run_cmd(ctx, tid: str, command: str, cwd: str | None, label: str):
    wrapped = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + command
    started = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", wrapped, cwd=cwd or None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW)
        TASKS[tid]["_proc"] = proc
        out, _ = await proc.communicate()
    except asyncio.CancelledError:
        p = TASKS[tid].get("_proc")
        if p and p.returncode is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        TASKS[tid].update(status="cancelled", finished=time.strftime("%H:%M"))
        raise
    except Exception as e:
        _finish(ctx, tid, False, f"{label} couldn't start: {e}", "")
        return
    text = (out or b"").decode("utf-8", "replace").strip()
    tail = text[-TAIL:]
    mins = (time.monotonic() - started) / 60
    took = f"{mins:.0f} min" if mins >= 1 else f"{mins * 60:.0f} s"
    ok = proc.returncode == 0
    last = next((ln.strip() for ln in reversed(tail.splitlines()) if ln.strip()), "")
    summary = (f"{label} finished after {took}." if ok else
               f"{label} failed after {took} (exit code {proc.returncode}). Last line: {last[:160]}")
    _finish(ctx, tid, ok, summary, f"`{command}`\n\nexit code {proc.returncode}, {took}\n\n```\n{tail}\n```")


@registry.tool(
    "run_and_watch",
    "Run a long PowerShell command in the background (a build, tests, an install, a download, a script) and tell "
    "the user when it finishes or fails, with the end of its output. The conversation goes on meanwhile. Use it "
    "for 'let me know when the build finishes', or for anything slower than ~30 seconds.",
    {"command": {"type": "string", "description": "The PowerShell command."},
     "folder": {"type": "string", "description": "Optional working folder (full path)."},
     "label": {"type": "string", "description": "Short name said to the user, e.g. 'The build'."},
     "reason": {"type": "string", "description": "One short sentence shown to the user explaining why."}},
    ["command", "label"],
    risk=_shell_risk,
    describe=lambda a: f"Run in the background: {a['command']}\n\nIn: {a.get('folder') or '(home)'}\n"
                       f"Why: {a.get('reason', '')}",
)
async def run_and_watch(ctx, command: str, label: str, folder: str = "", reason: str = ""):
    if folder and not os.path.isdir(folder):
        raise ToolError(f"No folder {folder}.")
    tid = uuid.uuid4().hex[:4]
    TASKS[tid] = {"task": f"{label}: {command}", "status": "running", "started": time.strftime("%H:%M"),
                  "finished": "", "summary": "", "result": ""}
    TASKS[tid]["_task"] = asyncio.create_task(_run_cmd(ctx, tid, command, folder or os.path.expanduser("~"), label))
    log.info("watching command %s: %s", tid, command[:120])
    return f"Started (task {tid}). The user is told when it ends; cancel_background_task stops it."


@registry.tool(
    "watch_program",
    "Watch an already running program (by process name, e.g. 'python' or 'blender', or by PID) and tell the "
    "user when it exits. Use for 'tell me when that render / script / download is done'.",
    {"name_or_pid": {"type": "string"}, "label": {"type": "string", "description": "Short name said to the user."}},
    ["name_or_pid", "label"],
)
async def watch_program(ctx, name_or_pid: str, label: str):
    import psutil
    key = name_or_pid.strip().lower().removesuffix(".exe")
    if key.isdigit():
        procs = [p for p in psutil.process_iter(["pid"]) if p.pid == int(key)]
    else:
        procs = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().removesuffix(".exe") == key]
    if not procs:
        raise ToolError(f"No running program matches {name_or_pid!r}.")
    tid = uuid.uuid4().hex[:4]
    TASKS[tid] = {"task": f"watch {label}", "status": "running", "started": time.strftime("%H:%M"),
                  "finished": "", "summary": "", "result": ""}

    async def wait():
        try:
            while any(p.is_running() and p.status() != psutil.STATUS_ZOMBIE for p in procs):
                await asyncio.sleep(3)
        except psutil.NoSuchProcess:
            pass
        except asyncio.CancelledError:
            TASKS[tid].update(status="cancelled")
            raise
        _finish(ctx, tid, True, f"{label} has finished (the program closed).", "")
    TASKS[tid]["_task"] = asyncio.create_task(wait())
    return f"Watching {len(procs)} process(es) (task {tid}); the user is told when they exit."


# ------------------------------------------------------------------ git
_GIT_READ = {"status": ["status", "--short", "--branch"], "diff": ["diff", "--stat"], "log": ["log", "--oneline", "-15"]}


def _git_risk(args, ctx):
    return "allow" if args.get("action") in _GIT_READ else "confirm"


def _git_describe(a):
    act = a.get("action")
    extra = f"\nMessage: {a.get('message', '')}" if act == "commit" else ""
    return f"git {act} in {a.get('folder')}{extra}"


@registry.tool(
    "git",
    "Git in a project folder: status, diff (summary), log, commit (stages all changes), push, pull. Commit and "
    "push are shown to the user for approval. Before committing, check status so you know what goes in.",
    {"action": {"type": "string", "enum": ["status", "diff", "log", "commit", "push", "pull"]},
     "folder": {"type": "string", "description": "The repository folder (full path)."},
     "message": {"type": "string", "description": "Commit message (commit only)."}},
    ["action", "folder"],
    risk=_git_risk,
    describe=_git_describe,
)
async def git(ctx, action: str, folder: str, message: str = ""):
    if not os.path.isdir(os.path.join(folder, ".git")) and not os.path.isdir(folder):
        raise ToolError(f"No folder {folder}.")

    def run(*args, timeout=120):
        p = subprocess.run(["git", "-C", folder, *args], capture_output=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()

    if action in _GIT_READ:
        code, out = await asyncio.to_thread(run, *_GIT_READ[action])
    elif action == "commit":
        if not message.strip():
            raise ToolError("A commit needs a message.")
        code, out = await asyncio.to_thread(run, "add", "-A")
        if code == 0:
            code, out = await asyncio.to_thread(run, "commit", "-m", message.strip())
    else:
        code, out = await asyncio.to_thread(run, action, timeout=300)
    return f"exit code {code}\n{out[:6000] or '(no output)'}"
