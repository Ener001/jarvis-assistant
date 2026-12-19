"""Hand tracking from the webcam, and the gestures that drive the on-screen hand menu.

Models: MediaPipe's palm detector and hand landmark model in OpenCV's model zoo (ONNX, run with cv2.dnn, so no
extra packages), downloaded on first use into models/. The pre / post-processing follows OpenCV zoo's
mp_palmdet.py / mp_handpose.py (Apache-2.0). Frames stay on this PC.

Gestures (with the picture mirrored, like the preview):
- open palm, held ~0.5 s       -> that hand's menu opens (right and left hands have their own), centred on the hand
- move the hand a little       -> points at the item in that direction
- pinch (thumb + index touch)  -> pick it (either hand), or rest on it ~1 s
- fist                         -> one level up (at the top: close); two fists close; hand gone 2 s: close
"""
from __future__ import annotations

import logging
import math
import re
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
        landmarks, conf, handed, _world = self.net.forward(self.net.getUnconnectedOutLayersNames())
        if float(conf[0][0]) < self.conf:
            return None
        self.last_handed = float(np.asarray(handed).ravel()[0])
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
        self.handed: dict[int, float] = {}        # id(landmarks) -> the model's left / right score (last frame)

    def find_all(self, frame: np.ndarray) -> list[np.ndarray]:
        palms = self.palm.detect(frame)
        out: list[np.ndarray] = []
        self.handed = {}
        for palm in palms[np.argsort(-palms[:, -1])][: self.max_hands + 1]:
            lm = self.hand.estimate(frame, palm)
            if lm is None:
                continue
            size = max(float(np.linalg.norm(lm[0, :2] - lm[9, :2])), 1.0)
            if any(np.linalg.norm(lm[0, :2] - o[0, :2]) < 0.5 * size for o in out):   # the same hand twice
                continue
            out.append(lm)
            self.handed[id(lm)] = getattr(self.hand, "last_handed", 0.5)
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
    palm: tuple[float, float] = (0.5, 0.5)  # palm centre, 0..1 mirrored: steadier, and a pinch doesn't move it
    pinch_d: float = 1.0                   # thumb tip <-> index tip, in hand sizes
    aspect: float = 16 / 9                 # the picture's width / height
    side: str = ""                         # "right" / "left": which of your hands (assign_sides)
    handed: float | None = None            # the hand model's left / right score


def read_pose(lm: np.ndarray, width: int, height: int, handed: float | None = None) -> Pose:
    p = lm[:, :2]
    d = lambda a, b: float(np.linalg.norm(p[a] - p[b]))    # noqa: E731
    size = max(d(0, 9), 1.0)                               # wrist -> middle finger base
    extended = [d(0, tip) > d(0, pip) * 1.12 for tip, pip in zip(TIPS, PIPS)]
    thumb_out = d(4, 5) > 0.55 * size
    pinch_d = d(4, 8) / size
    pinch = pinch_d < 0.30 and d(0, 8) > 0.95 * size       # the index finger reaches out (not curled in a fist)
    x, y = p[8]
    cx, cy = p[[0, 5, 9, 13, 17]].mean(0)
    return Pose(open_palm=all(extended) and thumb_out and pinch_d > 0.45,
                fist=not any(extended) and not pinch,
                pinch=pinch,
                pointer=(1 - x / width, y / height),
                palm=(1 - cx / width, cy / height),
                pinch_d=pinch_d, aspect=width / max(height, 1), handed=handed)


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
        self.last_x = 0.5                                       # your body's middle, 0..1 of the (unmirrored) frame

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
            self.last_x = 0.5
            return w * 0.5, h * 1.0, w * 0.34, w * 0.46
        cx, cy, fw = me[0] * scale, me[1] * scale, me[2] * scale
        self.last_x = min(1.0, max(0.0, cx / max(w, 1)))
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


DEAD = 0.42      # the cursor within this share of the ring's radius from the centre: nothing is chosen
REACH = 1.4      # the cursor never goes further out than this: the centre follows the hand (no long way back)


class OneEuro:
    """One Euro filter (Casiez et al.): steady when the hand is still, little lag when it moves fast."""

    def __init__(self, min_cutoff: float = 1.5, beta: float = 6.0, d_cutoff: float = 1.0):
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self._x = self._dx = None
        self._t = 0.0

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x, t: float):
        x = np.asarray(x, dtype=np.float64)
        if self._x is None:
            self._x, self._dx, self._t = x, np.zeros_like(x), t
            return tuple(x)
        dt = max(1e-3, t - self._t)
        self._t = t
        dx = (x - self._x) / dt
        self._dx = self._dx + self._alpha(self.d_cutoff, dt) * (dx - self._dx)
        cutoff = self.min_cutoff + self.beta * float(np.linalg.norm(self._dx))
        self._x = self._x + self._alpha(cutoff, dt) * (x - self._x)
        return tuple(self._x)


