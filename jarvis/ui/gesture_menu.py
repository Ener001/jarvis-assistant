"""The hand menu: a ring of options drawn over the whole screen, driven by your hands in front of the webcam.
Each hand has its own menu (the right hand's in the theme colour, the left hand's in amber). Hold an open palm to
open it; move the hand a little toward an item to point at it; pinch (either hand) or rest on it to pick. Items
with sub-items open their own ring, a slider item (volume, scroll…) follows the hand up and down, a fist goes
back, two fists close. The window never takes mouse clicks or focus: everything under it keeps working."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from .. import hands
from .hud import THEMES

LEFT_COLOUR = QColor(245, 165, 36)


def _round_pen(color, width):
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


class GestureMenu(QWidget):
    def __init__(self, tr: bool = False):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        L = lambda t, e: t if tr else e     # noqa: E731
        self.text = {"right": L("Sağ el", "Right hand"), "left": L("Sol el", "Left hand"),
                     "hint": L("elini kaydır → seç\nçimdikle ya da bekle\nyumruk = geri",
                               "move your hand → point\npinch or rest to pick\nfist = back"),
                     "slider": L("elini yukarı / aşağı\nçimdik = tamam", "move your hand up / down\npinch = done")}
        self.accent, self.glass = THEMES["jarvis"]
        self.state = None
        self.states: list = []
        self._fade = 0.0                       # 0..1 open / level-change animation
        self._anim = QTimer(self, interval=16, timeout=self._tick)
        self.setGeometry(QGuiApplication.primaryScreen().geometry())

    def set_theme(self, name: str):
        self.accent, self.glass = THEMES.get(name, THEMES["jarvis"])
        self.update()

    # ---- state from the tracker (Qt thread)
    def show_state(self, st):
        states = [] if st is None else (list(st) if isinstance(st, (list, tuple)) else [st])
        self.states = [s for s in states if s is not None]
        self.state = next((s for s in self.states if s.open), self.states[0] if self.states else None)
        visible = any(s.open or s.arming > 0 for s in self.states)
        if any(s.event in ("open", "enter", "back", "slider") for s in self.states):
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

    def _colour(self, side: str) -> QColor:
        return LEFT_COLOUR if side == "left" else self.accent

    # ---- drawing
    def paintEvent(self, _):
        if not self.states:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        opened = [s for s in self.states if s.open]
        if opened:
            p.fillRect(self.rect(), QColor(0, 0, 0, int(90 * self._fade)))
        for st in self.states:
            if not (st.open or st.arming > 0):
                continue
            if len(opened) == 2 and st.open:   # both hands: each ring on its own side, a little smaller
                cx = w * (0.7 if st.side == "right" else 0.3)
                self._paint_one(p, st, cx, h / 2, 0.78)
            else:
                self._paint_one(p, st, w / 2, h / 2, 1.0)
        p.end()

    def _paint_one(self, p, st, cx, cy, k):
        w, h = self.width(), self.height()
        short = min(w, h)
        a = lambda c, alpha: QColor(c.red(), c.green(), c.blue(), max(0, min(255, int(alpha))))   # noqa: E731
        if not st.open:                       # palm held: a ring filling up where the hand is
            if st.arming > 0 and st.hand:
                acc = self._colour(st.arming_side)
                c = QPointF(st.hand[0] * w, st.hand[1] * h)
                p.setPen(QPen(a(acc, 70), 6))
                p.drawEllipse(c, 34, 34)
                p.setPen(_round_pen(acc, 6))
                p.drawArc(QRectF(c.x() - 34, c.y() - 34, 68, 68), 90 * 16, int(-360 * 16 * st.arming))
                p.setPen(QColor(255, 255, 255, 230))
                p.setFont(QFont("Segoe UI Semibold", 11))
                p.drawText(QRectF(c.x() - 80, c.y() + 40, 160, 24), Qt.AlignmentFlag.AlignCenter,
                           self.text.get(st.arming_side, ""))
            return
        acc = self._colour(st.side)
        f = self._fade
        ring = hands.PC_RING * short * k
        cr = hands.CENTER * short * k
        if st.slider is not None:
            self._slider(p, st, acc, f, cx, cy, ring, a)
            return
        n = len(st.items)
        # the band the items sit on, and the hovered item's slice of it
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(a(acc, 40 * f), ring * 0.55))
        p.drawEllipse(QPointF(cx, cy), ring, ring)
        if st.hover is not None and n:
            span = 360.0 / n
            mid = 90 - st.hover * span            # Qt: degrees counter-clockwise from 3 o'clock
            path = QPainterPath()
            outer, inner = ring * 1.32, cr * 1.05
            path.arcMoveTo(QRectF(cx - outer, cy - outer, 2 * outer, 2 * outer), mid - span / 2)
            path.arcTo(QRectF(cx - outer, cy - outer, 2 * outer, 2 * outer), mid - span / 2, span)
            path.arcTo(QRectF(cx - inner, cy - inner, 2 * inner, 2 * inner), mid + span / 2, -span)
            path.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(a(acc, 60 + 60 * st.dwell))
            p.drawPath(path)
        # centre: whose menu, where you are, what to do
        g = QRadialGradient(QPointF(cx, cy), cr * 1.25)
        g.setColorAt(0, a(self.glass, 235 * f))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(g)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), cr * 1.25, cr * 1.25)
        p.setPen(QPen(a(acc, 200 * f), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), cr, cr)
        title = self.text.get(st.side, "") + ("  ›  " + " › ".join(st.crumbs) if st.crumbs else "")
        p.setPen(a(acc, 255 * f))
        p.setFont(QFont("Segoe UI Semibold", 12))
        p.drawText(QRectF(cx - cr * 1.1, cy - cr * 0.72, 2.2 * cr, cr * 0.5),
                   Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, title)
        hint = self.text["hint"]
        if st.side == "left" and not st.crumbs:          # the media menu: what's playing, in the middle
            from .. import media
            media.want(5)
            m = media.latest()
            if m and m.get("title"):
                hint = ("♪ " if m.get("status") == "Playing" else "❚❚ ") + m["title"][:28] + (
                    "\n" + m["artist"][:28] if m.get("artist") else "")
        p.setPen(QColor(226, 232, 240, int(210 * f)))
        p.setFont(QFont("Segoe UI", 9))
        p.drawText(QRectF(cx - cr * 0.95, cy - cr * 0.22, 1.9 * cr, cr * 0.95),
                   Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, hint)
        # the items
        ir = hands.item_radius(n, hands.PC_RING, hands.PC_ITEM) * short * k
        grow = (0.6 + 0.4 * f) * k
        for i, ((x, y), item) in enumerate(zip(hands.ring_centers(n, w / h, hands.PC_RING), st.items)):
            c = QPointF(cx + (x * w - w / 2) * grow, cy + (y * h - h / 2) * grow)
            hover = st.hover == i
            r = ir * (1.16 if hover else 1.0)
            back = item.get("back")
            p.setBrush(a(acc, 170) if hover else a(self.glass, (170 if back else 225) * f))
            p.setPen(QPen(a(acc, 230 * f), 2.5 if hover else 1.5, Qt.PenStyle.DashLine if back else Qt.PenStyle.SolidLine))
            p.drawEllipse(c, r, r)
            if item.get("branch") or item.get("slider"):   # opens something: a small outer ring
                p.setPen(QPen(a(acc, 200 * f), 2, Qt.PenStyle.DotLine if item.get("slider") else Qt.PenStyle.SolidLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(c, r + 5, r + 5)
            if hover and st.dwell > 0:          # resting on it: the ring fills, then it's picked
                p.setPen(_round_pen(QColor(255, 255, 255, 235), 5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(QRectF(c.x() - r - 9, c.y() - r - 9, 2 * r + 18, 2 * r + 18), 90 * 16, int(-360 * 16 * st.dwell))
            p.setPen(QColor(255, 255, 255, int(255 * f)))
            p.setFont(QFont("Segoe UI Emoji", max(10, int(r * 0.38))))
            p.drawText(QRectF(c.x() - r, c.y() - r * 0.78, 2 * r, r * 0.98), Qt.AlignmentFlag.AlignCenter,
                       item.get("icon") or "•")
            p.setFont(QFont("Segoe UI Semibold", max(8, int(r * 0.19))))
            label = item.get("label", "") + (" ›" if item.get("branch") else " ↕" if item.get("slider") else "")
            p.drawText(QRectF(c.x() - r - 14, c.y() + r * 0.18, 2 * r + 28, r * 0.7), Qt.AlignmentFlag.AlignCenter, label)
        self._others(p, st, w, h)
        # the cursor: where your hand points, from the centre
        if st.pointer:
            ox, oy = st.pointer
            c = QPointF(cx + ox * ring, cy + oy * ring)
            p.setPen(QPen(a(acc, 90), 2))
            p.drawLine(QPointF(cx, cy), c)
            glow = QRadialGradient(c, 24)
            glow.setColorAt(0, a(acc, 220))
            glow.setColorAt(1, a(acc, 0))
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(c, 24, 24)
            p.setBrush(QColor(255, 255, 255))
            p.drawEllipse(c, 6, 6)

    def _others(self, p, st, w, h):
        if st.other:                           # the other hand: pinch = pick, fist = back
            c = QPointF(st.other[0] * w, st.other[1] * h)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 150), 2, Qt.PenStyle.DashLine))
            p.drawEllipse(c, 16, 16)

    def _slider(self, p, st, acc, f, cx, cy, ring, a):
        """Adjusting (volume, scroll…): a track; the knob follows the hand; each notch is one step."""
        sl = st.slider
        top, bottom = cy - ring * hands.REACH, cy + ring * hands.REACH
        p.setPen(_round_pen(a(acc, 90 * f), 14))
        p.drawLine(QPointF(cx, top), QPointF(cx, bottom))
        ky = cy + (st.pointer[1] if st.pointer else 0.0) * ring
        p.setPen(_round_pen(a(acc, 230 * f), 14))
        p.drawLine(QPointF(cx, cy), QPointF(cx, ky))
        p.setPen(QPen(QColor(255, 255, 255, int(160 * f)), 2))
        p.drawLine(QPointF(cx - 22, cy), QPointF(cx + 22, cy))
        p.setBrush(QColor(255, 255, 255))
        p.setPen(QPen(a(acc, 255), 3))
        p.drawEllipse(QPointF(cx, ky), 15, 15)
        v = int(sl.get("value", 0))
        box = QRectF(cx + 40, cy - 70, 320, 140)
        p.setPen(QColor(255, 255, 255, int(255 * f)))
        p.setFont(QFont("Segoe UI Emoji", 30))
        p.drawText(QRectF(box.x(), box.y(), 60, 60), Qt.AlignmentFlag.AlignCenter, sl.get("icon") or "•")
        p.setFont(QFont("Segoe UI Semibold", 18))
        p.drawText(QRectF(box.x() + 66, box.y(), 250, 60), Qt.AlignmentFlag.AlignVCenter,
                   f"{sl.get('label', '')}  {'+' if v > 0 else ''}{v if v else ''}")
        p.setPen(QColor(226, 232, 240, int(210 * f)))
        p.setFont(QFont("Segoe UI", 11))
        p.drawText(QRectF(box.x(), box.y() + 64, 320, 60), Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                   self.text["slider"])
        for k in range(1, 4):                  # up / down arrows past the ends of the track
            alpha = 200 * f * (1 - k / 4)
            p.setPen(_round_pen(a(acc, alpha), 3))
            for sgn in (-1, 1):
                y0 = cy + sgn * (ring * hands.REACH + 18 + k * 12)
                p.drawLine(QPointF(cx - 10, y0 - sgn * 6), QPointF(cx, y0))
                p.drawLine(QPointF(cx + 10, y0 - sgn * 6), QPointF(cx, y0))
        self._others(p, st, self.width(), self.height())
