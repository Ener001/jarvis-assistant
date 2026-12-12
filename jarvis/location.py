"""Where the user is: their phone's GPS while the phone app is connected (it shares its position), otherwise this
PC's Windows location (Settings -> Privacy & security -> Location). The place name comes from OpenStreetMap's
reverse geocoder (config location.place_names: false keeps coordinates on this PC)."""
from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

_phone: dict | None = None          # {"lat", "lon", "acc", "t"} - the latest fix the phone sent
_phone_fresh = threading.Event()
ask_phone = None                    # set by the phone server: asks the connected phone for a fresh fix
_names: dict[tuple, str] = {}

_PS = r"""
Add-Type -AssemblyName System.Device
$w = New-Object System.Device.Location.GeoCoordinateWatcher([System.Device.Location.GeoPositionAccuracy]::High)
$null = $w.TryStart($false, [TimeSpan]::FromSeconds(10))
$end = (Get-Date).AddSeconds(8)
while ($w.Position.Location.IsUnknown -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 200 }
$l = $w.Position.Location
if ($l.IsUnknown) { '{"error":"' + $w.Status + ' / ' + $w.Permission + '"}' }
else { '{"lat":' + $l.Latitude.ToString([cultureinfo]::InvariantCulture) + ',"lon":' + $l.Longitude.ToString([cultureinfo]::InvariantCulture) + ',"acc":' + [int]$l.HorizontalAccuracy + '}' }
$w.Stop()
"""


def set_phone(lat, lon, acc=None):
    global _phone
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        _phone = {"lat": lat, "lon": lon, "acc": float(acc) if acc else None, "t": time.time()}
        _phone_fresh.set()
        try:
            from . import geo
            geo.on_fix(lat, lon, acc)
        except Exception:
            log.exception("location reminders check failed")


def phone_fix(max_age_s: float = 600, wait_s: float = 6) -> dict | None:
    """The phone's position, asking the phone for a fresh one when the last is older than a minute."""
    if ask_phone and (_phone is None or time.time() - _phone["t"] > 60):
        _phone_fresh.clear()
        try:
            if ask_phone():
                _phone_fresh.wait(wait_s)
        except Exception:
            log.debug("asking the phone for its location failed", exc_info=True)
    if _phone and time.time() - _phone["t"] <= max_age_s:
        return dict(_phone)
    return None


def pc_fix() -> dict:
    """This PC's position from Windows location services (Wi-Fi based on most PCs)."""
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS],
                             capture_output=True, text=True, timeout=25,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        res = json.loads(out.splitlines()[-1]) if out else {"error": "no answer"}
    except Exception as e:
        res = {"error": str(e)}
    if "error" not in res:
        res["t"] = time.time()
    return res


def place_name(lat: float, lon: float, lang: str = "en") -> str | None:
    key = (round(lat, 4), round(lon, 4), lang)
    if key in _names:
        return _names[key]
    q = urllib.parse.urlencode({"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": 18,
                                "accept-language": lang, "addressdetails": 1})
    req = urllib.request.Request(f"https://nominatim.openstreetmap.org/reverse?{q}",
                                 headers={"User-Agent": "kav-voice-assistant/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.load(r)
    except Exception as e:
        log.info("place name lookup failed: %s", e)
        return None
    a = d.get("address") or {}
    street = " ".join(x for x in (a.get("road") or a.get("pedestrian") or a.get("footway"), a.get("house_number")) if x)
    parts = [street, a.get("suburb") or a.get("neighbourhood") or a.get("quarter"),
             a.get("city") or a.get("town") or a.get("village") or a.get("municipality"),
             a.get("state") or a.get("province"), a.get("country")]
    name = ", ".join(dict.fromkeys(p for p in parts if p)) or d.get("display_name")
    _names[key] = name
    return name


def where(cfg, lang: str = "en", source: str = "auto") -> str:
    """A short text for the assistant: place, coordinates, accuracy, where it came from."""
    fix, src = None, ""
    if source in ("auto", "phone"):
        fix, src = phone_fix(), "phone GPS"
    if fix is None and source in ("auto", "pc"):
        fix, src = pc_fix(), "this PC (Windows location)"
        if "error" in fix:
            return ("Location unavailable: Windows location gave no position (" + fix["error"] + "). Turn on "
                    "Settings > Privacy & security > Location (and 'Let desktop apps access your location'), "
                    "or connect the phone app, which shares its GPS.")
    if fix is None:
        return "The phone hasn't shared its location (is the phone app open and location allowed in the browser?)."
    lat, lon, acc = fix["lat"], fix["lon"], fix.get("acc")
    loc_cfg = cfg.get("location") or {}
    name = place_name(lat, lon, lang) if loc_cfg.get("place_names", True) else None
    age = int(time.time() - fix.get("t", time.time()))
    lines = [f"Place: {name}" if name else "Place: (no name lookup)",
             f"Coordinates: {lat:.5f}, {lon:.5f}" + (f" (accuracy ~{int(acc)} m)" if acc else ""),
             f"Source: {src}" + (f", {age // 60} min ago" if age >= 120 else ""),
             f"Map: https://www.google.com/maps?q={lat:.5f},{lon:.5f}"]
    if src.startswith("this PC") and acc and acc > 1000:
        lines.append("Note: rough (no GPS/Wi-Fi fix); say it's approximate.")
    return "\n".join(lines)
