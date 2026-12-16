"""Tools: saved places ('home', 'work') and reminders that fire when the user arrives at or leaves a place."""
from __future__ import annotations

from .. import geo, location
from . import ToolError, registry

HERE = {"here", "burası", "burasi", "current", "şu an", "bulunduğum yer"}


def _lang(ctx) -> str:
    return "tr" if str(ctx.cfg.get("language_mode", "tr")) == "tr" else "en"


def _here() -> dict:
    fix = location.phone_fix(max_age_s=300, wait_s=6)
    if fix is None:
        raise ToolError("I need the phone's location for that: open Kav on the phone (and allow location), "
                        "then ask again.")
    if fix.get("acc") and fix["acc"] > 300:
        raise ToolError(f"The phone's position is too rough right now (~{int(fix['acc'])} m). Try again outside "
                        "or with GPS on.")
    return fix


def _resolve(ctx, place: str, radius: float) -> dict:
    key = place.strip().lower()
    saved = geo.places()
    if key in saved:
        p = dict(saved[key])
        if radius:
            p["radius"] = radius
        return p
    if key in HERE:
        f = _here()
        return {"name": "here", "lat": f["lat"], "lon": f["lon"], "radius": radius or 150}
    if key in ("home", "ev", "evim", "work", "iş", "işyeri", "okul", "school"):
        raise ToolError(f"I don't know where '{place}' is yet. Save it first: say 'save this place as {place}' "
                        "while you're there, or give its address.")
    if not (ctx.cfg.get("location") or {}).get("place_names", True):
        raise ToolError("Looking up addresses is turned off (location.place_names: false). Save the place while "
                        "you're there instead.")
    near = location._phone
    g = geo.geocode(place, _lang(ctx), near)
    if g is None:
        raise ToolError(f"Couldn't find '{place}' on the map. Give a fuller address, or save it while you're there.")
    return {"name": place.strip(), "lat": g["lat"], "lon": g["lon"], "radius": radius or 200, "address": g["name"]}


@registry.tool(
    "places",
    "The user's saved places (home, work, school, the gym...), used by location reminders. 'save' with "
    "address='here' (default) saves where the phone is now ('burayı ev olarak kaydet'), or give an address. "
    "'list' shows them, 'delete' removes one.",
    {"action": {"type": "string", "enum": ["save", "list", "delete"]},
     "name": {"type": "string", "description": "The place's name as the user says it ('ev', 'work')"},
     "address": {"type": "string", "description": "save: 'here' or an address"},
     "radius": {"type": "number", "description": "Metres that count as being there (default 150)"}},
    ["action"])
def places(ctx, action: str, name: str = "", address: str = "here", radius: float = 0) -> str:
    if action == "list":
        d = geo.places()
        if not d:
            return "No saved places yet."
        return "\n".join(f"- {p['name']}: {p['lat']:.5f}, {p['lon']:.5f} (radius {int(p['radius'])} m)"
                         + (f" – {p['address']}" if p.get("address") else "") for p in d.values())
    if not name.strip():
        raise ToolError("Which place?")
    if action == "delete":
        return f"Deleted {name}." if geo.delete_place(name) else f"No saved place called {name}."
    if action == "save":
        if not address.strip() or address.strip().lower() in HERE:
            f = _here()
            nm = location.place_name(f["lat"], f["lon"], _lang(ctx)) if (ctx.cfg.get("location") or {}).get(
                "place_names", True) else ""
            p = geo.save_place(name, f["lat"], f["lon"], radius or 150, nm or "")
        else:
            r = _resolve(ctx, address, radius)
            p = geo.save_place(name, r["lat"], r["lon"], radius or 150, r.get("address", address))
        return f"Saved '{p['name']}'" + (f" ({p['address']})" if p.get("address") else "") + "."
    raise ToolError(f"Unknown action {action}")


@registry.tool(
    "location_reminder",
    "A reminder that fires when the user ARRIVES at or LEAVES a place ('eve gelince bana anneni ara de', "
    "'remind me to buy milk when I leave work'). place = a saved place name (see places), 'here', or an address / "
    "shop name. It rings on the PC and the phone. It needs the phone app open (it may also work in the "
    "background); tell the user that once. 'list' and 'cancel' (by id) manage them. For clock times use set_alarm.",
    {"action": {"type": "string", "enum": ["add", "list", "cancel"]},
     "text": {"type": "string", "description": "add: what to remind them of"},
     "place": {"type": "string"},
     "on": {"type": "string", "enum": ["arrive", "leave"]},
     "repeat": {"type": "boolean", "description": "add: every time (default: only once)"},
     "radius": {"type": "number", "description": "add: metres around the place (default 150-200)"},
     "id": {"type": "string", "description": "cancel: which one"}},
    ["action"])
def location_reminder(ctx, action: str, text: str = "", place: str = "", on: str = "arrive", repeat: bool = False,
                      radius: float = 0, id: str = "") -> str:
    if action == "list":
        rs = geo.reminders()
        if not rs:
            return "No location reminders."
        return "\n".join(f"- id {r['id']}: when you {r['on']} {r['place']}: {r['text']}"
                         + (" (every time)" if r.get("repeat") else "") for r in rs)
    if action == "cancel":
        r = geo.cancel_reminder(id)
        if r is None:
            raise ToolError(f"No location reminder with id {id}.")
        return f"Cancelled: when you {r['on']} {r['place']}: {r['text']}"
    if action == "add":
        if not text.strip() or not place.strip():
            raise ToolError("Say what to remind and where.")
        p = _resolve(ctx, place, radius)
        r = geo.add_reminder(text, p, on, repeat)
        where = p.get("address") or p["name"]
        note = ""
        if r["inside"] is None:
            note = " I don't know where the phone is right now; it starts counting from its next position."
        elif on == "arrive" and r["inside"]:
            note = " You're there now, so it fires the next time you arrive."
        phone = getattr(ctx.extra.get("remote"), "client", None)
        if phone is None:
            note += " The phone app isn't connected: open Kav on the phone so it can follow your location."
        return f"Location reminder {r['id']}: when you {on} {where}: {text}.{note}"
    raise ToolError(f"Unknown action {action}")
