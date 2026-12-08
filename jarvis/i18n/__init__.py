"""Language packs.

Everything language-specific lives in jarvis/i18n/<code>.yaml: STT language + model,
TTS voice, UI/spoken strings, yes/no words for voice confirmation, the keywords that
mean "look at my screen", and the reply-language instruction for the LLM.
Adding a language = copying en.yaml to <code>.yaml and translating it.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_DIR = Path(__file__).resolve().parent


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[^\w\s']", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class LanguagePack:
    code: str
    name: str
    stt_language: str
    whisper_model: str
    edge_voice: str
    reply_instruction: str
    strings: dict = field(default_factory=dict)
    yes_words: list = field(default_factory=list)
    no_words: list = field(default_factory=list)
    screen_keywords: list = field(default_factory=list)

    def t(self, key: str, **kw) -> str:
        s = self.strings.get(key, key)
        return s.format(**kw) if kw else s

    def _has_any(self, text: str, words: list) -> bool:
        padded = f" {normalize(text)} "
        return any(f" {normalize(w)} " in padded for w in words)

    def mentions_screen(self, text: str) -> bool:
        return self._has_any(text, self.screen_keywords)

    def is_yes(self, text: str) -> bool:
        return self._has_any(text, self.yes_words) and not self.is_no(text)

    def is_no(self, text: str) -> bool:
        return self._has_any(text, self.no_words)


_TURKISH_CHARS = set("çğıöşüÇĞİÖŞÜ")
_TURKISH_WORDS = {"ne", "bu", "bir", "ve", "mi", "mı", "mu", "mü", "nasıl", "neden", "aç", "kapat", "şu", "ben",
                  "sen", "bana", "benim", "var", "yok", "değil", "evet", "hayır", "lütfen", "hava", "saat", "kaç"}


def guess_language(text: str, codes: list[str], default: str) -> str:
    """Cheap guess for typed text (spoken text gets Whisper's detection instead)."""
    if "tr" in codes:
        words = set(normalize(text).split())
        if any(c in _TURKISH_CHARS for c in text) or len(words & _TURKISH_WORDS) >= 2:
            return "tr"
    return default


def available_languages() -> list[str]:
    return sorted(p.stem for p in _DIR.glob("*.yaml"))


def load_language(code: str) -> LanguagePack:
    path = _DIR / f"{code}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"No language pack '{code}'. Available: {available_languages()}")
    data = yaml.safe_load(path.read_text("utf-8"))
    return LanguagePack(**data)
