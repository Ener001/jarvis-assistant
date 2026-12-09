"""Active screen watching: while it's on, the screen is looked at every second or so and every view that
differs from the last one is kept (a few at most). When you then talk to the assistant, the views since
its last answer go along with your request, oldest first, so it sees what you scrolled or clicked through,
not just one screenshot. Nothing is saved to disk or sent anywhere until you talk to it.
"""
from __future__ import annotations

import collections
import logging
import threading
import time

import numpy as np

from . import screen

log = logging.getLogger(__name__)


class ScreenWatcher:
    def __init__(self, every_s: float = 1.2, keep: int = 6, max_long_edge: int = 1280, jpeg_quality: int = 80,
                 change: float = 0.04):
        self.every_s, self.max_long_edge, self.jpeg_quality, self.change = every_s, max_long_edge, jpeg_quality, change
        self.frames: collections.deque = collections.deque(maxlen=keep)   # (time, Capture)
        self._last_small: np.ndarray | None = None
        self._last_taken = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="screen-watch", daemon=True)
        self._thread.start()
        log.info("screen watching on")

    def stop(self):
        self._stop.set()
        with self._lock:
            self.frames.clear()
        self._last_small = None
        log.info("screen watching off")

    def take(self, since: float = 0.0, most: int = 4) -> list:
        """Views kept after `since` (oldest first), at most `most` (spread over the whole span)."""
        with self._lock:
            got = [(t, c) for t, c in self.frames if t > since]
        if len(got) > most:
            idx = np.linspace(0, len(got) - 1, most).round().astype(int)
            got = [got[i] for i in sorted(set(idx))]
        return got

    def _run(self):
        while not self._stop.wait(self.every_s):
            try:
                cap = screen.capture("full_screen", None, self.max_long_edge, self.jpeg_quality)
                small = self._thumb(cap)
                if self._last_small is not None and small.shape == self._last_small.shape:
                    diff = float(np.mean(np.abs(small - self._last_small))) / 255.0
                    if diff < self.change:
                        continue
                self._last_small = small
                with self._lock:
                    self.frames.append((time.time(), cap))
            except Exception:
                log.debug("screen watch capture failed", exc_info=True)

    @staticmethod
    def _thumb(cap) -> np.ndarray:
        import base64
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(base64.standard_b64decode(cap.data_b64))).convert("L").resize((96, 54))
        return np.asarray(img, dtype=np.float32)
