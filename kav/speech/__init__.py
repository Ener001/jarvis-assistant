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
    """A trained wake-word model (.onnx), next to the Whisper check of the name. None = the name check alone."""
    if not cfg.wake_word.enabled or cfg.wake_word.engine == "whisper" or not cfg.wake_word.get("models"):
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


# the voices in the menu (Voice): "" = as config.yaml says; "own" = the cloned voice (tts.xtts); else an Edge voice.
# Multilingual Edge voices speak every language with the same voice; the others only their own (other languages then
# use the language pack's voice).
VOICE_CHOICES = [("", "As in config.yaml"), ("own", "Kav's own voice (cloned)"),
                 ("tr-TR-EmelNeural", "Emel (Turkish, female)"), ("tr-TR-AhmetNeural", "Ahmet (Turkish, male)"),
                 ("en-US-AvaMultilingualNeural", "Ava (multilingual, female)"),
                 ("en-US-EmmaMultilingualNeural", "Emma (multilingual, female)"),
                 ("en-US-AndrewMultilingualNeural", "Andrew (multilingual, male)"),
                 ("en-US-BrianMultilingualNeural", "Brian (multilingual, male)")]


def own_voice_ready(cfg) -> bool:
    """Is the cloned voice set up (its Python environment and the sample)?"""
    import os
    from ..config import ROOT_DIR
    x = dict(cfg.tts.get("xtts") or {})
    py = str(x.get("python") or "auto")
    if py == "auto":
        py = os.path.join(os.path.expanduser("~"), "venvs", "kavtts", "Scripts", "python.exe")
    return os.path.exists(py) and (ROOT_DIR / str(x.get("reference") or "data/voice/reference.wav")).exists()


def make_tts_choice(cfg, lang, extra_langs, choice: str, female: bool = False) -> TTS:
    """The voice picked in the menu, for every language Kav speaks."""
    if not choice:
        return make_tts(cfg, lang, extra_langs, female)
    from .tts import EdgeTTS, PerLanguageTTS, XttsTTS

    def one(pack):
        if choice == "own":
            x = dict(cfg.tts.get("xtts") or {})
            fb = (x.get("fallback_voices") or {}).get(pack.stt_language) or female_voices(cfg).get(pack.stt_language,
                                                                                                    pack.edge_voice)
            code = "zh-cn" if pack.stt_language == "zh" else pack.stt_language
            return XttsTTS(x, code, EdgeTTS(fb, cfg.tts.rate))
        if "Multilingual" in choice or choice.lower().startswith(pack.stt_language.lower() + "-"):
            return EdgeTTS(choice, cfg.tts.rate)
        return EdgeTTS(pack.edge_voice, cfg.tts.rate)
    if not extra_langs:
        return one(lang)
    engines = {lang.stt_language: one(lang)}
    for x in extra_langs:
        engines[x.stt_language] = one(x)
    return PerLanguageTTS(engines, lang.stt_language)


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
    if cfg.tts.engine == "xtts":
        from .tts import EdgeTTS, XttsTTS
        x = dict(cfg.tts.get("xtts") or {})
        fb = (x.get("fallback_voices") or {}).get(lang.stt_language) or female_voices(cfg).get(lang.stt_language, voice)
        return XttsTTS(x, "zh-cn" if lang.stt_language == "zh" else lang.stt_language, EdgeTTS(fb, cfg.tts.rate))
    if cfg.tts.engine == "elevenlabs":
        from .tts import ElevenLabsTTS
        return ElevenLabsTTS(cfg.tts.elevenlabs.voice_id, cfg.tts.elevenlabs.model_id, lang.stt_language)
    raise ValueError(f"unknown TTS engine {cfg.tts.engine!r}")
