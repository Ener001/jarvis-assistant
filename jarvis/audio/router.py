"""Microphone capture + audio routing.

One always-open 16 kHz mono input stream. Frames (80 ms = 1280 samples, the size
openWakeWord expects) are handed to a worker thread, which — depending on the mode —
feeds the wake-word detector or the utterance recorder. Nothing heavy runs in the
PortAudio callback itself.
"""
from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)

RATE = 16000
FRAME = 1280            # 80 ms
FRAME_MS = FRAME * 1000 // RATE


def rms(frame: np.ndarray) -> float:
    return float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)) + 1e-9)


class UtteranceRecorder:
    """Energy-based endpointing with an adaptive noise floor.

    Good enough to decide *when to stop recording*; Whisper's own VAD filter
    cleans up what's inside the clip.
    """

    def __init__(self, noise_floor: float, silence_ms: int, max_s: float, no_speech_timeout_s: float,
                 preroll: list[np.ndarray]):
        self.threshold = max(noise_floor * 3.0, 350.0)
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.max_frames = int(max_s * 1000 / FRAME_MS)
        self.timeout_frames = int(no_speech_timeout_s * 1000 / FRAME_MS)
        self.frames: list[np.ndarray] = list(preroll)
        self.loud_run = 0
        self.started = False
        self.quiet = 0
        self.n = 0

    def feed(self, frame: np.ndarray) -> Optional[str]:
        """Returns 'done', 'timeout' or None (keep going)."""
        self.n += 1
        self.frames.append(frame)
        loud = rms(frame) > self.threshold
        if not self.started:
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= 2:
                self.started = True
            elif self.n >= self.timeout_frames:
                return "timeout"
            else:
                # keep only a short pre-roll while waiting for speech
                del self.frames[:-8]
            return None
        self.quiet = 0 if loud else self.quiet + 1
        if self.quiet >= self.silence_frames or self.n >= self.max_frames:
            return "done"
        return None

    def audio(self) -> np.ndarray:
        return np.concatenate(self.frames) if self.frames else np.zeros(0, np.int16)


class AudioRouter:
    MODE_OFF, MODE_WAKE, MODE_RECORD = "off", "wake", "record"

    def __init__(self, device=None, on_level: Callable[[float], None] | None = None):
        self.device = device
        self.on_level = on_level
        self.wake_detector = None             # object with .process(frame)->bool and .reset()
        self.on_wake: Callable[[], None] | None = None
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        self._mode = self.MODE_OFF
        self._lock = threading.Lock()
        self._recorder: UtteranceRecorder | None = None
        self._rec_done: Callable[[str, np.ndarray], None] | None = None
        self._preroll = collections.deque(maxlen=4)
        self._noise = 300.0
        self._stream = None
        self._thread = None
        self._running = False
        self._last_level_emit = 0.0

    # ---- lifecycle -------------------------------------------------------
    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._worker, name="audio-router", daemon=True)
        self._thread.start()
        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME,
                                      device=self.device, callback=self._callback)
        self._stream.start()
        log.info("Microphone open: %s", sd.query_devices(self._stream.device)["name"])

    def stop(self):
        self._running = False
        if self._stream:
            self._stream.stop()
            self._stream.close()

    def _callback(self, indata, frames, time_info, status):
        try:
            self._q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    # ---- modes -----------------------------------------------------------
    def set_mode(self, mode: str):
        with self._lock:
            if mode != self.MODE_RECORD:
                self._recorder, self._rec_done = None, None
            self._mode = mode
            if mode == self.MODE_WAKE and self.wake_detector:
                self.wake_detector.reset()

    def record(self, silence_ms: int, max_s: float, timeout_s: float,
               done: Callable[[str, np.ndarray], None]):
        """Start recording one utterance; `done(reason, audio)` is called from the worker thread."""
        with self._lock:
            self._recorder = UtteranceRecorder(self._noise, silence_ms, max_s, timeout_s, list(self._preroll))
            self._rec_done = done
            self._mode = self.MODE_RECORD

    def finish_recording(self):
        """Stop the current recording now (e.g. hotkey pressed again)."""
        with self._lock:
            rec, cb = self._recorder, self._rec_done
            self._recorder, self._rec_done, self._mode = None, None, self.MODE_OFF
        if rec and cb:
            cb("done" if rec.started else "timeout", rec.audio())

    # ---- worker ----------------------------------------------------------
    def _worker(self):
        while self._running:
            try:
                frame = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            level = rms(frame)
            now = time.monotonic()
            if self.on_level and now - self._last_level_emit > 0.04:
                self._last_level_emit = now
                self.on_level(min(1.0, level / 6000.0))
            self._preroll.append(frame)

            with self._lock:
                mode, rec = self._mode, self._recorder
            if mode == self.MODE_WAKE:
                self._noise = 0.95 * self._noise + 0.05 * min(level, 3000.0)
                if self.wake_detector:
                    try:
                        if self.wake_detector.process(frame):
                            self.wake_detector.reset()
                            if self.on_wake:
                                self.on_wake()
                    except Exception:  # never let a detector bug kill the mic thread
                        log.exception("wake word detector failed")
            elif mode == self.MODE_RECORD and rec is not None:
                result = rec.feed(frame)
                if result:
                    with self._lock:
                        cb = self._rec_done if self._recorder is rec else None
                        if cb:
                            self._recorder, self._rec_done, self._mode = None, None, self.MODE_OFF
                    if cb:
                        cb(result, rec.audio())
