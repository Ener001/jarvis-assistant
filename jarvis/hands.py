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
    """Finds up to two hands in a frame: a list of 21-landmark arrays in pixels."""

    def __init__(self, max_hands: int = 2):
        self.palm = PalmDetector()
        self.hand = HandLandmarks()
        self.max_hands = max_hands

    def find_all(self, frame: np.ndarray) -> list[np.ndarray]:
        palms = self.palm.detect(frame)
        out: list[np.ndarray] = []
        for palm in palms[np.argsort(-palms[:, -1])][: self.max_hands + 1]:
            lm = self.hand.estimate(frame, palm)
            if lm is None:
                continue
            size = max(float(np.linalg.norm(lm[0, :2] - lm[9, :2])), 1.0)
            if any(np.linalg.norm(lm[0, :2] - o[0, :2]) < 0.5 * size for o in out):   # the same hand twice
                continue
            out.append(lm)
            if len(out) == self.max_hands:
                break
        return out

    def find(self, frame: np.ndarray) -> np.ndarray | None:
        hands_ = self.find_all(frame)
        return hands_[0] if hands_ else None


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


class OwnerHands:
    """Keeps only your hands when other people are around, even when only their hand is in the picture:
    - arm direction: the forearm (the line from the fingers back through the wrist), followed down to elbow
      height, has to land within your body's width. A hand reaching in from beside you lands outside it.
    - reach: the wrist has to be within an arm's length of your body.
    - lock: hands that were yours a moment ago are followed frame to frame; a new hand has to pass both tests.
    Your body: below your face (the face recognition knows, else the biggest face, remembered a few seconds
    when a hand covers it); with no face seen, the bottom middle of the picture."""

    def __init__(self, max_hands: int = 2, remember: float = 4.0):
        self.max_hands, self.remember = max_hands, remember
        self._me: tuple[float, float, float] | None = None     # face cx, cy, width (camera-frame pixels)
        self._me_at = 0.0
        self._was_owner = False
        self._prev: list[tuple[float, float, float]] = []      # wrists kept last time (x, y, hand size), hand px
        self._prev_at = 0.0

    def _my_face(self, faces, now: float):
        owner = [f for f in faces if getattr(f, "is_owner", False)]
        pick = None
        if owner:
            pick, self._was_owner = max(owner, key=lambda f: f.box[2] * f.box[3]), True
        elif faces and not (self._was_owner and self._me is not None and now - self._me_at < self.remember):
            pick = max(faces, key=lambda f: f.box[2] * f.box[3])   # no one recognized: the closest person
            self._was_owner = False
        if pick is not None:
            x, y, w, h = pick.box
            self._me, self._me_at = (x + w / 2, y + h / 2, float(max(w, 1))), now
        elif self._me is not None and now - self._me_at > self.remember:
            self._me = None
        return self._me

    def body(self, faces, scale: float, size: tuple[int, int], now: float):
        """Your body in hand-frame pixels: (middle x, elbow height y, half body width, reach sideways)."""
        me = self._my_face(list(faces or []), now)
        w, h = size
        if me is None:
            return w * 0.5, h * 1.0, w * 0.34, w * 0.46
        cx, cy, fw = me[0] * scale, me[1] * scale, me[2] * scale
        return cx, cy + 3.5 * fw, max(2.2 * fw, w * 0.08), max(3.2 * fw, w * 0.18)

    def pick(self, lms: list, faces, scale: float = 1.0, size: tuple[int, int] = (640, 360),
             now: float | None = None) -> list:
        """lms: hands found (pixels of the frame they were found in, `size` = its width, height); faces:
        vision.Face list with boxes in the camera frame's pixels; scale = hand frame width / camera width."""
        now = time.monotonic() if now is None else now
        if not lms:
            if now - self._prev_at > 1.0:
                self._prev = []
            return []
        if now - self._prev_at > 1.0:
            self._prev = []
        bx, by, half, reach = self.body(faces, scale, size, now)
        scored = []
        for lm in lms:
            wrist, mid = lm[0, :2], lm[9, :2]
            hs = max(float(np.linalg.norm(wrist - mid)), 1.0)
            # followed from the last frame (it was yours a moment ago)
            stuck = any(math.hypot(wrist[0] - px, wrist[1] - py) < 1.6 * max(ps, hs) for px, py, ps in self._prev)
            if abs(wrist[0] - bx) > reach * (1.25 if stuck else 1.0):
                continue                                      # out of your reach
            if not stuck:
                ax, ay = (wrist - mid) / hs                    # fingers -> wrist: along the forearm
                if ay < 0.25:
                    continue                                  # the arm comes in sideways / from above: not yours
                land = wrist[0] + ax * (max(by, wrist[1]) - wrist[1]) / ay   # where it reaches elbow height
                if abs(land - bx) > half:
                    continue                                  # the arm comes from beside you
            scored.append((0 if stuck else 1, abs(wrist[0] - bx), lm, hs))
        scored.sort(key=lambda t: (t[0], t[1]))
        keep = scored[: self.max_hands]
        self._prev = [(float(t[2][0, 0]), float(t[2][0, 1]), t[3]) for t in keep]
        if keep:
            self._prev_at = now
        return [t[2] for t in keep]


