"""Kav's long-term memory: facts the user told it to remember (preferences, people, plans), and a knowledge base of
topics it researched ('learn about X'). Facts and the list of known topics go into every conversation's prompt;
a topic's full notes are read on demand.

data/memory.json      - [{id, text, tags, at}]
data/knowledge/*.md   - one file per researched topic (written by background research)
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time

from .config import ROOT_DIR

log = logging.getLogger(__name__)

PATH = ROOT_DIR / "data" / "memory.json"
KNOW = ROOT_DIR / "data" / "knowledge"
MAX_FACTS_IN_PROMPT = 60
_lock = threading.Lock()


def facts() -> list[dict]:
    with _lock:
        try:
            return json.loads(PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except Exception:
            log.exception("couldn't read %s", PATH)
            return []


def _save(data: list[dict]):
    PATH.parent.mkdir(exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PATH)


def remember(text: str, tags: list[str] | None = None) -> dict:
    text = " ".join(text.split())[:400]
    with _lock:
        try:
            data = json.loads(PATH.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            data = []
        for f in data:                                  # same fact again: refresh instead of duplicating
            if f["text"].casefold() == text.casefold():
                f["at"] = time.strftime("%Y-%m-%d")
                _save(data)
                return f
        f = {"id": secrets.token_hex(3), "text": text, "tags": [t.lower() for t in (tags or [])][:6],
             "at": time.strftime("%Y-%m-%d")}
        data.append(f)
        _save(data)
    return f


def forget(fid_or_words: str) -> list[dict]:
    key = fid_or_words.strip().casefold()
    with _lock:
        try:
            data = json.loads(PATH.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return []
        gone = [f for f in data if f["id"] == key or (len(key) > 3 and key in f["text"].casefold())]
        if gone:
            _save([f for f in data if f not in gone])
    return gone


def search(query: str) -> list[dict]:
    words = [w for w in re.findall(r"\w+", query.casefold()) if len(w) > 2]
    scored = []
    for f in facts():
        hay = (f["text"] + " " + " ".join(f.get("tags", []))).casefold()
        s = sum(1 for w in words if w in hay)
        if s or not words:
            scored.append((s, f))
    scored.sort(key=lambda x: -x[0])
    return [f for _, f in scored[:20]]


# ---------------------------------------------------------------- knowledge base
def slug(title: str) -> str:
    return re.sub(r"[^\w\-]+", "-", title.casefold(), flags=re.UNICODE).strip("-")[:60] or "topic"


def save_topic(title: str, body: str, sources_note: str = "") -> str:
    KNOW.mkdir(parents=True, exist_ok=True)
    p = KNOW / f"{slug(title)}.md"
    head = f"# {title}\n\n_Researched {time.strftime('%Y-%m-%d %H:%M')}{(' · ' + sources_note) if sources_note else ''}_\n\n"
    if p.exists():                                       # researched before: keep the old notes below
        old = p.read_text(encoding="utf-8")
        body = body.rstrip() + "\n\n---\n\n## Earlier notes\n\n" + old.split("\n", 2)[-1][:20000]
    p.write_text(head + body.strip() + "\n", encoding="utf-8")
    return p.name


def topics() -> list[tuple[str, str, str]]:
    """[(slug, title, date)] newest first."""
    out = []
    if KNOW.exists():
        for p in sorted(KNOW.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
            first = p.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip()
            out.append((p.stem, first or p.stem, time.strftime("%Y-%m-%d", time.localtime(p.stat().st_mtime))))
    return out


def read_topic(name: str) -> tuple[str, str] | None:
    key = slug(name)
    if not KNOW.exists():
        return None
    for p in KNOW.glob("*.md"):
        if p.stem == key:
            return p.stem, p.read_text(encoding="utf-8")
    words = [w for w in re.findall(r"\w+", name.casefold()) if len(w) > 2]
    best = None
    for p in KNOW.glob("*.md"):
        text = p.read_text(encoding="utf-8")
        s = sum(3 for w in words if w in p.stem) + sum(1 for w in words if w in text[:4000].casefold())
        if s and (best is None or s > best[0]):
            best = (s, p.stem, text)
    return (best[1], best[2]) if best else None


def prompt() -> str:
    """Added to the system prompt: what Kav knows about the user, and which topics it has notes on."""
    parts = []
    fs = facts()[-MAX_FACTS_IN_PROMPT:]
    if fs:
        parts.append("\n\n# What you remember about the user (they told you; use it naturally, don't recite it)\n"
                     + "\n".join(f"- {f['text']}" for f in fs))
    ts = topics()[:25]
    if ts:
        parts.append("\n\n# Topics you researched before (read the notes with `knowledge` before answering about "
                     "them)\n" + "\n".join(f"- {t} ({d})" for _, t, d in ts))
    return "".join(parts)
