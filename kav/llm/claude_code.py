"""Kav's brain on the user's Claude subscription (Pro / Max) instead of API tokens.

It runs the user's own Claude Code CLI (`claude -p`, signed in with their claude.ai account) as a long-lived
headless process and talks to it in stream-json. Claude Code's own tools are all turned off; Kav's tools are
offered to it through a small MCP server on 127.0.0.1 (McpBridge), so they still run inside Kav: approvals,
the block list and private mode work exactly as with the API.

Nothing here reads or copies the subscription's login: the CLI signs in by itself (`claude auth login`, or
`claude setup-token` with CLAUDE_CODE_OAUTH_TOKEN in .env for a login that lasts a year).
"""
from __future__ import annotations

import asyncio
import collections
import glob
import json
import logging
import os
import re
import secrets
import shutil
from pathlib import Path

from .. import usage as usage_log
from ..config import ROOT_DIR
from ..self_improve import lessons_prompt
from . import SYSTEM_PROMPT, AgentCallbacks, persona_text

log = logging.getLogger(__name__)

CLI_MODELS = {"claude-haiku-5-5": "haiku", "claude-sonnet-5-5": "sonnet", "claude-opus-5-5": "opus",
              "fast": "haiku", "balanced": "sonnet", "smart": "opus"}
_LIMIT = re.compile(r"usage limit|hit your (usage )?limit|limit (has been )?reached|out of (extra )?usage|"
                    r"weekly limit|5-hour limit|session limit", re.I)
_AUTH = re.compile(r"failed to authenticate|not logged in|claude auth login|/login|invalid api key|"
                   r"oauth token|login .*(expired|time limit)", re.I)


class ProUnavailable(RuntimeError):
    """The subscription can't answer right now. kind: "limit" (usage used up), "login" (not signed in) or
    "cli" (Claude Code not found / crashed)."""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind, self.detail = kind, detail


def find_claude(cfg) -> str | None:
    """The Claude Code CLI: config pro.claude_path, `claude` on PATH, or the copy the Claude desktop app keeps."""
    path = ((cfg.get("pro") or {}).get("claude_path") or "").strip()
    if path and Path(path).exists():
        return path
    on_path = shutil.which("claude")
    if on_path:
        return on_path
    base = os.environ.get("LOCALAPPDATA", "")
    found = glob.glob(os.path.join(base, "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"))
    found += glob.glob(os.path.join(base, "AnthropicClaude", "**", "claude-code", "**", "claude.exe"), recursive=True)
    if not found:
        return None

    def version(p):
        parts = Path(p).parts
        v = next((x for x in reversed(parts) if re.fullmatch(r"\d+(\.\d+)+", x)), "0")
        return tuple(int(n) for n in v.split("."))
    return max(found, key=version)


