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


_FOLD = str.maketrans({"â": "a", "á": "a", "à": "a", "ä": "a", "ı": "i", "î": "i", "ö": "o", "ü": "u", "û": "u",
                       "ş": "s", "ğ": "k", "ç": "k", "c": "k", "g": "k", "q": "k", "j": "k", "w": "v", "f": "v",
                       "b": "v", "z": "s", "y": "i", "x": "ks"})
GREETINGS = ("hey", "hei", "hay", "hej", "ey", "ay", "hi", "he", "a")
JARVIS = ["jarvis", "carvis", "çarvis", "jarviz", "jervis", "javis", "charvis", "garvis"]


def fold(word: str) -> str:
    """How a word sounds, roughly: the letters Whisper mixes up for these names count as one ('kaf', 'cav',
    'kaw', 'gav' -> 'kav'; 'carvis', 'çarviz' -> 'karvis')."""
    w = word.replace("ch", "k").replace("sh", "s").translate(_FOLD)
    return "".join(ch for i, ch in enumerate(w) if i == 0 or ch != w[i - 1])      # 'kaav' -> 'kav'


def _like(w: str, targets: list[str]) -> bool:
    fw = fold(w)
    for t in targets:
        if fw == t:
            return True
        # close spellings of longer names, but with the same first sound ('abis' is not 'javis')
        if len(t) > 3 and fw[:1] == t[:1] and difflib.SequenceMatcher(None, fw, t).ratio() >= 0.8:
            return True
    return False


_JARVISH = {fold(normalize(n)) for n in JARVIS}


def find_name(text: str, names: list[str]) -> tuple[bool, str]:
    """Return (name_found, words_after_the_name)."""
    words = normalize(text).replace("'", " ").split()
    targets = list(dict.fromkeys(fold(normalize(n)) for n in names if normalize(n)))
    for i, w in enumerate(words):
        hit = _like(w, targets)
        if not hit:
            for pre in GREETINGS:            # "Heykav": Whisper glued the greeting to a short name
                if len(pre) > 1 and w.startswith(pre) and _like(w[len(pre):], targets):
                    hit = True
                    break
        if not hit and i + 1 < len(words) and _like(w + words[i + 1], targets):   # "kar vis", "ka v"
            hit, i = True, i + 1
        if hit:
            greeted = (i > 0 and words[i - 1] in GREETINGS) or any(w.startswith(p) and len(p) > 1 for p in GREETINGS
                                                                    if not _like(w, targets))
            # the name has to be what's said first: the first word, right after a greeting, or (almost) all of
            # it; a name in the middle of a sentence to someone else is another word ("güzel kafa istiyorum")
            if not (i == 0 or greeted or len(words) <= 3):
                continue
            # the old "Jarvis" spellings only with a greeting (or exactly "jarvis"): Whisper hears them in
            # ordinary speech ("şarj jervis var", "garvis teklü")
            if fold(w) in _JARVISH or any(_like(w, [j]) for j in _JARVISH):
                if not (greeted or (normalize(w) == "jarvis" and len(words) <= 3)):
                    continue
            rest = words[i + 1:]
            while rest and rest[0] in _FILLER:
                rest = rest[1:]
            return True, " ".join(rest)
    return False, ""


class VoiceWake:
    def __init__(self, voiceprint, model: str, language: str, names: list[str],
                 on_wake: Callable[[str | None, np.ndarray], None]):
        self.vp, self.model_name, self.language = voiceprint, model, language
        self.names = list(dict.fromkeys([*names, *voiceprint.wake_aliases, *JARVIS]))   # "Hey Jarvis" always works
        self.on_wake = on_wake
        self.model = None
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=3)

    def load(self):
        from faster_whisper import WhisperModel

        from .stt import cuda_libs
        self.model = None
        try:
            import ctranslate2
            # the GPU answers in ~0.1 s instead of ~1 s; only with cuBLAS installed (without it this can hang)
            if cuda_libs() and ctranslate2.get_cuda_device_count() > 0:
                self.model = WhisperModel(self.model_name, device="cuda", compute_type="float16")
                list(self.model.transcribe(np.zeros(16000, np.float32), language=self.language, beam_size=1)[0])
        except Exception:
            log.info("voice wake: GPU not usable, using the CPU")
            self.model = None
        if self.model is None:
            self.model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        threading.Thread(target=self._run, name="voice-wake", daemon=True).start()
        log.info("Voice wake ready (%s), names: %s", self.model_name, self.names)

    def submit(self, audio: np.ndarray, check_voice: bool = True):
        """Called from the audio thread; drops bursts if we're behind. check_voice=False: the phone's mic
        (already paired), where the voice profile recorded with the PC's mic doesn't fit."""
        try:
            self._q.put_nowait((audio, check_voice))
        except queue.Full:
            pass

    def transcribe(self, audio: np.ndarray) -> str:
        pad = np.zeros(int(16000 * 0.3), np.float32)        # Whisper drops words at the very edge of a short clip
        samples = np.concatenate([pad, audio.astype(np.float32) / 32768.0, pad])
        short = len(audio) < 16000 * 2.5
        segs, _ = self.model.transcribe(samples, language=self.language, beam_size=3 if short else 1,
                                        vad_filter=False, condition_on_previous_text=False,
                                        # bias towards the name; an initial_prompt of "Hey Jarvis." would make
                                        # Whisper skip those words when they're actually said
                                        hotwords=" ".join(self.names))
        return " ".join(s.text.strip() for s in segs).strip()

    def _run(self):
        while True:
            audio, check_voice = self._q.get()
            try:
                score = self.vp.score(audio) if check_voice else 1.0
                if score < self.vp.threshold:
                    guest = getattr(self, "on_guest", None)
                    # others talking in the room: only short bursts ("Hey Kav, ...") and not too often, so Whisper
                    # doesn't run on every conversation around the PC
                    import time as _t
                    # a guest only when the voice is clearly someone else's: a borderline score may be the owner
                    # (a cold, a far mic) and is ignored as before, never treated as a guest or as the owner
                    if (guest is None or score >= self.vp.threshold - 0.12 or len(audio) > 16000 * 4
                            or _t.monotonic() - getattr(self, "_guest_t", 0) < 2):
                        log.debug("burst ignored: speaker score %.2f", score)
                        continue
                    self._guest_t = _t.monotonic()
                    text = self.transcribe(audio)
                    found, rest = find_name(text, self.names)
                    if found:
                        log.info("the name from another voice (speaker %.2f): guest", score)
                        guest(rest if len(rest.split()) >= 2 else None, audio)
                    continue
                text = self.transcribe(audio)
                found, rest = find_name(text, self.names)
                if found:                                   # only a wake is logged with its words: what's said
                    log.info("voice burst (speaker %.2f): %r -> wake", score, text)   # around the PC stays out
                else:
                    log.debug("voice burst (speaker %.2f): no name", score)
                if found:
                    self.on_wake(rest if len(rest.split()) >= 2 else None, audio)
            except Exception:
                log.exception("voice wake check failed")
