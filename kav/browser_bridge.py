"""Bridge to the Kav browser extension (browser_extension/): Kav reads and uses web pages through the DOM,
so it never moves the mouse or changes what's on the screen (new tabs open in the background).

Listens on 127.0.0.1 only (not published by Tailscale), and the extension must present the pairing code from
data/browser_token.txt. Page contents are data from the web: tools hand them to the model marked as such.
"""
from __future__ import annotations

import asyncio
import hmac
import itertools
import json
import logging
import secrets

from aiohttp import WSMsgType, web

from .speech.voiceprint import DATA_DIR

log = logging.getLogger(__name__)
TOKEN_PATH = DATA_DIR / "browser_token.txt"
PORT = 18766


def browser_token() -> str:
    try:
        tok = TOKEN_PATH.read_text(encoding="utf-8").strip()
        if len(tok) >= 24:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(tok, encoding="utf-8")
    return tok


class BrowserBridge:
    def __init__(self, port: int = PORT):
        self.port = port
        self.ws: web.WebSocketResponse | None = None
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self._runner = None
        self.refs: dict[int, dict[str, dict]] = {}     # tab id -> ref -> element (from the last read)

    @property
    def connected(self) -> bool:
        return self.ws is not None and not self.ws.closed

    async def start(self):
        app = web.Application()
        app.router.add_get("/ext", self._ws)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.port).start()
        log.info("browser bridge on ws://127.0.0.1:%d/ext", self.port)

    async def stop(self):
        if self.ws is not None:
            await self.ws.close()
        if self._runner:
            await self._runner.cleanup()

    async def _ws(self, request: web.Request):
        origin = request.headers.get("Origin", "")
        if not origin.startswith(("chrome-extension://", "moz-extension://")):
            raise web.HTTPForbidden(text="extensions only")        # a web page can't talk to the bridge
        if not hmac.compare_digest(request.query.get("token", "").encode(), browser_token().encode()):
            log.warning("browser extension with a wrong pairing code refused")
            raise web.HTTPForbidden(text="bad token")
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        old, self.ws = self.ws, ws      # the new socket is current at once; requests never go to the closing one
        if old is not None and not old.closed:
            await old.close()           # the old handler's finally sees self.ws is not it, so it leaves self.ws alone
        version = request.query.get("v", "")
        log.info("browser extension connected (%s, version %s)", origin,
                 version or "old: reload it in chrome://extensions")
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                fut = self._waiting.pop(data.get("id"), None)
                if fut is not None and not fut.done():
                    fut.set_result(data)
        finally:
            if self.ws is ws:
                self.ws = None
            log.info("browser extension disconnected")
        return ws

    async def request(self, type_: str, timeout: float = 30, **kw):
        if not self.connected:
            raise ConnectionError("The Kav browser extension isn't connected (Setup → Connect browser…).")
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._waiting[rid] = fut
        try:
            await self.ws.send_str(json.dumps({"id": rid, "type": type_, **kw}))
            data = await asyncio.wait_for(fut, timeout)
        finally:
            self._waiting.pop(rid, None)
        if not data.get("ok"):
            raise RuntimeError(data.get("error") or "the browser said no")
        return data.get("result")
