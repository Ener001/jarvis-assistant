"""Speech plug-ins: wake word, STT and TTS engines behind small interfaces.

To add an engine, implement the protocol below and register it in the matching
factory (make_wake_detector / make_stt / make_tts).
"""
from __future__ import annotations

from typing import Protocol

import numpy as np


class WakeDetector(Protocol):
    def process(self, frame: np.ndarray) -> bool: ...   # 1280 int16 samples @16 kHz
    def reset(self) -> None: ...


class STT(Protocol):
    def load(self) -> None: ...
    def transcribe(self, audio: np.ndarray) -> str: ...  # int16 @16 kHz


class TTS(Protocol):
    async def synthesize(self, text: str) -> np.ndarray: ...  # int16 mono @24 kHz


def make_wake_detector(cfg) -> WakeDetector | None:
    if not cfg.wake_word.enabled:
        return None
    if cfg.wake_word.engine == "openwakeword":
        from .wake import OpenWakeWordDetector
        return OpenWakeWordDetector(cfg.wake_word.models, cfg.wake_word.threshold)
    raise ValueError(f"unknown wake word engine {cfg.wake_word.engine!r}")


def make_stt(cfg, lang, extra_langs=()) -> STT:
    if cfg.stt.engine == "faster_whisper":
        from .stt import WhisperSTT
        model = lang.whisper_model if cfg.stt.model == "auto" else cfg.stt.model
        languages = [lang.stt_language, *(x.stt_language for x in extra_langs)]
        if any(code != "en" for code in languages) and model.endswith(".en"):
            model = model[:-3]  # English-only checkpoints can't do other languages
        return WhisperSTT(model, cfg.stt.device, cfg.stt.compute_type, lang.stt_language,
                          hint=cfg.assistant_name, languages=languages)
    raise ValueError(f"unknown STT engine {cfg.stt.engine!r}")


FEMALE_VOICES = {"en": "en-US-AvaMultilingualNeural", "tr": "tr-TR-EmelNeural"}


def female_voices(cfg) -> dict:
    return {**FEMALE_VOICES, **dict(cfg.tts.get("female_voices") or {})}


def make_tts(cfg, lang, extra_langs=(), female: bool = False) -> TTS:
    """tts.voice applies to the main language; other languages use their language pack's voice.
    female=True: the female voice for every language (tts.female_voices)."""
    voices = dict(cfg.tts.get("voices") or {})          # per-language override, e.g. {tr: tr-TR-EmelNeural}
    if female:
        voices.update(female_voices(cfg))
    main_voice = lang.edge_voice if cfg.tts.voice == "auto" or female else cfg.tts.voice
    main_voice = voices.get(lang.stt_language, main_voice)
    if not extra_langs:
        return _tts_engine(cfg, lang, main_voice)
    from .tts import PerLanguageTTS
    engines = {lang.stt_language: _tts_engine(cfg, lang, main_voice)}
    for x in extra_langs:
        engines[x.stt_language] = _tts_engine(cfg, x, voices.get(x.stt_language, x.edge_voice))
    return PerLanguageTTS(engines, lang.stt_language)


def _tts_engine(cfg, lang, voice: str) -> TTS:
    if cfg.tts.engine == "edge":
        from .tts import EdgeTTS
        return EdgeTTS(voice, cfg.tts.rate)
    if cfg.tts.engine == "elevenlabs":
        from .tts import ElevenLabsTTS
        return ElevenLabsTTS(cfg.tts.elevenlabs.voice_id, cfg.tts.elevenlabs.model_id, lang.stt_language)
    raise ValueError(f"unknown TTS engine {cfg.tts.engine!r}")