def assign_sides(poses: list[Pose], body_x: float = 0.5, margin: float = 0.1) -> list[Pose]:
    """Which of your hands each one is ("right" / "left"), in the mirrored picture. Two hands: the one on the
    right is your right. One hand: the side of your body it's on; right in front of you, the hand model's guess
    (it assumes a mirrored picture and ours isn't, so its "right" is your left)."""
    if len(poses) >= 2:
        a, b = sorted(poses[:2], key=lambda p: p.palm[0])
        a.side, b.side = "left", "right"
        return poses
    for p in poses:
        off = p.palm[0] - body_x
        if abs(off) < margin and p.handed is not None:
            p.side = "left" if p.handed > 0.5 else "right"
        else:
            p.side = "right" if off >= 0 else "left"
    return poses


def read_hands(tracker: HandTracker, mine: OwnerHands, frame: np.ndarray, faces, scale: float = 1.0,
               only_me: bool = True, now: float | None = None) -> list[Pose]:
    """Up to two of your hands in a frame, as poses with their side. scale = frame width / camera width."""
    now = time.monotonic() if now is None else now
    h, w = frame.shape[:2]
    found = tracker.find_all(frame)
    if only_me:                                   # not the hands of people next to you
        found = mine.pick(found, faces, scale, (w, h), now)
    else:
        mine.body(faces, scale, (w, h), now)
    poses = [read_pose(lm, w, h, tracker.handed.get(id(lm))) for lm in found[:2]]
    return assign_sides(poses, 1 - mine.last_x)


def _units(p: Pose) -> tuple[float, float]:
    """The palm in units of the camera picture's short side (so a move counts the same across and up)."""
    short = min(p.aspect, 1.0)
    return p.palm[0] * p.aspect / short, p.palm[1] / short


@dataclass
class Settings:
    """gestures: in config.yaml."""
    hold_to_open: float = 0.5      # s of open palm to open that hand's menu
    dwell: float = 1.0             # s of resting on an item to pick it (0 = only a pinch picks)
    move: float = 0.09             # how far the hand moves to reach an item (share of the camera picture)
    only_me: bool = True           # ignore the hands of other people in the picture (see OwnerHands)
    swap_hands: bool = False       # right and left come out the wrong way round
    two_menus: bool = True         # each hand its own menu, both open at once (pinch / fist with that hand)
    close_after_pick: dict = field(default_factory=lambda: {"right": True, "left": False})

    @classmethod
    def from_cfg(cls, g: dict | None) -> "Settings":
        g = g or {}
        s = cls()
        for k in ("hold_to_open", "dwell", "move"):
            try:
                if g.get(k) is not None:
                    setattr(s, k, float(g[k]))
            except (TypeError, ValueError):
                pass
        for k in ("only_me", "swap_hands", "two_menus"):
            if k in g:
                setattr(s, k, bool(g[k]))
        if "close_after_pick" in g:
            s.close_after_pick = {"right": bool(g["close_after_pick"]), "left": bool(g["close_after_pick"])}
        for side in ("right", "left"):
            h = g.get(side)
            if isinstance(h, dict) and "close_after_pick" in h:
                s.close_after_pick[side] = bool(h["close_after_pick"])
        s.hold_to_open = min(3.0, max(0.2, s.hold_to_open))
        s.dwell = 0.0 if s.dwell <= 0 else min(5.0, max(0.4, s.dwell))
        s.move = min(0.3, max(0.04, s.move))
        return s


def trees_from_cfg(g: dict | None, lang: str) -> dict:
    """{"right": [...], "left": [...]}: each hand's own menu. right: / left: in the config, else items: for
    both, else the built-in ones. Then that hand's remove: and add: lists change the top ring (see _edit_ring)."""
    g = g or {}
    common = _menu_items(g.get("items"))
    out = {}
    for side in ("right", "left"):
        h = g.get(side) if isinstance(g.get(side), dict) else {}
        tree = _menu_items(h.get("items")) or common or default_items(lang, side)
        out[side] = _edit_ring(tree, h.get("remove"), h.get("add"))
    return out