# ---------------------------------------------------------------- MCP bridge (Kav's tools for Claude Code)
class McpBridge:
    """Kav's tool registry as an MCP server for Claude Code. Claude Code starts kav.llm.mcp_relay (stdio),
    which connects back here over a socket on 127.0.0.1 and must first send the one-time key. (Claude Code's
    own HTTP client kept rejecting local HTTP replies, so no HTTP.)"""

    def __init__(self, registry):
        self.registry = registry
        self.key = secrets.token_urlsafe(24)
        self.ctx = None                  # the current turn's ToolContext (set by the agent)
        self.cb: AgentCallbacks | None = None
        self.port = 0
        self._server: asyncio.base_events.Server | None = None
        self._one_at_a_time = asyncio.Lock()            # like the API path: confirmations must not overlap
        self._running: set[asyncio.Task] = set()

    def cancel_tools(self):
        """The turn was stopped (Alt+Space, a new request): stop the tools it started, as the API path does."""
        for t in list(self._running):
            t.cancel()

    def mcp_config(self) -> str:
        import sys
        exe = sys.executable                            # pythonw: no console window pops up for the relay
        if exe.lower().endswith("python.exe") and Path(exe[:-len("python.exe")] + "pythonw.exe").exists():
            exe = exe[:-len("python.exe")] + "pythonw.exe"
        return json.dumps({"mcpServers": {"kav": {
            "type": "stdio", "command": exe, "args": ["-m", "kav.llm.mcp_relay"],
            "env": {"KAV_BRIDGE_PORT": str(self.port), "KAV_BRIDGE_KEY": self.key,
                    "PYTHONPATH": str(ROOT_DIR)}}}})

    async def start(self):
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._conn, "127.0.0.1", 0, limit=64 << 20)
        self.port = self._server.sockets[0].getsockname()[1]
        log.info("tool bridge for Claude Code on 127.0.0.1:%s", self.port)

    async def stop(self):
        if self._server is not None:
            self._server.close()
            self._server = None

    async def _conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            first = (await reader.readline()).strip().decode(errors="replace")
            if not secrets.compare_digest(first, self.key):
                return
            lock = asyncio.Lock()

            async def answer(msg):
                res = await self._handle_any(msg)
                if res is not None:
                    async with lock:
                        writer.write((json.dumps(res) + "\n").encode())
                        await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                task = asyncio.create_task(answer(msg))   # tool calls may run long; keep reading
                self._running.add(task)
                task.add_done_callback(self._running.discard)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            log.exception("tool bridge connection failed")
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_any(self, msg):
        if isinstance(msg, list):
            out = [r for r in [await self._handle(m) for m in msg] if r is not None]
            return out or None
        return await self._handle(msg)

    async def _handle(self, msg: dict):
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if mid is None:                                 # a notification
            return None
        try:
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "kav", "version": "1"}}
            elif method == "tools/list":
                result = {"tools": [{"name": s["name"], "description": s.get("description", ""),
                                     "inputSchema": s.get("input_schema") or {"type": "object"}}
                                    for s in self.registry.specs()]}
            elif method == "tools/call":
                result = await self._call(params.get("name", ""), params.get("arguments") or {})
            elif method == "ping":
                result = {}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
        except Exception as e:
            log.exception("tool bridge: %s failed", method)
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    async def _call(self, name: str, args: dict) -> dict:
        if self.ctx is None:
            return {"content": [{"type": "text", "text": "Not available outside a conversation turn."}],
                    "isError": True}
        async with self._one_at_a_time:
            ctx, cb = self.ctx, self.cb
            if ctx is None:
                return {"content": [{"type": "text", "text": "The turn was stopped; not run."}], "isError": True}
            if cb:
                cb.on_tool_start(name, args)
            content, is_error = await self.registry.execute(name, args, ctx)
            if cb:
                cb.on_tool_end(name, is_error)
        return {"content": _to_mcp(content), "isError": bool(is_error)}


