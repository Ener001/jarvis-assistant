"""The dashboard's numbers, from Kav's own logs on this PC (logs/actions.jsonl and data/usage.jsonl)."""
from __future__ import annotations

import collections
import datetime as dt
import json
from pathlib import Path

from . import usage
from .config import LOG_DIR

ACTIONS = LOG_DIR / "actions.jsonl"
NOT_DONE = ("denied", "blocked", "blocked (typed)", "guest_refused")


def _rows(path: Path, since: str):
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue                               # a line cut off by a crash
                if isinstance(r, dict) and str(r.get("ts", "")) >= since:
                    yield r
    except OSError:
        return


def load(days: int = 7, today: dt.date | None = None, actions: Path | None = None, costs: Path | None = None) -> dict:
    """The last `days` days including today: one entry per day (also the empty ones), top tools, latest problems."""
    today = today or dt.date.today()
    dates = [(today - dt.timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    by_day = {d: {"date": d, "cost": 0.0, "requests": 0, "actions": 0, "failed": 0} for d in dates}
    tools, models, problems = collections.Counter(), collections.Counter(), []
    for r in _rows(costs or usage.FILE, dates[0]):
        day = by_day.get(r["ts"][:10])
        if day is None:
            continue
        cost = float(r.get("cost") or 0)
        day["cost"] += cost
        day["requests"] += 1
        models[str(r.get("model") or "?")] += cost
    for r in _rows(actions or ACTIONS, dates[0]):
        day = by_day.get(r["ts"][:10])
        if day is None or not r.get("tool"):
            continue
        if r.get("decision") in NOT_DONE:
            continue
        day["actions"] += 1
        tools[str(r["tool"])] += 1
        if r.get("error"):
            day["failed"] += 1
            problems.append({"ts": r["ts"], "tool": str(r["tool"]), "error": " ".join(str(r["error"]).split())[:160]})
    rows = list(by_day.values())
    return {"days": rows, "tools": tools.most_common(8), "models": [(m, c) for m, c in models.most_common() if c > 0],
            "problems": problems[-8:][::-1], **{k: sum(d[k] for d in rows) for k in ("cost", "requests", "actions", "failed")}}


def money(v: float) -> str:
    return "$0" if v == 0 else f"${v:.3f}" if v < 0.1 else f"${v:,.2f}"
