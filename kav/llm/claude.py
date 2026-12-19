"""Claude agent loop: streaming text, client-side tools, vision, append-only history."""
from __future__ import annotations

import asyncio
import json
import logging
import time

import anthropic

from .. import usage as usage_log
from ..self_improve import lessons_prompt
from . import SYSTEM_PROMPT, AgentCallbacks, AuthError, RefusedError, persona_text

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 15
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# The "brain" picked in the menu. Haiku is ~40x cheaper than Opus and plenty for everyday commands.
BRAINS = {"fast": "claude-haiku-5-5", "balanced": "claude-sonnet-5-5", "smart": "claude-opus-5-5"}
# $ per million tokens: input, output, cache read, cache write (5 min). For the spend log only (an estimate).
PRICES = {"haiku": (0.10, 0.50, 0.01, 0.125), "sonnet": (2.0, 10.0, 0.10, 2.5), "opus": (4.0, 20.0, 0.20, 5.0)}


def _join(parts: list[str]) -> str:
    out = ""
    for p in parts:
        if p == "\x00":
            if out and not out.endswith((" ", "\n")):
                out += " "
        else:
            out += p.lstrip() if out.endswith(" ") and p.startswith(" ") else p
    return out


def _price(model: str):
    return next((p for k, p in PRICES.items() if k in model), PRICES["opus"])


def estimate_cost(model: str, usage) -> float:
    pin, pout, pread, pwrite = _price(model)
    n_in, n_read = usage.input_tokens or 0, getattr(usage, "cache_read_input_tokens", 0) or 0
    n_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    more = 5 if "haiku-5" in model and n_in + n_read + n_write > 100_000 else 1      # Haiku 5.5's long-prompt price
    searches = getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0        # $10 per 1,000
    return more * (n_in * pin + (usage.output_tokens or 0) * pout + n_read * pread + n_write * pwrite) / 1e6 + \
        searches * 0.01


