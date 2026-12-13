"""The live interpreter tool (see jarvis/interpreter.py)."""
from __future__ import annotations

import asyncio

from .. import interpreter as it
from . import ToolError, registry


@registry.tool(
    "interpreter",
    "Live interpreter. 'in_person': at a desk / counter / with a visitor, Kav listens and speaks every sentence "
    "again in the other language (both ways; works from the phone app too) until someone says 'çeviriyi kapat' / "
    "'stop translating' or it's quiet for a few minutes. 'call': in a call on this PC (WhatsApp, Phone Link, "
    "Teams...): the other side hears only Kav speaking the user's words in their language, and the user hears "
    "theirs translated; start it when the call is ringing / just started; app 'whatsapp' when it's a WhatsApp call. "
    "'stop' ends the call interpreter. Languages as ISO codes (tr, nl, en, de, fr, ar, es, pl...). Before 'in_person' "
    "say one short sentence that it's starting; the interpreter then runs right after your answer.",
    {"action": {"type": "string", "enum": ["in_person", "call", "stop", "status"]},
     "my_language": {"type": "string", "description": "The user's language (default tr)"},
     "their_language": {"type": "string", "description": "The other person's language, e.g. nl"},
     "app": {"type": "string", "enum": ["whatsapp", "other"], "description": "call: which app the call is in"},
     "minutes": {"type": "number", "description": "in_person: at most this long (default 30)"}},
    ["action"])
async def interpreter(ctx, action: str, my_language: str = "tr", their_language: str = "nl", app: str = "other",
                      minutes: float = 30):
    orch = ctx.extra.get("orch")
    if orch is None:
        raise ToolError("The interpreter isn't available.")
    a, b = (my_language or "tr").lower()[:2], (their_language or "nl").lower()[:2]
    if action in ("in_person", "call") and a == b:
        raise ToolError("Two different languages are needed.")
    if action == "in_person":
        orch._after_turn = lambda: orch.interpret_in_person(a, b, minutes)
        return (f"The interpreter starts right after your answer: {it.NAMES.get(a, a)} ⇄ {it.NAMES.get(b, b)}. Say "
                f"in one short sentence that you'll translate now (they can say 'çeviriyi kapat' to stop).")
    if action == "call":
        try:
            mic = await asyncio.to_thread(orch.start_call_interpreter, a, b, app == "whatsapp")
        except Exception as e:
            raise ToolError(f"Couldn't start the call interpreter: {e}")
        return (f"Call interpreter on ({it.NAMES.get(a, a)} → {it.NAMES.get(b, b)} into the call, theirs back to the "
                f"user). The user speaks into '{mic}'; the call hears only Kav. Tell them in one sentence; headphones "
                "help. 'stop' when the call ends.")
    if action == "stop":
        n = await asyncio.to_thread(orch.stop_call_interpreter)
        return "The call interpreter wasn't on." if n < 0 else f"Call interpreter off ({n} sentences translated)."
    ci = getattr(orch, "call_interp", None)
    return (f"Call interpreter on, {ci.lines} sentences so far." if ci else "Call interpreter off.") + \
        (" Face-to-face interpreting is running." if getattr(orch, "_interpreting", False) else "")
