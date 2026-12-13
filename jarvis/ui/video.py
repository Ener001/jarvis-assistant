"""Video conversation window: what Kav's camera sees, with the HUD drawn over it (Stark style).

- Faces get corner brackets: you in the accent colour with your name, anyone else in amber ("unknown").
- Top left: the time and date. Top right: the weather, CPU / RAM / GPU gauges. Top middle: the agent's mission,
  when one runs. Bottom: Kav's state (listening / thinking / speaking) with a level meter and live subtitles.
- F or a double-click: full screen (Esc leaves it). H: HUD on / off. Closing the window ends the conversation.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

AMBER = QColor("#F59E0B")
DIM = QColor(148, 163, 184)
MONTHS_TR = ["", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim",
             "Kasım", "Aralık"]
DAYS_TR = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]


class VideoWindow(QWidget):
    def __init__(self, orch, owner_name: str, stranger: str = "Unknown", hud=None):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.orch, self.owner_name, self.stranger, self.hud = orch, owner_name, stranger, hud
        self.tr = getattr(getattr(orch, "lang", None), "stt_language", "en") == "tr"
        if self.tr and stranger == "Unknown":
            self.stranger = "Bilinmiyor"
        self.setWindowTitle("Kav – " + ("Görüntülü konuşma" if self.tr else "Video conversation"))
        self.resize(760, 470)
        self.setMinimumSize(320, 200)
        self.setStyleSheet("background:#05080f;")
        self.frame: QImage | None = None
        self.faces, self.fw, self.fh = [], 1, 1
        self.show_hud = True
        self._cpu = self._ram = None
        self._sys_next = 0.0
        self.timer = QTimer(self, interval=50, timeout=self._tick)
        self._closing_from_engine = False

    # ---------------------------------------------------------------- on / off
    def set_on(self, on: bool):
        if on:
            self.show()
            self.raise_()
            self.timer.start()
        else:
            self.timer.stop()
            self._closing_from_engine = True
            self.hide()
            self._closing_from_engine = False

    def closeEvent(self, e):
        # closing the window ends the video conversation
        self.timer.stop()
        if not self._closing_from_engine:
            self.orch.set_video(False)
        super().closeEvent(e)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_F:
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
        elif k == Qt.Key.Key_Escape and self.isFullScreen():
            self.showNormal()
        elif k == Qt.Key.Key_H:
            self.show_hud = not self.show_hud
            self.update()
        else:
            super().keyPressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    # ---------------------------------------------------------------- data
    def _tick(self):
        cam = self.orch.camera
        if cam is not None:
            frame, faces = cam.latest()
            if frame is not None:
                import cv2
                mirror = bool((self.orch.cfg.get("camera") or {}).get("mirror", True))
                img = cv2.flip(frame, 1) if mirror else frame
                h, w = img.shape[:2]
                rgb = img[:, :, ::-1].copy()
                self.frame = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
                self.fw, self.fh = w, h
                self.faces = [((w - x - bw) if mirror else x, y, bw, bh, f.is_owner, f.score)
                              for f in faces for (x, y, bw, bh) in [f.box]]
        if time.time() >= self._sys_next:
            self._sys_next = time.time() + 2
            try:
                import psutil
                self._cpu, self._ram = psutil.cpu_percent(), psutil.virtual_memory().percent
            except Exception:
                pass
            if self.hud is not None:
                self.hud.weather.maybe_refresh()
                self.hud.gpu.maybe_refresh()
        self.update()

    def _accent(self) -> QColor:
        return QColor(self.hud.accent) if self.hud is not None else QColor("#38BDF8")

    # ---------------------------------------------------------------- drawing
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor(5, 8, 15))
        acc = self._accent()
        if self.frame is None:
            p.setPen(DIM)
            p.setFont(QFont("Segoe UI", 11))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Kamera açılıyor…" if self.tr else "Starting camera…")
            p.end()
            return
        s = min(W / self.fw, H / self.fh)                          # the picture, fitted
        vw, vh = self.fw * s, self.fh * s
        ox, oy = (W - vw) / 2, (H - vh) / 2
        p.drawImage(QRectF(ox, oy, vw, vh), self.frame)
        if not self.show_hud:
            p.end()
            return
        # a soft vignette so the HUD reads over any picture
        p.fillRect(QRectF(0, 0, W, 70), QColor(0, 0, 0, 90))
        p.fillRect(QRectF(0, H - 90, W, 90), QColor(0, 0, 0, 110))
        self._faces(p, acc, ox, oy, s)
        self._clock(p, acc)
        self._top_right(p, acc, W)
        self._mission(p, acc, W)
        self._bottom(p, acc, W, H)
        p.end()

    def _faces(self, p, acc, ox, oy, s):
        for (x, y, bw, bh, owner, score) in self.faces:
            col = acc if owner else AMBER
            r = QRectF(ox + x * s, oy + y * s, bw * s, bh * s)
            L = max(10.0, min(r.width(), r.height()) * 0.22)
            pen = QPen(col, 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            for (cx, cy, dx, dy) in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                                     (r.left(), r.bottom(), 1, -1), (r.right(), r.bottom(), -1, -1)):
                p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
                p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))
            name = (self.owner_name or ("Sen" if self.tr else "You")) if owner else self.stranger
            tag = f"{name}" + (f"  {max(0, score) * 100:.0f}%" if score >= 0 else "")
            p.setFont(QFont("Segoe UI Semibold", 9))
            tw = p.fontMetrics().horizontalAdvance(tag) + 14
            box = QRectF(r.left(), r.top() - 22, tw, 18)
            path = QPainterPath()
            path.addRoundedRect(box, 5, 5)
            p.fillPath(path, QColor(col.red(), col.green(), col.blue(), 200))
            p.setPen(QColor(5, 8, 15))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, tag)

    def _clock(self, p, acc):
        now = time.localtime()
        p.setPen(QColor(255, 255, 255, 235))
        p.setFont(QFont("Consolas", 22, QFont.Weight.DemiBold))
        p.drawText(QRectF(16, 8, 200, 34), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   time.strftime("%H:%M", now))
        p.setPen(acc)
        p.setFont(QFont("Segoe UI", 9))
        date = (f"{DAYS_TR[now.tm_wday]}, {now.tm_mday} {MONTHS_TR[now.tm_mon]}" if self.tr
                else time.strftime("%A, %d %B", now))
        p.drawText(QRectF(18, 40, 260, 18), Qt.AlignmentFlag.AlignLeft, date)

    def _top_right(self, p, acc, W):
        x = W - 16
        if self.hud is not None and self.hud.weather.temp is not None:
            p.setPen(QColor(255, 255, 255, 235))
            p.setFont(QFont("Segoe UI Semibold", 13))
            t = f"{self.hud.weather.temp}°  {self.hud.weather.desc}"
            p.drawText(QRectF(x - 260, 8, 260, 24), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, t)
        gauges = [("CPU", self._cpu), ("RAM", self._ram)]
        if self.hud is not None and self.hud.gpu.load is not None:
            gauges.append(("GPU", self.hud.gpu.load))
        gx = x - 40 * len(gauges)
        for i, (label, v) in enumerate(gauges):
            if v is None:
                continue
            c = QPointF(gx + 20 + i * 40, 52)
            col = AMBER if v >= 85 else acc
            p.setPen(QPen(QColor(255, 255, 255, 40), 3))
            p.drawEllipse(c, 13, 13)
            pen = QPen(col, 3)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(QRectF(c.x() - 13, c.y() - 13, 26, 26), 90 * 16, int(-360 * 16 * v / 100))
            p.setPen(QColor(255, 255, 255, 220))
            p.setFont(QFont("Consolas", 7))
            p.drawText(QRectF(c.x() - 16, c.y() - 7, 32, 14), Qt.AlignmentFlag.AlignCenter, f"{v:.0f}")
            p.setPen(DIM)
            p.drawText(QRectF(c.x() - 16, c.y() + 14, 32, 12), Qt.AlignmentFlag.AlignCenter, label)

    def _mission(self, p, acc, W):
        m = (getattr(self.orch, "ctx", None) and self.orch.ctx.extra.get("mission")) or None
        if m is None or m.status not in ("running", "waiting", "paused", "starting"):
            return
        step = m.plan[m.current - 1] if m.plan and 0 < m.current <= len(m.plan) else ("Plan…" if not m.plan else "")
        text = f"🤖 {m.goal[:40]}  ·  {step[:48]}"
        p.setFont(QFont("Segoe UI", 9))
        tw = min(W - 360, p.fontMetrics().horizontalAdvance(text) + 24)
        box = QRectF((W - tw) / 2, 12, tw, 22)
        path = QPainterPath()
        path.addRoundedRect(box, 11, 11)
        p.fillPath(path, QColor(6, 12, 24, 200))
        p.setPen(QPen(acc, 1))
        p.drawPath(path)
        p.setPen(QColor(255, 255, 255, 230))
        p.drawText(box.adjusted(10, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(tw - 20)))

    def _bottom(self, p, acc, W, H):
        hud = self.hud
        state = getattr(hud, "state", "idle") if hud is not None else "idle"
        col = hud.state_color(voice=True) if hud is not None else acc
        label = hud.state_label() if hud is not None else ""
        # the state, with a level meter
        p.setBrush(col)
        p.setPen(Qt.PenStyle.NoPen)
        pulse = 4 + 3 * (hud.level if hud is not None else 0)
        p.drawEllipse(QPointF(24, H - 62), pulse, pulse)
        p.setPen(col)
        p.setFont(QFont("Consolas", 9, QFont.Weight.DemiBold))
        p.drawText(QRectF(36, H - 71, 160, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        if hud is not None and state in ("speaking", "listening"):
            n, bw = 24, 4
            for i in range(n):
                k = abs(((time.time() * 7 + i * 0.7) % 2) - 1)
                bh = 3 + 16 * hud.level * (0.4 + 0.6 * k)
                p.fillRect(QRectF(150 + i * (bw + 2), H - 62 - bh / 2, bw, bh),
                           QColor(col.red(), col.green(), col.blue(), 200))
        # subtitles: what you said / what Kav says
        if hud is not None:
            who, text = hud.subtitle()
            if text and text != "…":
                p.setFont(QFont("Segoe UI", 12))
                p.setPen(QColor(255, 255, 255, 240))
                r = QRectF(20, H - 46, W - 40, 40)
                fm = p.fontMetrics()
                line = fm.elidedText(text.replace("\n", " ")[-220:], Qt.TextElideMode.ElideLeft, int(r.width() - 60))
                p.setPen(DIM)
                p.setFont(QFont("Consolas", 8))
                p.drawText(QRectF(20, H - 44, 60, 16), Qt.AlignmentFlag.AlignLeft, who)
                p.setFont(QFont("Segoe UI", 12))
                p.setPen(QColor(255, 255, 255, 240))
                p.drawText(QRectF(20, H - 30, W - 40, 26), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)
