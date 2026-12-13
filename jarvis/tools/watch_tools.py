"""price_watch: tell me when a product gets cheaper or comes back in stock (see jarvis/watch.py)."""
from __future__ import annotations

import time

from . import ToolError, registry


@registry.tool(
    "price_watch",
    "Watch a product's price / stock and tell the user when it changes ('bu kulaklık 150 euronun altına düşünce "
    "haber ver', 'PS5 stoğa girince söyle', 'şu ayakkabının fiyatını takip et'). add needs the product PAGE url: if "
    "the user only names a product, first find its page at the shop they want (web search; ask which shop if it "
    "matters) and pass that url. want: 'below' (with target_price), 'in_stock', or 'drop' (any real drop). add "
    "reads the page once and returns the current price. list / remove (id or words of the name) / check (now; id "
    "or 'all') / history. Kav never buys anything: when it alerts, the user decides.",
    {"action": {"type": "string", "enum": ["add", "list", "remove", "check", "history"]},
     "url": {"type": "string"}, "name": {"type": "string", "description": "short product name"},
     "target_price": {"type": "number"}, "want": {"type": "string", "enum": ["below", "in_stock", "drop"]},
     "id": {"type": "string", "description": "remove / check / history: id or words of the name"}},
    ["action"])
async def price_watch(ctx, action: str, url: str = "", name: str = "", target_price: float | None = None,
                      want: str = "", id: str = ""):
    from .. import watch
    orch = ctx.extra.get("orch")
    tr = getattr(getattr(orch, "lang", None), "stt_language", "en") == "tr"
    if action == "add":
        if not url.startswith(("http://", "https://")):
            raise ToolError("Give the product page url (find it with web search first).")
        want = want or ("below" if target_price is not None else "drop")
        if want == "below" and target_price is None:
            raise ToolError("want=below needs target_price.")
        w = watch.add(url, name, target_price, want)
        from ..llm.quick import backend_of
        try:
            got = await watch.read(url, ctx.cfg, backend_of(orch))
        except Exception as e:
            got = {"error": str(e)[:160]}
        alert = watch.evaluate(w, got, tr)
        w["checked"] = time.time()
        items = watch.load()
        watch.save([w if x["id"] == w["id"] else x for x in items])
        cond = {"below": f"at or below {target_price} {w.get('currency') or ''}".strip(),
                "in_stock": "back in stock", "drop": "any real price drop"}[want]
        now = (f"Now: {watch.fmt(w['price'], w['currency'])}, "
               f"{'in stock' if w['in_stock'] else 'out of stock' if w['in_stock'] is False else 'stock unknown'}."
               if not got.get("error") else f"Couldn't read it yet: {got['error']}. It keeps trying; if the shop "
               "keeps refusing, suggest another shop's page.")
        return (f"Watching '{w['name']}' (id {w['id']}) for: {cond}. {now}"
                + (f" ALREADY MET: {alert}" if alert else "") + " Checked about every hour; alerts go to the phone.")
    items = watch.load()
    if action == "list":
        if not items:
            return "No watches."
        return "\n".join(f"- {w['id']}: {w['name']} — {watch.fmt(w['price'], w['currency'])}"
                         f"{', out of stock' if w['in_stock'] is False else ''}; wants "
                         f"{'≤ ' + str(w['target']) if w['want'] == 'below' else w['want']}"
                         f"{' (error: ' + w['error'] + ')' if w.get('error') else ''}" for w in items)
    if action == "remove":
        w = watch.find(items, id or name)
        if w is None:
            raise ToolError("No such watch. Use list.")
        watch.save([x for x in items if x["id"] != w["id"]])
        return f"Stopped watching {w['name']}."
    if action == "history":
        w = watch.find(items, id or name)
        if w is None:
            raise ToolError("No such watch. Use list.")
        return f"{w['name']} ({w['url']}):\n" + ("\n".join(f"{d}: {watch.fmt(p, w['currency'])}" for d, p in w["history"])
                                                 or "no prices yet")
    if action == "check":
        sel = items if not id or id == "all" else [w for w in [watch.find(items, id)] if w]
        if not sel:
            raise ToolError("No such watch.")
        out = []
        for w in sel[:10]:
            wt = watch.Watcher(orch)
            alert = await wt.check(w, tr)
            out.append(f"{w['name']}: {watch.fmt(w['price'], w['currency'])}"
                       f"{', out of stock' if w['in_stock'] is False else ''}"
                       f"{' (' + w['error'] + ')' if w.get('error') else ''}" + (f" → {alert}" if alert else ""))
        fresh = {w["id"]: w for w in sel}
        watch.save([fresh.get(w["id"], w) for w in watch.load()])
        return "\n".join(out)
    raise ToolError(f"Unknown action {action}")