@dataclass
class MenuState:
    open: bool = False
    side: str = ""                                # whose menu is open: "right" / "left"
    pointer: tuple[float, float] | None = None   # the cursor, from the ring's centre: 1 = on the ring
    hover: int | None = None                      # item index, or None
    dwell: float = 0.0                            # 0..1 progress of "rest on it to pick it"
    picked: dict | None = None                    # an item to run, for one step
    arming: float = 0.0                           # 0..1 while an open palm is held, before its menu opens
    arming_side: str = ""
    hand: tuple[float, float] | None = None       # the menu's hand (palm), 0..1 on the screen
    other: tuple[float, float] | None = None      # the other hand, if it's up
    items: list = field(default_factory=list)     # this level: [{icon, label, branch, slider, back}]
    crumbs: list = field(default_factory=list)    # labels of the branches we're in (empty = top)
    event: str = ""                               # "open" / "enter" / "back" / "close" / "pick" / "slider", one step
    slider: dict | None = None                    # {icon, label, value}: moving the hand up / down adjusts it


def _view(items: list[dict]) -> list[dict]:
    return [{"icon": str(i.get("icon", "")), "label": str(i.get("label", "")), "branch": bool(i.get("items")),
             "slider": bool(i.get("slider")), "back": bool(i.get("back"))} for i in items]


