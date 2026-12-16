"""Location reminders: 'remind me to buy bread when I leave work', 'when I get home, tell me to call mom'.

Places the user names ('home', 'work', 'the gym') are kept in data/places.json; reminders in data/geo_reminders.json.
They're checked against the phone's position, which the phone app sends while it's open (also in the background
on most phones, though a phone may pause a background browser after a while). A reminder fires once, on the PC and
on the phone, when the user arrives at or leaves the place.
"""
from __future__ import annotations

import json
import logging
import math
import secrets
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime

from .config import ROOT_DIR

log = logging.getLogger(__name__)

PLACES = ROOT_DIR / "data" / "places.json"
REMINDERS = ROOT_DIR / "data" / "geo_reminders.json"
MAX_ACC = 400                  # ignore fixes rougher than this (m)

_lock = threading.Lock()
fire = None                    # set by the orchestrator: fire(reminder: dict)


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception:
        log.exception("couldn't read %s", path)
        return default


def _write(path, data):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def distance(lat1, lon1, lat2, lon2) -> float:
    """Metres between two points."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# ---------------------------------------------------------------- places
def places() -> dict:
    with _lock:
        return _read(PLACES, {})


def save_place(name: str, lat: float, lon: float, radius: float = 150, address: str = "") -> dict:
    key = name.strip().lower()
    p = {"name": name.strip(), "lat": float(lat), "lon": float(lon), "radius": float(radius), "address": address}
    with _lock:
        d = _read(PLACES, {})
        d[key] = p
        _write(PLACES, d)
    return p


def delete_place(name: str) -> bool:
    with _lock:
        d = _read(PLACES, {})
        if d.pop(name.strip().lower(), None) is None:
            return False
        _write(PLACES, d)
        return True


def geocode(query: str, lang: str = "en", near: dict | None = None) -> dict | None:
    """An address or place name -> {lat, lon, name} (OpenStreetMap), preferring results near `near`."""
    params = {"format": "jsonv2", "q": query, "limit": 5, "accept-language": lang}
    if near:
        d = 0.5     # ~50 km box around the user, not a hard limit
        params["viewbox"] = f"{near['lon'] - d},{near['lat'] + d},{near['lon'] + d},{near['lat'] - d}"
    req = urllib.request.Request("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": "kav-voice-assistant/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.load(r)
    except Exception as e:
        log.info("geocoding failed: %s", e)
        return None
    if not res:
        return None
    if near:
        res.sort(key=lambda x: distance(near["lat"], near["lon"], float(x["lat"]), float(x["lon"])))
    best = res[0]
    return {"lat": float(best["lat"]), "lon": float(best["lon"]), "name": best.get("display_name", query)}


# ---------------------------------------------------------------- reminders
def reminders() -> list[dict]:
    with _lock:
        return _read(REMINDERS, [])


def add_reminder(text: str, place: dict, on: str, repeat: bool = False) -> dict:
    r = {"id": secrets.token_hex(3), "text": text.strip(), "place": place["name"], "lat": place["lat"],
         "lon": place["lon"], "radius": place.get("radius", 150), "on": on, "repeat": bool(repeat),
         "inside": None, "created": datetime.now().isoformat(timespec="minutes")}
    from . import location
    fix = location._phone
    if fix and time.time() - fix["t"] < 600:        # where we are now decides what counts as 'arriving'
        r["inside"] = distance(fix["lat"], fix["lon"], r["lat"], r["lon"]) <= r["radius"]
    with _lock:
        d = _read(REMINDERS, [])
        d.append(r)
        _write(REMINDERS, d)
    log.info("location reminder %s: %s %s", r["id"], on, r["place"])
    return r


def cancel_reminder(rid: str) -> dict | None:
    with _lock:
        d = _read(REMINDERS, [])
        for r in d:
            if r["id"] == rid.strip():
                d.remove(r)
                _write(REMINDERS, d)
                return r
    return None


def on_fix(lat: float, lon: float, acc: float | None):
    """Called with every position the phone sends."""
    if acc and acc > MAX_ACC:
        return
    due = []
    with _lock:
        d = _read(REMINDERS, [])
        if not d:
            return
        changed = False
        for r in list(d):
            dist = distance(lat, lon, r["lat"], r["lon"])
            slack = max(50.0, float(acc or 0))
            if dist <= r["radius"]:
                now_in = True
            elif dist > r["radius"] + slack:
                now_in = False
            else:
                continue                                      # on the edge: wait for a clearer fix
            was = r.get("inside")
            if was is None:
                r["inside"], changed = now_in, True           # first fix: just learn where we are
                continue
            if now_in != was:
                r["inside"], changed = now_in, True
                if (r["on"] == "arrive" and now_in) or (r["on"] == "leave" and not now_in):
                    due.append(dict(r))
                    if not r.get("repeat"):
                        d.remove(r)
        if changed:
            _write(REMINDERS, d)
    for r in due:
        log.info("location reminder due: %s %s", r["on"], r["place"])
        try:
            if fire:
                fire(r)
        except Exception:
            log.exception("location reminder failed")


def status() -> dict:
    """For the HUD: how many reminders, the nearest saved place."""
    from . import location
    fix = location._phone
    out = {"reminders": len(reminders()), "place": None}
    if fix and time.time() - fix["t"] < 900:
        best = None
        for p in places().values():
            dist = distance(fix["lat"], fix["lon"], p["lat"], p["lon"])
            if dist <= p.get("radius", 150) and (best is None or dist < best[0]):
                best = (dist, p["name"])
        out["place"] = best[1] if best else None
    return out