def _to_mcp(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return [{"type": "text", "text": json.dumps(content, default=str)}]
    out = []
    for b in content:
        t = b.get("type") if isinstance(b, dict) else None
        if t == "text":
            out.append({"type": "text", "text": b.get("text", "")})
        elif t == "image" and (b.get("source") or {}).get("type") == "base64":
            out.append({"type": "image", "data": b["source"]["data"], "mimeType": b["source"]["media_type"]})
        else:
            out.append({"type": "text", "text": json.dumps(b, default=str)})
    return out or [{"type": "text", "text": "(no output)"}]


# ---------------------------------------------------------------- the agent
class ClaudeCodeAgent:
    """Same interface as ClaudeAgent (run_turn / reset / set_mode / set_model)."""

    def __init__(self, cfg, lang, registry):
        self.cfg, self.lang, self.registry = cfg, lang, registry
        self.bridge = McpBridge(registry)
        self.mode, self.model = "kav", cfg.llm.model
        self.session_id: str | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self.last_activity = 0.0

    # ---- interface
    def reset(self):
        self.session_id = None
        self._kill()

    def set_mode(self, mode: str):
        self.mode = mode
        self.reset()                                    # a new system prompt: a fresh session

    def set_model(self, model: str):
        model = CLI_MODELS.get(model, model)
        if model != CLI_MODELS.get(self.model, self.model):
            self.model = model
            self._kill()                                # the next turn resumes the session on the new model

    async def run_turn(self, user_content: list, ctx, cb: AgentCallbacks) -> str:
        import time
        idle = float(self.cfg.llm.get("conversation_reset_after_s", 300) or 300)
        if self.session_id and time.monotonic() - self.last_activity > idle:
            self.reset()
        async with self._lock:
            self.bridge.ctx, self.bridge.cb = ctx, cb
            try:
                await self.bridge.start()
                await self._ensure_process()
                line = {"type": "user", "message": {"role": "user", "content": user_content}}
                self._proc.stdin.write((json.dumps(line) + "\n").encode())
                await self._proc.stdin.drain()
                return await self._read_turn(cb)
            except (asyncio.CancelledError, GeneratorExit):
                self._kill()                            # stop it now; the next turn resumes the session
                raise
            finally:
                self.bridge.ctx = self.bridge.cb = None
                self.last_activity = time.monotonic()

    # ---- process
    def _system(self) -> str:
        return SYSTEM_PROMPT.format(name=self.cfg.assistant_name, reply_instruction=self.lang.reply_instruction,
                                    persona=persona_text(self.cfg, self.mode)) + lessons_prompt() + (
            "\n\nYour tools are named mcp__kav__<tool> (e.g. mcp__kav__whatsapp_call); besides them you only have "
            "WebSearch / WebFetch for quick facts from the web (WebSearch mode 'standard' first; if the results "
            "look old for something that changes daily, search once more with mode 'extended').")

    async def _ensure_process(self):
        if self._proc is not None and self._proc.returncode is None:
            return
        exe = find_claude(self.cfg)
        if not exe:
            raise ProUnavailable("cli", "Claude Code isn't installed (or set pro.claude_path in config.yaml).")
        mcp = self.bridge.mcp_config()
        args = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--system-prompt", self._system(),
                # Claude Code's own tools stay off except its read-only web search (part of the subscription)
                "--tools", "WebSearch,WebFetch" if self.cfg.llm.get("web_search", True) else "",
                "--mcp-config", mcp, "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
                "--allowedTools", "mcp__kav,WebSearch,WebFetch", "--model", CLI_MODELS.get(self.model, self.model)]
        effort = (self.cfg.get("pro") or {}).get("effort") or self.cfg.llm.get("effort")
        if effort:
            args += ["--effort", str(effort)]
        if self.session_id:
            args += ["--resume", self.session_id]
        env = dict(os.environ)
        for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
            env.pop(k, None)                            # never bill API tokens from here: the subscription only
        env["MCP_TOOL_TIMEOUT"] = str(3 * 3600 * 1000)  # a WhatsApp call can last a long time
        env["MCP_TIMEOUT"] = "30000"
        env["ENABLE_TOOL_SEARCH"] = "false"             # Kav's tools always in front of the model, not deferred
        env["MAX_MCP_OUTPUT_TOKENS"] = "50000"
        work = ROOT_DIR / "data" / "claude-code"
        work.mkdir(parents=True, exist_ok=True)
        self._proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(work), env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=32 << 20,
            creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0))
        self._stderr = collections.deque(maxlen=60)
        asyncio.create_task(self._drain_stderr(self._proc))   # a full stderr pipe would freeze Claude Code
        log.info("Claude Code (subscription) started: %s, model %s%s", Path(exe).parent.name,
                 CLI_MODELS.get(self.model, self.model), f", resuming {self.session_id[:8]}" if self.session_id else "")

    async def _drain_stderr(self, proc):
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                self._stderr.append(line.decode(errors="replace").rstrip())
        except Exception:
            pass

    def _kill(self):
        self.bridge.cancel_tools()
        p, self._proc = self._proc, None
        if p is not None and p.returncode is None:
            try:
                p.kill()
            except Exception:
                pass

    async def _read_turn(self, cb: AgentCallbacks) -> str:
        shown: list[str] = []
        while True:
            raw = await self._proc.stdout.readline()
            if not raw:                                 # the process ended
                await asyncio.sleep(0.2)                 # let the stderr reader catch the last lines
                err = "\n".join(self._stderr)[-800:]
                self._proc = None
                raise self._classify(err or "Claude Code stopped.", "cli")
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            t = ev.get("type")
            if t == "system" and ev.get("session_id"):
                self.session_id = ev["session_id"]
                if ev.get("subtype") == "init" and not any(str(x).startswith("mcp__kav__") for x in ev.get("tools") or []):
                    # without its tools the model would only write tool calls out as text: don't answer like that
                    raise self._classify("Kav's tools didn't load in Claude Code (" +
                                         json.dumps(ev.get("mcp_servers"))[:200] + ").", "cli")
            elif t == "stream_event":
                e = ev.get("event") or {}
                if e.get("type") == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
                    shown.append(e["delta"]["text"])
                    cb.on_text(e["delta"]["text"])
                elif e.get("type") == "message_start" and shown and not shown[-1].endswith((" ", "\n")):
                    shown.append(" ")                   # a new message after a tool call
                    cb.on_text(" ")
            elif t == "result":
                self.session_id = ev.get("session_id") or self.session_id
                text = ev.get("result") or ""
                if ev.get("is_error"):
                    raise self._classify(text or json.dumps(ev)[:500], "cli",
                                         status=ev.get("api_error_status"))
                u = ev.get("usage") or {}
                log.info("subscription turn: in %s, cached %s, out %s (no API tokens)", u.get("input_tokens"),
                         u.get("cache_read_input_tokens"), u.get("output_tokens"))
                usage_log.record("subscription", CLI_MODELS.get(self.model, self.model), u)
                return "".join(shown) or text

    def _classify(self, text: str, default: str, status=None) -> ProUnavailable:
        if status == 429 or _LIMIT.search(text):
            kind = "limit"
        elif status in (401, 403) or _AUTH.search(text):
            kind = "login"
        else:
            kind = default
        log.warning("subscription unavailable (%s): %s", kind, text[:300])
        self._kill()
        return ProUnavailable(kind, text.strip())


