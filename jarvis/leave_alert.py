"""Leave-now warnings: for calendar events with a place, Kav works out the travel time and tells you when to leave
(leave_alert: in config.yaml).

Every 2 minutes it looks at the events of the next few hours that have a location. From where you are (the phone's
location if it's fresh, else the saved place "home"/"ev", else this PC's location) to the event's place, the route
time comes from OpenStreetMap's routing service (routing.openstreetmap.de: by bike, on foot or by car; your
position is rounded to ~100 m). Then:
- `warn_before_min` minutes before you have to go: a heads-up on the PC and the phone;
- when it's time to go: it rings like a reminder ("Şimdi çıkman lazım…").
Public transport isn't covered (no free journey planner for it); set `mode` to how you usually go.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request
from datetime import datetime, timedelta

from . import geo

log = logging.getLogger(__name__)
PROFILES = {"bike": "routed-bike", "walk": "routed-foot", "car": "routed-car"}
DEFAULTS = {"enabled": False, "mode": "bike", "buffer_min": 5, "warn_before_min": 10, "look_ahead_h": 4}
UA = {"User-Agent": "kav-voice-assistant/1.0"}


def settings(cfg) -> dict:
    g = dict(DEFAULTS)
    g.update({k: v for k, v in (cfg.get("leave_alert") or {}).items() if v is not None})
    return g


def route_minutes(a: dict, b: dict, mode: str) -> float | None:
    """Travel time in minutes from a to b ({lat, lon}) by bike / walk / car, or None."""
    prof = PROFILES.get(mode, "routed-bike")
    url = (f"https://routing.openstreetmap.de/{prof}/route/v1/driving/"
           f"{round(a['lon'], 3)},{round(a['lat'], 3)};{b['lon']:.5f},{b['lat']:.5f}?overview=false")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
            d = json.load(r)
        return float(d["routes"][0]["duration"]) / 60 if d.get("routes") else None
    except Exception as e:
        log.info("leave alert: routing failed: %s", e)
        return None


def origin(orch) -> tuple[dict | None, str]:
    from . import location
    fix = location.phone_fix(max_age_s=1800, wait_s=4)
    if fix:
        return fix, "phone"
    ps = geo.places()
    home = next((v for k, v in ps.items() if k.casefold() in ("home", "ev", "evim")), None)
    if home:
        return home, "home"
    pc = location.pc_fix()
    return (pc, "PC") if "error" not in pc else (None, "")


class LeaveAlerts:
    def __init__(self, orch):
        self.orch = orch
        self.done: set[str] = set()                  # "<event id>:warn" / "<event id>:go"
        self.dest: dict[str, dict | None] = {}       # event id -> geocoded place

    def due(self, ev: dict, minutes: float, now: datetime, g: dict) -> tuple[str | None, datetime]:
        """Which alert is due now for this event ("warn", "go" or None), and when to leave."""
        start = datetime.fromisoformat(ev["start"])
        leave = start - timedelta(minutes=minutes + float(g["buffer_min"]))
        if now >= start:
            return None, leave
        if now >= leave and f"{ev['id']}:go" not in self.done:
            return "go", leave
        if now >= leave - timedelta(minutes=float(g["warn_before_min"])) and f"{ev['id']}:warn" not in self.done \
                and f"{ev['id']}:go" not in self.done:
            return "warn", leave
        return None, leave

    async def loop(self):
        while True:
            try:
                await self.check()
            except Exception:
                log.exception("leave alert check failed")
            await asyncio.sleep(120)

    async def check(self):
        g = settings(self.orch.cfg)
        if not g["enabled"]:
            return
        from .tools.assist import upcoming_events
        now = datetime.now()
        evs = [e for e in upcoming_events(1) if e.get("location") and not e.get("all_day")
               and now <= datetime.fromisoformat(e["start"]) <= now + timedelta(hours=float(g["look_ahead_h"]))]
        if not evs:
            return
        here, src = await asyncio.to_thread(origin, self.orch)
        if here is None:
            return
        for ev in evs:
            if ev["id"] not in self.dest:
                self.dest[ev["id"]] = await asyncio.to_thread(geo.geocode, ev["location"], "en", here)
            dest = self.dest[ev["id"]]
            if not dest:
                continue
            mins = await asyncio.to_thread(route_minutes, here, dest, g["mode"])
            if mins is None:
                continue
            kind, leave = self.due(ev, mins, now, g)
            if kind:
                self.done.add(f"{ev['id']}:{kind}")
                self.alert(ev, kind, leave, mins, g["mode"])

    def alert(self, ev: dict, kind: str, leave: datetime, mins: float, mode: str):
        o = self.orch
        tr = o.lang.stt_language == "tr"
        how = {"bike": ("bisikletle", "by bike"), "walk": ("yürüyerek", "on foot"), "car": ("arabayla", "by car")}[
            mode if mode in PROFILES else "bike"][0 if tr else 1]
        start = datetime.fromisoformat(ev["start"])
        title = ev.get("title") or ev["location"]
        if kind == "warn":
            left = max(1, round((leave - datetime.now()).total_seconds() / 60))
            text = (f"{title} saat {start:%H:%M}'de. {left} dakika sonra çıkman lazım, {how} {mins:.0f} dakika." if tr
                    else f"{title} is at {start:%H:%M}. You need to leave in {left} minutes, {mins:.0f} min {how}.")
        else:
            text = (f"Şimdi çıkman lazım: {title}, saat {start:%H:%M}. {how.capitalize()} {mins:.0f} dakika." if tr
                    else f"Time to leave: {title} at {start:%H:%M}. {mins:.0f} minutes {how}.")
        log.info("leave alert: %s for an event at %s", kind, f"{start:%H:%M}")
        client = getattr(getattr(o, "remote", None), "client", None)
        if client is not None:
            client.send_event(type="reminder", title="Kav", text=text)
        if kind == "go":
            asyncio.ensure_future(o._ring({"kind": "reminder", "label": text, "when": "now"}))
        else:
            o.bus.notify.emit("Kav", text)
            if o.state.value == "idle" and not getattr(o, "silent", False):
                o.speaker.say(text)