@dataclass
class GestureController:
    """Turns hand poses into menu navigation. Pure logic (no camera, no UI), so it can be tested.

    Each hand has its own menu (trees = {"right": [...], "left": [...]}). Hold an open palm: that hand's ring
    opens, centred where the hand is. Move the hand a little toward an item to point at it (direction, not
    position: a few centimetres are enough); pinch (either hand) or rest on it to pick. Items with sub-items open
    a new ring; a slider item adjusts with up / down movement until a pinch or a fist. A fist goes one level up
    (at the top: closes); two fists close.

    tree item: {icon, label, action} | {icon, label, items: [...]} | {icon, label, slider: {up, down, step}}"""
    trees: dict
    settings: Settings = field(default_factory=Settings)
    back_label: str = "Back"
    close_after: float = 0.35      # s of a fist to go back / two fists to close
    settle: float = 0.45           # s after opening / changing level before anything can be picked
    lost_after: float = 2.0        # s without the menu's hand: it closes
    state: MenuState = field(default_factory=MenuState)
    path: list = field(default_factory=list)
    _hold: dict = field(default_factory=dict)
    _fired: set = field(default_factory=set)
    _pinched: dict = field(default_factory=dict)
    _filter: OneEuro | None = None
    _anchor: tuple[float, float] | None = None
    _pos: tuple[float, float] | None = None
    _seen: float = 0.0
    _level_at: float = 0.0
    _hover_since: float | None = None
    _need_leave: bool = False
    _slider_item: dict | None = None
    _slider_y: float = 0.0
    _slider_done: int = 0

    def __post_init__(self):
        if isinstance(self.trees, list):
            self.trees = {"right": self.trees, "left": self.trees}

    # ---- tree
    @property
    def tree(self) -> list:
        return self.trees.get(self.state.side or "right") or []

    def level(self) -> list[dict]:
        items = self.tree
        for i in self.path:
            items = items[i].get("items") or []
        return list(items) + ([{"icon": "⬅", "label": self.back_label, "back": True}] if self.path else [])

    def _crumbs(self) -> list[str]:
        out, items = [], self.tree
        for i in self.path:
            out.append(str(items[i].get("label", "")))
            items = items[i].get("items") or []
        return out

    def _sync(self, s: MenuState):
        s.items, s.crumbs = _view(self.level()), self._crumbs()

    def _go(self, now: float, event: str, recentre: bool = True):
        s = self.state
        s.hover, s.dwell, s.event, s.slider = None, 0.0, event, None
        self._hover_since, self._level_at, self._need_leave = None, now, False
        if recentre and self._pos is not None:
            self._anchor = self._pos                 # the new ring starts where the hand is
        s.pointer = (0.0, 0.0)
        self._sync(s)

    # ---- hand helpers
    def _held(self, key: str, on: bool, now: float, grace: float = 0.2) -> float | None:
        """For how long `on` has held (a frame or two of the tracker missing it doesn't reset it)."""
        since, last = self._hold.get(key, (None, 0.0))
        if on:
            if since is None or now - last > grace:
                since = now
            self._hold[key] = (since, now)
            return now - since
        if since is not None and now - last <= grace:
            return now - since
        self._hold.pop(key, None)
        self._fired.discard(key)
        return None

    def _pinch_edge(self, key: str, p: Pose | None) -> bool:
        was = self._pinched.get(key, False)
        on = p is not None and (p.pinch or (was and p.pinch_d < 0.45))   # let go only when clearly open
        self._pinched[key] = on
        return on and not was

    # ---- one camera frame
    def step(self, poses, now: float | None = None) -> MenuState:
        now = time.monotonic() if now is None else now
        if isinstance(poses, Pose):
            poses = [poses]
        poses = [p for p in (poses or []) if p is not None][:2]
        flip = {"right": "left", "left": "right"}
        by: dict[str, Pose] = {}
        for p in poses:
            side = flip.get(p.side, p.side) if self.settings.swap_hands else p.side
            if side not in ("right", "left") or side in by:
                side = "left" if "right" in by else "right"
            by[side] = p
        s = self.state
        s.picked, s.arming, s.arming_side, s.event = None, 0.0, "", ""
        if not s.open:
            return self._closed(by, now)
        return self._opened(by, now)

    def _closed(self, by: dict, now: float) -> MenuState:
        s = self.state
        s.pointer = s.other = None
        best, best_t = None, -1.0
        for side in ("right", "left"):
            p = by.get(side)
            t = self._held("palm-" + side, p is not None and p.open_palm, now)
            if t is not None and p is not None and t > best_t:
                best, best_t = side, t
        s.hand = by[best].palm if best else None
        if best is None:
            return s
        s.arming, s.arming_side = min(1.0, best_t / self.settings.hold_to_open), best
        if best_t >= self.settings.hold_to_open:
            self._open(best, by, now)
        return self.state

    def _open(self, side: str, by: dict, now: float):
        p = by[side]
        self.state = MenuState(open=True, side=side, hand=p.palm)
        self.path = []
        self._hold.clear()
        self._fired.clear()
        self._pinched = {"me": p.pinch, "other": any(q.pinch for k, q in by.items() if k != side)}
        self._filter = OneEuro()
        self._pos = self._filter(_units(p), now)
        self._seen = now
        self._go(now, "open")

    def _opened(self, by: dict, now: float) -> MenuState:
        s = self.state
        me = by.get(s.side)
        other = by.get("left" if s.side == "right" else "right")
        if me is None and other is not None and len(by) == 1:
            me, other = other, None                  # one hand up: it's the menu's (it may have crossed over)
        if me is None:
            s.hand = s.other = None
            self._pinched.clear()
            if now - self._seen > self.lost_after:
                self._close("close")
            return self.state
        self._seen = now
        self._pos = pos = self._filter(_units(me), now)
        s.hand, s.other = me.palm, (other.palm if other is not None else None)
        click_me, click_other = self._pinch_edge("me", me), self._pinch_edge("other", other)
        click = click_me or click_other

        # two fists: close everything
        both = self._held("both", other is not None and me.fist and other.fist, now)
        if both is not None and both >= self.close_after:
            self._close("close")
            return self.state
        # a fist (the other hand's, or the menu hand's when it's alone): one level up; at the top it closes
        back_t = self._held("back", (other.fist and not me.fist) if other is not None else me.fist, now)
        if back_t is not None:
            s.dwell = 0.0
            if back_t >= self.close_after and "back" not in self._fired:
                self._fired.add("back")
                self._end_slider(now) if s.slider is not None else self._back(now)
            return self.state

        move = self.settings.move
        if s.slider is not None:                     # adjusting: up / down steps
            dy = self._slider_y - pos[1]
            unit = move * max(0.1, float((self._slider_item.get("slider") or {}).get("step", 0.3)))
            want = int(dy / unit + (1e-6 if dy > 0 else -1e-6))
            sl = self._slider_item.get("slider") or {}
            if want != self._slider_done:
                up = want > self._slider_done
                self._slider_done += 1 if up else -1
                s.picked = {"label": f"{self._slider_item.get('label', '')} {'+' if up else '−'}",
                            "action": sl.get("up" if up else "down") or {}, "quiet": True}
            s.slider["value"] = self._slider_done
            s.pointer = (0.0, max(-REACH, min(REACH, -dy / move)))
            if click:
                self._end_slider(now)
            return self.state

        ax, ay = self._anchor
        ox, oy = (pos[0] - ax) / move, (pos[1] - ay) / move
        r = math.hypot(ox, oy)
        if r > REACH:                                # past the ring: the centre comes along
            k = (r - REACH) / r
            self._anchor = (ax + (pos[0] - ax) * k, ay + (pos[1] - ay) * k)
            ox, oy, r = ox * REACH / r, oy * REACH / r, REACH
        n = len(s.items)
        hover = None
        if n and r >= (DEAD * 0.8 if s.hover is not None else DEAD):
            sector = 2 * math.pi / n
            ang = (math.atan2(oy, ox) + math.pi / 2) % (2 * math.pi)   # 0 = up, clockwise (y points down)
            hover = int(round(ang / sector)) % n
            if s.hover is not None and abs((ang - s.hover * sector + math.pi) % (2 * math.pi) - math.pi) < sector * 0.62:
                hover = s.hover                      # stay on it near the border: no flicker
        elif r < DEAD * 0.5:                         # resting in the middle: the centre follows slow drift
            self._anchor = (ax + (pos[0] - ax) * 0.04, ay + (pos[1] - ay) * 0.04)
        s.pointer = (ox, oy)
        if hover != s.hover:
            s.hover, self._hover_since, self._need_leave = hover, now, False
        settled = now - self._level_at >= self.settle
        if hover is None or not settled:
            s.dwell = 0.0
            return self.state
        dwell = self.settings.dwell
        if dwell > 0 and not self._need_leave:
            s.dwell = min(1.0, (now - max(self._hover_since or now, self._level_at + self.settle)) / dwell)
        else:
            s.dwell = 0.0
        if click or (dwell > 0 and s.dwell >= 1.0):
            self._choose(hover, now)
        return self.state

    def _back(self, now: float):
        if self.path:
            self.path.pop()
            self._go(now, "back")
        else:
            self._close("close")

    def _end_slider(self, now: float):
        self._slider_item = None
        if self.settings.close_after_pick.get(self.state.side, True):
            self._close("close")
        else:
            self._go(now, "back")

    def _choose(self, index: int, now: float):
        level = self.level()
        if not 0 <= index < len(level):
            return
        item, s = level[index], self.state
        if item.get("back"):
            self._back(now)
        elif item.get("items"):
            self.path.append(index)
            self._go(now, "enter")
        elif item.get("slider"):
            self._go(now, "slider")
            self._slider_item, self._slider_y, self._slider_done = item, self._pos[1], 0
            s.slider = {"icon": str(item.get("icon", "")), "label": str(item.get("label", "")), "value": 0}
        elif self.settings.close_after_pick.get(s.side, True):
            self._close("pick", picked=item)
        else:                                         # stays open: pinch again to repeat, or move away and back
            s.picked, s.event, s.dwell = item, "pick", 0.0
            self._need_leave, self._level_at = True, now

    def _close(self, event: str, picked: dict | None = None):
        self.state = MenuState(picked=picked, event=event, hand=self.state.hand)
        self.path = []
        self._hold.clear()
        self._fired.clear()
        self._slider_item = None


