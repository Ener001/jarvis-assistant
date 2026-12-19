"""The apps the user connected (Notion, Linear, GitHub, ...): which ones, their sign-ins and their tools.

Connecting and signing in only happen from the menu, by the user: a web page or a message can't add a service.
Everything here runs on the engine's event loop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time

from .config import ROOT_DIR
from .mcp_client import (PROTOCOL, HttpLink, McpError, NeedsSignIn, SessionGone, StdioLink, Vault, check_url, refresh,
                         sign_in)

log = logging.getLogger(__name__)
DATA = ROOT_DIR / "data"
# name -> (address, how you get in): "browser" = sign in on the service's own page; "token" = a token you make there
KNOWN = {
    "Notion": ("https://mcp.notion.com/mcp", "browser"),
    "Linear": ("https://mcp.linear.app/mcp", "browser"),
    "Todoist": ("https://ai.todoist.net/mcp", "browser"),
    "Sentry": ("https://mcp.sentry.dev/mcp", "browser"),
    "GitHub": ("https://api.githubcopilot.com/mcp/", "token"),
}
_CHANGES = re.compile(r"(^|[^a-z])(create|update|delete|remove|send|post|write|add|move|merge|archive|set|edit|push|close|"
                      r"publish|invite|assign|reply|comment|run|execute)", re.I)


class Service:
    def __init__(self, name: str, spec: dict, vault: Vault, timeout: float = 60):
        self.name, self.spec, self.vault, self.timeout = name, dict(spec), vault, timeout
        self.link = None
        self.tools: dict[str, dict] = {}
        self.error = ""
        self._lock, self._sign_lock = asyncio.Lock(), asyncio.Lock()
        self._www = ""

    # ---- sign-in
    async def _token(self) -> str:
        if self.spec.get("token_env"):
            return os.environ.get(str(self.spec["token_env"]), "")
        async with self._sign_lock:                          # a refresh token may only be used once
            s = self.vault.load(self.name)
            if s.get("refresh_token") and time.time() > s.get("expires", 0) - 60:
                try:
                    s = await refresh(s)
                except McpError as e:
                    log.warning("%s: %s", self.name, e)
                    raise NeedsSignIn(self._www) from None
                self.vault.save(self.name, s)
            return s.get("access_token", "")

    async def sign_in(self, open_browser=None):
        """Opens the service's own sign-in page in the browser and waits for the user."""
        kw = {"open_browser": open_browser} if open_browser else {}
        s = await sign_in(str(self.spec["url"]), self._www, str(self.spec.get("client_id") or ""), **kw)
        self.vault.save(self.name, s)
        await self.close()

    # ---- connection
    def _new_link(self):
        if "command" not in self.spec:
            return HttpLink(str(self.spec["url"]), self._token, self.timeout)
        env = {str(k): os.environ.get(str(v), "") for k, v in (self.spec.get("env") or {}).items()}
        return StdioLink(str(self.spec["command"]), [str(a) for a in self.spec.get("args") or []], env, self.timeout)

    async def ensure(self):
        async with self._lock:
            if self.link is not None and (not isinstance(self.link, StdioLink) or self.link.alive):
                return
            await self._close()
            try:
                self.link = self._new_link()
                if isinstance(self.link, StdioLink):
                    await self.link.start()
                hello = self._result(await self.link.request("initialize", {
                    "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "Kav", "version": "1"}}))
                self.link.version = str(hello.get("protocolVersion") or PROTOCOL)
                await self.link.notify("notifications/initialized")
                tools, cursor = {}, None
                for _ in range(20):
                    page = self._result(await self.link.request("tools/list", {"cursor": cursor} if cursor else {}))
                    tools.update({str(t["name"]): t for t in page.get("tools") or [] if isinstance(t, dict) and t.get("name")})
                    cursor = page.get("nextCursor")
                    if not cursor:
                        break
                self.tools, self.error = tools, ""
                log.info("service %s: connected, %d tools", self.name, len(tools))
            except NeedsSignIn as e:
                self._www = e.www or self._www
                self.error = "sign-in needed"
                await self._close()
                raise
            except (McpError, asyncio.TimeoutError, OSError) as e:
                self.error = str(e) if isinstance(e, McpError) else \
                    "it didn't answer in time." if isinstance(e, asyncio.TimeoutError) else "it couldn't start."
                await self._close()
                raise McpError(self.error) from None

    @staticmethod
    def _result(m: dict) -> dict:
        if "error" in m:
            raise McpError(str((m["error"] or {}).get("message") or "error")[:400])
        return m.get("result") or {}

    async def call(self, tool: str, args: dict) -> dict:
        for attempt in (1, 2):
            await self.ensure()
            if tool not in self.tools:
                raise McpError(f"there is no tool '{tool}'. Look it up with app_tools first.")
            try:
                return self._result(await self.link.request("tools/call", {"name": tool, "arguments": args}))
            except SessionGone:                              # refused before it ran: safe to send again
                await self.close()
                if attempt == 2:
                    raise
            except asyncio.TimeoutError:
                raise McpError("it didn't answer in time; it may still have been done.") from None
            except NeedsSignIn as e:
                self._www, self.error = e.www or self._www, "sign-in needed"
                await self.close()
                raise

    def asks(self, tool: str) -> bool:
        """Does this need the user's OK? Everything that isn't clearly marked read-only does."""
        t = self.tools.get(tool) or {}
        read_only = (t.get("annotations") or {}).get("readOnlyHint") is True and not _CHANGES.search(tool)
        return self.spec.get("ask") == "always" or not read_only

    async def _close(self):
        link, self.link = self.link, None
        if link is not None:
            try:
                await link.close()
            except Exception:
                log.debug("closing %s", self.name, exc_info=True)

    async def close(self):
        async with self._lock:
            await self._close()


class Services:
    def __init__(self, cfg, data=None):
        self.cfg = cfg.get("services") or {}
        self.data = data or DATA
        self.vault = Vault(self.data / "services")
        self.file = self.data / "services.json"              # the ones added from the menu
        self.all: dict[str, Service] = {}
        for name, spec in {**self._saved(), **(self.cfg.get("servers") or {})}.items():
            self._make(str(name), spec)

    def _saved(self) -> dict:
        try:
            got = json.loads(self.file.read_text("utf-8"))
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, saved: dict):
        self.data.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")

    def _make(self, name: str, spec) -> Service | None:
        try:
            if not isinstance(spec, dict) or not (spec.get("command") or spec.get("url")):
                raise McpError("needs url: or command:")
            if spec.get("url"):
                check_url(str(spec["url"]))
        except McpError as e:
            log.warning("services: %s skipped: %s", name, e)
            return None
        s = self.all[name] = Service(name, spec, self.vault, float(self.cfg.get("timeout_s", 60)))
        return s

    def find(self, name: str) -> Service | None:
        low = name.strip().lower()
        return next((s for n, s in self.all.items() if n.lower() == low), None)

    async def add(self, name: str, url: str, token: str = "", open_browser=None) -> Service:
        """From the menu. With a token: kept encrypted; without: browser sign-in if the service wants one."""
        check_url(url)
        if self.find(name):
            raise McpError(f"{name} is already connected.")
        svc = self._make(name, {"url": url})
        if token:
            self.vault.save(name, {"access_token": token})
        try:
            try:
                await svc.ensure()
            except NeedsSignIn:
                if token:
                    raise McpError("the service didn't accept this token.") from None
                await svc.sign_in(open_browser)
                await svc.ensure()
        except Exception:
            self.all.pop(name, None)
            self.vault.forget(name)
            raise
        self._save({**self._saved(), name: {"url": url}})
        return svc

    async def remove(self, name: str):
        svc = self.find(name)
        if svc is None:
            return
        await svc.close()
        self.all.pop(svc.name)
        self.vault.forget(svc.name)
        saved = self._saved()
        if saved.pop(svc.name, None) is not None:
            self._save(saved)

    async def close(self):
        for s in list(self.all.values()):
            await s.close()