# ---------------------------------------------------------------- switching between the two
class SwitchableAgent:
    """Answers with the subscription ("pro") or API tokens ("api"), switchable from the menu. When the
    subscription can't answer (usage used up, not signed in), it asks before spending API tokens."""

    def __init__(self, cfg, lang, registry, api_agent, on_backend=None):
        self.cfg, self.lang = cfg, lang
        self.api = api_agent
        self.pro = ClaudeCodeAgent(cfg, lang, registry)
        self.backend = "api"
        self.on_backend = on_backend                    # tells the menu when it switched by itself

    def set_backend(self, backend: str):
        if backend in ("pro", "api") and backend != self.backend:
            self.backend = backend
            log.info("answering with: %s", "Claude subscription" if backend == "pro" else "API tokens")
            if self.on_backend:
                self.on_backend(backend)

    def reset(self):
        self.api.reset()
        self.pro.reset()

    def set_mode(self, mode: str):
        self.api.set_mode(mode)
        self.pro.set_mode(mode)

    def set_model(self, model: str):
        self.api.set_model(model)
        self.pro.set_model(model)

    async def run_turn(self, user_content: list, ctx, cb: AgentCallbacks) -> str:
        if self.backend == "pro":
            try:
                return await self.pro.run_turn(user_content, ctx, cb)
            except ProUnavailable as e:
                tr = self.lang.stt_language == "tr"
                why = {"limit": ("Claude Pro kullanım limitin doldu." if tr else "Your Claude Pro usage is used up."),
                       "login": ("Claude Pro girişi gerekiyor (claude auth login)." if tr
                                 else "Claude Pro needs you to sign in (claude auth login)."),
                       "cli": ("Claude Code'a ulaşamadım." if tr else "I couldn't reach Claude Code.")}[e.kind]
                ask = why + (" API tokenlarıyla devam edeyim mi?" if tr else " Continue with API tokens?")
                if not await ctx.confirm(ask + f"\n\n({e.detail[:200]})"):
                    msg = why + (" Limit sıfırlanınca ya da giriş yapınca tekrar dene." if tr
                                 else " Try again once it resets or after signing in.")
                    cb.on_text(msg)
                    return msg
                self.set_backend("api")
        return await self.api.run_turn(user_content, ctx, cb)