class DualGesture:
    """Both hands at once: two independent menus, one per hand, each opened, pointed, picked (pinch) and closed
    (fist) with its own hand only. step() returns [right state, left state]."""

    def __init__(self, trees: dict, settings: Settings | None = None, back_label: str = "Back"):
        self.settings = settings or Settings()
        self.ctl = {side: GestureController({"right": trees.get(side) or [], "left": trees.get(side) or []},
                                            settings=self.settings, back_label=back_label)
                    for side in ("right", "left")}

    @property
    def trees(self) -> dict:
        return {s: c.trees.get(s) for s, c in self.ctl.items()}

    @trees.setter
    def trees(self, t: dict):
        for side, c in self.ctl.items():
            c.trees = {"right": t.get(side) or [], "left": t.get(side) or []}

    def step(self, poses, now: float | None = None) -> list:
        now = time.monotonic() if now is None else now
        poses = [p for p in (poses or []) if p is not None][:2]
        flip = {"right": "left", "left": "right"}
        by: dict = {}
        for p in poses:
            side = flip.get(p.side, p.side) if self.settings.swap_hands else p.side
            if side not in ("right", "left") or side in by:
                side = "left" if "right" in by else "right"
            by[side] = p
        out = []
        for side in ("right", "left"):
            c = self.ctl[side]
            c.settings = self.settings
            p = by.get(side)
            if p is not None:                                  # its own hand only, under its own side
                p = Pose(**{**vars(p), "side": flip[side] if self.settings.swap_hands else side})
            st = c.step([p] if p is not None else [], now)
            if st.open:
                st.side = side
            if not st.open and st.arming and st.arming_side != side:
                st.arming = 0.0
            st.other = None                                    # no helper hand in this mode
            out.append(st)
        return out


