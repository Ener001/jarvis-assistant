"""Text-to-speech engines. Both return int16 mono PCM at 24 kHz."""
from __future__ import annotations

import os

import numpy as np

RATE = 24000


class PerLanguageTTS:
    """Several TTS engines, one per language; set .language before speaking."""

    def __init__(self, engines: dict, language: str):
        self.engines, self.language = engines, language

    async def synthesize(self, text: str) -> np.ndarray:
        engine = self.engines.get(self.language) or next(iter(self.engines.values()))
        return await engine.synthesize(text)


class EdgeTTS:
    """Microsoft Edge neural voices: free, natural, needs internet. `edge-tts --list-voices` lists them."""

    def __init__(self, voice: str, rate: str = "+0%"):
        self.voice, self.rate = voice, rate

    async def synthesize(self, text: str) -> np.ndarray:
        import edge_tts
        import miniaudio

        mp3 = bytearray()
        async for chunk in edge_tts.Communicate(text, self.voice, rate=self.rate).stream():
            if chunk["type"] == "audio":
                mp3 += chunk["data"]
        if not mp3:
            return np.zeros(0, np.int16)
        decoded = miniaudio.decode(bytes(mp3), output_format=miniaudio.SampleFormat.SIGNED16,
                                   nchannels=1, sample_rate=RATE)
        return np.frombuffer(decoded.samples, dtype=np.int16)


class ElevenLabsTTS:
    """ElevenLabs REST API, raw 24 kHz PCM output (no decoding needed)."""

    def __init__(self, voice_id: str, model_id: str, language: str):
        self.voice_id, self.model_id, self.language = voice_id, model_id, language
        self.key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not self.key:
            raise RuntimeError("ELEVENLABS_API_KEY is not set")

    async def synthesize(self, text: str) -> np.ndarray:
        import httpx

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}?output_format=pcm_24000"
        body = {"text": text, "model_id": self.model_id, "language_code": self.language}
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(url, json=body, headers={"xi-api-key": self.key})
            r.raise_for_status()
            return np.frombuffer(r.content, dtype=np.int16)
