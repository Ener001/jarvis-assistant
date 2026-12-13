"""One small question to a small model, for background helpers (reading a price off a page, ...).

It goes the same way Kav's answers go: on the Claude subscription (the user's own Claude Code CLI, no API cost)
when Kav runs on it, else with API tokens.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess

log = logging.getLogger(__name__)


async def ask(cfg, prompt: str, system: str = "", backend: str = "api", model: str = "claude-haiku-5-5",
              max_tokens: int = 600, timeout: float = 90) -> str:
    if backend == "pro":
        from .claude_code import CLI_MODELS, find_claude
        exe = find_claude(cfg)
        if exe:
            env = dict(os.environ)
            for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
                env.pop(k, None)                       # the subscription only
            args = [exe, "-p", "--output-format", "text", "--tools", "", "--strict-mcp-config", "--setting-sources",
                    "", "--disable-slash-commands", "--model", CLI_MODELS.get(model, "haiku")]
            if system:
                args += ["--system-prompt", system]
            from ..config import ROOT_DIR
            work = ROOT_DIR / "data" / "claude-code"
            work.mkdir(parents=True, exist_ok=True)
            proc = await asyncio.create_subprocess_exec(
                *args, cwd=str(work), env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError("Claude Code took too long")
            if proc.returncode != 0:
                raise RuntimeError((err or out).decode(errors="replace")[-300:] or "Claude Code failed")
            return out.decode("utf-8", errors="replace").strip()
        log.info("quick ask: Claude Code not found; using API tokens")
    import anthropic
    client = anthropic.AsyncAnthropic()
    kw = {"system": system} if system else {}
    msg = await client.messages.create(model=model, max_tokens=max_tokens,
                                       messages=[{"role": "user", "content": prompt}], **kw)
    return "".join(b.text for b in msg.content if b.type == "text").strip()


def backend_of(orch) -> str:
    return getattr(getattr(orch, "agent", None), "backend", "api") if orch is not None else "api"
