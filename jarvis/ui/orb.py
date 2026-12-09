"""The animated orb: a glowing, organically wobbling blob whose colour and motion encode state,
and whose amplitude follows the microphone (listening) or Jarvis's voice (speaking)."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QRadialGradient, QConicalGradient, QPen
from PySide6.QtWidgets import QWidget

PALETTE = {  # state -> (primary, secondary, base wobble, spin speed)
    "loading":   ("#6b7a99", "#a6b3d1", 0.025, 0.4),
    "idle":      ("#3a6df0", "#23d5ff", 0.035, 0.25),
    "listening": ("#00e5ff", "#2bffb8", 0.060, 0.6),
    "thinking":  ("#8a5cff", "#ff4fd8", 0.080, 2.2),
    "speaking":  ("#4d8bff", "#b8f2ff", 0.050, 0.8),
    "confirm":   ("#ffb02e", "#ff6a3d", 0.060, 0.9),
    "error":     ("#ff3b5c", "#ff8a3d", 0.050, 0.5),
}

THEMES = {
    "jarvis": PALETTE,
    # private mode: red and black
    "private": {
        "loading":   ("#3a0a0e", "#7a1a22", 0.025, 0.4),
        "idle":      ("#5c0008", "#ff1f3d", 0.035, 0.25),
        "listening": ("#ff1f3d", "#ff7a7a", 0.060, 0.6),
        "thinking":  ("#2a0004", "#ff003c", 0.080, 2.2),
        "speaking":  ("#8a0010", "#ff4d5e", 0.050, 0.8),
        "confirm":   ("#ff5a00", "#ff1f3d", 0.060, 0.9),
        "error":     ("#ff0000", "#600000", 0.050, 0.5),
    },
    "girlfriend": {
        "loading":   ("#7a4a66", "#c79ab5", 0.025, 0.4),
        "idle":      ("#d63384", "#ff9ccf", 0.035, 0.25),
        "listening": ("#ff5fa8", "#ffc2e0", 0.060, 0.6),
        "thinking":  ("#a64dff", "#ff5fa8", 0.080, 2.2),
        "speaking":  ("#ff4d94", "#ffd6ea", 0.050, 0.8),
        "confirm":   ("#ffb02e", "#ff6a3d", 0.060, 0.9),
        "error":     ("#ff3b5c", "#ff8a3d", 0.050, 0.5),
    },
}


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor.fromRgbF(_lerp(c1.redF(), c2.redF(), t), _lerp(c1.greenF(), c2.greenF(), t),
                           _lerp(c1.blueF(), c2.blueF(), t), _lerp(c1.alphaF(), c2.alphaF(), t))


class Orb(QWidget):
    clicked = Signal()

    def __init__(self, size: int = 200, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)
        self.state = "loading"
        self.palette = PALETTE
        p, s, w, sp = PALETTE["loading"]
        self.c1, self.c2, self.wobble, self.spin = QColor(p), QColor(s), w, sp
        self.level = 0.0          # smoothed audio level 0..1
        self._target_level = 0.0
        self._t0 = time.monotonic()
        self._angle = 0.0
        self._last = time.monotonic()
        self._press_pos = None
        timer = QTimer(self)
        timer.timeout.connect(self._tick)
        timer.start(16)

    # --- inputs
    def set_theme(self, name: str):
        self.palette = THEMES.get(name, PALETTE)     # colours glide over on the next frames

    def set_state(self, state: str):
        self.state = state if state in PALETTE else "idle"

    def set_level(self, level: float):
        self._target_level = max(self._target_level, float(level))

    # --- animation
    def _tick(self):
        now = time.monotonic()
        dt = min(0.05, now - self._last)
        self._last = now
        p, s, w, sp = self.palette[self.state]
        k = min(1.0, dt * 4.0)
        self.c1 = _lerp_color(self.c1, QColor(p), k)
        self.c2 = _lerp_color(self.c2, QColor(s), k)
        self.wobble = _lerp(self.wobble, w, k)
        self.spin = _lerp(self.spin, sp, k)
        # fast attack, slow release
        tgt = self._target_level if self.state in ("listening", "speaking", "confirm") else 0.0
        self.level = _lerp(self.level, tgt, 0.5 if tgt > self.level else 0.08)
        self._target_level *= 0.6
        self._angle += self.spin * dt * 60.0
        self.update()

    def _blob(self, cx, cy, r, t, seed, amp) -> QPainterPath:
        path = QPainterPath()
        n = 120
        for i in range(n + 1):
            th = 2 * math.pi * i / n
            d = (math.sin(3 * th + t * 1.3 + seed) * 0.5 +
                 math.sin(5 * th - t * 1.7 + seed * 2) * 0.3 +
                 math.sin(2 * th + t * 0.9 + seed * 3) * 0.4)
            rr = r * (1 + d * amp)
            pt = QPointF(cx + rr * math.cos(th), cy + rr * math.sin(th))
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        path.closeSubpath()
        return path

    def paintEvent(self, _):
        t = time.monotonic() - self._t0
        w, h = self.width(), self.height()
        cx, cy = w / 2, h / 2
        breathe = 1 + 0.03 * math.sin(t * (1.2 if self.state != "thinking" else 3.0))
        base_r = min(w, h) * 0.26 * breathe * (1 + self.level * 0.35)
        amp = self.wobble + self.level * 0.22

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # outer glow
        glow = QRadialGradient(cx, cy, base_r * 1.9)
        g1 = QColor(self.c1); g1.setAlphaF(0.40 + 0.3 * self.level)
        g2 = QColor(self.c2); g2.setAlphaF(0.18)
        glow.setColorAt(0.0, g1)
        glow.setColorAt(0.45, g2)
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(cx, cy), base_r * 1.9, base_r * 1.9)

        # two layered blobs, additive
        p.setCompositionMode(QPainter.CompositionMode_Plus)
        for seed, col, scale in ((0.0, self.c1, 1.0), (2.1, self.c2, 0.92)):
            grad = QRadialGradient(cx - base_r * 0.25, cy - base_r * 0.3, base_r * 1.4)
            inner = _lerp_color(col, QColor("white"), 0.22)
            inner.setAlphaF(0.62)
            outer = QColor(col); outer.setAlphaF(0.30)
            grad.setColorAt(0.0, inner)
            grad.setColorAt(1.0, outer)
            p.setBrush(grad)
            p.drawPath(self._blob(cx, cy, base_r * scale, t * (1 + self.spin * 0.4), seed, amp))

        # thinking / loading: rotating arc ring
        if self.state in ("thinking", "loading", "confirm"):
            cg = QConicalGradient(cx, cy, -self._angle)
            hi = QColor(self.c2); hi.setAlphaF(0.9)
            cg.setColorAt(0.0, hi)
            cg.setColorAt(0.35, QColor(0, 0, 0, 0))
            cg.setColorAt(1.0, QColor(0, 0, 0, 0))
            pen = QPen(cg, 3.0)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            ring = base_r * 1.45
            p.drawEllipse(QPointF(cx, cy), ring, ring)

        # specular core
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        core = QRadialGradient(cx, cy, base_r * 0.55)
        core.setColorAt(0.0, QColor(255, 255, 255, int(45 + 90 * self.level)))
        core.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(core)
        p.drawEllipse(QPointF(cx, cy), base_r * 0.55, base_r * 0.55)
        p.end()

    # click (but not drag) toggles listening
    def mousePressEvent(self, e):
        self._press_pos = e.globalPosition().toPoint()
        e.ignore()   # let the window start a drag

    def mouseReleaseEvent(self, e):
        if self._press_pos is not None and (e.globalPosition().toPoint() - self._press_pos).manhattanLength() < 6:
            if e.button() == Qt.LeftButton:
                self.clicked.emit()
        self._press_pos = None
        e.ignore()
