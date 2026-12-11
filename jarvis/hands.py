"""Hand tracking from the webcam, and the gestures that drive the on-screen hand menu.

Models: MediaPipe's palm detector and hand landmark model in OpenCV's model zoo (ONNX, run with cv2.dnn, so no
extra packages), downloaded on first use into models/. The pre / post-processing follows OpenCV zoo's
mp_palmdet.py / mp_handpose.py (Apache-2.0). Frames stay on this PC.

Gestures (with the picture mirrored, like the preview):
- open palm, held ~0.5 s       -> the menu opens
- index fingertip              -> the pointer
- pinch (thumb + index touch)  -> pick the item under the pointer (or keep pointing at it ~1.2 s)
- fist, or no hand for 3 s     -> the menu closes
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

import numpy as np

from .vision import _ZOO, _ensure

log = logging.getLogger(__name__)

PALM_MODEL = ("palm_detection_mediapipe_2023feb.onnx",
              _ZOO + "palm_detection_mediapipe/palm_detection_mediapipe_2023feb.onnx")
HAND_MODEL = ("handpose_estimation_mediapipe_2023feb.onnx",
              _ZOO + "handpose_estimation_mediapipe/handpose_estimation_mediapipe_2023feb.onnx")


def _anchors() -> np.ndarray:
    """SSD anchors of the 192x192 palm detector: a 24x24 grid with 2 per cell, then 12x12 with 6 (2016)."""
    out = []
    for grid, per in ((24, 2), (12, 6)):
        for y in range(grid):
            for x in range(grid):
                out += [((x + 0.5) / grid, (y + 0.5) / grid)] * per
    return np.array(out, dtype=np.float32)


class PalmDetector:
    SIZE = np.array([192, 192])

    def __init__(self, score=0.5, nms=0.3):
        import cv2
        self.cv2, self.score, self.nms = cv2, score, nms
        self.net = cv2.dnn.readNet(str(_ensure(PALM_MODEL)))
        self.anchors = _anchors()

    def detect(self, image: np.ndarray) -> np.ndarray:
        """Rows of [x1, y1, x2, y2, 7 x (x, y) palm landmarks, score] in image pixels."""
        cv2 = self.cv2
        h, w = image.shape[:2]
        ratio = min(self.SIZE / np.array([h, w]))
        rh, rw = int(h * ratio), int(w * ratio)
        img = cv2.resize(image, (rw, rh))
        left, top = (192 - rw) // 2, (192 - rh) // 2
        img = cv2.copyMakeBorder(img, top, 192 - rh - top, left, 192 - rw - left, cv2.BORDER_CONSTANT, None, (0, 0, 0))
        blob = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32)[np.newaxis] / 255.0
        pad = (np.array([left, top]) / ratio).astype(np.int32)
        self.net.setInput(blob)
        out = self.net.forward(self.net.getUnconnectedOutLayersNames())
        scores = 1 / (1 + np.exp(-out[1][0, :, 0].astype(np.float64)))
        delta = out[0][0]
        scale = max(w, h)
        cxy, wh = delta[:, :2] / self.SIZE, delta[:, 2:4] / self.SIZE
        boxes = np.concatenate([(cxy - wh / 2 + self.anchors) * scale, (cxy + wh / 2 + self.anchors) * scale], 1)
        boxes -= [pad[0], pad[1], pad[0], pad[1]]
        keep = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self.score, self.nms, top_k=5000)
        if len(keep) == 0:
            return np.empty((0, 19))
        keep = np.array(keep).reshape(-1)
        lms = (delta[keep, 4:].reshape(-1, 7, 2) / self.SIZE + self.anchors[keep][:, None, :]) * scale - pad
        return np.c_[boxes[keep], lms.reshape(-1, 14), scores[keep]]


class HandLandmarks:
    SIZE = np.array([224, 224])

    def __init__(self, conf=0.8):
        import cv2
        self.cv2, self.conf = cv2, conf
        self.net = cv2.dnn.readNet(str(_ensure(HAND_MODEL)))

    def _crop(self, image, box, for_rotation):
        cv2 = self.cv2
        wh = box[1] - box[0]
        box = box + (np.array([0, 0]) if for_rotation else np.array([0, -0.4])) * wh
        center, wh = box.sum(0) / 2, box[1] - box[0]
        half = wh * (4 if for_rotation else 3) / 2
        box = np.array([center - half, center + half]).astype(np.int32)
        box[:, 0] = np.clip(box[:, 0], 0, image.shape[1])
        box[:, 1] = np.clip(box[:, 1], 0, image.shape[0])
        crop = image[box[0][1]:box[1][1], box[0][0]:box[1][0]]
        side = int(np.linalg.norm(crop.shape[:2]) if for_rotation else max(crop.shape[:2]))
        ph, pw = side - crop.shape[0], side - crop.shape[1]
        crop = cv2.copyMakeBorder(crop, ph // 2, ph - ph // 2, pw // 2, pw - pw // 2, cv2.BORDER_CONSTANT, None, (0, 0, 0))
        return crop, box, box[0] - [pw // 2, ph // 2]

    def estimate(self, image: np.ndarray, palm: np.ndarray) -> np.ndarray | None:
        """21 x (x, y, z) landmarks in image pixels, or None if it isn't sure it's a hand."""
        cv2 = self.cv2
        crop, big_box, bias = self._crop(image, palm[0:4].reshape(2, 2), True)
        crop = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        if crop.size == 0:
            return None
        lm7 = palm[4:18].reshape(7, 2) - bias
        p1, p2 = lm7[0], lm7[2]                               # palm base, middle finger base
        rad = math.pi / 2 - math.atan2(-(p2[1] - p1[1]), p2[0] - p1[0])
        rad -= 2 * math.pi * math.floor((rad + math.pi) / (2 * math.pi))
        angle = math.degrees(rad)
        center = (big_box - bias).sum(0) / 2                 # centre of the enlarged palm box, in the crop
        rot = cv2.getRotationMatrix2D((float(center[0]), float(center[1])), angle, 1.0)
        rotated = cv2.warpAffine(crop, rot, (crop.shape[1], crop.shape[0]))
        rl = np.c_[lm7, np.ones(7)] @ rot.T
        hand, rbox, _ = self._crop(rotated, np.array([rl.min(0), rl.max(0)]), False)
        if hand.size == 0:
            return None
        blob = cv2.resize(hand, tuple(int(v) for v in self.SIZE), interpolation=cv2.INTER_AREA).astype(np.float32)
        self.net.setInput(blob[np.newaxis] / 255.0)
        landmarks, conf, _handed, _world = self.net.forward(self.net.getUnconnectedOutLayersNames())
        if float(conf[0][0]) < self.conf:
            return None
        lm = landmarks[0].reshape(-1, 3).astype(np.float64)
        s = max((rbox[1] - rbox[0]) / self.SIZE)
        lm[:, :2] = (lm[:, :2] - self.SIZE / 2) * s
        lm[:, 2] *= s
        back = cv2.getRotationMatrix2D((0, 0), angle, 1.0)
        xy = lm[:, :2] @ back[:, :2]
        r, t = rot[:, :2].T, rot[:, 2]
        inv = np.c_[r, [-r[0] @ t, -r[1] @ t]]
        c = np.append(rbox.sum(0) / 2, 1)
        lm[:, :2] = xy + np.array([c @ inv[0], c @ inv[1]]) + bias
        return lm


class HandTracker:
    """Finds the most confident hand in a frame: 21 landmarks in pixels, or None."""

    def __init__(self):
        self.palm = PalmDetector()
        self.hand = HandLandmarks()

    def find(self, frame: np.ndarray) -> np.ndarray | None:
        palms = self.palm.detect(frame)
        if len(palms) == 0:
            return None
        best = palms[np.argmax(palms[:, -1])]
        return self.hand.estimate(frame, best)


# ---------------------------------------------------------------- gestures
TIPS, PIPS = (8, 12, 16, 20), (6, 10, 14, 18)


@dataclass
class Pose:
    open_palm: bool
    fist: bool
    pinch: bool
    pointer: tuple[float, float]           # index fingertip, 0..1 in the mirrored picture


def read_pose(lm: np.ndarray, width: int, height: int) -> Pose:
    p = lm[:, :2]
    d = lambda a, b: float(np.linalg.norm(p[a] - p[b]))    # noqa: E731
    size = max(d(0, 9), 1.0)                               # wrist -> middle finger base
    extended = [d(0, tip) > d(0, pip) * 1.12 for tip, pip in zip(TIPS, PIPS)]
    thumb_out = d(4, 5) > 0.55 * size
    pinch = d(4, 8) < 0.28 * size
    x, y = p[8]
    return Pose(open_palm=all(extended) and thumb_out and not pinch,
                fist=not any(extended) and not pinch,
                pinch=pinch,
                pointer=(1 - x / width, y / height))


@dataclass
class MenuState:
    open: bool = False
    pointer: tuple[float, float] | None = None   # 0..1 on the screen
    hover: int | None = None
    dwell: float = 0.0                            # 0..1 progress of "keep pointing to pick"
    picked: int | None = None                     # set for one step when an item is chosen
    arming: float = 0.0                           # 0..1 while an open palm is held, before the menu opens
    hand: tuple[float, float] | None = None       # where the hand is (0..1 on the screen), menu closed or open


@dataclass
class GestureController:
    """Turns a stream of poses into menu actions. Pure logic (no camera, no UI), so it can be tested."""
    items: int
    hit: callable = None                          # (x, y) on screen -> item index or None
    open_after: float = 0.5
    close_after: float = 0.4
    dwell_s: float = 1.2
    lost_after: float = 3.0
    state: MenuState = field(default_factory=MenuState)
    _palm_since: float | None = None
    _fist_since: float | None = None
    _hover_since: float | None = None
    _last_seen: float = 0.0
    _was_pinch: bool = False
    _smooth: tuple[float, float] | None = None
    _opened_at: float = 0.0

    def step(self, pose: Pose | None, now: float | None = None) -> MenuState:
        now = time.monotonic() if now is None else now
        s = self.state
        s.picked = None
        s.arming = 0.0
        if pose is None:
            s.hand = None
            self._palm_since = self._fist_since = None
            if s.open and now - self._last_seen > self.lost_after:
                self._close()
            return self.state
        self._last_seen = now
        # the central ~70 % of the picture covers the whole screen, smoothed against jitter
        px = min(1.0, max(0.0, (pose.pointer[0] - 0.15) / 0.7))
        py = min(1.0, max(0.0, (pose.pointer[1] - 0.12) / 0.6))
        if self._smooth is None:
            self._smooth = (px, py)
        else:
            a = 0.45
            self._smooth = (self._smooth[0] + a * (px - self._smooth[0]), self._smooth[1] + a * (py - self._smooth[1]))
        s.hand = self._smooth
        if not s.open:
            self._was_pinch = pose.pinch
            if pose.open_palm:
                self._palm_since = self._palm_since or now
                s.arming = min(1.0, (now - self._palm_since) / self.open_after)
                if now - self._palm_since >= self.open_after:
                    s.arming = 0.0
                    s.open, self._opened_at, self._hover_since = True, now, None
                    s.hover, s.dwell = None, 0.0
                    self._palm_since = None
            else:
                self._palm_since = None
            return s
        s.pointer = self._smooth
        if pose.fist:
            self._fist_since = self._fist_since or now
            if now - self._fist_since >= self.close_after:
                self._close()
                return self.state
        else:
            self._fist_since = None
        hover = self.hit(*s.pointer) if self.hit else None
        if hover != s.hover:
            s.hover, self._hover_since = hover, now
        settle = now - self._opened_at > 0.6               # the opening palm itself never picks anything
        pinch_edge = pose.pinch and not self._was_pinch
        self._was_pinch = pose.pinch
        if hover is not None and settle:
            s.dwell = min(1.0, (now - (self._hover_since or now)) / self.dwell_s)
            if pinch_edge or s.dwell >= 1.0:
                s.picked = hover
                self._close(keep_pick=True)
        else:
            s.dwell = 0.0
        return self.state

    def _close(self, keep_pick: bool = False):
        picked = self.state.picked if keep_pick else None
        self.state = MenuState(picked=picked)
        self._fist_since = self._hover_since = None


# ---------------------------------------------------------------- the ring on the phone screen
PHONE_RING, PHONE_ITEM = 0.34, 0.085     # ring radius / item radius as a share of the screen's short side


def ring_centers(n: int, aspect: float, ring: float = PHONE_RING) -> list[tuple[float, float]]:
    """Item centres (0..1 of width / height) on a screen with aspect = width / height. The phone app draws
    the same layout (app.js ringCenters)."""
    short = min(aspect, 1.0)                       # short side, in units of the height
    rx, ry = ring * short / aspect, ring * short
    return [(0.5 + rx * math.cos(-math.pi / 2 + 2 * math.pi * i / n),
             0.5 + ry * math.sin(-math.pi / 2 + 2 * math.pi * i / n)) for i in range(n)]


def ring_hit(x: float, y: float, n: int, aspect: float) -> int | None:
    short = min(aspect, 1.0)
    best, dist = None, PHONE_ITEM * 1.45 * short   # in units of the height
    for i, (cx, cy) in enumerate(ring_centers(n, aspect)):
        d = math.hypot((x - cx) * aspect, y - cy)
        if d < dist:
            best, dist = i, d
    return best


# ---------------------------------------------------------------- the menu's default items
def default_items(lang: str) -> list[dict]:
    tr = lang == "tr"
    L = lambda t, e: t if tr else e      # noqa: E731
    return [
        {"icon": "🎙", "label": L("Konuş", "Talk"), "action": {"type": "listen"}},
        {"icon": "🖥", "label": L("Ekrana bak", "Look"), "action": {"type": "prompt", "with_screen": True,
                                                                    "prompt": L("Ekranıma bak, kısaca ne gördüğünü söyle.",
                                                                                "Look at my screen and tell me briefly what you see.")}},
        {"icon": "⏯", "label": L("Oynat/Durdur", "Play/Pause"), "action": {"type": "keys", "keys": ["playpause"]}},
        {"icon": "⏭", "label": L("Sonraki", "Next"), "action": {"type": "keys", "keys": ["nexttrack"]}},
        {"icon": "🔊", "label": L("Ses +", "Vol +"), "action": {"type": "tool", "name": "pc_control",
                                                                "args": {"action": "volume_up", "level": 10}}},
        {"icon": "🔉", "label": L("Ses −", "Vol −"), "action": {"type": "tool", "name": "pc_control",
                                                                "args": {"action": "volume_down", "level": 10}}},
        {"icon": "⛅", "label": L("Hava", "Weather"), "action": {"type": "prompt", "prompt": L("Hava nasıl? Kısaca.",
                                                                                            "What's the weather? Briefly.")}},
        {"icon": "⏲", "label": L("5 dk", "5 min"), "action": {"type": "tool", "name": "set_timer",
                                                             "args": {"seconds": 300, "label": ""}}},
        {"icon": "🔒", "label": L("Kilitle", "Lock"), "action": {"type": "tool", "name": "pc_control",
                                                                "args": {"action": "lock"}}},
        {"icon": "✋", "label": L("Sus", "Stop"), "action": {"type": "stop"}},
    ]
