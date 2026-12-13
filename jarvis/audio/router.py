"""Microphone capture + audio routing.

One always-open 16 kHz mono input stream. Frames (80 ms = 1280 samples, the size
openWakeWord expects) are handed to a worker thread, which — depending on the mode —
feeds the wake-word detectors or the utterance recorder. Nothing heavy runs in the
PortAudio callback itself.

With a voice profile loaded (see jarvis/speech/voiceprint.py), other people's speech is
treated like silence: it neither wakes Jarvis nor keeps a recording going, and it is cut
out of what gets transcribed.

During a phone call (`external = True`) the local microphone is ignored and frames come
from the phone via push_external(). The voice profile is not applied then (the phone's mic
sounds different, and the caller is already authenticated); instead any speech in idle mode
starts a turn (`on_voice`), like talking on a call. In phone standby (`standby = True`) the
phone only listens for "Hey Kav": the wake word is needed again, still without the voice profile.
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
SPK_STEP = 6            # re-check the speaker every 6 frames (480 ms) ...
SPK_WINDOW = 18         # ... over the last 18 frames (1.44 s)


def rms(frame: np.ndarray) -> float:
    return float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)) + 1e-9)


class UtteranceRecorder:
    """Energy-based endpointing with an adaptive noise floor, optionally speaker-gated.

    Good enough to decide *when to stop recording*; Whisper's own VAD filter
    cleans up what's inside the clip.
    """

    def __init__(self, noise_floor: float, silence_ms: int, max_s: float, no_speech_timeout_s: float,
                 preroll: list[np.ndarray], voiceprint=None):
        self.threshold = max(noise_floor * 3.0, 350.0)
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.max_frames = int(max_s * 1000 / FRAME_MS)
        self.timeout_frames = int(no_speech_timeout_s * 1000 / FRAME_MS)
        self.vp = voiceprint
        self.frames: list[np.ndarray] = list(preroll)
        self.labels: list[Optional[bool]] = [None] * len(preroll)   # is this frame the owner's voice?
        self.user_now = voiceprint is None
        self.loud_run = 0
        self.started = False
        self.quiet = 0
        self.n = 0

    def _check_speaker(self):
        window = self.frames[-SPK_WINDOW:]
        audio = np.concatenate(window)
        if rms(audio) < self.threshold * 0.7:
            self.user_now = False
        else:
            # short windows score a bit lower than full clips, hence the slack
            self.user_now = self.vp.is_user(audio, slack=0.05)
        # The window is 1.44 s long, so its verdict describes its middle best: label the frames
        # one step back. This keeps a friend who starts talking right after you out of the clip.
        n = len(self.labels)
        for i in range(max(0, n - 2 * SPK_STEP), max(0, n - SPK_STEP)):
            self.labels[i] = self.user_now

    def feed(self, frame: np.ndarray) -> Optional[str]:
        """Returns 'done', 'timeout' or None (keep going)."""
        self.n += 1
        self.frames.append(frame)
        self.labels.append(None)
        if self.vp is not None and self.n % SPK_STEP == 0 and len(self.frames) >= SPK_STEP:
            self._check_speaker()
        loud = rms(frame) > self.threshold and self.user_now
        if not self.started:
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= 2:
                self.started = True
            elif self.n >= self.timeout_frames:
                return "timeout"
            elif self.vp is None:
                # keep only a short pre-roll while waiting for speech
                del self.frames[:-8]
                del self.labels[:-8]
            elif len(self.frames) > 40:
                del self.frames[:-SPK_WINDOW - 4]
                del self.labels[:-SPK_WINDOW - 4]
            return None
        self.quiet = 0 if loud else self.quiet + 1
        if self.quiet >= self.silence_frames or self.n >= self.max_frames:
            return "done"
        return None

    def audio(self) -> np.ndarray:
        if not self.frames:
            return np.zeros(0, np.int16)
        if self.vp is None:
            return np.concatenate(self.frames)
        # frames newer than the last verdict take the current one
        labels = [self.user_now if l is None and i >= len(self.labels) - SPK_STEP else l
                  for i, l in enumerate(self.labels)]
        # keep the owner's speech (+/- 2 frames of padding), drop everyone else
        keep = np.array([bool(l) for l in labels])
        if not keep.any():
            return np.zeros(0, np.int16)
        padded = keep.copy()
        for shift in range(1, 3):
            padded[:-shift] |= keep[shift:]
            padded[shift:] |= keep[:-shift]
        return np.concatenate([f for f, k in zip(self.frames, padded) if k])


class AudioRouter:
    MODE_OFF, MODE_WAKE, MODE_RECORD = "off", "wake", "record"

    def _spec_buf(self, frame):
        buf = getattr(self, "_spec", None)
        buf = frame if buf is None else np.concatenate([buf, frame])[-1024:]
        self._spec = buf
        return buf

    def __init__(self, device=None, on_level: Callable[[float], None] | None = None):
        self.device = device
        self.on_level = on_level
        self.wake_detector = None             # object with .process(frame)->bool and .reset()
        self.voiceprint = None                # VoicePrint, set once a profile is loaded
        self.on_wake: Callable[[], None] | None = None
        self.on_burst: Callable[[np.ndarray], None] | None = None   # short speech bursts while idle
        self.on_voice: Callable[[], None] | None = None   # speech started while idle (phone calls)
        self.on_guest_wake: Callable[[], None] | None = None   # the wake word in another voice (guest mode)
        self.guest_listen = False             # a guest's turn: record without the voice profile filter
        self.external = False                 # True during a phone call: frames come from push_external()
        self.standby = False                  # phone standby: only the wake word starts a turn
        self._vad_run = 0
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        self._mode = self.MODE_OFF
        self._lock = threading.Lock()
        self._recorder: UtteranceRecorder | None = None
        self._rec_done: Callable[[str, np.ndarray], None] | None = None
        self._preroll = collections.deque(maxlen=6)
        self._history = collections.deque(maxlen=25)   # last 2 s, for checking who said the wake word
        self._burst: list[np.ndarray] = []
        self._burst_quiet = 0
        self._near_miss = 0.0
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
        if self.external:
            return
        try:
            self._q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def push_external(self, frame: np.ndarray):
        """Feed one 1280-sample int16 frame from a remote caller."""
        if self.external:
            try:
                self._q.put_nowait(frame)
            except queue.Full:
                pass

    def set_external(self, on: bool, standby: bool = False):
        with self._lock:
            self.external = on
            self.standby = bool(on and standby)
            self._recorder, self._rec_done, self._mode = None, None, self.MODE_OFF
            self._burst, self._burst_quiet, self._vad_run = [], 0, 0
        while not self._q.empty():          # don't mix the two sources
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._preroll.clear()
        self._history.clear()
        self._noise = 300.0

    # ---- modes -----------------------------------------------------------
    def set_mode(self, mode: str):
        with self._lock:
            if mode != self.MODE_RECORD:
                self._recorder, self._rec_done = None, None
            self._mode = mode
            self._burst, self._burst_quiet, self._vad_run = [], 0, 0
            if mode == self.MODE_WAKE and self.wake_detector:
                self.wake_detector.reset()

    def record(self, silence_ms: int, max_s: float, timeout_s: float,
               done: Callable[[str, np.ndarray], None]):
        """Start recording one utterance; `done(reason, audio)` is called from the worker thread."""
        with self._lock:
            self._recorder = UtteranceRecorder(self._noise, silence_ms, max_s, timeout_s, list(self._preroll),
                                               None if self.external or self.guest_listen else self.voiceprint)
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
            from .spectrum import feed
            feed("mic", self._spec_buf(frame), RATE)
            now = time.monotonic()
            if self.on_level and now - self._last_level_emit > 0.04:
                self._last_level_emit = now
                self.on_level(min(1.0, level / 6000.0))
            self._preroll.append(frame)
            self._history.append(frame)

            with self._lock:
                mode, rec = self._mode, self._recorder
            if mode == self.MODE_WAKE:
                # capped so a room full of chatter can't push the speech threshold out of reach
                self._noise = 0.95 * self._noise + 0.05 * min(level, 600.0)
                self._wake_frame(frame, level)
            elif mode == self.MODE_RECORD and rec is not None:
                try:
                    result = rec.feed(frame)
                except Exception:
                    log.exception("recorder failed")
                    result = "done"
                if result:
                    with self._lock:
                        cb = self._rec_done if self._recorder is rec else None
                        if cb:
                            self._recorder, self._rec_done, self._mode = None, None, self.MODE_OFF
                    if cb:
                        cb(result, rec.audio())

    def _wake_frame(self, frame: np.ndarray, level: float):
        if self.external and not self.standby:
            # phone call: no wake word needed, speech itself starts the turn
            loud = level > max(self._noise * 3.0, 350.0)
            self._vad_run = self._vad_run + 1 if loud else 0
            if self._vad_run >= 2 and self.on_voice:
                self.set_mode(self.MODE_OFF)
                self.on_voice()
            return
        # 1) openWakeWord (fast path) — confirmed against the voice profile when there is one
        if self.wake_detector:
            try:
                if self.wake_detector.process(frame):
                    self.wake_detector.reset()
                    recent = np.concatenate(list(self._history)[-20:])
                    if self.voiceprint is None or self.external or self.voiceprint.is_user(recent, slack=0.05):
                        self._burst, self._burst_quiet = [], 0
                        if self.on_wake:
                            self.on_wake()
                        return
                    if self.on_guest_wake is not None:
                        self._burst, self._burst_quiet = [], 0
                        self.on_guest_wake()
                        return
                    log.info("wake word from another voice ignored")
                else:
                    # almost "Hey Jarvis" (accents score lower): let Whisper listen to the last 2 s too
                    sc = float(getattr(self.wake_detector, "last_score", 0.0))
                    thr = float(getattr(self.wake_detector, "threshold", 0.5))
                    now = time.monotonic()
                    if sc >= 0.4 * thr and self.on_burst is not None and now - self._near_miss > 2.0:
                        self._near_miss = now
                        log.info("wake word near miss (score %.2f): asking Whisper", sc)
                        self._burst_out(np.concatenate(list(self._history)[-25:]))
            except Exception:  # never let a detector bug kill the mic thread
                log.exception("wake word detector failed")

        # 2) speech bursts for the voice-profile wake (Whisper hears "Jarvis")
        if self.on_burst is None:
            return
        loud = level > max(self._noise * 3.0, 350.0)
        if loud:
            if not self._burst:
                self._burst = list(self._preroll)[:-1]
            self._burst.append(frame)
            self._burst_quiet = 0
        elif self._burst:
            self._burst.append(frame)
            self._burst_quiet += 1
        if self._burst and (self._burst_quiet >= 5 or len(self._burst) >= 100):   # 400 ms pause or 8 s
            speech_frames = len(self._burst) - self._burst_quiet
            burst = np.concatenate(self._burst)
            self._burst, self._burst_quiet = [], 0
            if speech_frames >= 5:   # ignore clicks / coughs shorter than ~0.4 s
                self._burst_out(burst)

    def _burst_out(self, audio: np.ndarray):
        if self.external:          # the phone's mic: the voice profile (made with the PC's mic) is skipped
            self.on_burst(audio, False)
        else:
            self.on_burst(audio)
