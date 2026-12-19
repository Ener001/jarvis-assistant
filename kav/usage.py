"""What Kav's answers cost: one line per request to Claude in data/usage.jsonl (only numbers, no content)."""
from __future__ import annotations

import json
import logging
import re
import threading
import time

from .config import LOG_DIR, ROOT_DIR

log = logging.getLogger(__name__)
FILE = ROOT_DIR / "data" / "usage.jsonl"
_lock = threading.Lock()
_OLD = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d).*? tokens: in (\S+), cached (\S+) \(\+(\S+) written\), out (\S+) · "
                  r".*\[(\S+)\]")


def _n(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def record(kind: str, model: str, usage, cost: float = 0.0):
    """kind: chat | research | mission | subscription (no API cost). usage: the API's object or a dict."""
    get = usage.get if isinstance(usage, dict) else lambda k: getattr(usage, k, 0)
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "model": model, "in": _n(get("input_tokens")),
           "cached": _n(get("cache_read_input_tokens")), "written": _n(get("cache_creation_input_tokens")),
           "out": _n(get("output_tokens")), "cost": round(float(cost), 6)}
    try:
        with _lock:
            import_logs()
            with FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
    except OSError as e:
        log.warning("couldn't write the usage log: %s", e)


def import_logs():
    """First time only: what the normal log still knows about earlier requests."""
    if FILE.exists():
        return
    FILE.parent.mkdir(exist_ok=True)
    from types import SimpleNamespace
    from .llm.claude import estimate_cost
    rows = []
    for p in LOG_DIR.glob("kav.log*"):
        for line in p.read_text("utf-8", errors="replace").splitlines():
            m = _OLD.match(line)
            if m:
                n_in, cached, written, out = (_n(m[i]) for i in (3, 4, 5, 6))
                cost = estimate_cost(m[7], SimpleNamespace(input_tokens=n_in, output_tokens=out, cache_read_input_tokens=cached,
                                                           cache_creation_input_tokens=written))     # at today's prices
                rows.append({"ts": f"{m[1]}T{m[2]}", "kind": "chat", "model": m[7], "in": n_in, "cached": cached,
                             "written": written, "out": out, "cost": round(cost, 6)})
    rows.sort(key=lambda r: r["ts"])
    FILE.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
