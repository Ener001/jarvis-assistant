"""Where can I buy it? Nearby shops for a product type (Albert Heijn, Jumbo, Kruidvat, Action, MediaMarkt...), with
distance and whether they're open now, from OpenStreetMap (Overpass; free, no account). The position sent is rounded
to ~100 m. Prices and stock come from the shops' own sites, which the model checks with web search.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime

from . import geo

log = logging.getLogger(__name__)
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"]           # the main one is busy now and then
UA = {"User-Agent": "kav-voice-assistant/1.0"}

# shop types -> OpenStreetMap tags and the chains people mean (NL first; others are found by tag anyway)
TYPES = {
    "supermarket": ("shop=supermarket", ["Albert Heijn", "Jumbo", "Lidl", "Aldi", "Plus", "Dirk", "Vomar", "Coop",
                                         "Spar", "DekaMarkt", "Hoogvliet", "Ekoplaza"]),
    "drugstore": ("shop=chemist", ["Kruidvat", "Etos", "Trekpleister", "DA"]),
    "pharmacy": ("amenity=pharmacy", []),
    "household": ("shop~\"variety_store|department_store|houseware|general\"", ["Action", "HEMA", "Blokker", "Xenos"]),
    "electronics": ("shop~\"electronics|mobile_phone|computer\"", ["MediaMarkt", "Coolblue", "BCC", "Expert"]),
    "diy": ("shop~\"doityourself|hardware\"", ["Gamma", "Praxis", "Karwei", "Hornbach", "Hubo"]),
    "pets": ("shop=pet", ["Pets Place", "Jumper", "Discus"]),
    "sports": ("shop=sports", ["Decathlon", "Intersport", "Perry Sport"]),
    "clothes": ("shop~\"clothes|shoes\"", ["Primark", "H&M", "Zeeman", "C&A", "Wibra"]),
    "books": ("shop~\"books|stationery\"", ["Bruna", "AKO", "Primera"]),
    "toys": ("shop=toys", ["Intertoys", "Bart Smit"]),
    "bakery": ("shop=bakery", []),
    "butcher": ("shop=butcher", []),
    "ethnic": ("shop~\"supermarket|convenience|greengrocer\"", []),   # Turkish / international grocers: by name
    "convenience": ("shop=convenience", []),
}
ONLINE = {"supermarket": ["ah.nl", "jumbo.com", "picnic.app"], "drugstore": ["kruidvat.nl", "etos.nl"],
          "electronics": ["coolblue.nl", "mediamarkt.nl", "bol.com"], "household": ["action.com", "hema.nl", "bol.com"],
          "diy": ["gamma.nl", "praxis.nl"], "books": ["bol.com", "bruna.nl"], "toys": ["intertoys.nl", "bol.com"],
          "sports": ["decathlon.nl"], "clothes": ["zalando.nl"], "pets": ["zooplus.nl"]}
DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]


def open_now(spec: str, now: datetime | None = None) -> bool | None:
    """A rough reading of OSM opening_hours ("Mo-Sa 08:00-22:00; Su 10:00-20:00"); None if it can't tell."""
    if not spec:
        return None
    now = now or datetime.now()
    spec = spec.strip()
    if spec == "24/7":
        return True
    day, minute = DAYS[now.weekday()], now.hour * 60 + now.minute
    verdict, any_days, any_rule = None, False, False
    for rule in [r.strip() for r in spec.split(";") if r.strip()]:
        m = re.match(r"^((?:[A-Z][a-z](?:-[A-Z][a-z])?,?)+)?\s*(.*)$", rule)
        if not m:
            continue
        days, times = m.group(1), m.group(2).strip()
        any_days |= bool(days)
        applies = True
        if days:
            applies = False
            for part in days.split(","):
                if "-" in part:
                    a, b = part.split("-")
                    if a in DAYS and b in DAYS:
                        i, j, k = DAYS.index(a), DAYS.index(b), DAYS.index(day)
                        applies |= (i <= k <= j) if i <= j else (k >= i or k <= j)
                elif part == day:
                    applies = True
        if not applies:
            continue
        any_rule = True
        if times in ("off", "closed"):
            verdict = False
            continue
        spans = re.findall(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", times)
        if not spans:
            continue
        verdict = any(int(a) * 60 + int(b) <= minute < (int(c) * 60 + int(d) if int(c) * 60 + int(d) > int(a) * 60 + int(b)
                                                         else 24 * 60 + int(c) * 60 + int(d)) for a, b, c, d in spans)
    if verdict is None and any_days and not any_rule:
        return False                          # hours are given, but none for today: closed today
    return verdict


# what to ask OpenStreetMap's search (Nominatim) for each shop type
PHRASES = {"supermarket": ["supermarket"], "drugstore": ["chemist", "drugstore"], "pharmacy": ["pharmacy"],
           "household": ["variety store", "department store"], "electronics": ["electronics shop"],
           "diy": ["DIY store", "hardware store"], "pets": ["pet shop"], "sports": ["sports shop"],
           "clothes": ["clothes shop"], "books": ["bookshop"], "toys": ["toy shop"], "bakery": ["bakery"],
           "butcher": ["butcher"], "ethnic": ["supermarket", "greengrocer"], "convenience": ["convenience store"]}
_last_call = [0.0]


def _search(q: str, lat: float, lon: float, radius_m: int) -> list[dict]:
    d_lat = radius_m / 111_000
    d_lon = radius_m / (111_000 * max(0.2, abs(__import__("math").cos(__import__("math").radians(lat)))))
    params = {"format": "jsonv2", "q": q, "limit": 40, "extratags": 1, "addressdetails": 1, "bounded": 1,
              "viewbox": f"{lon - d_lon},{lat + d_lat},{lon + d_lon},{lat - d_lat}"}
    wait = 1.1 - (time.time() - _last_call[0])          # its rule: at most one request a second
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()
    req = urllib.request.Request("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params),
                                 headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def nearby(lat: float, lon: float, kinds: list[str], radius_m: int = 3000, name: str = "") -> list[dict]:
    """Shops of these kinds within radius, nearest first: name, brand, kind, distance (m), open now, hours, address.
    From OpenStreetMap's search (the Overpass servers refused / failed from here)."""
    lat, lon = round(lat, 3), round(lon, 3)                      # ~100 m: enough to find what's near
    seen, out = set(), []
    for kind in kinds:
        queries = [name] if name else PHRASES.get(kind, [kind])
        for q in queries[:2]:
            try:
                res = _search(q, lat, lon, radius_m)
            except Exception as e:
                log.info("shop search %r failed: %s", q, e)
                continue
            for e in res:
                if e.get("osm_id") in seen:
                    continue
                seen.add(e.get("osm_id"))
                la, lo = float(e["lat"]), float(e["lon"])
                dist = int(geo.distance(lat, lon, la, lo))
                if dist > radius_m * 1.2:
                    continue
                x = e.get("extratags") or {}
                a = e.get("address") or {}
                addr = " ".join(v for v in (a.get("road"), a.get("house_number")) if v)
                city = a.get("city") or a.get("town") or a.get("village") or ""
                out.append({"name": e.get("name") or x.get("brand") or kind, "brand": x.get("brand", ""), "kind": kind,
                            "distance_m": dist, "open_now": open_now(x.get("opening_hours", "")),
                            "hours": x.get("opening_hours", ""), "address": addr + (f", {city}" if city else ""),
                            "lat": la, "lon": lo})
    out.sort(key=lambda s: s["distance_m"])
    return out


def _matches(kind: str, tags: dict) -> bool:
    tag = TYPES[kind][0]
    if "=" in tag:
        k, v = tag.split("=")
        return tags.get(k) == v
    k, _, v = tag.partition("~")
    return bool(re.fullmatch(v.strip('"'), tags.get(k, "")))