# ---------------------------------------------------------------- ring layout (the PC overlay and the phone draw the same)
PHONE_RING, PHONE_ITEM = 0.34, 0.085     # ring radius / item radius as a share of the screen's short side
PC_RING, PC_ITEM = 0.24, 0.06
CENTER = 0.13                            # the circle in the middle


def item_radius(n: int, ring: float, item: float) -> float:
    """Item radius (share of the short side): smaller when there are many, so neighbours don't overlap."""
    return min(item, ring * math.sin(math.pi / max(n, 2)) * 0.92)


def ring_centers(n: int, aspect: float, ring: float = PHONE_RING) -> list[tuple[float, float]]:
    """Item centres (0..1 of width / height) on a screen with aspect = width / height, item 0 at the top and
    going clockwise (the same directions GestureController picks by). The phone app draws the same (app.js)."""
    short = min(aspect, 1.0)                       # short side, in units of the height
    rx, ry = ring * short / aspect, ring * short
    return [(0.5 + rx * math.cos(-math.pi / 2 + 2 * math.pi * i / n),
             0.5 + ry * math.sin(-math.pi / 2 + 2 * math.pi * i / n)) for i in range(n)]


# ---------------------------------------------------------------- the menus' default trees
def default_items(lang: str, side: str = "right") -> list[dict]:
    """right hand: Kav and the PC; left hand: media and quick controls (stays open: step through songs)."""
    tr = lang == "tr"
    L = lambda t, e: t if tr else e      # noqa: E731
    keys = lambda *k: {"type": "keys", "keys": list(k)}                                   # noqa: E731
    tool = lambda name, **args: {"type": "tool", "name": name, "args": args}            # noqa: E731
    ask = lambda t, e, screen=False: {"type": "prompt", "prompt": L(t, e), "with_screen": screen}   # noqa: E731
    music = lambda q: {"type": "music", "query": q, "kind": "playlist"}                 # noqa: E731
    timer = lambda m: {"icon": "⏲", "label": L(f"{m} dk", f"{m} min"), "action": tool("set_timer", seconds=m * 60, label="")}  # noqa
    if side == "left":
        return [
            {"icon": "⏯", "label": L("Oynat/Durdur", "Play/Pause"), "action": keys("playpause")},
            {"icon": "⏭", "label": L("Sonraki", "Next"), "action": keys("nexttrack")},
            {"icon": "🔊", "label": L("Ses", "Volume"), "slider": {"up": keys("volumeup"), "down": keys("volumedown"),
                                                                "step": 0.25}},
            {"icon": "📜", "label": L("Kaydır", "Scroll"), "slider": {"up": {"type": "scroll", "amount": 3},
                                                                    "down": {"type": "scroll", "amount": -3},
                                                                    "step": 0.3}},
            {"icon": "🔇", "label": L("Sessiz", "Mute"), "action": keys("volumemute")},
            {"icon": "🗂", "label": L("Sekme", "Tabs"), "slider": {"up": keys("ctrl", "shift", "tab"),
                                                                "down": keys("ctrl", "tab"), "step": 0.5}},
            {"icon": "⏮", "label": L("Önceki", "Previous"), "action": keys("prevtrack")},
            {"icon": "🎵", "label": L("Müzik", "Music"), "items": [
                {"icon": "🌙", "label": L("Sakin", "Chill"), "action": music("chill relaxing")},
                {"icon": "⚡", "label": L("Enerjik", "Energy"), "action": music("energy workout hits")},
                {"icon": "🎧", "label": L("Odak", "Focus"), "action": music("lofi focus study")},
                {"icon": "🇹🇷", "label": L("Türkçe", "Turkish"), "action": music("türkçe pop hits")},
                {"icon": "🔁", "label": L("Baştan", "Restart"), "action": tool("music_control", action="restart")},
            ]},
        ]
    return [
        {"icon": "🎙", "label": L("Konuş", "Talk"), "action": {"type": "listen"}},
        {"icon": "💡", "label": L("Sor", "Ask"), "items": [
            {"icon": "👁", "label": L("Ekrana bak", "Look"), "action": ask("Ekranıma bak, kısaca ne gördüğünü söyle.",
                                                                       "Look at my screen and tell me briefly what you see.", True)},
            {"icon": "⛅", "label": L("Hava", "Weather"), "action": ask("Hava nasıl? Kısaca.", "What's the weather? Briefly.")},
            {"icon": "📅", "label": L("Bugün", "Today"), "action": ask("Bugün neler var? Kısaca.", "What's on today? Briefly.")},
            {"icon": "📍", "label": L("Neredeyim", "Where"), "action": ask("Neredeyim? Kısaca.", "Where am I? Briefly.")},
            {"icon": "❓", "label": L("Bu ne?", "What's this?"), "action": ask(
                "Ekranımda şu an açık olanı açıkla ya da ne yapmam gerektiğini söyle. Kısaca.",
                "Explain what's open on my screen right now, or what I should do. Briefly.", True)},
        ]},
        {"icon": "⏲", "label": L("Zamanlayıcı", "Timer"), "items": [timer(1), timer(5), timer(10), timer(25)]},
        {"icon": "🖥", "label": L("Bilgisayar", "PC"), "items": [
            {"icon": "🗔", "label": L("Masaüstü", "Desktop"), "action": keys("win", "d")},
            {"icon": "🔀", "label": L("Pencereler", "Windows"), "action": keys("win", "tab")},
            {"icon": "📸", "label": L("Ekran al", "Snip"), "action": keys("win", "shift", "s")},
            {"icon": "📊", "label": L("Görevler", "Tasks"), "action": keys("ctrl", "shift", "esc")},
            {"icon": "🔒", "label": L("Kilitle", "Lock"), "action": tool("pc_control", action="lock")},
        ]},
        {"icon": "📁", "label": L("Dosyalar", "Files"), "items": [
            {"icon": "🕘", "label": L("Son dosya", "Last file"), "action": tool("recent_files", open=True)},
            {"icon": "⬇", "label": L("Son indirilen", "Last download"),
             "action": tool("search_files", folder="Downloads", days=30, open=True)},
            {"icon": "📂", "label": L("İndirilenler", "Downloads"), "action": tool("open_path", path="~/Downloads")},
            {"icon": "🗂", "label": L("Masaüstü", "Desktop"), "action": tool("open_path", path="~/Desktop")},
        ]},
        {"icon": "📝", "label": L("Not al", "Notes"), "action": {"type": "meeting_toggle"}},
        {"icon": "✨", "label": L("Yeni sohbet", "New chat"), "action": {"type": "new_conversation"}},
        {"icon": "✋", "label": L("Sus", "Stop"), "action": {"type": "stop"}},
    ]


