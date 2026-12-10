"""The hand menu: a ring of options drawn over the whole screen, picked with the hand in front of the webcam
(open palm opens it, the index finger points, a pinch or holding still picks, a fist closes). The window
never takes mouse clicks or focus: everything under it keeps working."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from .hud import THEMES

ITEM_R = 58          # item circle radius (px)


def _round_pen(color, width):
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


class GestureMenu(QWidget):
    def __init__(self, items: list[dict], hint: str):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.items, self.hint = items, hint
        self.accent, self.glass = THEMES["jarvis"]
        self.state = None
        self._fade = 0.0                       # 0..1 open animation
        self._anim = QTimer(self, interval=16, timeout=self._tick)
        geo = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(geo)

    def set_theme(self, name: str):
        self.accent, self.glass = THEMES.get(name, THEMES["jarvis"])
        self.update()

    # ---- layout
    def centers(self) -> list[QPointF]:
        w, h = self.width(), self.height()
        r = min(w, h) * 0.30
        n = len(self.items)
        return [QPointF(w / 2 + r * math.cos(-math.pi / 2 + 2 * math.pi * i / n),
                        h / 2 + r * math.sin(-math.pi / 2 + 2 * math.pi * i / n)) for i in range(n)]

    def hit(self, x: float, y: float) -> int | None:
        """(x, y) as 0..1 of the screen -> the item under it (a generous target: hands aren't mice)."""
        p = QPointF(x * self.width(), y * self.height())
        best, dist = None, ITEM_R * 1.45
        for i, c in enumerate(self.centers()):
            d = math.hypot(p.x() - c.x(), p.y() - c.y())
            if d < dist:
                best, dist = i, d
        return best

    # ---- state from the tracker (Qt thread)
    def show_state(self, st):
        self.state = st
        visible = st is not None and (st.open or st.arming > 0)
        if visible and not self.isVisible():
            self._fade = 0.0
            self.show()
            self._anim.start()
        elif not visible and self.isVisible():
            self.hide()
            self._anim.stop()
        self.update()

    def _tick(self):
        if self._fade < 1:
            self._fade = min(1.0, self._fade + 0.12)
            self.update()

    # ---- drawing
    def paintEvent(self, _):
        st = self.state
        if st is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        acc = self.accent
        if not st.open:                       # palm held: a ring filling up where the hand is
            if st.arming > 0 and st.hand:
                c = QPointF(st.hand[0] * w, st.hand[1] * h)
                p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 70), 6))
                p.drawEllipse(c, 34, 34)
                p.setPen(_round_pen(acc, 6))
                p.drawArc(QRectF(c.x() - 34, c.y() - 34, 68, 68), 90 * 16, int(-360 * 16 * st.arming))
            return
        f = self._fade
        p.fillRect(self.rect(), QColor(0, 0, 0, int(70 * f)))
        cx, cy = w / 2, h / 2
        # centre: the hint
        g = QRadialGradient(QPointF(cx, cy), 120)
        g.setColorAt(0, QColor(self.glass.red(), self.glass.green(), self.glass.blue(), int(210 * f)))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(g)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), 120, 120)
        p.setPen(QColor(226, 232, 240, int(200 * f)))
        p.setFont(QFont("Segoe UI", 11))
        p.drawText(QRectF(cx - 110, cy - 40, 220, 80), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.hint)
        # the ring of items
        for i, (c, item) in enumerate(zip(self.centers(), self.items)):
            hover = st.hover == i
            r = ITEM_R * (1.14 if hover else 1.0) * (0.6 + 0.4 * f)
            fill = QColor(acc.red(), acc.green(), acc.blue(), 150) if hover else \
                QColor(self.glass.red(), self.glass.green(), self.glass.blue(), int(215 * f))
            p.setBrush(fill)
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), int(230 * f)), 2.5 if hover else 1.5))
            p.drawEllipse(c, r, r)
            if hover and st.dwell > 0:                # keep pointing to pick: the ring fills
                p.setPen(_round_pen(QColor(255, 255, 255, 230), 5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(QRectF(c.x() - r - 7, c.y() - r - 7, 2 * r + 14, 2 * r + 14), 90 * 16, int(-360 * 16 * st.dwell))
            p.setPen(QColor(255, 255, 255, int(255 * f)))
            p.setFont(QFont("Segoe UI Emoji", 22))
            p.drawText(QRectF(c.x() - r, c.y() - r * 0.75, 2 * r, r * 0.95), Qt.AlignmentFlag.AlignCenter,
                       item.get("icon", "•"))
            p.setFont(QFont("Segoe UI Semibold", 10))
            p.drawText(QRectF(c.x() - r - 10, c.y() + r * 0.15, 2 * r + 20, r * 0.7), Qt.AlignmentFlag.AlignCenter,
                       item.get("label", ""))
        # the pointer
        if st.pointer:
            c = QPointF(st.pointer[0] * w, st.pointer[1] * h)
            glow = QRadialGradient(c, 26)
            glow.setColorAt(0, QColor(acc.red(), acc.green(), acc.blue(), 200))
            glow.setColorAt(1, QColor(acc.red(), acc.green(), acc.blue(), 0))
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(c, 26, 26)
            p.setBrush(QColor(255, 255, 255))
            p.drawEllipse(c, 6, 6)
        p.end()
