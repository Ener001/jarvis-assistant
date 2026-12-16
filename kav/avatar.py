"""Talking avatar (PROTOTYPE, off by default: avatar.enabled in config.yaml): a face that moves its mouth with
Kav's voice in the video conversation. Only the groundwork is here:

- Avatars live in data/avatars/<id>/avatar.json:
      {"name": "...", "image": "face.png",          # a photo (or later a 3D photo / model, see "kind")
       "kind": "photo2d",                           # photo2d now; "model3d" etc. plug in as new renderers
       "voice": "own",                              # which voice it belongs to (a VOICE_CHOICES key or "*")
       "mouth": [x, y, w, h],                       # the mouth in the image, pixels (for photo2d)
       "consent": true}                             # the person agreed to their face being used: required
  Each voice can have its own avatar (and so its own model): for_voice(choice) picks it.
- lipsync(pcm) turns any voice's audio (int16, 24 kHz) into mouth frames every 20 ms: how open (0..1) and a rough
  shape ("closed", "a", "e", "i", "o") from the sound's brightness. It works the same for every voice engine.
- A renderer draws one frame: Photo2D stretches the mouth region of the photo by the openness (a prototype; a 3D
  renderer is a class with the same render(mouth) method).
- AvatarDriver lines the frames up with what's being played (feed() with each piece of speech as it's queued)
  and answers mouth_at(now) for whoever draws (the video window).
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import ROOT_DIR

log = logging.getLogger(__name__)
DIR = ROOT_DIR / "data" / "avatars"
RATE = 24000
STEP = 0.02                               # one mouth frame every 20 ms


@dataclass
class Mouth:
    open: float = 0.0                     # 0 closed .. 1 wide open
    shape: str = "closed"                 # closed / a / e / i / o


@dataclass
class Avatar:
    id: str
    name: str
    image: Path
    kind: str = "photo2d"
    voice: str = "*"
    mouth: tuple | None = None


def load_all() -> list[Avatar]:
    """Every avatar whose person agreed (consent: true). Others are skipped with a log line."""
    out = []
    if not DIR.exists():
        return out
    for f in sorted(DIR.glob("*/avatar.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("avatar %s unreadable: %s", f.parent.name, e)
            continue
        if d.get("consent") is not True:
            log.warning("avatar %s skipped: no consent recorded (\"consent\": true in avatar.json)", f.parent.name)
            continue
        img = f.parent / str(d.get("image", ""))
        if not img.is_file():
            log.warning("avatar %s skipped: image %s missing", f.parent.name, img.name)
            continue
        m = d.get("mouth")
        out.append(Avatar(f.parent.name, str(d.get("name") or f.parent.name), img, str(d.get("kind", "photo2d")),
                          str(d.get("voice", "*")), tuple(int(v) for v in m) if isinstance(m, list) and len(m) == 4 else None))
    return out


def for_voice(choice: str, avatars: list[Avatar] | None = None) -> Avatar | None:
    """The avatar of this voice (its own one first, then one marked for any voice)."""
    avatars = load_all() if avatars is None else avatars
    return next((a for a in avatars if a.voice == (choice or "")), None) or \
        next((a for a in avatars if a.voice == "*"), None)


# ---------------------------------------------------------------- lip sync from the voice itself
def lipsync(pcm: np.ndarray, rate: int = RATE) -> list[Mouth]:
    """Mouth frames (every 20 ms) for this speech: openness from loudness, shape from brightness."""
    x = pcm.astype(np.float32) / 32768.0
    n = int(rate * STEP)
    if len(x) < n:
        return [Mouth()]
    frames = x[: len(x) // n * n].reshape(-1, n)
    rms = np.sqrt((frames ** 2).mean(1))
    peak = max(1e-4, float(np.percentile(rms, 95)))
    opn = np.clip((rms / peak - 0.08) / 0.92, 0, 1)
    # smooth: a mouth opens fast and closes a little slower
    out_open = np.zeros_like(opn)
    v = 0.0
    for i, o in enumerate(opn):
        v = v + (o - v) * (0.6 if o > v else 0.35)
        out_open[i] = v
    spec = np.abs(np.fft.rfft(frames * np.hanning(n), axis=1))
    freqs = np.fft.rfftfreq(n, 1 / rate)
    centroid = (spec * freqs).sum(1) / (spec.sum(1) + 1e-9)
    out = []
    for o, c in zip(out_open, centroid):
        if o < 0.12:
            shape = "closed"
        elif c < 900:
            shape = "o"
        elif c < 1500:
            shape = "a"
        elif c < 2300:
            shape = "e"
        else:
            shape = "i"
        out.append(Mouth(float(o), shape))
    return out


class AvatarDriver:
    """Lines the mouth frames up with playback: feed() each piece of speech as it's queued to the player,
    mouth_at() while drawing. stop() when speech is cut off."""

    def __init__(self):
        self._track: list[tuple[float, list[Mouth]]] = []      # (start time, frames)
        self._end = 0.0

    def feed(self, pcm: np.ndarray, rate: int = RATE):
        now = time.monotonic()
        start = max(now, self._end)
        frames = lipsync(pcm, rate)
        self._track.append((start, frames))
        self._end = start + len(pcm) / rate
        cut = now - 5
        self._track = [(s, f) for s, f in self._track if s + len(f) * STEP > cut]

    def stop(self):
        self._track.clear()
        self._end = 0.0

    def mouth_at(self, t: float | None = None) -> Mouth:
        t = time.monotonic() if t is None else t
        for start, frames in reversed(self._track):
            if start <= t < start + len(frames) * STEP:
                return frames[min(len(frames) - 1, int((t - start) / STEP))]
        return Mouth()


# ---------------------------------------------------------------- renderers
class Photo2D:
    """Prototype renderer: the photo, with its mouth region stretched open by the voice."""

    def __init__(self, avatar: Avatar):
        import cv2
        self.cv2 = cv2
        self.img = cv2.imread(str(avatar.image))
        if self.img is None:
            raise ValueError(f"can't read {avatar.image}")
        self.mouth = avatar.mouth

    def render(self, mouth: Mouth) -> np.ndarray:
        """A BGR picture of the face with the mouth open by `mouth.open`."""
        img = self.img.copy()
        if not self.mouth or mouth.open <= 0.02:
            return img
        x, y, w, h = self.mouth
        H, W = img.shape[:2]
        x, y, w, h = max(0, x), max(0, y), min(w, W - x), min(h, H - y)
        if w < 4 or h < 4:
            return img
        region = img[y:y + h, x:x + w]
        k = 1.0 + 0.9 * mouth.open * (0.7 if mouth.shape in ("i", "e") else 1.0)
        nh = int(h * k)
        stretched = self.cv2.resize(region, (int(w * (1.05 if mouth.shape == "o" else 1.0)), nh))
        top = max(0, y - (nh - h) // 2)
        sh, sw = stretched.shape[:2]
        sh, sw = min(sh, H - top), min(sw, W - x)
        # a soft edge so the stretched part blends into the face
        mask = np.zeros((sh, sw), np.float32)
        self.cv2.ellipse(mask, (sw // 2, sh // 2), (max(1, sw // 2 - 2), max(1, sh // 2 - 2)), 0, 0, 360, 1.0, -1)
        mask = self.cv2.GaussianBlur(mask, (0, 0), max(1.0, min(sw, sh) / 10))[..., None]
        base = img[top:top + sh, x:x + sw].astype(np.float32)
        img[top:top + sh, x:x + sw] = (stretched[:sh, :sw] * mask + base * (1 - mask)).astype(np.uint8)
        # a darker inside of the mouth, deeper when wide open
        cx, cy = x + sw // 2, top + sh // 2
        self.cv2.ellipse(img, (cx, cy), (max(1, int(w * 0.32)), max(1, int(h * 0.42 * mouth.open))), 0, 0, 360,
                         (25, 15, 20), -1, lineType=self.cv2.LINE_AA)
        return img


RENDERERS = {"photo2d": Photo2D}           # "model3d": a 3D renderer with the same render(mouth) goes here


def renderer_for(avatar: Avatar):
    cls = RENDERERS.get(avatar.kind)
    if cls is None:
        raise ValueError(f"no renderer for avatar kind {avatar.kind!r} yet")
    return cls(avatar)
