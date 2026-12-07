"""Local speech-to-text with faster-whisper (CTranslate2). Uses CUDA when available."""
from __future__ import annotations

import logging

import numpy as np

log = logging.getLogger(__name__)

# Whisper tends to "hear" these in silence or noise.
_HALLUCINATIONS = {"thank you.", "thanks for watching!", "thank you for watching.", "you", ".", "bye.",
                   "altyazı m.k.", "izlediğiniz için teşekkürler."}


class WhisperSTT:
    def __init__(self, model: str, device: str, compute_type: str, language: str, hint: str = "Jarvis"):
        self.model_name, self.device, self.compute_type = model, device, compute_type
        self.language, self.hint = language, hint
        self.model = None

    def load(self):
        from faster_whisper import WhisperModel

        device = self.device
        if device == "auto":
            try:
                import ctranslate2
                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"
        compute = self.compute_type
        if compute == "auto":
            compute = "float16" if device == "cuda" else "int8"
        try:
            self.model = WhisperModel(self.model_name, device=device, compute_type=compute)
            # CUDA libraries (cuBLAS/cuDNN) are only loaded on first inference, so warm up here
            list(self.model.transcribe(np.zeros(16000, np.float32), language=self.language, beam_size=1)[0])
        except Exception:
            if device == "cpu":
                raise
            log.warning("CUDA Whisper unavailable (install cuBLAS/cuDNN for GPU speed); using CPU")
            self.model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
            device = "cpu"
        log.info("Whisper '%s' loaded on %s", self.model_name, device)

    def transcribe(self, audio: np.ndarray) -> str:
        if self.model is None:
            self.load()
        if audio.size < 16000 * 0.3:
            return ""
        samples = audio.astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(
            samples, language=self.language, beam_size=1, vad_filter=True,
            condition_on_previous_text=False, initial_prompt=f"{self.hint}.",
        )
        parts = [s.text.strip() for s in segments if s.no_speech_prob < 0.7]
        text = " ".join(parts).strip()
        return "" if text.lower() in _HALLUCINATIONS else text