BACK = -1        # MenuState.hover when the pointer is on the centre of the ring (one level up)


@dataclass
class Settings:
    """gestures: in config.yaml."""
    hold_to_open: float = 0.5      # s of open palm to open the menu
    dwell: float = 1.2             # s of pointing at an item to pick it (0 = only a pinch picks)
    close_after_pick: bool = True  # False: the menu stays open after an action (step through a list)
    pointer_hand: str = "right"    # with two hands up, the one that points: right | left (the other clicks / goes back)
    area: float = 0.7              # share of the camera picture the pointer moves in (smaller = less arm movement)
    only_me: bool = True           # ignore the hands of other people in the picture (see OwnerHands)

    @classmethod
    def from_cfg(cls, g: dict | None) -> "Settings":
        g = g or {}
        s = cls()
        for k in ("hold_to_open", "dwell", "area"):
            try:
                if g.get(k) is not None:
                    setattr(s, k, float(g[k]))
            except (TypeError, ValueError):
                pass
        if "close_after_pick" in g:
            s.close_after_pick = bool(g["close_after_pick"])
        if "only_me" in g:
            s.only_me = bool(g["only_me"])
        if str(g.get("pointer_hand", "")).lower() in ("left", "right"):
            s.pointer_hand = str(g["pointer_hand"]).lower()
        s.area = min(1.0, max(0.3, s.area))
        return s


@dataclass
class MenuState:
    open: bool = False
    pointer: tuple[float, float] | None = None   # 0..1 on the screen
    hover: int | None = None                      # item index, BACK (centre), or None
    dwell: float = 0.0                            # 0..1 progress of "keep pointing to pick"
    picked: dict | None = None                    # set for one step when a leaf item is chosen
    arming: float = 0.0                           # 0..1 while an open palm is held, before the menu opens
    hand: tuple[float, float] | None = None       # where the (pointing) hand is, 0..1 on the screen
    other: tuple[float, float] | None = None      # the second hand, if it's up
    items: list = field(default_factory=list)     # this level: [{icon, label, branch}]
    crumbs: list = field(default_factory=list)    # labels of the branches we're in (empty = top)
    event: str = ""                               # "open" / "enter" / "back" / "close" / "pick", for one step


def _view(items: list[dict]) -> list[dict]:
    return [{"icon": str(i.get("icon", "")), "label": str(i.get("label", "")), "branch": bool(i.get("items"))}
            for i in items]


