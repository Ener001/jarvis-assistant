"""Words the user says that Whisper gets wrong, learned in voice training (data/vocab.json, never committed).

Per language:
  words - the user's own words (names, places, jargon): Whisper is biased towards them (hotwords)
  fixes - "what Whisper wrote" -> "what the user said", applied to transcripts as whole words
"""
from __future__ import annotations

import json
import logging
import re
import threading

from ..config import ROOT_DIR

log = logging.getLogger(__name__)
VOCAB_PATH = ROOT_DIR / "data" / "vocab.json"
_lock = threading.Lock()
_cache: dict | None = None


def load() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            try:
                _cache = json.loads(VOCAB_PATH.read_text(encoding="utf-8"))
            except FileNotFoundError:
                _cache = {}
            except Exception:
                log.warning("couldn't read %s", VOCAB_PATH, exc_info=True)
                _cache = {}
        return _cache


def save(data: dict):
    global _cache
    with _lock:
        VOCAB_PATH.parent.mkdir(exist_ok=True)
        VOCAB_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        _cache = data


def words(lang: str) -> list[str]:
    return list((load().get(lang) or {}).get("words") or [])


def hotwords(lang: str, extra: str = "") -> str | None:
    """Bias text for Whisper: the assistant's name and the user's words (kept short: a long list hurts)."""
    w = [extra] if extra else []
    w += words(lang)[:40]
    return " ".join(dict.fromkeys(x for x in w if x)) or None


def fix(text: str, lang: str) -> str:
    """Replace phrases Whisper is known to mishear for this user (whole words, case-insensitive)."""
    fixes = (load().get(lang) or {}).get("fixes") or {}
    for heard, said in sorted(fixes.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"(?<!\w){re.escape(heard)}(?!\w)", said, text, flags=re.IGNORECASE)
    return text


def learn(lang: str, new_words=(), new_fixes: dict | None = None):
    data = load()
    entry = data.setdefault(lang, {})
    entry["words"] = list(dict.fromkeys([*entry.get("words", []), *[w for w in new_words if w]]))
    entry["fixes"] = {**entry.get("fixes", {}), **(new_fixes or {})}
    save(data)
