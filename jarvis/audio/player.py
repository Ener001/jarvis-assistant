"""Gapless, interruptible PCM playback (24 kHz mono int16) with a level meter for the orb."""
from __future__ import annotations

import asyncio
import collections
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

RATE = 24000


class Player:
    def __init__(self, device=None, on_level: Callable[[float], None] | None = None):
        self._chunks: collections.deque[np.ndarray] = collections.deque()
        self._pos = 0
        self._lock = threading.Lock()
        self._on_level = on_level
        self._last_emit = 0.0
        self._stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=960,
                                       device=device, callback=self._callback)
        self._stream.start()

    def enqueue(self, pcm: np.ndarray):
        if pcm.size:
            with self._lock:
                self._chunks.append(pcm.astype(np.int16, copy=False))

    def stop(self):
        with self._lock:
            self._chunks.clear()
            self._pos = 0

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(self._chunks)

    async def wait_done(self):
        while self.busy:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.12)  # let the device buffer drain

    def close(self):
        self._stream.stop()
        self._stream.close()

    def _callback(self, outdata, frames, time_info, status):
        out = outdata[:, 0]
        filled = 0
        with self._lock:
            while filled < frames and self._chunks:
                chunk = self._chunks[0]
                take = min(frames - filled, len(chunk) - self._pos)
                out[filled:filled + take] = chunk[self._pos:self._pos + take]
                filled += take
                self._pos += take
                if self._pos >= len(chunk):
                    self._chunks.popleft()
                    self._pos = 0
        out[filled:] = 0
        now = time.monotonic()
        if self._on_level and now - self._last_emit > 0.04:
            self._last_emit = now
            lvl = float(np.sqrt(np.mean(out.astype(np.float32) ** 2))) / 5000.0 if filled else 0.0
            self._on_level(min(1.0, lvl))


def earcon(kind: str = "start") -> np.ndarray:
    """Short two-tone chime, generated so there are no asset files to ship."""
    tones = {"start": (660, 990), "stop": (880, 587), "error": (300, 220)}[kind]
    parts = []
    for f in tones:
        t = np.arange(int(RATE * 0.07)) / RATE
        env = np.minimum(1, np.minimum(t / 0.008, (t[-1] - t) / 0.03))
        parts.append(0.18 * np.sin(2 * np.pi * f * t) * env)
    return (np.concatenate(parts) * 32767).astype(np.int16)