@dataclass
class GestureController:
    """Turns poses (one or two hands) into menu navigation. Pure logic (no camera, no UI), so it can be tested.

    tree: [{icon, label, action} | {icon, label, items: [...]}]
    hit(x, y, n) -> item index, BACK, or None (x, y = 0..1 on the screen, n = items on this level)
    """
    tree: list
    hit: callable = None
    settings: Settings = field(default_factory=Settings)
    close_after: float = 0.4       # s of a fist to go back / two fists to close
    settle: float = 0.5            # s after opening / changing level before anything can be picked
    lost_after: float = 3.0
    state: MenuState = field(default_factory=MenuState)
    path: list = field(default_factory=list)
    _palm_since: float | None = None
    _fist_since: float | None = None
    _fist_used: bool = False
    _both_since: float | None = None
    _hover_since: float | None = None
    _last_seen: float = 0.0
    _pinch_prev: dict = field(default_factory=dict)
    _smooth: tuple[float, float] | None = None
    _level_at: float = 0.0
    _ptr_raw: tuple[float, float] | None = None

    # ---- tree
    def level(self) -> list[dict]:
        items = self.tree
        for i in self.path:
            items = items[i].get("items") or []
        return items

    def _crumbs(self) -> list[str]:
        out, items = [], self.tree
        for i in self.path:
            out.append(str(items[i].get("label", "")))
            items = items[i].get("items") or []
        return out

    def _sync(self, s: MenuState):
        s.items, s.crumbs = _view(self.level()), self._crumbs()

    def _go(self, now: float, event: str):
        s = self.state
        s.hover, s.dwell, s.event = None, 0.0, event
        self._hover_since, self._level_at = None, now
        self._sync(s)

    # ---- hands
    def _split(self, poses: list[Pose]) -> tuple[Pose, Pose | None]:
        if len(poses) == 1:
            return poses[0], None
        a, b = poses[0], poses[1]
        if self._ptr_raw is not None and self.state.open:       # keep following the hand that was pointing
            d = lambda p: math.hypot(p.pointer[0] - self._ptr_raw[0], p.pointer[1] - self._ptr_raw[1])   # noqa
            if abs(d(a) - d(b)) > 0.08:
                return (a, b) if d(a) < d(b) else (b, a)
        right_first = a.pointer[0] >= b.pointer[0]               # mirrored picture: your right hand is on the right
        ptr, other = (a, b) if right_first else (b, a)
        return (ptr, other) if self.settings.pointer_hand == "right" else (other, ptr)

    def _edge(self, key: str, on: bool) -> bool:
        was = self._pinch_prev.get(key, False)
        self._pinch_prev[key] = on
        return on and not was

    def _screen(self, p: tuple[float, float]) -> tuple[float, float]:
        a = self.settings.area
        lo_x, lo_y = (1 - a) / 2, max(0.0, (1 - a) / 2 - 0.05)    # a little higher: hands rest low
        return (min(1.0, max(0.0, (p[0] - lo_x) / a)), min(1.0, max(0.0, (p[1] - lo_y) / a)))

    def step(self, poses, now: float | None = None) -> MenuState:
        now = time.monotonic() if now is None else now
        if isinstance(poses, Pose):
            poses = [poses]
        poses = [p for p in (poses or []) if p is not None]
        s = self.state
        s.picked, s.arming, s.event = None, 0.0, ""
        if not poses:
            s.hand = s.other = None
            self._palm_since = self._fist_since = self._both_since = None
            self._pinch_prev.clear()
            if s.open and now - self._last_seen > self.lost_after:
                self._close("close")
            return self.state
        self._last_seen = now
        ptr, other = self._split(poses)
        self._ptr_raw = ptr.pointer
        px, py = self._screen(ptr.pointer)
        if self._smooth is None or not s.open and s.hand is None:
            self._smooth = (px, py)
        else:
            k = 0.45
            self._smooth = (self._smooth[0] + k * (px - self._smooth[0]), self._smooth[1] + k * (py - self._smooth[1]))
        s.hand = self._smooth
        s.other = self._screen(other.pointer) if other is not None else None

        if not s.open:                                       # an open palm (either hand), held, opens the menu
            for key, p in (("p", ptr), ("o", other)):
                if p is not None:
                    self._edge(key, p.pinch)
            if any(p.open_palm for p in poses):
                self._palm_since = self._palm_since or now
                s.arming = min(1.0, (now - self._palm_since) / max(0.05, self.settings.hold_to_open))
                if now - self._palm_since >= self.settings.hold_to_open:
                    s.arming, s.open, self.path = 0.0, True, []
                    self._palm_since, self._fist_since, self._fist_used = None, None, True
                    self._go(now, "open")
            else:
                self._palm_since = None
            return self.state

        s.pointer = self._smooth
        settled = now - self._level_at >= self.settle
        # two fists: close everything
        if other is not None and ptr.fist and other.fist:
            self._both_since = self._both_since or now
            if now - self._both_since >= self.close_after:
                self._close("close")
                return self.state
        else:
            self._both_since = None
        # a fist (the other hand's, or the only hand's): one level up; at the top it closes
        back_fist = (other.fist and not ptr.fist) if other is not None else ptr.fist
        if back_fist:
            self._fist_since = self._fist_since or now
            if not self._fist_used and now - self._fist_since >= self.close_after:
                self._fist_used = True
                self._back(now)
                return self.state
        else:
            self._fist_since, self._fist_used = None, False
        # pick: a pinch of either hand (the pointing hand's index finger says what), or keep pointing
        hover = self.hit(*s.pointer, len(s.items)) if self.hit else None
        if hover == BACK and not self.path:
            hover = None                                     # no "back" at the top level
        if hover != s.hover:
            s.hover, self._hover_since = hover, now
        click = self._edge("p", ptr.pinch) | (self._edge("o", other.pinch) if other is not None else
                                              self._edge("o", False))
        if hover is None or not settled:
            s.dwell = 0.0
            return self.state
        dwell = self.settings.dwell
        s.dwell = min(1.0, (now - max(self._hover_since or now, self._level_at + self.settle)) / dwell) if dwell > 0 else 0.0
        if click or (dwell > 0 and s.dwell >= 1.0):
            self._choose(hover, now)
        return self.state

    def _back(self, now: float):
        if self.path:
            self.path.pop()
            self._go(now, "back")
        else:
            self._close("close")

    def _choose(self, index: int, now: float):
        if index == BACK:
            self._back(now)
            return
        level = self.level()
        if not 0 <= index < len(level):
            return
        item = level[index]
        if item.get("items"):
            self.path.append(index)
            self._go(now, "enter")
            return
        if self.settings.close_after_pick:
            self._close("pick", picked=item)
        else:
            self._go(now, "pick")
            self.state.picked = item

    def _close(self, event: str, picked: dict | None = None):
        self.state = MenuState(picked=picked, event=event, hand=self.state.hand)
        self.path = []
        self._fist_since = self._hover_since = self._both_since = None
        self._palm_since = None


