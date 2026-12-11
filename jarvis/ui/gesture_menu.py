"""The hand menu: a ring of options drawn over the whole screen, picked with the hands in front of the webcam.
A tree: items with sub-items open their own ring; the centre of the ring goes back up. Open palm opens it, the
index finger points, a pinch (either hand) or holding still picks, a fist goes back, two fists close.
The window never takes mouse clicks or focus: everything under it keeps working."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from .. import hands
from .hud import THEMES


def _round_pen(color, width):
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


class GestureMenu(QWidget):
    def __init__(self, hint: str, back: str = "Back"):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.hint, self.back = hint, back
        self.accent, self.glass = THEMES["jarvis"]
        self.state = None
        self._fade = 0.0                       # 0..1 open / level-change animation
        self._anim = QTimer(self, interval=16, timeout=self._tick)
        self.setGeometry(QGuiApplication.primaryScreen().geometry())

    def set_theme(self, name: str):
        self.accent, self.glass = THEMES.get(name, THEMES["jarvis"])
        self.update()

    # ---- state from the tracker (Qt thread)
    def show_state(self, st):
        self.state = st
        visible = st is not None and (st.open or st.arming > 0)
        if st is not None and st.event in ("open", "enter", "back"):
            self._fade = 0.0                    # each new ring grows in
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
        short = min(w, h)
        acc = self.accent
        a = lambda c, alpha: QColor(c.red(), c.green(), c.blue(), int(alpha))   # noqa: E731
        if not st.open:                       # palm held: a ring filling up where the hand is
            if st.arming > 0 and st.hand:
                c = QPointF(st.hand[0] * w, st.hand[1] * h)
                p.setPen(QPen(a(acc, 70), 6))
                p.drawEllipse(c, 34, 34)
                p.setPen(_round_pen(acc, 6))
                p.drawArc(QRectF(c.x() - 34, c.y() - 34, 68, 68), 90 * 16, int(-360 * 16 * st.arming))
            return
        f = self._fade
        p.fillRect(self.rect(), QColor(0, 0, 0, int(80 * f)))
        cx, cy = w / 2, h / 2
        # centre: where you are, and "back" when inside a branch
        cr = hands.CENTER * short
        back_hover = st.hover == hands.BACK
        g = QRadialGradient(QPointF(cx, cy), cr * 1.3)
        g.setColorAt(0, a(acc, 150) if back_hover else a(self.glass, 225 * f))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(g)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), cr * 1.3, cr * 1.3)
        if st.crumbs:
            p.setPen(QPen(a(acc, 200 * f), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), cr, cr)
            if back_hover and st.dwell > 0:
                p.setPen(_round_pen(QColor(255, 255, 255, 230), 5))
                p.drawArc(QRectF(cx - cr - 6, cy - cr - 6, 2 * cr + 12, 2 * cr + 12), 90 * 16, int(-360 * 16 * st.dwell))
            p.setPen(QColor(255, 255, 255, int(240 * f)))
            p.setFont(QFont("Segoe UI Semibold", 13))
            p.drawText(QRectF(cx - cr, cy - cr * 0.55, 2 * cr, cr * 0.5), Qt.AlignmentFlag.AlignCenter, "⬅ " + self.back)
            p.setPen(QColor(148, 163, 184, int(230 * f)))
            p.setFont(QFont("Segoe UI", 10))
            p.drawText(QRectF(cx - cr * 1.2, cy, 2.4 * cr, cr * 0.6), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       " › ".join(st.crumbs))
        else:
            p.setPen(QColor(226, 232, 240, int(200 * f)))
            p.setFont(QFont("Segoe UI", 10))
            p.drawText(QRectF(cx - cr * 1.3, cy - cr, 2.6 * cr, 2 * cr),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.hint)
        # the ring of items
        n = len(st.items)
        ir = hands.item_radius(n, hands.PC_RING, hands.PC_ITEM) * short
        grow = 0.6 + 0.4 * f
        for i, ((x, y), item) in enumerate(zip(hands.ring_centers(n, w / h, hands.PC_RING), st.items)):
            c = QPointF(cx + (x * w - cx) * grow, cy + (y * h - cy) * grow)
            hover = st.hover == i
            r = ir * (1.14 if hover else 1.0)
            p.setBrush(a(acc, 150) if hover else a(self.glass, 220 * f))
            p.setPen(QPen(a(acc, 230 * f), 2.5 if hover else 1.5))
            p.drawEllipse(c, r, r)
            if item.get("branch"):             # has a sub-ring: a small outer arc
                p.setPen(QPen(a(acc, 200 * f), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(c, r + 5, r + 5)
            if hover and st.dwell > 0:          # keep pointing to pick: the ring fills
                p.setPen(_round_pen(QColor(255, 255, 255, 230), 5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(QRectF(c.x() - r - 9, c.y() - r - 9, 2 * r + 18, 2 * r + 18), 90 * 16, int(-360 * 16 * st.dwell))
            p.setPen(QColor(255, 255, 255, int(255 * f)))
            p.setFont(QFont("Segoe UI Emoji", max(10, int(r * 0.36))))
            p.drawText(QRectF(c.x() - r, c.y() - r * 0.75, 2 * r, r * 0.95), Qt.AlignmentFlag.AlignCenter,
                       item.get("icon") or "•")
            p.setFont(QFont("Segoe UI Semibold", max(8, int(r * 0.17))))
            label = item.get("label", "") + (" ›" if item.get("branch") else "")
            p.drawText(QRectF(c.x() - r - 12, c.y() + r * 0.15, 2 * r + 24, r * 0.7), Qt.AlignmentFlag.AlignCenter, label)
        # the second hand (clicks / goes back)
        if st.other:
            c = QPointF(st.other[0] * w, st.other[1] * h)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 140), 2, Qt.PenStyle.DashLine))
            p.drawEllipse(c, 16, 16)
        # the pointer
        if st.pointer:
            c = QPointF(st.pointer[0] * w, st.pointer[1] * h)
            glow = QRadialGradient(c, 26)
            glow.setColorAt(0, a(acc, 200))
            glow.setColorAt(1, a(acc, 0))
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(c, 26, 26)
            p.setBrush(QColor(255, 255, 255))
            p.drawEllipse(c, 6, 6)
        p.end()
