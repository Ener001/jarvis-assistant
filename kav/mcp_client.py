"""A small client for MCP (Model Context Protocol) servers: the standard way apps such as Notion, Linear or GitHub let an
assistant use them. Two kinds of server: a web address (streamable HTTP, with browser sign-in) or a local program
(JSON-RPC over its stdin / stdout).

Written against the protocol directly instead of the `mcp` package, whose new native libraries Windows' Smart App
Control tends to block.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import __version__

log = logging.getLogger(__name__)
PROTOCOL = "2025-06-18"
MAX_BYTES = 16 * 1024 * 1024            # one answer
GARBLED = ("the answer started but never arrived whole. An antivirus that scans web traffic (AVG, Avast...) can cause this; "
           "its web protection settings have a list of exceptions for addresses the user trusts.")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class McpError(Exception):
    pass


class NeedsSignIn(McpError):
    def __init__(self, www: str = ""):
        super().__init__("sign-in needed")
        self.www = www


class SessionGone(McpError):
    pass


def _client(**kw) -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=False, **kw)


def check_url(url: str) -> str:
    """Only https (plain http just for this PC itself); no user:password in it."""
    u = urlparse(url)
    if not u.hostname or u.username or u.password or \
            not (u.scheme == "https" or (u.scheme == "http" and u.hostname in LOOPBACK)):
        raise McpError(f"Not a safe address: {url[:120]}")
    return url


def _origin(url: str) -> str:
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}"


# ---------------------------------------------------------------- sign-ins, encrypted for this Windows user
class Vault:
    def __init__(self, folder: Path):
        self.folder = folder

    def _path(self, name: str) -> Path:
        return self.folder / (re.sub(r"[^a-z0-9_-]", "_", name.lower()) + ".bin")

    def load(self, name: str) -> dict:
        try:
            import win32crypt
            return json.loads(win32crypt.CryptUnprotectData(self._path(name).read_bytes(), None, None, None, 0)[1])
        except FileNotFoundError:
            return {}
        except Exception as e:
            log.warning("sign-in of %s can't be read (%s): sign in again", name, type(e).__name__)
            return {}

    def save(self, name: str, data: dict):
        import win32crypt
        self.folder.mkdir(parents=True, exist_ok=True)
        blob = win32crypt.CryptProtectData(json.dumps(data).encode(), "Kav", None, None, None, 0)
        tmp = self._path(name).with_suffix(".tmp")
        tmp.write_bytes(blob)
        tmp.replace(self._path(name))

    def forget(self, name: str):
        self._path(name).unlink(missing_ok=True)


# ---------------------------------------------------------------- transports
def _reply(m: dict) -> dict:
    """Our answer when the server asks something: only ping is supported."""
    if m["method"] == "ping":
        return {"jsonrpc": "2.0", "id": m["id"], "result": {}}
    return {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "not supported"}}


class HttpLink:
    """Streamable HTTP: every message is a POST; the answer is JSON or a short event stream."""

    def __init__(self, url: str, token, timeout: float = 60):
        self.url, self.token, self.timeout = check_url(url), token, timeout        # token: async () -> str
        self.http = _client(timeout=httpx.Timeout(timeout, connect=15))
        self.session = self.version = ""
        self._id = 0

    async def _post(self, msg: dict):
        h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
             "User-Agent": f"Kav/{__version__}"}
        if self.session:
            h["Mcp-Session-Id"] = self.session
        if self.version:
            h["MCP-Protocol-Version"] = self.version
        tok = await self.token()
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        want = msg.get("id") if "method" in msg else None
        began = False
        try:
            async with self.http.stream("POST", self.url, json=msg, headers=h) as r:
                if r.status_code == 401:                   # what's needed is in the header; don't wait for the body
                    raise NeedsSignIn(r.headers.get("www-authenticate", ""))
                if r.status_code == 404 and self.session:
                    raise SessionGone("the session ended")
                if r.status_code == 403:
                    raise McpError("the service refused this (403): the sign-in has no permission for it.")
                if r.status_code >= 300:
                    raise McpError(f"the service answered with an error (HTTP {r.status_code}).")
                self.session = r.headers.get("mcp-session-id", self.session)
                began = "text/event-stream" not in r.headers.get("content-type", "")
                if want is None:
                    return None
                if "text/event-stream" in r.headers.get("content-type", ""):
                    return await self._from_events(r, want)
                body = bytearray()
                async for part in r.aiter_bytes():
                    body += part
                    if len(body) > MAX_BYTES:
                        raise McpError("the answer is too large.")
                got = json.loads(bytes(body))
                for m in got if isinstance(got, list) else [got]:
                    if isinstance(m, dict) and m.get("id") == want:
                        return m
                raise McpError("the service sent no answer.")
        except (httpx.TimeoutException, httpx.RemoteProtocolError) if began else ():
            raise McpError(GARBLED) from None
        except httpx.TimeoutException:
            raise McpError("the service didn't answer in time.") from None
        except httpx.HTTPError as e:
            raise McpError(f"couldn't reach the service ({type(e).__name__}).") from None
        except ValueError:
            raise McpError("the service sent something that isn't MCP.") from None

    async def _from_events(self, r, want):
        data, size = [], 0
        async for line in r.aiter_lines():
            size += len(line)
            if size > MAX_BYTES:
                raise McpError("the answer is too large.")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                text, data = "\n".join(data), []
                if not text.strip():
                    continue
                m = json.loads(text)
                if "method" not in m and m.get("id") == want:
                    return m
                if "method" in m and "id" in m:
                    await self._post(_reply(m))
        raise McpError("the service closed the connection before answering.")

    async def request(self, method: str, params: dict) -> dict:
        self._id += 1
        return await asyncio.wait_for(
            self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}), self.timeout + 15)

    async def notify(self, method: str):
        await self._post({"jsonrpc": "2.0", "method": method})

    async def close(self):
        await self.http.aclose()


class StdioLink:
    """A program on this PC, one JSON message per line."""

    def __init__(self, command: str, args: list[str], env: dict, timeout: float = 60):
        self.command, self.args, self.env, self.timeout = command, args, env, timeout
        self.proc = self._reader = None
        self.version = ""
        self._id = 0
        self._waiting: dict[int, asyncio.Future] = {}

    async def start(self):
        exe = shutil.which(self.command)
        if not exe:
            raise McpError(f"'{self.command}' isn't installed on this PC.")
        keep = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
                "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "USERNAME")
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}        # not Kav's own keys
        env.update(self.env)
        self.proc = await asyncio.create_subprocess_exec(
            exe, *self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
            limit=MAX_BYTES, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while line := await self.proc.stdout.readline():
                try:
                    m = json.loads(line)
                except ValueError:
                    continue                               # a program that also prints other things
                if not isinstance(m, dict):
                    continue
                if "method" in m:
                    if "id" in m:
                        await self._send(_reply(m))
                elif (fut := self._waiting.get(m.get("id"))) and not fut.done():
                    fut.set_result(m)
        except (ValueError, OSError, McpError) as e:
            log.warning("%s: reading stopped (%s)", self.command, e)
        finally:
            for fut in self._waiting.values():
                if not fut.done():
                    fut.set_exception(McpError("the program stopped."))

    async def _send(self, msg: dict):
        try:
            self.proc.stdin.write(json.dumps(msg).encode() + b"\n")
            await self.proc.stdin.drain()
        except (OSError, RuntimeError):
            raise McpError("the program stopped.") from None

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and not self._reader.done()

    async def request(self, method: str, params: dict) -> dict:
        self._id += 1
        mid, fut = self._id, asyncio.get_running_loop().create_future()
        self._waiting[mid] = fut
        try:
            if not self.alive:
                raise McpError("the program stopped.")
            await self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
            return await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError:
            raise McpError("the program didn't answer in time.") from None
        finally:
            self._waiting.pop(mid, None)

    async def notify(self, method: str):
        await self._send({"jsonrpc": "2.0", "method": method})

    async def close(self):
        if self._reader:
            self._reader.cancel()
        if self.proc and self.proc.returncode is None:
            import psutil
            try:                                           # npx and the like start the real server as a child
                kids = psutil.Process(self.proc.pid).children(recursive=True)
            except psutil.Error:
                kids = []
            for p in (*kids, self.proc):
                try:
                    p.kill()
                except (psutil.Error, OSError):
                    pass
            await self.proc.wait()


# ---------------------------------------------------------------- browser sign-in (OAuth 2.1 with PKCE and a local callback)
def _www(www: str, key: str) -> str:
    m = re.search(rf'\b{key}="([^"]*)"|\b{key}=([^",\s]+)', www)
    return (m[1] or m[2] or "") if m else ""


async def _get_json(http: httpx.AsyncClient, url: str) -> dict | None:
    try:
        r = await http.get(check_url(url), headers={"Accept": "application/json"})
        got = r.json() if r.status_code == 200 else None
        return got if isinstance(got, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


async def discover(http: httpx.AsyncClient, url: str, www: str) -> dict:
    """Where this service signs people in: the authorization server's metadata + scope + resource."""
    origin, path = _origin(url), urlparse(url).path.rstrip("/")
    given = _www(www, "resource_metadata")
    res: dict = {}
    for p in ([given] if given else []) + [origin + "/.well-known/oauth-protected-resource" + path,
                                           origin + "/.well-known/oauth-protected-resource"]:
        res = await _get_json(http, p) or {}
        if res:
            break
    resource = str(res.get("resource") or url)
    if _origin(resource) != origin:
        raise McpError("the service's sign-in information is for another address.")
    issuer = str((res.get("authorization_servers") or [origin])[0])
    a_origin, a_path = _origin(issuer), urlparse(issuer).path.rstrip("/")
    for p in (a_origin + "/.well-known/oauth-authorization-server" + a_path,
              a_origin + "/.well-known/openid-configuration" + a_path,
              issuer.rstrip("/") + "/.well-known/openid-configuration"):
        meta = await _get_json(http, p)
        if meta:
            break
    else:
        raise McpError("this service has no browser sign-in. Use an access token instead.")
    if str(meta.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
        raise McpError("the service's sign-in information doesn't match.")
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise McpError("this service's sign-in is too old to be safe (no PKCE).")
    for k in ("authorization_endpoint", "token_endpoint"):
        check_url(str(meta.get(k) or ""))
    meta["scope"] = _www(www, "scope") or " ".join(res.get("scopes_supported") or [])
    meta["resource"] = resource
    return meta


PAGE = ("<!doctype html><meta charset=utf-8><title>Kav</title><body style='font:18px Segoe UI;background:#070B1A;"
        "color:#E9EEFF;display:grid;place-items:center;height:90vh'><p>{}</p>")


async def _callback(state: str):
    """(server, port, future): waits on 127.0.0.1 for the browser to come back with the code."""
    fut = asyncio.get_running_loop().create_future()

    async def serve(reader, writer):
        try:
            line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            parts = line.split(" ")
            target = urlparse(parts[1]) if len(parts) == 3 and parts[0] == "GET" else urlparse("")
            q = {k: v[0] for k, v in parse_qs(target.query).items()}
            ok = target.path == "/callback" and secrets.compare_digest(q.get("state", "").encode(), state.encode())
            if ok and not fut.done():
                fut.set_result(q)
            text = ("Nothing here." if not ok else "Signed in. You can close this tab and go back to Kav." if "code" in q
                    else "Sign-in was not completed.")
            body = PAGE.format(text).encode()
            writer.write((f"HTTP/1.1 {'200 OK' if ok else '404 Not Found'}\r\nContent-Type: text/html; charset=utf-8\r\n"
                          f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body)
            await writer.drain()
        except (asyncio.TimeoutError, OSError, ValueError):
            pass
        finally:
            writer.close()
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], fut


async def _token_call(http, sign: dict, form: dict) -> dict:
    form = {**form, "client_id": sign["client_id"], "resource": sign["resource"]}
    if sign.get("client_secret"):
        form["client_secret"] = sign["client_secret"]
    try:
        r = await http.post(check_url(sign["token_endpoint"]), data=form, headers={"Accept": "application/json"})
        got = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise McpError(f"sign-in failed ({type(e).__name__}).") from None
    if r.status_code != 200 or not isinstance(got, dict) or not got.get("access_token"):
        raise McpError(f"sign-in failed ({str(got.get('error') if isinstance(got, dict) else r.status_code)[:60]}).")
    return {**sign, "access_token": got["access_token"],
            "refresh_token": got.get("refresh_token") or sign.get("refresh_token"),
            "expires": time.time() + float(got.get("expires_in") or 10 ** 9)}


async def sign_in(url: str, www: str = "", client_id: str = "", open_browser=webbrowser.open, wait_s: float = 300) -> dict:
    """The whole browser sign-in; returns what to keep in the Vault."""
    async with _client(timeout=20) as http:
        meta = await discover(http, url, www)
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        server, port, fut = await _callback(state)
        try:
            back, secret = f"http://127.0.0.1:{port}/callback", ""
            if not client_id:
                if not meta.get("registration_endpoint"):
                    raise McpError("this service only lets in apps registered beforehand: put your own client_id in "
                                   "config.yaml, or use an access token.")
                try:
                    r = await http.post(check_url(meta["registration_endpoint"]), json={
                        "client_name": "Kav", "redirect_uris": [back], "response_types": ["code"],
                        "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"})
                    reg = r.json()
                    client_id, secret = str(reg["client_id"]), reg.get("client_secret") or ""
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
                    raise McpError(f"the service didn't accept Kav as an app ({type(e).__name__}).") from None
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            q = {"response_type": "code", "client_id": client_id, "redirect_uri": back, "state": state,
                 "code_challenge": challenge, "code_challenge_method": "S256", "resource": meta["resource"]}
            if meta["scope"]:
                q["scope"] = meta["scope"]
            auth = meta["authorization_endpoint"]
            open_browser(auth + ("&" if "?" in auth else "?") + urlencode(q))
            try:
                got = await asyncio.wait_for(fut, wait_s)
            except asyncio.TimeoutError:
                raise McpError("nobody signed in, so it was cancelled.") from None
            if (got.get("iss") or meta.get("authorization_response_iss_parameter_supported")) and \
                    got.get("iss", "").rstrip("/") != meta["issuer"].rstrip("/"):
                raise McpError("the sign-in came back from another place; not used.")
            if "code" not in got:
                raise McpError("sign-in was not completed.")
            sign = {"client_id": client_id, "client_secret": secret, "token_endpoint": meta["token_endpoint"],
                    "resource": meta["resource"]}
            return await _token_call(http, sign, {"grant_type": "authorization_code", "code": got["code"],
                                                  "redirect_uri": back, "code_verifier": verifier})
        finally:
            server.close()


async def refresh(sign: dict) -> dict:
    async with _client(timeout=20) as http:
        return await _token_call(http, sign, {"grant_type": "refresh_token", "refresh_token": sign["refresh_token"]})
