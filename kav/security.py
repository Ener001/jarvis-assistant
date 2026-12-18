"""Security mode: the webcam watches the desk.

- You (face profile) walk away -> after `lock_after_s` the PC locks (Windows lock screen).
- You come back -> what you missed: messages, calls Kav answered, anyone at your PC (spoken, `welcome_back`).
- Someone else is at the PC while you're not there -> a photo is saved in data/security/ and sent to your phone
  (Kav phone app, when it's open) and the tray, at most once a minute.

Train your face first (tray -> "Train my face…"). The camera is shared with video conversation mode.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)

PHOTO_DIR = Path(__file__).resolve().parent.parent / "data" / "security"


class Guard:
    def __init__(self, orch):
        self.orch = orch
        orch.ctx.extra["guard"] = self
        self.on = False
        self.cam = None              # vision.Camera in use (ours, or the video conversation's)
        self._own_cam = False
        self._task: asyncio.Task | None = None
        self.alerts: list[dict] = []  # {time, photo}

    @property
    def scfg(self) -> dict:
        return self.orch.cfg.get("security") or {}

    async def set_on(self, on: bool) -> str:
        from . import vision
        o = self.orch
        if on == self.on:
            return "Security mode is already " + ("on." if on else "off.")
        if on:
            fid = o.ctx.extra.get("faceid")
            if fid is None:
                try:
                    fid = await asyncio.to_thread(vision.FaceID, (o.cfg.get("camera") or {}).get("owner_threshold"))
                    o.ctx.extra["faceid"] = fid
                except Exception as e:
                    return f"Face recognition isn't available: {e}"
            if not fid.has_profile():
                return "I don't know your face yet: use 'Train my face…' in the tray menu first."
            shared = o.running_camera()
            if shared is not None:
                self.cam, self._own_cam = shared, False
                if shared.faceid is None:
                    shared.faceid = fid
            else:
                ccfg = o.cfg.get("camera") or {}
                cam = vision.Camera(int(ccfg.get("index", 0)), ccfg.get("owner_threshold"), analyse_every=0.8)
                cam.faceid = fid
                cam.start()
                frame, _ = await asyncio.to_thread(cam.wait_frame, 30)
                if frame is None:
                    cam.stop()
                    return cam.error or "The camera didn't deliver a picture."
                self.cam, self._own_cam = cam, True
            self.on = True
            self._task = asyncio.create_task(self._watch())
            log.info("security mode on")
        else:
            self.on = False
            if self._task:
                self._task.cancel()
            if self.cam is not None and not o.camera_still_used(self.cam, "guard"):   # video / hand menu need it?
                await asyncio.to_thread(self.cam.stop)
            self.cam, self._own_cam = None, False
            log.info("security mode off")
        o.bus.security_changed.emit(self.on)
        return ("Security mode is on: I'll lock the PC when you leave and tell you if someone else uses it."
                if on else "Security mode is off.")

    async def _watch(self):
        lock_after = float(self.scfg.get("lock_after_s", 20))
        grace = float(self.scfg.get("stranger_grace_s", 4))
        cooldown = float(self.scfg.get("alert_every_s", 60))
        owner_seen_at, locked, last_alert, stranger_since = 0.0, False, 0.0, 0.0
        while self.on:
            await asyncio.sleep(1.0)
            cam = self.cam
            if cam is None or not cam.running:
                continue
            frame, faces = cam.latest()
            if frame is None:
                continue
            now = time.time()
            owner = any(f.is_owner for f in faces)
            strangers = [f for f in faces if not f.is_owner]
            if owner:
                if locked and self.scfg.get("welcome_back", True):    # you're back: what you missed
                    o = self.orch
                    o._call(o.welcome_back, owner_seen_at)
                owner_seen_at, locked = now, False
            elif owner_seen_at and not locked and now - owner_seen_at > lock_after \
                    and self.scfg.get("lock_when_away", True):
                ctypes.windll.user32.LockWorkStation()
                locked = True
                log.info("security: you left, PC locked")
            # someone who isn't you, while you're not there
            if strangers and not owner:
                stranger_since = stranger_since or now
                if now - stranger_since >= grace and now - last_alert >= cooldown:
                    last_alert = now
                    await self._alert(frame, faces, len(strangers))
            else:
                stranger_since = 0.0

    async def _alert(self, frame, faces, n: int):
        import cv2
        from . import vision
        o = self.orch
        owner_name = (o.cfg.get("persona") or {}).get("owner_name", "")
        img = vision.annotate(frame, faces, owner_name, "?")
        PHOTO_DIR.mkdir(parents=True, exist_ok=True)
        path = PHOTO_DIR / time.strftime("%Y%m%d-%H%M%S.jpg")
        ok, buf = await asyncio.to_thread(cv2.imencode, ".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 82])
        if not ok:
            return
        path.write_bytes(buf.tobytes())
        when = time.strftime("%H:%M:%S")
        text = f"{'Someone' if n == 1 else f'{n} people'} at your PC ({when}), and it isn't you."
        self.alerts.append({"time": when, "photo": str(path)})
        o.log_event("stranger")
        log.warning("security: %s Photo: %s", text, path)
        o.bus.notify.emit("Security", text)
        srv = o.ctx.extra.get("remote")
        client = getattr(srv, "client", None)
        if client is not None:
            small = vision.jpeg_block(img, 640, 70)["source"]["data"]
            client.send_event(type="security_alert", text=text, image="data:image/jpeg;base64," + small)
        o.ctx.audit.write(tool="security_mode", args={}, decision="alert", result=f"{text} {path.name}")


async def security_tool(ctx, on: bool):
    g = ctx.extra.get("guard")
    if g is None:
        return "Security mode isn't available."
    return await g.set_on(bool(on))


async def hud_tool(ctx, on: bool, arrange: bool = False):
    if arrange:
        ctx.bus.hud_arrange.emit(True)
        return ("Arrange mode is on: the user drags the panels with the mouse, double-clicks one to put it back, and "
                "clicks Done at the top of the screen.")
    ctx.bus.hud_changed.emit(bool(on))
    return "HUD panels " + ("shown." if on else "hidden.")


async def show_card_tool(ctx, title: str, rows: list, seconds: float = 10):
    orch = ctx.extra.get("orch")
    emit = getattr(orch, "hud_card", None)
    if emit is None:
        return "The HUD isn't available; say it instead."
    clean = []
    for r in rows[:12]:
        if isinstance(r, dict):
            bar = r.get("bar")
            clean.append({"label": str(r.get("label", ""))[:60], "value": str(r.get("value", ""))[:24],
                          "bar": float(bar) if isinstance(bar, (int, float)) else None})
    emit(title[:40], clean, float(seconds or 10))
    return "Shown on screen. Say at most one short sentence about it; don't read the card out."


def _register():
    from .tools import registry
    registry.tool(
        "show_card",
        "Show information as a clean card on the user's screen for ~10 seconds instead of reading it aloud: weather, "
        "git status, a list of results, prices, scores, stats. Rows have a label and optionally a value and a number "
        "for a bar (bars are scaled to the largest). Then say one short sentence.",
        {"title": {"type": "string"},
         "rows": {"type": "array", "items": {"type": "object", "properties": {
             "label": {"type": "string"}, "value": {"type": "string"},
             "bar": {"type": "number", "description": "Optional number drawn as a bar"}}, "required": ["label"]}},
         "seconds": {"type": "number", "description": "How long to show it (3-60, default 10)"}},
        ["title", "rows"],
    )(show_card_tool)
    registry.tool("hud", "Show or hide the HUD info panels on the screen edge (clock, weather, schedule, calls, "
                         "tasks, system). arrange=true: let the user move the panels with the mouse (when they're in the way).",
                  {"on": {"type": "boolean"}, "arrange": {"type": "boolean"}}, ["on"])(hud_tool)
    registry.tool(
        "security_mode",
        "Turn security mode on or off: the webcam watches the desk; the PC locks when the user walks away, and if "
        "someone else uses it while they're away, a photo goes to their phone.",
        {"on": {"type": "boolean"}}, ["on"],
    )(security_tool)


_register()
