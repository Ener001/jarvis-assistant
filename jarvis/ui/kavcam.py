"""Kav as a camera: in a WhatsApp video call the other side sees Kav, not the PC's webcam.

The picture: a black, star-filled night sky; Kav's orb in the middle (the same animated orb as on the desktop,
moving with its voice), "KAV" above it and what it's doing below (KONUŞUYOR / DİNLİYOR / DÜŞÜNÜYOR / HAZIR).
It's drawn on the Qt thread ~15 times a second and sent to the "OBS Virtual Camera" device (OBS Studio installs
it; OBS itself doesn't need to be open) through pyvirtualcam, in its own thread.
"""
from __future__ import annotations

import logging
import math
import queue
import random
import threading
import time

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QRadialGradient

from .orb import Orb

log = logging.getLogger(__name__)
W, H, FPS = 1280, 720, 15
LABELS = {"tr": {"speaking": "KONUŞUYOR", "listening": "DİNLİYOR", "thinking": "DÜŞÜNÜYOR", "idle": "HAZIR",
                 "confirm": "ONAY BEKLİYOR", "loading": "BAŞLIYOR"},
          "en": {"speaking": "SPEAKING", "listening": "LISTENING", "thinking": "THINKING", "idle": "ONLINE",
                 "confirm": "AWAITING OK", "loading": "STARTING"}}
COLORS = {"speaking": QColor("#38BDF8"), "listening": QColor("#2DD4BF"), "thinking": QColor("#A78BFA"),
          "confirm": QColor("#F59E0B"), "idle": QColor("#94A3B8"), "loading": QColor("#94A3B8")}


def available() -> str:
    """'' if the virtual camera can be used, else why not."""
    try:
        import pyvirtualcam
        with pyvirtualcam.Camera(width=320, height=180, fps=5, backend="obs"):
            return ""
    except Exception as e:
        return str(e)


class KavCamera(QObject):
    def __init__(self, bus, name: str = "Kav", lang: str = "tr"):
        super().__init__()
        self.name, self.lang = name.upper(), lang if lang in LABELS else "en"
        self.state = "idle"
        self.orb = Orb(420)                                    # never shown: painted into the camera picture
        self.orb.hide()
        bus.state_changed.connect(self._on_state)
        bus.speak_level.connect(self.orb.set_level)
        bus.mic_level.connect(self.orb.set_level)
        rnd = random.Random(7)
        self.stars = [(rnd.random() * W, rnd.random() * H, rnd.uniform(0.4, 1.8), rnd.uniform(0, 6.3),
                       rnd.uniform(0.4, 1.6)) for _ in range(260)]
        self.timer = QTimer(self, interval=int(1000 / FPS), timeout=self._draw)
        self._q: queue.Queue = queue.Queue(maxsize=2)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error = ""
        self.t0 = time.monotonic()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _on_state(self, s: str):
        self.state = s if s in COLORS else "idle"
        self.orb.set_state(s)

    # ---- on / off (Qt thread)
    def set_on(self, on: bool):
        """Connected to bus.kavcam: Qt runs it on this object's (the GUI) thread, whoever emits."""
        self.start() if on else self.stop()

    def start(self) -> bool:
        if self.running:
            return True
        self._stop.clear()
        self.error = ""
        self._thread = threading.Thread(target=self._send, name="kav-camera", daemon=True)
        self._thread.start()
        self.timer.start()
        log.info("Kav camera on")
        return True

    def stop(self):
        self.timer.stop()
        self._stop.set()
        log.info("Kav camera off")

    # ---- the picture
    def render(self) -> QImage:
        img = QImage(W, H, QImage.Format.Format_RGB888)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = time.monotonic() - self.t0
        # night sky: deep navy at the top fading to black, a faint glow behind Kav
        g = QRadialGradient(QPointF(W / 2, H * 0.45), W * 0.75)
        g.setColorAt(0, QColor(10, 16, 34))
        g.setColorAt(1, QColor(0, 0, 3))
        p.fillRect(0, 0, W, H, g)
        for (x, y, r, ph, sp) in self.stars:                   # twinkling stars
            a = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * sp + ph))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, int(255 * a)))
            p.drawEllipse(QPointF(x, y), r, r)
        col = COLORS.get(self.state, COLORS["idle"])
        halo = QRadialGradient(QPointF(W / 2, H * 0.47), 330)
        halo.setColorAt(0, QColor(col.red(), col.green(), col.blue(), 70))
        halo.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(halo)
        p.drawEllipse(QPointF(W / 2, H * 0.47), 330, 330)
        # the orb itself (the same widget as on the desktop, drawn here)
        s = self.orb.width()
        self.orb.render(p, QPoint(int(W / 2 - s / 2), int(H * 0.47 - s / 2)))
        # name and state
        p.setPen(QColor(255, 255, 255, 235))
        p.setFont(QFont("Segoe UI Semibold", 30))
        p.drawText(QRectF(0, 40, W, 60), Qt.AlignmentFlag.AlignCenter, self.name)
        p.setPen(col)
        p.setFont(QFont("Consolas", 22, QFont.Weight.DemiBold))
        label = LABELS[self.lang].get(self.state, self.state.upper())
        dots = "." * (int(t * 2) % 4) if self.state in ("thinking", "listening") else ""
        p.drawText(QRectF(0, H - 120, W, 50), Qt.AlignmentFlag.AlignCenter, label + dots)
        p.end()
        return img

    def _draw(self):
        try:
            img = self.render()
            ptr = img.constBits()
            import numpy as np
            arr = np.frombuffer(ptr, np.uint8, count=img.sizeInBytes()).reshape(H, img.bytesPerLine())[:, :W * 3]
            frame = arr.reshape(H, W, 3).copy()
            if self._q.full():
                self._q.get_nowait()
            self._q.put_nowait(frame)
        except Exception:
            log.debug("Kav camera frame failed", exc_info=True)

    def _send(self):
        try:
            import pyvirtualcam
            with pyvirtualcam.Camera(width=W, height=H, fps=FPS, backend="obs") as cam:
                log.info("Kav camera sending to %s", cam.device)
                last = None
                while not self._stop.is_set():
                    try:
                        last = self._q.get(timeout=0.2)
                    except queue.Empty:
                        pass
                    if last is not None:
                        cam.send(last)
                        cam.sleep_until_next_frame()
        except Exception as e:
            self.error = str(e)
            log.warning("Kav camera couldn't start: %s", e)