# ---------------------------------------------------------------- ring layout (the PC overlay and the phone draw the same)
PHONE_RING, PHONE_ITEM = 0.34, 0.085     # ring radius / item radius as a share of the screen's short side
PC_RING, PC_ITEM = 0.30, 0.065
CENTER = 0.13                            # the "back" circle in the middle


def item_radius(n: int, ring: float, item: float) -> float:
    """Item radius (share of the short side): smaller when there are many, so neighbours don't overlap."""
    return min(item, ring * math.sin(math.pi / max(n, 2)) * 0.92)


def ring_centers(n: int, aspect: float, ring: float = PHONE_RING) -> list[tuple[float, float]]:
    """Item centres (0..1 of width / height) on a screen with aspect = width / height. The phone app draws
    the same layout (app.js ringCenters)."""
    short = min(aspect, 1.0)                       # short side, in units of the height
    rx, ry = ring * short / aspect, ring * short
    return [(0.5 + rx * math.cos(-math.pi / 2 + 2 * math.pi * i / n),
             0.5 + ry * math.sin(-math.pi / 2 + 2 * math.pi * i / n)) for i in range(n)]


def ring_hit(x: float, y: float, n: int, aspect: float, ring: float = PHONE_RING, item: float = PHONE_ITEM) -> int | None:
    short = min(aspect, 1.0)
    if math.hypot((x - 0.5) * aspect, y - 0.5) < CENTER * short:
        return BACK
    best, dist = None, item_radius(n, ring, item) * 1.45 * short   # in units of the height
    for i, (cx, cy) in enumerate(ring_centers(n, aspect, ring)):
        d = math.hypot((x - cx) * aspect, y - cy)
        if d < dist:
            best, dist = i, d
    return best