# ---------------------------------------------------------------- one-line entries (config.yaml)
_SIMPLE_WORDS = {"app": "app", "aç": "app", "ask": "ask", "sor": "ask", "look": "look", "bak": "look",
                 "timer": "timer", "sayaç": "timer", "music": "music", "müzik": "music", "listen": "listen",
                 "dinle": "listen", "stop": "stop", "sus": "stop", "new": "new", "yeni": "new"}
_RING_KEYS = {"icon", "label", "action", "items", "slider", "back"}


def _low(s: str) -> str:
    """Lower case; the Turkish dotted capital İ becomes i (a plain I becomes i, as in English)."""
    return s.replace("İ", "i").lower()


def _icon_label(text: str) -> tuple[str | None, str]:
    """"🎵 Müzik" -> ("🎵", "Müzik"): the first word is the icon when it has no letters or digits; else None."""
    word, _, rest = text.strip().partition(" ")
    if word and not any(c.isalnum() for c in word):
        return word, rest.strip()
    return None, text.strip()


def _as_list(v) -> list:
    return [] if v is None else v if isinstance(v, list) else [v]


def _key_names(combo: str) -> list[str] | None:
    """["ctrl", "c"] for "ctrl+c" if every part is a key pyautogui presses (the keys action), else None."""
    try:
        import pyautogui                                  # lazy: only for entries that could be key names
    except Exception as e:
        log.warning("hand menu: keyboard keys not available (%s)", e)
        return None
    valid = {str(k).lower() for k in pyautogui.KEYBOARD_KEYS}
    names = combo.split("+")
    return names if all(n in valid for n in names) else None


