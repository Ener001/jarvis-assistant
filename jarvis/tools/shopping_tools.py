"""where_to_buy: nearby shops for a product (or the whole shopping list), open now, nearest first; prices / stock
are checked on the shops' sites with web search. See jarvis/shopping.py."""
from __future__ import annotations

from . import ToolError, registry


def _here(ctx):
    from .. import location
    fix = location.phone_fix(max_age_s=900)
    if fix:
        return fix, "phone"
    pc = location.pc_fix()
    if "error" not in pc:
        return pc, "PC"
    return None, ""


@registry.tool(
    "where_to_buy",
    "Where can the user buy something nearby, and where it's cheapest ('bunu nereden alabilirim?', 'yakında pil "
    "nerede satılır', 'alışveriş listemdekileri nereden alayım?', 'en yakın açık market'). YOU pick store_types for "
    "the product (supermarket for food / drinks / basics, drugstore for cosmetics / vitamins / batteries, pharmacy "
    "for medicine, household for cheap home stuff (Action, HEMA), electronics, diy, pets, sports, clothes, books, toys, "
    "bakery, butcher, ethnic for Turkish / international products (name: 'Turks' or a shop name)). It returns the "
    "nearest shops with distance and open-now, plus the online shops to check. THEN, when price or stock matters, look "
    "it up with web search on those shops' sites (e.g. 'site:ah.nl <product in Dutch>', jumbo.com, kruidvat.nl) and "
    "answer: where to go (nearest open one), what it costs there, and a cheaper option if there is one. For the "
    "shopping list: list_name='alışveriş' groups its items by the store type that has them. remind=true: a reminder "
    "of the list when the user gets to the nearest suitable shop.",
    {"item": {"type": "string", "description": "the product, in the user's words (empty with list_name)"},
     "store_types": {"type": "array", "items": {"type": "string", "enum": ["supermarket", "drugstore", "pharmacy",
                     "household", "electronics", "diy", "pets", "sports", "clothes", "books", "toys", "bakery", "butcher",
                     "ethnic", "convenience"]}},
     "name": {"type": "string", "description": "optional: a shop name to look for (e.g. 'Albert Heijn', 'Turks')"},
     "radius_km": {"type": "number", "description": "default 3"},
     "list_name": {"type": "string", "description": "a shopping list to plan for, e.g. 'alışveriş'"},
     "remind": {"type": "boolean", "description": "remind the user of the list at the nearest suitable shop"}},
    ["store_types"])
def where_to_buy(ctx, store_types: list, item: str = "", name: str = "", radius_km: float = 3, list_name: str = "",
                 remind: bool = False) -> str:
    from .. import shopping
    kinds = [k for k in store_types if k in shopping.TYPES][:4] or ["supermarket"]
    here, src = _here(ctx)
    if here is None:
        raise ToolError("I don't know where the user is (open the Kav app on the phone, or turn on location on the PC).")
    try:
        shops = shopping.nearby(here["lat"], here["lon"], kinds, int(max(0.3, min(radius_km, 20)) * 1000), name)
    except Exception as e:
        raise ToolError(f"The map service didn't answer ({e}); try again in a moment.")
    if not shops and radius_km < 10:
        shops = shopping.nearby(here["lat"], here["lon"], kinds, 10000, name)
    lines = []
    for s in shops[:10]:
        km = f"{s['distance_m'] / 1000:.1f} km" if s["distance_m"] >= 1000 else f"{s['distance_m']} m"
        state = {True: "open now", False: "CLOSED now", None: "hours unknown"}[s["open_now"]]
        lines.append(f"- {s['name']} ({s['kind']}), {km}, {state}" + (f" [{s['hours']}]" if s["hours"] else "") +
                     (f", {s['address']}" if s["address"] else ""))
    online = sorted({o for k in kinds for o in shopping.ONLINE.get(k, [])})
    out = [f"Position from the {src} (rounded). Nearby {', '.join(kinds)} shops, nearest first:" if shops else
           "No such shops found within 10 km."]
    out += lines
    if online:
        out.append("Online / to check prices: " + ", ".join(online))
    if list_name:
        from .everyday import lists
        out.append("The list: " + lists(ctx, "show", list_name))
        out.append("Group the list's items by the shop type that sells them, and say which shop covers most of it.")
    if remind and shops:
        from .. import geo
        target = next((s for s in shops if s["open_now"] is not False), shops[0])
        text = ("Alışveriş listen: " if ctx.extra.get("orch") and getattr(ctx.extra["orch"].lang, "stt_language", "") == "tr"
                else "Your shopping list: ")
        if list_name:
            from .everyday import _load_lists
            items = next((v for k, v in _load_lists().items() if k.casefold() == list_name.casefold()), [])
            text += ", ".join(items) if items else "(empty)"
        else:
            text += item
        r = geo.add_reminder(text, {"name": target["name"], "lat": target["lat"], "lon": target["lon"], "radius": 120},
                             "arrive", repeat=False)
        out.append(f"Reminder set (id {r['id']}): when the user arrives at {target['name']} the list pops up on the phone.")
    if item:
        out.append(f"Product: {item}. If price / stock matters, check it on the shops' sites with web search now.")
    return "\n".join(out)
