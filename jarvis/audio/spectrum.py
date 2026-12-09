"""Live frequency spectrum (FFT bands) of the microphone and of Jarvis's voice, for the HUD.

The audio callbacks call feed(); the HUD reads latest() at its own frame rate (in-process memory, no polling of
anything external). Cheap: one 1024-point rFFT every ~40 ms per source.
"""
from __future__ import annotations

import time

import numpy as np

N_BANDS = 28
_latest = {"mic": (np.zeros(N_BANDS, np.float32), 0.0), "out": (np.zeros(N_BANDS, np.float32), 0.0)}
_last_feed = {"mic": 0.0, "out": 0.0}
_edges_cache: dict[int, np.ndarray] = {}


def _edges(rate: int) -> np.ndarray:
    if rate not in _edges_cache:
        freqs = np.fft.rfftfreq(1024, 1 / rate)
        hz = np.geomspace(80, min(8000, rate / 2 - 1), N_BANDS + 1)          # log-spaced, speech range
        _edges_cache[rate] = np.searchsorted(freqs, hz)
    return _edges_cache[rate]


def feed(source: str, samples: np.ndarray, rate: int):
    now = time.monotonic()
    if now - _last_feed[source] < 0.04 or samples is None or len(samples) == 0:
        return
    _last_feed[source] = now
    x = samples[-1024:].astype(np.float32) / 32768.0
    if len(x) < 1024:
        x = np.pad(x, (1024 - len(x), 0))
    mag = np.abs(np.fft.rfft(x * np.hanning(1024)))
    e = _edges(rate)
    bands = np.array([mag[e[i]:max(e[i + 1], e[i] + 1)].mean() for i in range(N_BANDS)], np.float32)
    bands = np.clip((20 * np.log10(bands + 1e-6) + 60) / 50, 0, 1)            # ~ -60..-10 dB -> 0..1
    _latest[source] = (bands, now)


def latest(source: str) -> np.ndarray:
    """Most recent bands (0..1); fades to zero when the source has been silent for a moment."""
    bands, t = _latest[source]
    age = time.monotonic() - t
    return bands * max(0.0, 1.0 - age * 4) if age > 0.15 else bands