def _simple_action(what: str, label: str) -> tuple[str, dict] | None:
    """(default icon, action) for the "what it does" part of a one-line entry, or None if it isn't understood."""
    if not what:
        return None
    low = _low(what)
    domain = r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?"
    if re.fullmatch(r"https?://\S+", low) or re.fullmatch(domain, low):
        url = what if low.startswith("http") else "https://" + what
        return "🌐", {"type": "tool", "name": "open_url", "args": {"url": url}}
    m = re.match(r"([^\s:]+)\s*:?\s*(.*)$", what)          # the first word (or "ask:" with a colon), then the rest
    if m is None:
        return None
    word, rest = _SIMPLE_WORDS.get(_low(m.group(1))), m.group(2).strip()
    if word is None:                                     # a key combination: ctrl+c, win+shift+s, f5, volumeup
        combo = re.sub(r"\s*\+\s*", "+", low)
        names = _key_names(combo) if re.fullmatch(r"[a-z0-9_+]+", combo) else None
        return ("⌨", {"type": "keys", "keys": names}) if names else None
    if word == "app" and rest:
        return "🚀", {"type": "tool", "name": "open_application", "args": {"name": rest}}
    if word == "ask" and rest:
        return "💬", {"type": "prompt", "prompt": rest, "with_screen": False}
    if word == "look" and rest:
        return "👁", {"type": "prompt", "prompt": rest, "with_screen": True}
    if word == "music" and rest:
        return "🎵", {"type": "music", "query": rest, "kind": "playlist"}
    if word == "timer":
        try:
            minutes = float(rest.replace(",", "."))
        except ValueError:
            return None
        if not (math.isfinite(minutes) and minutes > 0):
            return None
        return "⏲", {"type": "tool", "name": "set_timer", "args": {"seconds": int(minutes * 60), "label": label}}
    plain = {"listen": ("🎙", {"type": "listen"}), "stop": ("✋", {"type": "stop"}),
             "new": ("✨", {"type": "new_conversation"})}
    if word in plain and rest.lower() in ("", "sohbet", "chat"):
        return plain[word]
    return None


def simple_item(entry) -> dict | None:
    """A menu item from one line, "[emoji ]Label = what it does" (a complete dict is returned as it is):
    app NAME / aç NAME, a web address or a bare domain, ask / sor TEXT (ask: also with a colon), look / bak TEXT
    (with the screen), timer N / sayaç N (minutes), music TEXT / müzik TEXT, listen / dinle, stop / sus,
    new / yeni, and key combinations such as ctrl+c or f5. None, with a warning, if it can't be understood."""
    if isinstance(entry, dict):
        return entry
    parts = re.split(r"\s*=\s*", entry, maxsplit=1) if isinstance(entry, str) else []
    if len(parts) != 2:
        log.warning("hand menu: %r isn't 'Label = what it does'; skipped", entry)
        return None
    head, label = _icon_label(parts[0])
    found = _simple_action(parts[1].strip(), label) if label else None
    if found is None:
        log.warning("hand menu: couldn't understand %r; skipped", entry)
        return None
    default, action = found
    return {"icon": head or default, "label": label, "action": action}


def _menu_item(entry) -> dict | None:
    """simple_item, plus a sub-ring {"Title": [entries]} (icon 📂 unless the title starts with one) and
    items inside a ring given as mappings."""
    if isinstance(entry, dict):
        if len(entry) == 1 and isinstance(next(iter(entry.values())), list) and not set(entry) & _RING_KEYS:
            (title, sub), = entry.items()
            head, label = _icon_label(str(title))
            if not label:
                log.warning("hand menu: a sub-ring needs a title; skipped %r", entry)
                return None
            return {"icon": head or "📂", "label": label, "items": _menu_items(sub)}
        if isinstance(entry.get("items"), list):
            return {**entry, "items": _menu_items(entry["items"])}
        return entry
    return simple_item(entry)


def _menu_items(entries) -> list[dict]:
    """The usable items of a list of entries (lines, mappings, sub-rings); the others are skipped."""
    if not isinstance(entries, list):
        return []
    return [it for it in (_menu_item(e) for e in entries) if it is not None]


def _edit_ring(tree: list[dict], remove, add) -> list[dict]:
    """The top ring with a hand's remove: labels taken out and its add: entries put in (an added item with the
    label of an existing one replaces it in place). Nothing set: the same list."""
    if not remove and not add:
        return tree
    gone = {_low(str(r)).strip() for r in _as_list(remove)}

    def names(it: dict) -> set[str]:
        return {_low(str(it.get("label", ""))).strip(), _low(f"{it.get('icon', '')} {it.get('label', '')}").strip()}

    ring = [it for it in tree if not names(it) & gone]
    for entry in _menu_items(_as_list(add)):
        label = _low(str(entry.get("label", ""))).strip()
        at = next((i for i, it in enumerate(ring) if _low(str(it.get("label", ""))).strip() == label), None)
        if at is None:
            ring.append(entry)
        else:
            ring[at] = entry
    return ring
