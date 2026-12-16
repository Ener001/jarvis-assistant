"""Gapless, interruptible PCM playback (24 kHz mono int16) with a level meter for the orb.

During a phone call `remote` is set: audio is handed to it (sent to the phone) instead of
the speakers, and `busy` follows the audio's duration on the phone's clock.
"""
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
        self.remote = None              # object with .send_audio(bytes) and .stop_audio()
        self.muted = False              # silent mode: nothing plays on the PC (phone calls still get audio)
        self._remote_end = 0.0          # monotonic time the phone finishes playing
        self._stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=960,
                                       device=device, callback=self._callback)
        self._stream.start()

    def enqueue(self, pcm: np.ndarray):
        remote = self.remote
        if remote is not None and pcm.size:
            pcm = pcm.astype(np.int16, copy=False)
            with self._lock:
                start = max(time.monotonic(), self._remote_end)
                self._remote_end = start + len(pcm) / RATE
            remote.send_audio(pcm.tobytes())
            return
        if pcm.size and not self.muted:
            with self._lock:
                self._chunks.append(pcm.astype(np.int16, copy=False))

    def stop(self):
        with self._lock:
            self._chunks.clear()
            self._pos = 0
            was_remote = self._remote_end > time.monotonic()
            self._remote_end = 0.0
        if was_remote and self.remote is not None:
            self.remote.stop_audio()

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(self._chunks) or self._remote_end > time.monotonic()

    async def wait_done(self):
        while self.busy:
            await asyncio.sleep(0.05)
        # let the device buffer drain (longer for a phone: network + its audio buffer)
        await asyncio.sleep(0.4 if self.remote is not None else 0.12)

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
        if filled:
            from .spectrum import feed
            feed("out", out[:filled], RATE)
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
