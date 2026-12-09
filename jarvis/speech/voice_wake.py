"""Wake on the owner's voice saying the assistant's name.

The audio router hands over every short burst of speech it hears while idle. A burst is
accepted only if (1) the speaker matches the voice profile and (2) a small Whisper model
hears the name ("Jarvis", or one of the variants recorded during enrollment) in it.
Whisper copes with accents far better than the stock openWakeWord model, and anything
said after the name ("Hey Jarvis, open Spotify") is passed on as the request.
"""
from __future__ import annotations

import difflib
import logging
import queue
import threading
from typing import Callable

import numpy as np

from ..i18n import normalize

log = logging.getLogger(__name__)
_FILLER = {"hey", "hi", "ok", "okay", "yo", "hello", "so", "and", "please", "jarvis"}


def find_name(text: str, names: list[str]) -> tuple[bool, str]:
    """Return (name_found, words_after_the_name)."""
    words = normalize(text).replace("'", " ").split()
    targets = [normalize(n) for n in names]
    for i, w in enumerate(words):
        for pre in ("hey", "hei", "hay", "ey"):        # "Heykav": Whisper glued the greeting to a short name
            if w.startswith(pre) and w[len(pre):] in targets:
                w = w[len(pre):]
                break
        if w in targets or any(difflib.SequenceMatcher(None, w, t).ratio() >= 0.8 for t in targets if len(t) > 3):
            rest = words[i + 1:]
            while rest and rest[0] in _FILLER:
                rest = rest[1:]
            return True, " ".join(rest)
    return False, ""


class VoiceWake:
    def __init__(self, voiceprint, model: str, language: str, names: list[str],
                 on_wake: Callable[[str | None, np.ndarray], None]):
        self.vp, self.model_name, self.language = voiceprint, model, language
        self.names = list(dict.fromkeys([*names, *voiceprint.wake_aliases]))
        self.on_wake = on_wake
        self.model = None
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=3)

    def load(self):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        threading.Thread(target=self._run, name="voice-wake", daemon=True).start()
        log.info("Voice wake ready (%s), names: %s", self.model_name, self.names)

    def submit(self, audio: np.ndarray):
        """Called from the audio thread; drops bursts if we're behind."""
        try:
            self._q.put_nowait(audio)
        except queue.Full:
            pass

    def transcribe(self, audio: np.ndarray) -> str:
        segs, _ = self.model.transcribe(audio.astype(np.float32) / 32768.0, language=self.language, beam_size=1,
                                        vad_filter=False, condition_on_previous_text=False,
                                        # bias towards the name; an initial_prompt of "Hey Jarvis." would make
                                        # Whisper skip those words when they're actually said
                                        hotwords=" ".join(self.names))
        return " ".join(s.text.strip() for s in segs).strip()

    def _run(self):
        while True:
            audio = self._q.get()
            try:
                score = self.vp.score(audio)
                if score < self.vp.threshold:
                    log.debug("burst ignored: speaker score %.2f", score)
                    continue
                text = self.transcribe(audio)
                found, rest = find_name(text, self.names)
                log.info("voice burst (speaker %.2f): %r -> wake=%s", score, text, found)
                if found:
                    self.on_wake(rest if len(rest.split()) >= 2 else None, audio)
            except Exception:
                log.exception("voice wake check failed")
