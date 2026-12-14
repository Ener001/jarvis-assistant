"""The call server: static call screen + one authenticated WebSocket at a time."""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web
from PySide6.QtCore import Qt

from . import get_token
from ..audio.router import FRAME

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).with_name("web")
APK = Path(__file__).resolve().parents[2] / "android" / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk"
CHUNK = 24000 // 2          # send speech in 0.5 s pieces so the phone can start playing sooner


class Client:
    """One connected phone. send_* are safe to call from any thread."""

    def __init__(self, ws: web.WebSocketResponse, loop: asyncio.AbstractEventLoop):
        self.ws, self.loop = ws, loop
        self.q: asyncio.Queue = asyncio.Queue()
        self.in_call = False
        self.video = False          # the phone's video call is on (it gets the HUD numbers)
        self.standby = False        # listening for "Hey Kav" only
        self._buf = b""

    def _put(self, item):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.q.put_nowait, item)

    def send_event(self, **event):
        self._put(("text", json.dumps(event)))

    def send_audio(self, pcm: bytes):                 # Player.remote interface
        for i in range(0, len(pcm), CHUNK * 2):
            self._put(("bytes", pcm[i:i + CHUNK * 2]))

    def send_screen(self, frame: bytes):
        """A picture of the PC's screen (screenshare: MAGIC + frame id + JPEG). Never queued behind more than one
        other picture: an old frame is dropped rather than shown late."""
        self._put(("screen", frame))

    def stop_audio(self):                             # Player.remote interface
        self.send_event(type="stop_audio")

    def frames(self, data: bytes):
        """Split incoming PCM into the router's 1280-sample frames."""
        self._buf += data
        n = FRAME * 2
        while len(self._buf) >= n:
            chunk, self._buf = self._buf[:n], self._buf[n:]
            yield np.frombuffer(chunk, dtype=np.int16).copy()

    async def sender(self):
        while True:
            kind, data = await self.q.get()
            if self.ws.closed:
                return
            if kind == "screen" and any(k == "screen" for k, _ in list(self.q._queue)):
                continue                              # a newer picture is already waiting: skip this one
            try:
                if kind in ("bytes", "screen"):
                    await self.ws.send_bytes(data)
                else:
                    await self.ws.send_str(data)
            except (ConnectionError, RuntimeError):
                return


