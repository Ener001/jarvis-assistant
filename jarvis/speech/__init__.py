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


def make_stt(cfg, lang) -> STT:
    if cfg.stt.engine == "faster_whisper":
        from .stt import WhisperSTT
        model = lang.whisper_model if cfg.stt.model == "auto" else cfg.stt.model
        if lang.stt_language != "en" and model.endswith(".en"):
            model = model[:-3]  # English-only checkpoints can't do other languages
        return WhisperSTT(model, cfg.stt.device, cfg.stt.compute_type, lang.stt_language)
    raise ValueError(f"unknown STT engine {cfg.stt.engine!r}")


def make_tts(cfg, lang) -> TTS:
    voice = lang.edge_voice if cfg.tts.voice == "auto" else cfg.tts.voice
    if cfg.tts.engine == "edge":
        from .tts import EdgeTTS
        return EdgeTTS(voice, cfg.tts.rate)
    if cfg.tts.engine == "elevenlabs":
        from .tts import ElevenLabsTTS
        return ElevenLabsTTS(cfg.tts.elevenlabs.voice_id, cfg.tts.elevenlabs.model_id, lang.stt_language)
    raise ValueError(f"unknown TTS engine {cfg.tts.engine!r}")
