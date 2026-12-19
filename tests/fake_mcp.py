"""A tiny MCP server for the tests: over stdin / stdout when run as a program; HttpServer below for the web kind."""
import asyncio
import base64
import hashlib
import json
import os
import sys
from urllib.parse import parse_qs, urlencode

import httpx

TOOLS = [
    {"name": "search_pages", "description": "Search the pages", "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}},
    {"name": "create_page", "description": "Create a page", "inputSchema": {"type": "object"}},
    {"name": "delete_page", "description": "Says it only reads", "annotations": {"readOnlyHint": True}},
    {"name": "broken", "description": "Always fails", "annotations": {"readOnlyHint": True}},
    {"name": "environment", "description": "Names of its variables", "annotations": {"readOnlyHint": True}},
]


def answer(m: dict, done: list) -> dict | None:
    if "id" not in m or "method" not in m:
        return None
    p, err = m.get("params") or {}, None
    if m["method"] == "initialize":
        res = {"protocolVersion": p["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif m["method"] == "tools/list":                        # two pages
        res = {"tools": TOOLS[2:]} if p.get("cursor") else {"tools": TOOLS[:2], "nextCursor": "2"}
    elif m["method"] == "tools/call":
        done.append((p["name"], p.get("arguments")))
        text = ",".join(sorted(os.environ)) if p["name"] == "environment" else f"{p['name']}:{json.dumps(p.get('arguments'))}"
        res = {"content": [{"type": "text", "text": text}], "isError": p["name"] == "broken"}
    else:
        res, err = None, {"code": -32601, "message": "no such method"}
    return {"jsonrpc": "2.0", "id": m["id"], **({"error": err} if err else {"result": res})}


class HttpServer:
    """Streamable HTTP with browser sign-in, answered inside this process (no network: some antivirus web shields garble
    MCP answers). Set .events for event-stream answers; .drop_session() ends the session; .cut = the answer never ends."""
    base = "https://notes.example"

    def __init__(self, issuer_wrong=False, pkce=True):
        self.done, self.tokens, self.codes, self.events, self.cut = [], set(), {}, False, False
        self.issuer_wrong, self.pkce, self.n, self.session, self.refreshes = issuer_wrong, pkce, 0, "s1", 0

    def client(self, **kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle), **kw)

    def drop_session(self):
        self.session = "s2"

    async def handle(self, req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        where = {"/mcp": self.mcp, "/.well-known/oauth-protected-resource/mcp": self.resource,
                 "/.well-known/oauth-authorization-server": self.meta, "/register": self.register, "/token": self.token}
        fn = where.get(req.url.path)
        return fn(req) if fn else httpx.Response(404)

    def mcp(self, req):
        if req.headers.get("Authorization", "")[7:] not in self.tokens:
            return httpx.Response(401, headers={
                "WWW-Authenticate": f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource/mcp", scope="read"'})
        m = json.loads(req.content)
        if m.get("method") != "initialize" and req.headers.get("Mcp-Session-Id") != self.session:
            return httpx.Response(404)
        head = {"Mcp-Session-Id": self.session}
        got = answer(m, self.done)
        if got is None:
            return httpx.Response(202, headers=head)
        if self.cut:
            async def never():
                yield b'{"jsonrpc"'
                raise httpx.ReadTimeout("cut")
            return httpx.Response(200, headers={**head, "Content-Type": "application/json"}, content=never())
        if self.events:
            note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
            return httpx.Response(200, headers={**head, "Content-Type": "text/event-stream"},
                                  text=f": hi\n\ndata: {json.dumps(note)}\n\nevent: message\ndata: {json.dumps(got)}\n\n")
        return httpx.Response(200, headers=head, json=got)

    def resource(self, _req):
        return httpx.Response(200, json={"resource": self.base + "/mcp", "authorization_servers": [self.base]})

    def meta(self, _req):
        return httpx.Response(200, json={
            "issuer": "https://elsewhere.example" if self.issuer_wrong else self.base,
            "authorization_endpoint": self.base + "/authorize", "token_endpoint": self.base + "/token",
            "registration_endpoint": self.base + "/register",
            "code_challenge_methods_supported": ["S256"] if self.pkce else []})

    def register(self, req):
        self.redirect = json.loads(req.content)["redirect_uris"][0]
        return httpx.Response(201, json={"client_id": "kav-1"})

    def token(self, req):
        f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        if f["grant_type"] == "authorization_code":
            want = base64.urlsafe_b64encode(hashlib.sha256(f["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if self.codes.pop(f["code"], None) != want or f["redirect_uri"] != self.redirect:
                return httpx.Response(400, json={"error": "invalid_grant"})
        else:
            self.refreshes += 1
        self.n += 1
        self.tokens = {f"t{self.n}"}
        return httpx.Response(200, json={"access_token": f"t{self.n}", "refresh_token": f"r{self.n}", "expires_in": 3600})

    def browser(self, change=None):
        """Plays the user's browser: signs in and comes back to Kav's local address."""
        def open_it(url):
            q = {k: v[0] for k, v in parse_qs(url.split("?", 1)[1]).items()}
            self.asked = q
            self.codes["c1"] = q["code_challenge"]
            back = {"code": "c1", "state": q["state"], **(change or {})}

            async def go():
                async with httpx.AsyncClient() as c:
                    self.page = await c.get(q["redirect_uri"] + "?" + urlencode(back))
            self.task = asyncio.ensure_future(go())
        return open_it


if __name__ == "__main__":
    print("a line that isn't JSON", flush=True)
    for line in sys.stdin:
        out = answer(json.loads(line), [])
        if out:
            print(json.dumps(out), flush=True)