class ClaudeAgent:
    def __init__(self, cfg, lang, registry):
        self.cfg, self.lang, self.registry = cfg, lang, registry
        self.client = anthropic.AsyncAnthropic()
        self.system = [{
            "type": "text",
            "text": SYSTEM_PROMPT.format(name=cfg.assistant_name, reply_instruction=lang.reply_instruction,
                                         persona=persona_text(cfg)) + lessons_prompt(),
            "cache_control": {"type": "ephemeral"},
        }]
        self.tools = registry.specs()
        if (cfg.llm.get("web_search", True)):
            # quick facts (news, scores, prices, opening hours) answered in the conversation itself;
            # long research still goes to start_background_task
            self.tools = self.tools + [{"type": "web_search_20250305", "name": "web_search",
                                        "max_uses": int(cfg.llm.get("web_search_max_uses", 3) or 3)}]
        self.mode = "kav"
        self.model = cfg.llm.model
        self.spent = 0.0                     # estimated $ since start (logged after every request)
        self.messages: list[dict] = []
        self.last_activity = 0.0

    def refresh_tools(self):
        """A skill was added / removed: the model sees the new tool list from the next request."""
        extra = [t for t in self.tools if t.get("type", "").startswith("web_search")]
        self.tools = self.registry.specs() + extra

    def reset(self):
        self.messages = []

    def set_mode(self, mode: str):
        """Switch personality (kav / girlfriend / private). A new system prompt means a fresh conversation:
        earlier thinking blocks are bound to the old one."""
        self.mode = mode
        self.system[0]["text"] = SYSTEM_PROMPT.format(name=self.cfg.assistant_name,
                                                      reply_instruction=self.lang.reply_instruction,
                                                      persona=persona_text(self.cfg, mode)) + lessons_prompt()
        self.messages = []

    def set_model(self, model: str):
        """Switch the brain (a model id or fast / balanced / smart). Thinking blocks belong to the model that
        wrote them, so this starts a fresh conversation."""
        model = BRAINS.get(model, model)
        if model != self.model:
            self.model, self.messages = model, []
            log.info("brain: %s", model)

    def _maybe_expire(self):
        # History is append-only (thinking blocks must be replayed unchanged), so instead of
        # trimming old turns we start a fresh conversation after a period of inactivity.
        if self.messages and time.monotonic() - self.last_activity > self.cfg.llm.conversation_reset_after_s:
            log.info("Conversation idle for a while; starting fresh")
            self.reset()

    def _request_kwargs(self) -> dict:
        effort = self.cfg.llm.effort
        kw = dict(
            model=self.model,
            max_tokens=int(self.cfg.llm.max_tokens),
            system=self.system,              # cached up to here (tools + system prompt)
            tools=self.tools,
            messages=self.messages,
            output_config={"effort": effort},
            cache_control={"type": "ephemeral"},   # automatic: the growing conversation is cached too
        )
        if effort in ("low", "medium", "high"):    # quick voice replies: no thinking where the model allows it
            if "haiku" in self.model:
                kw["thinking"] = {"type": "disabled"}
            elif "sonnet" in self.model:
                kw["thinking"] = {"type": "between_tools"}
        if self.cfg.llm.server_fallbacks and "haiku" not in self.model:   # Haiku has no server fallback
            kw["betas"] = [FALLBACK_BETA]
            kw["fallbacks"] = "default"   # server picks a fallback model if a classifier declines
        return kw

    async def run_turn(self, user_content: list, ctx, cb: AgentCallbacks) -> str:
        self._maybe_expire()
        self._turn_seq = getattr(self, "_turn_seq", 0) + 1
        my_turn = self._turn_seq
        self._repair_after_interrupt()   # a turn that was torn down earlier must not break this one
        self.messages.append({"role": "user", "content": user_content})
        self.last_activity = time.monotonic()
        try:
            try:
                return await self._turn_loop(ctx, cb, my_turn)
            except anthropic.BadRequestError as e:
                # A history the API no longer accepts (an unanswered tool call, a thinking block whose
                # prefix changed) would fail every turn from now on: start over with just this message.
                msg = str(e).lower()
                if len(self.messages) <= 1 or not any(k in msg for k in ("tool_use", "tool_result", "thinking",
                                                                         "signature", "roles must alternate")):
                    raise
                log.warning("conversation history was rejected (%s); starting a fresh conversation", e)
                self.messages = [{"role": "user", "content": user_content}]
                return await self._turn_loop(ctx, cb, my_turn)
        except (asyncio.CancelledError, GeneratorExit, KeyboardInterrupt):
            # interrupted, or the task was dropped (e.g. the phone hung up mid-tool): every tool_use
            # still needs its tool_result. Only if no newer turn has started: never write into another
            # turn's exchange (that would put content before its thinking blocks)
            if self._turn_seq == my_turn:
                self._repair_after_interrupt()
            raise
        except (anthropic.AuthenticationError, AuthError) as e:
            self.reset()   # nothing was answered; don't leave a dangling user turn
            raise e if isinstance(e, AuthError) else AuthError(str(e)) from e
        except anthropic.APIError:
            if self._turn_seq == my_turn:
                self._repair_after_interrupt()   # keep roles alternating for the next turn
            raise
        except RefusedError:
            self.reset()   # don't carry a declined exchange into the next request
            raise
        finally:
            self.last_activity = time.monotonic()

    async def _turn_loop(self, ctx, cb: AgentCallbacks, my_turn: int) -> str:
        final_text: list[str] = []
        for _ in range(MAX_TOOL_ROUNDS):
            response = await self._stream_once(cb)
            if self._turn_seq != my_turn:      # a newer turn took over while this one was waiting
                raise asyncio.CancelledError()
            self.messages.append({"role": "assistant", "content": response.content})
            for b in response.content:
                if b.type != "text":
                    final_text.append("\x00")             # a web search between two texts
                else:
                    final_text.append(b.text)

            if response.stop_reason == "refusal":
                raise RefusedError(getattr(response, "stop_details", None))
            if response.stop_reason == "pause_turn":     # a long web search paused the turn: let it go on
                continue
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "max_tokens" and tool_uses:
                # a truncated tool input parses as a partial object - never run it
                self.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                     "content": "Output was cut off at max_tokens; tool not run."} for b in tool_uses]})
                continue
            if not tool_uses:
                return _join(final_text)

            results = []
            for block in tool_uses:   # sequential: confirmations must not overlap
                args = block.input if isinstance(block.input, dict) else {}
                cb.on_tool_start(block.name, args)
                content, is_error = await self.registry.execute(block.name, block.input, ctx)
                cb.on_tool_end(block.name, is_error)
                if not isinstance(content, (str, list)):
                    content = json.dumps(content, default=str)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": content, "is_error": is_error})
            if self._turn_seq != my_turn:
                raise asyncio.CancelledError()
            self.messages.append({"role": "user", "content": results})
        return _join(final_text) + " (I stopped after too many steps.)"

    async def _stream_once(self, cb: AgentCallbacks):
        try:
            async with self.client.beta.messages.stream(**self._request_kwargs()) as stream:
                said, searched = "", False
                async for event in stream:
                    if event.type == "text":
                        cb.on_text(event.text)
                        said = event.text or said
                    elif event.type == "content_block_start":
                        if getattr(event.content_block, "type", "") != "text":
                            searched = True
                        elif searched and said and not said.endswith((" ", "\n")):
                            cb.on_text(" ")                # text before and after a web search: keep them apart
                            said, searched = " ", False
                msg = await stream.get_final_message()
            self._log_usage(msg)
            return msg
        except TypeError as e:
            # No credentials at all surfaces as a TypeError from the client
            if "auth" in str(e).lower() or "api_key" in str(e).lower():
                raise AuthError(str(e)) from e
            raise

    def _log_usage(self, msg):
        u = getattr(msg, "usage", None)
        if u is None:
            return
        cost = estimate_cost(self.model, u)
        self.spent += cost
        usage_log.record("chat", self.model, u, cost)
        log.info("tokens: in %s, cached %s (+%s written), out %s · ~$%.4f (session ~$%.3f) [%s]",
                 u.input_tokens, getattr(u, "cache_read_input_tokens", 0), getattr(u, "cache_creation_input_tokens", 0),
                 u.output_tokens, cost, self.spent, self.model)

    def _repair_after_interrupt(self):
        """Keep the transcript valid (every tool_use answered, roles alternating) without editing history."""
        if not self.messages:
            return
        last = self.messages[-1]
        if last["role"] == "assistant":
            pending = [b for b in last["content"] if getattr(b, "type", None) == "tool_use"]
            if pending:
                self.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                     "content": "Interrupted by the user before this ran."} for b in pending]})
                self.messages.append({"role": "assistant", "content": [{"type": "text", "text": "(Stopped.)"}]})
        else:
            self.messages.append({"role": "assistant", "content": [{"type": "text", "text": "(Interrupted.)"}]})
