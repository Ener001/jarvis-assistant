"""Click-through, always-on-top overlay that draws the model's highlight boxes on the real screen."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .. import screen as screen_mod

ACCENT = QColor("#23d5ff")


class _ScreenOverlay(QWidget):
    def __init__(self, qscreen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setGeometry(qscreen.geometry())
        self.boxes: list[tuple[QRectF, str]] = []
        screen_mod.exclude_from_capture(int(self.winId()))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = QFont("Segoe UI", 10, QFont.DemiBold)
        p.setFont(font)
        fm = QFontMetrics(font)
        for rect, label in self.boxes:
            for width, alpha in ((9, 40), (5, 70), (2.2, 255)):   # soft glow + crisp edge
                c = QColor(ACCENT); c.setAlpha(alpha)
                p.setPen(QPen(c, width))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect, 8, 8)
            fill = QColor(ACCENT); fill.setAlpha(28)
            p.fillRect(rect.adjusted(2, 2, -2, -2), fill)
            if label:
                tw = fm.horizontalAdvance(label) + 16
                th = fm.height() + 8
                ly = rect.top() - th - 4 if rect.top() - th - 4 > 0 else rect.bottom() + 4
                tag = QRectF(rect.left(), ly, tw, th)
                path = QPainterPath()
                path.addRoundedRect(tag, 6, 6)
                p.fillPath(path, QColor(10, 14, 24, 230))
                p.setPen(QPen(ACCENT, 1.2))
                p.drawPath(path)
                p.setPen(QColor("white"))
                p.drawText(tag, Qt.AlignCenter, label)
        p.end()


class AnnotationManager:
    def __init__(self, seconds: int = 45):
        self.seconds = seconds
        self.overlays: dict[str, _ScreenOverlay] = {}
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.clear)

    def show(self, regions: list[dict]):
        self.clear()
        screens = {s.name(): s for s in QGuiApplication.screens()}
        for r in regions:
            qs = screens.get(r["device"]) or QGuiApplication.primaryScreen()
            dpr = qs.devicePixelRatio()
            g = qs.geometry()
            # physical pixels (relative to the monitor) -> Qt logical coordinates on that screen
            rect = QRectF((r["x"] - r["mon_x"]) / dpr, (r["y"] - r["mon_y"]) / dpr, r["w"] / dpr, r["h"] / dpr)
            ov = self.overlays.get(qs.name())
            if ov is None:
                ov = self.overlays[qs.name()] = _ScreenOverlay(qs)
                ov.setGeometry(g)
            ov.boxes.append((rect, r["label"]))
        for ov in self.overlays.values():
            ov.show()
            ov.update()
        self.timer.start(self.seconds * 1000)

    def clear(self):
        for ov in self.overlays.values():
            ov.boxes.clear()
            ov.hide()