class RemoteServer:
    def __init__(self, orch, cfg, bus):
        self.orch, self.cfg, self.bus = orch, cfg, bus
        self.port = int(cfg.remote.get("port", 18765))
        self.token = get_token()
        self.client: Client | None = None
        # stream Jarvis's WhatsApp calls to the phone (phone button "Hear calls"; default from config)
        self.listen_calls = bool((cfg.get("whatsapp") or {}).get("listen_on_phone", True))
        self._runner: web.AppRunner | None = None
        self._connect_bus()
        from ..tools.whatsapp import RELAY            # the user joining / taking over a WhatsApp call
        self.relay = RELAY
        RELAY.listeners.append(self._relay_changed)

    def _relay_changed(self, st: dict):
        if self.client is not None:
            self.client.send_event(type="wa_call", **st)

    # ---- bus -> phone ------------------------------------------------------
    def _connect_bus(self):
        direct = Qt.ConnectionType.DirectConnection     # forward from whichever thread emits
        b = self.bus
        b.state_changed.connect(lambda v: self._event(type="state", value=v), direct)
        b.transcript.connect(lambda t: self._event(type="transcript", text=t), direct)
        b.response.connect(lambda t: self._event(type="response", text=t), direct)
        b.status.connect(lambda t: self._event(type="status", text=t), direct)
        b.confirm_request.connect(lambda t: self._event(type="confirm_request", text=t), direct)
        b.confirm_done.connect(lambda: self._event(type="confirm_done"), direct)
        b.notify.connect(lambda title, msg: self._event(type="notify", title=title, text=msg), direct)
        b.video_changed.connect(lambda on: self._event(type="video", on=bool(on)), direct)

    def _event(self, **event):
        c = self.client
        if c is not None:
            c.send_event(**event)

    # ---- lifecycle ---------------------------------------------------------
    async def start(self):
        @web.middleware
        async def no_cache(request, handler):
            resp = await handler(request)
            if request.path != "/ws":
                self._no_cache(resp)       # always serve the current call screen after an update
            return resp

        app = web.Application(middlewares=[no_cache])
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_static("/static/", WEB_DIR, show_index=False)
        app.router.add_get("/manifest.webmanifest", self._manifest)
        app.router.add_get("/sw.js", self._sw)          # keeps the app on the phone for when the PC is off
        app.router.add_get("/kav.apk", self._apk)       # the Android app (android/, built with Gradle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.port).start()
        log.info("Phone call server on http://127.0.0.1:%d (publish with: tailscale serve --bg %d)", self.port, self.port)

    async def stop(self):
        await self.kick()
        if self._runner:
            await self._runner.cleanup()

    async def kick(self):
        c, self.client = self.client, None
        if c is not None:
            await c.ws.close()

    async def set_token(self, token: str):
        """Switch to a new pairing token (see new_token) and drop the connected phone."""
        self.token = token
        await self.kick()

    # ---- http --------------------------------------------------------------
    @staticmethod
    def _no_cache(resp: web.StreamResponse) -> web.StreamResponse:
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    async def _index(self, request):
        return self._no_cache(web.FileResponse(WEB_DIR / "index.html"))

    async def _manifest(self, request):
        return self._no_cache(web.FileResponse(WEB_DIR / "manifest.webmanifest",
                                               headers={"Content-Type": "application/manifest+json"}))

    async def _sw(self, request):
        return self._no_cache(web.FileResponse(WEB_DIR / "sw.js",
                                               headers={"Content-Type": "text/javascript"}))

    async def _apk(self, request):
        apk = APK
        if not apk.exists():
            raise web.HTTPNotFound(text="The Kav Android app isn't built on this PC yet (see android/README.md).")
        return web.FileResponse(apk, headers={"Content-Type": "application/vnd.android.package-archive",
                                              "Content-Disposition": 'attachment; filename="Kav.apk"'})

    # ---- offline Kav: the phone answers by itself when the PC is off ------
    def _offline_info(self, with_key: bool) -> dict:
        """What the phone needs to answer on its own: the model, a short system prompt with what Kav knows
        about you, and (only when you turn offline mode on, on the phone) the API key."""
        import os
        from datetime import datetime
        from .. import memory
        cfg, name = self.cfg, self.cfg.assistant_name
        lang = getattr(getattr(self.orch, "lang", None), "stt_language", "en") or "en"
        if lang == "tr":
            base = (f"Sen {name}'sın, kullanıcının kişisel asistanı. Şu an telefondan konuşuyorsun ve kullanıcının "
                    "bilgisayarı kapalı: bilgisayardaki işleri (dosyalar, WhatsApp, uygulamalar, e-posta) şimdi "
                    "yapamazsın. Böyle bir istekte defer_to_pc aracıyla işi bilgisayar açılınca yapılmak üzere sıraya "
                    "koy ve bunu söyle. Cevapların sesli okunur: kısa ve doğal konuş, Türkçe cevap ver, liste ve "
                    "markdown kullanma.")
        else:
            base = (f"You are {name}, the user's personal assistant, talking through their phone while their PC is "
                    "off: PC tasks (files, WhatsApp, apps, email) can't be done now. For such a request, queue it with "
                    "defer_to_pc and say so. Replies are read aloud: keep them short and natural, no lists or markdown.")
        try:
            known = memory.prompt()
        except Exception:
            known = ""
        try:
            known += self.orch.shared_context() if hasattr(self.orch, "shared_context") else ""
        except Exception:
            log.debug("shared context failed", exc_info=True)
        info = {"type": "offline_config", "name": name, "lang": lang,
                "model": str((cfg.remote or {}).get("offline_model") or "claude-haiku-5-5"),
                "prompt": (base + ("\n\n" + known if known else ""))[:16000],
                "synced": datetime.now().strftime("%Y-%m-%d %H:%M")}
        if with_key:
            info["key"] = os.environ.get("ANTHROPIC_API_KEY", "")
        return info

    async def _ws(self, request: web.Request):
        token = request.query.get("token", "")
        if not hmac.compare_digest(token.encode(), self.token.encode()):
            log.warning("phone connection with a wrong token refused")
            raise web.HTTPForbidden(text="bad token")
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8 << 20)
        await ws.prepare(request)
        await self.kick()                                # one phone at a time
        client = self.client = Client(ws, asyncio.get_running_loop())
        from .. import location

        def ask_phone(c=client):                         # get_location wants a fresh GPS fix
            if self.client is not c:
                return False
            c.send_event(type="locate")
            return True
        location.ask_phone = ask_phone
        sender = asyncio.create_task(client.sender())
        hud_task = asyncio.create_task(self._hud_loop(client))
        log.info("phone connected")
        client.send_event(type="hello", name=self.cfg.assistant_name, state=self.orch.state.value)
        client.send_event(type="listen_calls", on=self.listen_calls)
        client.send_event(type="wa_call", **self.relay.state())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    if client.in_call:
                        to_call = self.relay.active and self.relay.talk and self.relay.source == "phone"
                        for frame in client.frames(msg.data):
                            if to_call:
                                self.relay.feed(frame, 16000)        # into the WhatsApp call
                            else:
                                self.relay.overhear(frame, 16000)    # listening in: "Hey Kav" still works
                                self.orch.router.push_external(frame)
                elif msg.type == WSMsgType.TEXT:
                    try:
                        self._handle(client, json.loads(msg.data))
                    except Exception:
                        log.exception("bad message from phone")
        finally:
            if client.in_call:
                client.in_call = False
                self.orch.remote_end(client)
            if getattr(self.orch, "screenshare", None) is not None and self.orch.screenshare.client is client:
                self.orch.stop_screenshare("phone disconnected")
            if self.client is client:
                from .. import location
                location.ask_phone = None
                self.client = None
                self.orch.phone_camera(client, False, False)
            sender.cancel()
            hud_task.cancel()
            log.info("phone disconnected")
        return ws

    # ---- the video call's HUD on the phone ---------------------------------
    def _hud_info(self, client: Client):
        """Weather, CPU / RAM / GPU and the agent's mission, for the HUD over the phone's video call."""
        info = {"type": "hud_info"}
        try:
            import psutil
            info["cpu"], info["ram"] = round(psutil.cpu_percent()), round(psutil.virtual_memory().percent)
        except Exception:
            pass
        hud = getattr(self.orch, "hud", None)
        if hud is not None:
            hud.weather.maybe_refresh()
            hud.gpu.maybe_refresh()
            if hud.weather.temp is not None:
                info["temp"], info["desc"] = hud.weather.temp, hud.weather.desc
            if hud.gpu.load is not None:
                info["gpu"] = round(hud.gpu.load)
        m = self.orch.ctx.extra.get("mission") if hasattr(self.orch, "ctx") else None
        if m is not None and m.status in ("running", "waiting", "paused", "starting"):
            step = m.plan[m.current - 1] if m.plan and 0 < m.current <= len(m.plan) else ""
            info["mission"] = f"{m.goal[:50]}" + (f" · {step[:50]}" if step else "")
        client.send_event(**info)

    async def _hud_loop(self, client: Client):
        while True:
            await asyncio.sleep(10)
            if getattr(client, "video", False) and self.client is client:
                try:
                    self._hud_info(client)
                except Exception:
                    log.debug("hud info failed", exc_info=True)

    def _handle(self, client: Client, m: dict):
        t = m.get("type")
        o = self.orch
        if t == "call_start":
            standby = bool(m.get("standby"))
            if client.in_call and client.standby == standby:
                return
            if client.in_call and standby:              # a call goes back to waiting for "Hey Kav"
                o.remote_end(client)
            client.in_call, client.standby = True, standby
            o.remote_begin(client, standby=standby)
        elif t == "phone_hidden":                      # the phone's screen went off: stop talking, keep working
            client.hidden = True
            o.phone_hidden(client)
        elif t == "call_end" and client.in_call:
            client.in_call = client.standby = False
            o.remote_end(client)
        elif t == "talk":
            o._on_trigger("hotkey", None, False)
        elif t == "stop":
            if o.state.value in ("thinking", "speaking", "confirm"):
                o._on_trigger("hotkey", None, False)
        elif t == "barge_in" and client.in_call:
            o.barge_in()
        elif t == "wa_talk":
            self.relay.set_talk(bool(m.get("on")), "phone")
        elif t == "wa_takeover":
            self.relay.take_over("phone")
        elif t == "wa_end":
            self.relay.end_call()
        elif t == "text" and str(m.get("text", "")).strip():
            o._on_trigger("remote", str(m["text"]).strip()[:4000], bool(m.get("with_screen", False)))
        elif t == "listen_calls":
            self.listen_calls = bool(m.get("on"))
            log.info("hear WhatsApp calls on the phone: %s", self.listen_calls)
            client.send_event(type="listen_calls", on=self.listen_calls, changed=bool(m.get("user")))
        elif t == "confirm":
            o._resolve_confirm(bool(m.get("ok")))
        elif t == "location":
            from .. import location
            location.set_phone(m.get("lat"), m.get("lon"), m.get("acc"))
        elif t == "frame" and isinstance(m.get("jpg"), str):      # a picture from the phone's camera
            cam = getattr(o, "phone_cam", None)
            if cam is not None:
                try:
                    cam.push_jpeg(base64.b64decode(m["jpg"]))
                except ValueError:
                    pass
        elif t == "phone_cam":
            client.video = bool(m.get("video"))
            o.phone_camera(client, bool(m.get("video")), bool(m.get("hands")), m.get("aspect") or 0.5)
            if client.video:
                self._hud_info(client)
        elif t in ("menu", "menu_do"):                  # the tray menu, mirrored in the phone app
            pm = getattr(o, "phone_menu", None)
            reply = lambda snap: client.send_event(type="menu", **snap)     # noqa: E731
            if pm is None:
                client.send_event(type="menu", status="", items=[])
            elif t == "menu":
                pm.request(reply)
            else:
                pm.run(str(m.get("id", "")), reply)
        elif t == "ping":
            client.send_event(type="pong")
        elif t == "photo" and isinstance(m.get("jpg"), str) and len(m["jpg"]) < 8_000_000:
            try:
                jpg = base64.b64decode(m["jpg"])
            except ValueError:
                return
            if jpg[:3] == b"\xff\xd8\xff":                 # a JPEG, nothing else
                o.phone_photo(jpg, str(m.get("text", ""))[:2000])
        elif t == "offline_setup":                     # you turned offline mode on, on the phone
            if not (self.cfg.remote or {}).get("offline_brain", True):
                client.send_event(type="offline_error", text="Offline mode is turned off in config.yaml (remote.offline_brain).")
                return
            info = self._offline_info(with_key=True)
            if not info.get("key"):
                client.send_event(type="offline_error", text="No ANTHROPIC_API_KEY in the PC's .env, so the phone can't answer on its own.")
                return
            log.info("offline mode set up on the phone")
            client.send_event(**info)
        elif t == "ring_ack":                          # the phone's ringing was tapped: stop the PC's alarm too
            o._stop_ringing()
        elif t == "screen_start":                      # the phone opened the PC's screen
            o.start_screenshare(client, m)
        elif t == "screen_stop":
            o.stop_screenshare("phone")
        elif t == "screen_ack":
            ss = getattr(o, "screenshare", None)
            if ss is not None:
                ss.ack(int(m.get("id", 0)))
        elif t == "screen_input":
            ss = getattr(o, "screenshare", None)
            if ss is not None:
                ss.handle(m)
        elif t == "offline_history":                   # what you talked about with the phone while the PC was off
            items = [{"at": str(i.get("at", ""))[:20], "q": str(i.get("q", ""))[:2000], "a": str(i.get("a", ""))[:3000]}
                     for i in (m.get("items") or []) if isinstance(i, dict)][:30]
            if items:
                o.phone_history(items)
        elif t == "mission_ctl":                       # pause / resume / stop the agent's mission from the phone
            ms = o.ctx.extra.get("mission")
            act = str(m.get("action", ""))
            if ms is not None and act in ("pause", "resume", "stop"):
                getattr(ms, act)()
                ms._show()
        elif t == "offline_sync":                      # refresh what the phone knows (no key)
            client.send_event(**self._offline_info(with_key=False))
        elif t == "offline_tasks":                     # asked on the phone while the PC was off
            tasks = [str(x).strip()[:1000] for x in (m.get("tasks") or []) if str(x).strip()][:10]
            if tasks:
                lead = ("Bilgisayar kapalıyken telefondan istediğim işler:" if getattr(o.lang, "stt_language", "") == "tr"
                        else "Things I asked on my phone while the PC was off:")
                o._on_trigger("remote", lead + "\n" + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(tasks)), False)
