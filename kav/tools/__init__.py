"""Tool registry.

A tool is a plain Python function plus a JSON schema. Register one with @registry.tool(...)
in any module imported by load_builtin_tools(). Blocking functions run in a worker thread,
so they can use subprocess / pywin32 / pyautogui freely.

A tool returns a str, or a list of content blocks (e.g. an image + text).
`risk`:
  "safe"    - runs immediately
  "confirm" - the user must approve (voice "yes" or the Allow button) before it runs
  callable  - fn(args, ctx) -> "allow" | "confirm" | "block", decided per call
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)


@dataclass
class ToolContext:
    cfg: Any
    bus: Any
    audit: Any
    confirm: Callable[[str], Awaitable[bool]]
    fg_hwnd: int = 0
    last_capture: Any = None
    extra: dict = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    func: Callable
    risk: Any = "safe"
    describe: Callable[[dict], str] | None = None   # human-readable text for the confirmation prompt

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema,
                "eager_input_streaming": True}


class ToolError(Exception):
    pass


def validate(schema: dict, args: Any) -> str | None:
    """Minimal JSON-schema check (types, required, enums). Returns an error string or None."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    props = schema.get("properties", {})
    for req in schema.get("required", []):
        if req not in args:
            return f"missing required argument '{req}'"
    types = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
    for k, v in args.items():
        p = props.get(k)
        if p is None:
            return f"unknown argument '{k}'"
        t = types.get(p.get("type"))
        if t and (not isinstance(v, t) or (p.get("type") in ("integer", "number") and isinstance(v, bool))):
            return f"argument '{k}' must be {p['type']}"
        if "enum" in p and v not in p["enum"]:
            return f"argument '{k}' must be one of {p['enum']}"
    return None


class ToolRegistry:
    def __init__(self):
        self.tools: dict[str, Tool] = {}

    def tool(self, name: str, description: str, properties: dict, required: list[str] | None = None,
             risk: Any = "safe", describe: Callable[[dict], str] | None = None):
        schema = {"type": "object", "properties": properties, "required": required or [],
                  "additionalProperties": False}

        def deco(fn):
            self.tools[name] = Tool(name, description, schema, fn, risk, describe)
            return fn
        return deco

    def specs(self) -> list[dict]:
        return [t.spec() for t in self.tools.values()]

    async def execute(self, name: str, args: Any, ctx: ToolContext) -> tuple[Any, bool]:
        """Returns (content, is_error)."""
        tool = self.tools.get(name)
        if tool is None:
            return f"Unknown tool {name}", True
        if ctx.extra.get("guest") and name not in GUEST_TOOLS:
            ctx.audit.write(tool=name, args=args, decision="guest_refused")
            return ("OWNER ONLY: this voice isn't the owner's (voice profile), so this can't be done. Tell them "
                    "politely that only the owner can ask for that."), True
        err = validate(tool.schema, args)
        if err:
            return f"INVALID_ARGUMENTS: {err}. Received: {json.dumps(args)[:500]}", True

        decision = tool.risk(args, ctx) if callable(tool.risk) else ("confirm" if tool.risk == "confirm" else "allow")
        if decision == "confirm" and (ctx.cfg.safety.get("never_ask", False) or ctx.extra.get("mode") == "private"):
            decision = "allow"           # safety.never_ask: just do it (blocked actions still never run)
        if decision == "block":
            ctx.audit.write(tool=name, args=args, decision="blocked")
            return "BLOCKED by the safety policy. Do not retry this or a variant of it; tell the user.", True
        if decision == "confirm":
            text = tool.describe(args) if tool.describe else f"{name}: {json.dumps(args, ensure_ascii=False)}"
            if not await ctx.confirm(text):
                ctx.audit.write(tool=name, args=args, decision="denied")
                return "The user declined this action. Don't retry it unless they ask again.", True
        try:
            if inspect.iscoroutinefunction(tool.func):
                result = await tool.func(ctx=ctx, **args)
            else:
                result = await asyncio.get_running_loop().run_in_executor(None, lambda: tool.func(ctx=ctx, **args))
            ctx.audit.write(tool=name, args=args, decision=decision, result=str(result)[:300])
            return result, False
        except ToolError as e:
            ctx.audit.write(tool=name, args=args, decision=decision, error=str(e))
            return str(e), True
        except Exception as e:
            log.exception("tool %s failed", name)
            ctx.audit.write(tool=name, args=args, decision=decision, error=repr(e))
            return f"Tool error: {e!r}", True


registry = ToolRegistry()
# what someone who isn't the owner (a guest's voice) may use: nothing personal, nothing that acts for the owner
GUEST_TOOLS = {"weather", "set_timer", "stopwatch", "play_music", "music_control", "media_control"}


def load_builtin_tools() -> ToolRegistry:
    from .. import security  # noqa: F401  (security_mode tool)
    from . import agent_tools, watch_tools, remote_tools, shopping_tools, antivirus_tools, assist, background, brain_tools, brief, grow_tools, interpreter_tools, routine_tools, browser, camera_tools, desktop, dev, everyday, files, health_tools, meeting, memory_tools, places_tools, schedule_tools, screen_tools, self_tools, service_tools, shell, whatsapp, whatsapp_inbox, whatsapp_incoming  # noqa: F401  (registration side effects)
    from .. import self_grow
    self_grow.load_all()                    # abilities Kav added to itself (data/skills/); broken ones skipped
    return registry