# ---------------------------------------------------------------- the menu's default tree
def default_items(lang: str) -> list[dict]:
    tr = lang == "tr"
    L = lambda t, e: t if tr else e      # noqa: E731
    keys = lambda *k: {"type": "keys", "keys": list(k)}                                   # noqa: E731
    tool = lambda name, **args: {"type": "tool", "name": name, "args": args}            # noqa: E731
    ask = lambda t, e, screen=False: {"type": "prompt", "prompt": L(t, e), "with_screen": screen}   # noqa: E731
    timer = lambda m: {"icon": "⏲", "label": L(f"{m} dk", f"{m} min"), "action": tool("set_timer", seconds=m * 60, label="")}  # noqa
    return [
        {"icon": "🎙", "label": L("Konuş", "Talk"), "action": {"type": "listen"}},
        {"icon": "🎵", "label": L("Müzik", "Music"), "items": [
            {"icon": "⏯", "label": L("Oynat/Durdur", "Play/Pause"), "action": keys("playpause")},
            {"icon": "⏭", "label": L("Sonraki", "Next"), "action": keys("nexttrack")},
            {"icon": "⏮", "label": L("Önceki", "Previous"), "action": keys("prevtrack")},
            {"icon": "🔊", "label": L("Ses +", "Vol +"), "action": tool("pc_control", action="volume_up", level=10)},
            {"icon": "🔉", "label": L("Ses −", "Vol −"), "action": tool("pc_control", action="volume_down", level=10)},
            {"icon": "🔇", "label": L("Sessiz", "Mute"), "action": tool("pc_control", action="mute")},
        ]},
        {"icon": "⏲", "label": L("Zamanlayıcı", "Timer"), "items": [timer(1), timer(5), timer(10), timer(25)]},
        {"icon": "🖥", "label": L("Bilgisayar", "PC"), "items": [
            {"icon": "🗔", "label": L("Masaüstü", "Desktop"), "action": keys("win", "d")},
            {"icon": "🔀", "label": L("Pencereler", "Windows"), "action": keys("win", "tab")},
            {"icon": "📸", "label": L("Ekran al", "Snip"), "action": keys("win", "shift", "s")},
            {"icon": "🔒", "label": L("Kilitle", "Lock"), "action": tool("pc_control", action="lock")},
        ]},
        {"icon": "💡", "label": L("Sor", "Ask"), "items": [
            {"icon": "👁", "label": L("Ekrana bak", "Look"), "action": ask("Ekranıma bak, kısaca ne gördüğünü söyle.",
                                                                       "Look at my screen and tell me briefly what you see.", True)},
            {"icon": "⛅", "label": L("Hava", "Weather"), "action": ask("Hava nasıl? Kısaca.", "What's the weather? Briefly.")},
            {"icon": "📅", "label": L("Bugün", "Today"), "action": ask("Bugün neler var? Kısaca.", "What's on today? Briefly.")},
        ]},
        {"icon": "✨", "label": L("Yeni sohbet", "New chat"), "action": {"type": "new_conversation"}},
        {"icon": "✋", "label": L("Sus", "Stop"), "action": {"type": "stop"}},
    ]
