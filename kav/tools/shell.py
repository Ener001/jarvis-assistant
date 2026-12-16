"""PowerShell execution behind the safety policy."""
from __future__ import annotations

import subprocess

from ..safety import classify
from . import ToolError, registry

MAX_OUT = 8000


def _risk(args, ctx):
    return classify(args.get("command", ""), ctx.cfg.safety.shell_mode, ctx.cfg.safety.extra_blocked_patterns)


def run_powershell_command(command: str, timeout: float) -> str:
    wrapped = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + command
    try:
        p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", wrapped],
                           capture_output=True, timeout=timeout, encoding="utf-8", errors="replace",
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise ToolError(f"Command timed out after {timeout:.0f}s")
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    text = out + (f"\n[stderr]\n{err}" if err else "")
    if len(text) > MAX_OUT:
        text = text[:MAX_OUT] + f"\n…[truncated {len(text) - MAX_OUT} chars]"
    return f"exit code {p.returncode}\n{text or '(no output)'}"


@registry.tool(
    "run_powershell",
    "Run a Windows PowerShell command on the user's PC and return its output. Read-only commands run "
    "immediately; commands that change anything are shown to the user for approval first (you don't need "
    "to ask in text). Some destructive commands are always blocked. Prefer specific tools (open_application, "
    "search_files, manage_window) when they fit. Output is truncated to 8000 chars.",
    {"command": {"type": "string", "description": "The PowerShell command."},
     "reason": {"type": "string", "description": "One short sentence shown to the user explaining why."}},
    ["command", "reason"],
    risk=_risk,
    describe=lambda a: f"Run PowerShell: {a['command']}\n\nWhy: {a.get('reason', '')}",
)
def run_powershell(ctx, command: str, reason: str = "") -> str:
    return run_powershell_command(command, float(ctx.cfg.safety.shell_timeout_s))
