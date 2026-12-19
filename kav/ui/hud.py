"""HUD: a state-driven overlay made of small separate layers.

- Ambient: a breathing energy ring with the clock in the corner (all that's left when nothing is going on).
- Voice: while you talk or Kav answers, a glass bar at the bottom centre with a live FFT spectrum and subtitles.
- Work: when background tasks or a call are running, a panel on the right edge with radial gauges (CPU / RAM /
  GPU or network) and a live execution tree (what Kav is doing, each task's time, steps and tokens).
- Red alert: RAM nearly full, battery almost empty, a stranger at the PC, an event in a few minutes, a failed
  task: an amber / red card that pulls the attention.
- Approval card: when Kav wants to run something risky, a compact card: Allow / Deny / Edit (also
  Ctrl+Alt+Y / Ctrl+Alt+N without touching the mouse).
- Context cards: Kav shows weather, git status or a list as a card for ~10 s instead of reading it out.
- Game mode: when a full-screen app is in front, only a thin strip (time, CPU / GPU, notifications) stays.

Only the approval card and the small grip tab on each movable panel's top edge take clicks (the tab drags the
panel); every other part of a layer lets clicks through to what's behind it. Animations run
only while a layer is visible (the ambient ring at a low frame rate); data arrives through Qt signals. All layers
are left out of Kav's own screenshots. Show / hide: tray "HUD panels" or Ctrl+Alt+U.
"""
from __future__ import annotations

import json
import logging
import math
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from PySide6.QtCore import QObject, QPoint, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
                           QPen, QRadialGradient)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

log = logging.getLogger(__name__)

# palette: cool cyan accent, slate for secondary data, amber / red for warnings, dark navy glass
ACCENT = QColor("#38BDF8")
SLATE = QColor("#94A3B8")
TEXT = QColor("#E2E8F0")
AMBER = QColor("#F59E0B")
RED = QColor("#EF4444")
GLASS = QColor(6, 12, 24, 184)            # rgba(6, 12, 24, 0.72)
THEMES = {"kav": (QColor("#38BDF8"), QColor(6, 12, 24, 184)),
          "private": (QColor("#FF1F3D"), QColor(0, 0, 0, 205)),
          "girlfriend": (QColor("#FF5FA8"), QColor(24, 8, 18, 184))}
STATE_COLORS = {"listening": QColor("#2DD4BF"), "thinking": QColor("#A78BFA"), "confirm": AMBER,
                "loading": SLATE, "error": RED}

_WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "drizzle",
        53: "drizzle", 55: "drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 71: "light snow", 73: "snow",
        75: "heavy snow", 80: "showers", 81: "showers", 82: "heavy showers", 95: "thunderstorm", 96: "thunderstorm",
        99: "thunderstorm"}


def _family(prefs: list[str], fallback: str) -> str:
    have = set(QFontDatabase.families())
    return next((f for f in prefs if f in have), fallback)


_FONTS: dict[str, str] = {}


def mono(size: float, weight=QFont.Normal) -> QFont:
    """Numbers: monospaced, tabular digits, so they don't jitter as they change."""
    fam = _FONTS.setdefault("mono", _family(["JetBrains Mono", "Cascadia Mono", "Cascadia Code", "Consolas"],
                                            "Consolas"))
    f = QFont(fam)
    f.setPointSizeF(size)
    f.setWeight(weight)
    f.setStyleHint(QFont.Monospace)
    try:
        f.setFeature(QFont.Tag("tnum"), 1)
    except Exception:
        pass
    return f


def display(size: float, weight=QFont.DemiBold) -> QFont:
    fam = _FONTS.setdefault("disp", _family(["Rajdhani", "Orbitron", "Bahnschrift", "Segoe UI Variable Display"],
                                            "Segoe UI"))
    f = QFont(fam)
    f.setPointSizeF(size)
    f.setWeight(weight)
    f.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
    return f


def body(size: float = 9.5) -> QFont:
    f = QFont(_family(["Segoe UI Variable Text", "Segoe UI"], "Segoe UI"))
    f.setPointSizeF(size)
    return f


def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def alpha(c: QColor, a: float) -> QColor:
    c = QColor(c)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def draw_card(p: QPainter, rect: QRectF, accent: QColor, glass: QColor, k: float, radius: float = 12,
              border: QColor | None = None):
    """Glass card whose outline is drawn in first (stroke-dashoffset style), the fill fading in behind it."""
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    p.setPen(Qt.NoPen)
    p.setBrush(alpha(glass, glass.alphaF() * ease_out(k * 1.4)))
    p.drawPath(path)
    shine = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    shine.setColorAt(0, alpha(QColor(255, 255, 255), 0.06 * k))
    shine.setColorAt(0.4, alpha(QColor(255, 255, 255), 0.0))
    p.setBrush(shine)
    p.drawPath(path)
    w = 1.2
    length = path.length() / w
    pen = QPen(alpha(border or accent, 0.75), w)
    pen.setDashPattern([length, length])
    pen.setDashOffset(length * (1 - ease_out(k / 0.55)))
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)


def content_opacity(k: float) -> float:
    return ease_out((k - 0.35) / 0.65)


# ====================================================================== data helpers
class Weather:
    """Current weather from Open-Meteo (no key). Only the city name from config is sent."""

    def __init__(self, city: str):
        self.city, self.text, self.temp, self.desc, self._next = city, "", None, "", 0.0

    def maybe_refresh(self):
        if self.city and time.time() >= self._next:
            self._next = time.time() + 900
            threading.Thread(target=self._fetch, daemon=True).start()

    def _fetch(self):
        try:
            q = urllib.parse.urlencode({"name": self.city, "count": 1})
            with urllib.request.urlopen(f"https://geocoding-api.open-meteo.com/v1/search?{q}", timeout=10) as r:
                place = json.load(r)["results"][0]
            q = urllib.parse.urlencode({"latitude": place["latitude"], "longitude": place["longitude"],
                                        "current": "temperature_2m,weather_code,wind_speed_10m"})
            with urllib.request.urlopen(f"https://api.open-meteo.com/v1/forecast?{q}", timeout=10) as r:
                cur = json.load(r)["current"]
            self.temp = round(cur["temperature_2m"])
            self.desc = _WMO.get(int(cur["weather_code"]), "")
            self.text = f"{place['name']}  {self.temp}°C  {self.desc}  · wind {round(cur['wind_speed_10m'])} km/h"
        except Exception:
            log.debug("weather failed", exc_info=True)
            self._next = time.time() + 120


class Gpu:
    """NVIDIA GPU load and temperature via nvidia-smi (every few seconds, in a thread); None without one."""

    def __init__(self):
        self.exe = shutil.which("nvidia-smi")
        self.load = self.temp = None
        self._next = 0.0

    def maybe_refresh(self):
        if self.exe and time.time() >= self._next:
            self._next = time.time() + 4
            threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            out = subprocess.run([self.exe, "--query-gpu=utilization.gpu,temperature.gpu",
                                  "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4,
                                 creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip().splitlines()[0]
            load, temp = (float(x) for x in out.split(","))
            self.load, self.temp = load, temp
        except Exception:
            self.exe = None


def fullscreen_app(own: set[int]) -> bool:
    """Is a full-screen app (a game, a video) in front?"""
    try:
        import win32api
        import win32gui
        h = win32gui.GetForegroundWindow()
        if not h or h in own or win32gui.GetClassName(h) in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False
        mon = win32api.GetMonitorInfo(win32api.MonitorFromWindow(h))["Monitor"]
        return tuple(win32gui.GetWindowRect(h)) == tuple(mon)
    except Exception:
        return False


def plain(markdown: str) -> str:
    t = re.sub(r"```.*?```", " ", markdown or "", flags=re.S)
    t = re.sub(r"[*_`#>|\[\]]", "", t)
    t = re.sub(r"\(https?://[^)]*\)", "", t)
    return " ".join(t.split())


# ====================================================================== layers
class Layer(QWidget):
    """A frameless, translucent, always-on-top layer that fades / draws itself in and out (~180 ms)."""
    FPS_ANIM = 60

    def __init__(self, hud, interactive: bool = False, continuous_fps: int = 0):
        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        if not interactive:
            flags |= Qt.WindowTransparentForInput            # clicks go straight through
        super().__init__(None, flags)
        self.hud = hud
        self.interactive = interactive
        self.handle: Handle | None = None              # arrange mode: the frame you drag the layer by
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.k = 0.0                    # 0 hidden .. 1 fully drawn
        self.target = 0.0
        self.continuous_fps = continuous_fps
        self._last = time.monotonic()
        self.timer = QTimer(self, timeout=self._step)
        self._excluded = False
        self.grip: Grip | None = None                   # always on: the small tab you drag the layer by

    def fade(self, on: bool):
        self.target = 1.0 if on else 0.0
        if on and not self.isVisible():
            self.k = 0.0
            self.show()
            if not self._excluded:
                self._excluded = True
                try:
                    from .. import screen
                    screen.exclude_from_capture(int(self.winId()))
                except Exception:
                    pass
        self._run(self.FPS_ANIM)

    def _run(self, fps: int):
        self._last = time.monotonic()
        iv = int(1000 / max(1, fps))
        if not self.timer.isActive() or self.timer.interval() != iv:
            self.timer.start(iv)

    def _step(self):
        now = time.monotonic()
        dt, self._last = now - self._last, now
        if self.k != self.target:
            step = dt / 0.18
            self.k = min(self.target, self.k + step) if self.target > self.k else max(self.target, self.k - step)
            if self.k == 0.0 and self.target == 0.0:
                self.hide()
                self.timer.stop()
                return
        elif self.continuous_fps and self.isVisible():
            self._run(self.continuous_fps)
        else:
            self.timer.stop()
        self.tick(dt)
        self.update()

    def tick(self, dt: float):
        pass

    def set_arrange(self, on: bool, name: str = "", label: str = ""):
        """Arrange mode: the layer takes the mouse (to be dragged by its frame); otherwise clicks go through it."""
        if on and self.handle is None:
            self.handle = Handle(self, name, label)
        visible = self.isVisible()
        self.setWindowFlag(Qt.WindowTransparentForInput, not on and not self.interactive)
        self._excluded = False                          # new window flags: a new native window, excluded again below
        if self.handle is not None:
            self.handle.setGeometry(self.rect())
            self.handle.setVisible(on)
            self.handle.raise_()
        if on:
            self.target, self.k = 1.0, 1.0
            self.show()
        elif visible:
            self.show()
        if self.isVisible():
            self._excluded = True
            try:
                from .. import screen
                screen.exclude_from_capture(int(self.winId()))
            except Exception:
                pass
        self.update()

    def resizeEvent(self, e):
        if self.handle is not None:
            self.handle.setGeometry(self.rect())
        if self.grip is not None:
            self.grip.follow()
        super().resizeEvent(e)

    def moveEvent(self, e):
        if self.grip is not None:
            self.grip.follow()
        super().moveEvent(e)

    def showEvent(self, e):
        if self.grip is not None:
            self.grip.follow()
            self.grip.show()
        super().showEvent(e)

    def hideEvent(self, e):
        if self.grip is not None:
            self.grip.hide()
        super().hideEvent(e)


class Handle(QWidget):
    """Arrange mode, over a layer: a dashed frame with the layer's name. Drag = move the layer, double-click = back to
    its usual place, mouse wheel on the side panel = taller / shorter. Kept in QSettings by the Hud."""

    def __init__(self, layer: Layer, name: str, label: str):
        super().__init__(layer)
        self.layer, self.name, self.label = layer, name, label
        self._grab: QPoint | None = None
        self.setCursor(Qt.SizeAllCursor)
        self.hide()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        acc = self.layer.hud.accent
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        p.setBrush(alpha(acc, 0.10))                    # not fully transparent: Windows only gives a window the clicks
        pen = QPen(alpha(acc, 0.95), 2, Qt.DashLine)     # on pixels it actually paints
        p.setPen(pen)
        p.drawRoundedRect(r, 12, 12)
        p.setFont(body(9.5))
        tw = p.fontMetrics().horizontalAdvance(self.label) + 20
        tag = QRectF(r.left() + 8, r.top() + 8, tw, 24)
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(acc, 0.9))
        p.drawRoundedRect(tag, 8, 8)
        p.setPen(QColor(5, 8, 15))
        p.drawText(tag, Qt.AlignCenter, self.label)
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._grab = e.globalPosition().toPoint() - self.layer.pos()

    def mouseMoveEvent(self, e):
        if self._grab is not None and e.buttons() & Qt.LeftButton:
            self.layer.move(e.globalPosition().toPoint() - self._grab)

    def mouseReleaseEvent(self, e):
        if self._grab is not None:
            self._grab = None
            self.layer.hud.save_place(self.name)

    def mouseDoubleClickEvent(self, e):
        self.layer.hud.reset_place(self.name)

    def wheelEvent(self, e):
        if self.name == "panel":
            h = self.layer.height() + (60 if e.angleDelta().y() > 0 else -60)
            self.layer.setFixedHeight(max(260, min(h, self.layer.hud.screen_rect().height())))
            self.layer.hud.save_place(self.name)


class Grip(QWidget):
    """Always on: a small tab on the top edge of a panel. It's the only part of the panel that takes the mouse (the rest
    stays click-through): drag = move the panel, double-click = back to its usual place. Kept in QSettings by the Hud."""
    W, H = 56, 14

    def __init__(self, layer: Layer, name: str, label: str):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus)
        self.layer, self.name = layer, name
        self._grab: QPoint | None = None
        self._excluded = False
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(self.W, self.H)
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip(label)
        self.hide()

    def follow(self):
        """Centred on the layer's top edge; called whenever the layer moves, resizes, shows or hides."""
        L = self.layer
        self.move(L.x() + (L.width() - self.W) // 2, L.y() - self.H + 4)

    def showEvent(self, e):
        if not self._excluded:
            self._excluded = True
            try:
                from .. import screen
                screen.exclude_from_capture(int(self.winId()))
            except Exception:
                pass
        super().showEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        acc = self.layer.hud.accent
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(acc, 0.10))                    # painted, not transparent: Windows only gives a window the clicks
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)   # on pixels it actually paints
        p.setBrush(alpha(acc, 0.75))
        p.drawRoundedRect(QRectF(self.W / 2 - 14, self.H / 2 - 2, 28, 4), 2, 2)
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._grab = e.globalPosition().toPoint() - self.layer.pos()

    def mouseMoveEvent(self, e):
        if self._grab is not None and e.buttons() & Qt.LeftButton:
            self.layer.move(e.globalPosition().toPoint() - self._grab)

    def mouseReleaseEvent(self, e):
        if self._grab is not None:
            self._grab = None
            self.layer.hud.save_place(self.name)

    def mouseDoubleClickEvent(self, e):
        self.layer.hud.reset_place(self.name)


class ArrangeBar(QWidget):
    """Arrange mode: what to do, and the Done / Reset buttons, at the top of the screen."""

    def __init__(self, hud, tr: bool):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("QLabel{color:#E2E8F0;background:transparent;}"
                           "QPushButton{border:0;border-radius:9px;padding:7px 16px;color:#E2E8F0;"
                           "background:rgba(148,163,184,0.18);}QPushButton:hover{background:rgba(148,163,184,0.3);}"
                           "QPushButton#done{background:#38BDF8;color:#04111d;}")
        text = QLabel("Panelleri sürükle. Çift tık: eski yerine. Sağ panelde tekerlek: boyu." if tr else
                      "Drag the panels. Double-click: back to its place. Wheel on the side panel: its height.")
        text.setFont(body(10))
        reset = QPushButton("Hepsini sıfırla" if tr else "Reset all")
        done = QPushButton("Bitti" if tr else "Done", objectName="done")
        reset.setFont(display(9))
        done.setFont(display(9))
        reset.clicked.connect(hud.reset_all)
        done.clicked.connect(lambda: hud.arrange(False))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 12, 12, 12)
        lay.setSpacing(10)
        lay.addWidget(text)
        lay.addWidget(reset)
        lay.addWidget(done)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(6, 12, 24, 235))
        p.setPen(QPen(QColor("#38BDF8"), 1.2))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)
        p.end()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
            self.close_bar()

    def close_bar(self):
        self.hide()


class Ring(Layer):
    """Ambient: a breathing energy ring with the time, in a screen corner."""
    S = 150

    def __init__(self, hud):
        super().__init__(hud, continuous_fps=20)
        self.setFixedSize(self.S, self.S)
        self.level = 0.0
        self.t0 = time.monotonic()

    def tick(self, dt):
        lv = self.hud.level
        self.level += (lv - self.level) * min(1.0, dt * 10)
        if self.hud.state in ("listening", "speaking", "thinking"):
            self._run(40)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        k = ease_out(self.k)
        p.setOpacity(k)
        col = self.hud.state_color()
        t = time.monotonic() - self.t0
        breath = 0.5 + 0.5 * math.sin(t * 2 * math.pi / (1.6 if self.hud.alerting else 4.2))
        cx = cy = self.S / 2
        r = 50 + 3 * breath + 10 * self.level
        glow = QRadialGradient(cx, cy, r + 22)
        glow.setColorAt(0.55, alpha(col, 0.0))
        glow.setColorAt(0.8, alpha(col, 0.10 + 0.12 * breath + 0.2 * self.level))
        glow.setColorAt(1.0, alpha(col, 0.0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(cx - r - 22, cy - r - 22, 2 * r + 44, 2 * r + 44))
        p.setBrush(alpha(self.hud.glass, 0.55))
        p.drawEllipse(QRectF(cx - r + 6, cy - r + 6, 2 * r - 12, 2 * r - 12))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(alpha(col, 0.22), 2))
        p.drawEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
        # seconds arc, plus a slow counter-rotating segment
        now = time.localtime()
        frac = (now.tm_sec + time.time() % 1) / 60
        pen = QPen(alpha(col, 0.95), 3)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 90 * 16, int(-frac * 360 * 16))
        pen = QPen(alpha(col, 0.45), 1.5)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        rr = r - 9
        p.drawArc(QRectF(cx - rr, cy - rr, 2 * rr, 2 * rr), int(-t * 40 * 16) % (360 * 16), 70 * 16)
        p.drawArc(QRectF(cx - rr, cy - rr, 2 * rr, 2 * rr), int(-t * 40 * 16 + 180 * 16) % (360 * 16), 70 * 16)
        p.setPen(TEXT)
        p.setFont(mono(15, QFont.Medium))
        p.drawText(QRectF(0, cy - 17, self.S, 24), Qt.AlignCenter, time.strftime("%H:%M", now))
        p.setPen(alpha(col, 0.9))
        p.setFont(display(7))
        p.drawText(QRectF(0, cy + 8, self.S, 14), Qt.AlignCenter, self.hud.state_label())
        p.end()


class VoiceBar(Layer):
    """Bottom centre while listening / speaking: live spectrum + subtitles on glass."""
    W, H = 720, 132

    def __init__(self, hud):
        super().__init__(hud, continuous_fps=40)
        self.setFixedSize(self.W, self.H)
        import numpy as np
        self.bars = np.zeros(28, dtype=float)

    def tick(self, dt):
        from ..audio.spectrum import latest
        src = "mic" if self.hud.state == "listening" else "out"
        b = latest(src)
        rise, fall = min(1.0, dt * 25), min(1.0, dt * 6)
        self.bars += (b - self.bars) * ((b > self.bars) * rise + (b <= self.bars) * fall)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        k = self.k
        rect = QRectF(4, 4, self.W - 8, self.H - 8)
        col = self.hud.state_color(voice=True)
        draw_card(p, rect, col, self.hud.glass, k, 16)
        p.setOpacity(content_opacity(k))
        # spectrum: mirrored bars, centre-weighted, accent -> lighter at the top
        n = len(self.bars)
        bw, gap = 6.0, 4.0
        total = n * 2 * (bw + gap)
        x0 = (self.W - total) / 2
        base = 46
        for i in range(n):
            v = float(self.bars[i])
            h = 3 + 30 * v
            grad = QLinearGradient(0, base - h, 0, base + h)
            grad.setColorAt(0, alpha(col.lighter(140), 0.95))
            grad.setColorAt(0.5, alpha(col, 0.85))
            grad.setColorAt(1, alpha(col.lighter(140), 0.95))
            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            for x in (x0 + (n - 1 - i) * (bw + gap), x0 + (n + i) * (bw + gap)):
                p.drawRoundedRect(QRectF(x, base - h, bw, 2 * h), 3, 3)
        # subtitles
        who, text = self.hud.subtitle()
        p.setPen(alpha(col, 0.9))
        p.setFont(display(7.5))
        p.drawText(QRectF(24, 82, 120, 16), Qt.AlignLeft | Qt.AlignVCenter, who)
        p.setPen(TEXT)
        p.setFont(body(11))
        fm = p.fontMetrics()
        p.drawText(QRectF(24, 98, self.W - 48, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(text, Qt.ElideLeft, int(self.W - 48)))
        p.end()


class Panel(Layer):
    """Work mode, right edge: radial gauges + live execution tree + the useful cards."""
    W = 330

    def __init__(self, hud):
        super().__init__(hud, continuous_fps=4)
        self.vals = {"cpu": 0.0, "ram": 0.0, "third": 0.0}
        self.shown = {"cpu": 0.0, "ram": 0.0, "third": 0.0}

    def tick(self, dt):
        for key in self.vals:
            self.shown[key] += (self.vals[key] - self.shown[key]) * min(1.0, dt * 3)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        k = self.k
        h = self.hud
        acc = h.accent
        y = 0.0
        # gauges card
        gh = 160
        draw_card(p, QRectF(4, y + 4, self.W - 8, gh), acc, h.glass, k)
        p.setOpacity(content_opacity(k))
        cx, cy = 92, y + 4 + gh / 2
        third_label, third_text, third_col = h.third_gauge()
        for i, (key, col) in enumerate((("cpu", acc), ("ram", acc.lighter(125)), ("third", third_col))):
            r = 62 - i * 14
            rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
            p.setPen(QPen(alpha(col, 0.14), 8, cap=Qt.FlatCap) if False else _pen(alpha(col, 0.14), 8, Qt.FlatCap))
            p.drawArc(rect, 225 * 16, -270 * 16)
            v = max(0.0, min(1.0, self.shown[key] / 100))
            warn = v > 0.9
            p.setPen(_pen(alpha(RED if warn else col, 0.95), 8, Qt.RoundCap))
            if v > 0.005:
                p.drawArc(rect, 225 * 16, int(-270 * 16 * v))
        p.setPen(TEXT)
        p.setFont(mono(13, QFont.Medium))
        p.drawText(QRectF(cx - 40, cy - 12, 80, 24), Qt.AlignCenter, f"{self.shown['cpu']:3.0f}%")
        rows = [("CPU", f"{self.vals['cpu']:5.1f} %", acc), ("RAM", f"{self.vals['ram']:5.1f} %", acc.lighter(125)),
                (third_label, third_text, third_col)]
        for i, (lab, val, col) in enumerate(rows):
            yy = cy - 34 + i * 26
            p.setBrush(col)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QRectF(176, yy + 7, 6, 6))
            p.setPen(SLATE)
            p.setFont(display(8))
            p.drawText(QRectF(188, yy, 50, 20), Qt.AlignLeft | Qt.AlignVCenter, lab)
            p.setPen(TEXT)
            p.setFont(mono(9.5))
            p.drawText(QRectF(222, yy, self.W - 236, 20), Qt.AlignRight | Qt.AlignVCenter, val)
        y += gh + 12
        # execution tree
        tree = h.execution_tree()
        if tree:
            th = 34 + 19 * len(tree)
            p.setOpacity(1)
            draw_card(p, QRectF(4, y, self.W - 8, th), acc, h.glass, k)
            p.setOpacity(content_opacity(k))
            p.setPen(acc)
            p.setFont(display(8.5))
            p.drawText(QRectF(18, y + 8, 200, 16), Qt.AlignLeft | Qt.AlignVCenter, "EXECUTION")
            pulse = 0.55 + 0.45 * math.sin(time.monotonic() * 5)
            for i, (depth, text, right, col, live) in enumerate(tree):
                yy = y + 30 + 19 * i
                xx = 20 + depth * 16
                if depth:
                    p.setPen(QPen(alpha(SLATE, 0.5), 1))
                    p.drawLine(int(xx - 10), int(yy - 9), int(xx - 10), int(yy + 9 if i + 1 < len(tree) and
                                                                         tree[i + 1][0] == depth else yy + 1))
                    p.drawLine(int(xx - 10), int(yy + 1), int(xx - 3), int(yy + 1))
                p.setPen(Qt.NoPen)
                p.setBrush(alpha(col, pulse if live else 0.8))
                p.drawEllipse(QRectF(xx, yy - 2, 6, 6))
                p.setPen(TEXT if depth == 0 else alpha(TEXT, 0.9))
                p.setFont(body(9))
                fm = p.fontMetrics()
                rw = 92 if right else 0
                p.drawText(QRectF(xx + 12, yy - 8, self.W - xx - 40 - rw, 18), Qt.AlignLeft | Qt.AlignVCenter,
                           fm.elidedText(text, Qt.ElideRight, int(self.W - xx - 40 - rw)))
                if right:
                    p.setPen(SLATE)
                    p.setFont(mono(8))
                    p.drawText(QRectF(self.W - 20 - rw, yy - 8, rw, 18), Qt.AlignRight | Qt.AlignVCenter, right)
            y += th + 12
        # info cards
        for title, lines in h.sections:
            ch = 30 + 19 * len(lines)
            if y + ch > self.height() - 6:
                break
            p.setOpacity(1)
            draw_card(p, QRectF(4, y, self.W - 8, ch), acc, h.glass, k)
            p.setOpacity(content_opacity(k))
            p.setPen(acc)
            p.setFont(display(8.5))
            p.drawText(QRectF(18, y + 7, self.W - 36, 16), Qt.AlignLeft | Qt.AlignVCenter, title)
            p.setFont(body(9.5))
            for i, (text, col) in enumerate(lines):
                p.setPen(col)
                p.drawText(QRectF(18, y + 25 + 19 * i, self.W - 36, 18), Qt.AlignLeft | Qt.AlignVCenter,
                           p.fontMetrics().elidedText(text, Qt.ElideRight, self.W - 36))
            y += ch + 10
        p.end()


def _pen(col: QColor, width: float, cap) -> QPen:
    pen = QPen(col, width)
    pen.setCapStyle(cap)
    return pen


class AlertCard(Layer):
    """Red alert: an amber / red card at the top centre with a pulsing border."""
    W, H = 560, 96

    def __init__(self, hud):
        super().__init__(hud, continuous_fps=30)
        self.setFixedSize(self.W, self.H)
        self.level, self.title, self.text = "warn", "", ""

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        col = RED if self.level == "critical" else AMBER
        pulse = 0.5 + 0.5 * math.sin(time.monotonic() * 6)
        glass = QColor(28, 6, 8, 215) if self.level == "critical" else QColor(26, 16, 4, 215)
        draw_card(p, QRectF(4, 4, self.W - 8, self.H - 8), col, glass, self.k, 14,
                  border=alpha(col, 0.55 + 0.45 * pulse))
        p.setOpacity(content_opacity(self.k))
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(col, 0.25 + 0.35 * pulse))
        p.drawEllipse(QRectF(22, 30, 34, 34))
        p.setPen(col)
        p.setFont(display(16, QFont.Bold))
        p.drawText(QRectF(22, 30, 34, 34), Qt.AlignCenter, "!")
        p.setFont(display(11, QFont.Bold))
        p.drawText(QRectF(72, 16, self.W - 96, 24), Qt.AlignLeft | Qt.AlignVCenter, self.title.upper())
        p.setPen(TEXT)
        p.setFont(body(10))
        p.drawText(QRectF(72, 42, self.W - 96, 40), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.text)
        p.end()


class ContextCard(Layer):
    """Information Kav shows instead of reading it out: title + rows (with bars for numbers)."""
    W = 360

    def __init__(self, hud):
        super().__init__(hud)
        self.title, self.rows = "", []

    def set(self, title: str, rows: list[dict]):
        self.title, self.rows = title, rows[:12]
        self.setFixedSize(self.W, 52 + 26 * len(self.rows))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.hud
        draw_card(p, QRectF(4, 4, self.W - 8, self.height() - 8), h.accent, h.glass, self.k, 14)
        p.setOpacity(content_opacity(self.k))
        p.setPen(h.accent)
        p.setFont(display(10))
        p.drawText(QRectF(20, 12, self.W - 40, 24), Qt.AlignLeft | Qt.AlignVCenter, self.title.upper())
        top = max([r.get("bar") for r in self.rows if isinstance(r.get("bar"), (int, float))] or [0]) or 1
        for i, r in enumerate(self.rows):
            y = 42 + 26 * i
            label, value = str(r.get("label", "")), str(r.get("value", ""))
            bar = r.get("bar")
            p.setFont(body(9.5))
            p.setPen(SLATE if value else TEXT)
            fm = p.fontMetrics()
            lw = self.W - 40 - (110 if value else 0)
            p.drawText(QRectF(20, y, lw, 22), Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(label, Qt.ElideRight, lw))
            if value:
                p.setPen(TEXT)
                p.setFont(mono(9.5))
                p.drawText(QRectF(self.W - 130, y, 110, 22), Qt.AlignRight | Qt.AlignVCenter, value)
            if isinstance(bar, (int, float)):
                frac = max(0.0, min(1.0, float(bar) / top)) * ease_out(self.k)
                p.setPen(Qt.NoPen)
                p.setBrush(alpha(h.accent, 0.15))
                p.drawRoundedRect(QRectF(20, y + 20, self.W - 40, 3), 1.5, 1.5)
                p.setBrush(h.accent)
                p.drawRoundedRect(QRectF(20, y + 20, (self.W - 40) * frac, 3), 1.5, 1.5)
        p.end()


class GameStrip(Layer):
    """Game mode: one thin line in the top-left corner."""
    W, H = 300, 30

    def __init__(self, hud):
        super().__init__(hud, continuous_fps=1)
        self.setFixedSize(self.W, self.H)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.hud
        p.setOpacity(ease_out(self.k))
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(h.glass, 0.6))
        p.drawRoundedRect(QRectF(0, 0, self.W, self.H), 8, 8)
        parts = [time.strftime("%H:%M"), f"CPU {h.panel.vals['cpu']:3.0f}%"]
        if h.gpu.temp is not None:
            parts.append(f"GPU {h.gpu.temp:.0f}°C")
        p.setPen(TEXT)
        p.setFont(mono(9))
        p.drawText(QRectF(12, 0, self.W - 40, self.H), Qt.AlignLeft | Qt.AlignVCenter, "   ".join(parts))
        p.setBrush(AMBER if h.unread else alpha(SLATE, 0.5))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(self.W - 20, self.H / 2 - 4, 8, 8))
        p.end()


class ActionCard(Layer):
    """Approval card (takes clicks): Allow [Y] / Deny [N] / Edit [E]; Ctrl+Alt+Y / Ctrl+Alt+N work from anywhere."""
    W = 460

    def __init__(self, hud):
        super().__init__(hud, interactive=True)
        self.setFixedWidth(self.W)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(10)
        self.head = QLabel("APPROVAL NEEDED")
        self.head.setFont(display(9.5))
        self.head.setStyleSheet("color:#F59E0B; background:transparent;")
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setFont(mono(9))
        self.text.setStyleSheet("color:#E2E8F0; background:transparent;")
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.buttons = []
        for key, label, style in (("y", "Allow   Y", "background:#F59E0B; color:#1a1203;"),
                                  ("n", "Deny   N", "background:rgba(148,163,184,0.16); color:#E2E8F0;"),
                                  ("e", "Edit   E", "background:rgba(56,189,248,0.14); color:#E2E8F0;")):
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            b.setFont(display(9))
            b.setStyleSheet(f"QPushButton{{{style} border:0; border-radius:9px; padding:7px 14px;}}"
                            "QPushButton:hover{border:1px solid rgba(255,255,255,0.45);}")
            b.clicked.connect(lambda _=False, k=key: hud.answer(k))
            row.addWidget(b)
            self.buttons.append(b)
        row.addStretch(1)
        hint = QLabel("Ctrl+Alt+Y / N")
        hint.setFont(mono(8))
        hint.setStyleSheet("color:#94A3B8; background:transparent;")
        row.addWidget(hint)
        lay.addWidget(self.head)
        lay.addWidget(self.text)
        lay.addLayout(row)

    def set(self, description: str):
        lines = description.strip().splitlines()
        if len(lines) > 14:
            lines = lines[:14] + ["…"]
        self.text.setText("\n".join(ln[:90] for ln in lines))
        self.adjustSize()

    def keyPressEvent(self, e):
        k = e.text().lower()
        if k in ("y", "n", "e"):
            self.hud.answer(k)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pulse = 0.6 + 0.4 * math.sin(time.monotonic() * 4)
        draw_card(p, QRectF(3, 3, self.width() - 6, self.height() - 6), AMBER, QColor(10, 12, 20, 235), self.k, 14,
                  border=alpha(AMBER, pulse))
        p.end()
        for w in (self.head, self.text, *self.buttons):
            w.setVisible(self.k > 0.3)


# ====================================================================== controller
class LiveStrip(Layer):
    """Next to the ring: what's going on right now, one row each - the song playing (with progress), a meeting being
    recorded, the next timer counting down, a location reminder waiting. Hidden when there's nothing."""
    W, ROW, MAX = 300, 40, 5

    def __init__(self, hud):
        super().__init__(hud, continuous_fps=4)
        self.rows: list[dict] = []
        self.setFixedSize(self.W, Ring.S)

    def fit(self):
        """Taller when there are more rows than fit next to the ring (two videos and a timer)."""
        h = max(Ring.S, 20 + self.ROW * min(len(self.rows), self.MAX))
        if h != self.height():
            self.setFixedHeight(h)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.hud
        rows = self.rows[:LiveStrip.MAX]
        if not rows:
            p.end()
            return
        total = 12 + self.ROW * len(rows)
        top = (self.height() - total) / 2
        draw_card(p, QRectF(4, top, self.W - 8, total), h.accent, h.glass, self.k, 12)
        p.setOpacity(content_opacity(self.k))
        pulse = 0.55 + 0.45 * math.sin(time.monotonic() * 4)
        for i, r in enumerate(rows):
            y = top + 6 + i * self.ROW
            col = r.get("color") or h.accent
            # icon disc
            p.setPen(Qt.NoPen)
            p.setBrush(alpha(col, (0.25 + 0.3 * pulse) if r.get("live") else 0.22))
            p.drawEllipse(QRectF(14, y + 7, 24, 24))
            p.setPen(col)
            p.setFont(body(10))
            p.drawText(QRectF(14, y + 7, 24, 24), Qt.AlignCenter, r.get("icon", "•"))
            # title + right value
            right = r.get("right", "")
            rw = 64 if right else 0
            p.setPen(TEXT)
            p.setFont(body(9.5))
            fm = p.fontMetrics()
            p.drawText(QRectF(46, y + 3, self.W - 66 - rw, 18), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(r.get("title", ""), Qt.ElideRight, int(self.W - 66 - rw)))
            if right:
                p.setPen(col)
                p.setFont(mono(9, QFont.Medium))
                p.drawText(QRectF(self.W - 18 - rw, y + 3, rw, 18), Qt.AlignRight | Qt.AlignVCenter, right)
            sub = r.get("sub", "")
            frac = r.get("progress")
            if sub:
                p.setPen(SLATE)
                p.setFont(body(8))
                fm = p.fontMetrics()
                p.drawText(QRectF(46, y + 19, self.W - 66, 14), Qt.AlignLeft | Qt.AlignVCenter,
                           fm.elidedText(sub, Qt.ElideRight, int(self.W - 66)))
            if isinstance(frac, (int, float)):
                yb = y + 34
                p.setPen(Qt.NoPen)
                p.setBrush(alpha(col, 0.16))
                p.drawRoundedRect(QRectF(46, yb, self.W - 66, 2.5), 1.2, 1.2)
                p.setBrush(col)
                p.drawRoundedRect(QRectF(46, yb, (self.W - 66) * max(0.0, min(1.0, float(frac))), 2.5), 1.2, 1.2)
        p.end()


class Hud(QObject):
    """Owns the layers and decides which ones are on screen."""
    card_requested = Signal(str, object, float)      # title, rows, seconds (from any thread)

    def __init__(self, cfg, orch):
        super().__init__()
        self.cfg, self.orch = cfg, orch
        hcfg = cfg.get("hud") or {}
        self.style = str(hcfg.get("style", "adaptive"))     # adaptive | full
        self.corner = str(hcfg.get("corner", "top-right"))
        self.accent, self.glass = THEMES["kav"]
        self.on = False
        self.state = "loading"
        self.level = 0.0
        self.alerting = False
        self.gaming = False
        self.unread = False
        self.status_text = ""
        self.heard, self.said = "", ""
        self.sections: list = []
        self.on_edit = None                              # set by the app: open the type box
        self.weather = Weather(str(hcfg.get("city", "") or ""))
        self.gpu = Gpu()
        self._net = None
        self._alert_seen: dict[str, float] = {}
        self.ring, self.voice, self.panel = Ring(self), VoiceBar(self), Panel(self)
        self.alert_card, self.card, self.game = AlertCard(self), ContextCard(self), GameStrip(self)
        self.action = ActionCard(self)
        self.live = LiveStrip(self)
        self._layers = (self.ring, self.voice, self.panel, self.alert_card, self.card, self.game, self.action, self.live)
        self.store = QSettings("Kav", "Kav")              # where you dragged the panels to (arrange mode)
        self.arranging = False
        self._bar: ArrangeBar | None = None
        for name, (layer, label) in self.movable().items():
            layer.grip = Grip(layer, name, label)       # always on: drag a panel by its tab, no arrange mode needed
        self._place()
        from .widgets import Board
        self.board = Board(self)                          # the small widgets you add yourself
        bus = orch.bus
        bus.state_changed.connect(self._on_state)
        bus.mic_level.connect(self._on_level)
        bus.speak_level.connect(self._on_level)
        bus.transcript.connect(lambda t: setattr(self, "heard", t))
        bus.response.connect(lambda t: setattr(self, "said", plain(t)))
        bus.status.connect(lambda t: setattr(self, "status_text", t))
        bus.confirm_request.connect(self._on_confirm)
        bus.confirm_done.connect(lambda: self.action.fade(False))
        bus.notify.connect(self._on_notify)
        self.card_requested.connect(self.show_card)
        self._card_hide = QTimer(self, singleShot=True, timeout=lambda: self.card.fade(False))
        self._alert_hide = QTimer(self, singleShot=True, timeout=self._end_alert)
        self._voice_hide = QTimer(self, singleShot=True, timeout=lambda: self.voice.fade(False))
        self.timer = QTimer(self, timeout=self._tick)
        self.timer.start(1000)

    # ---- placement
    def _place(self):
        g = QGuiApplication.primaryScreen().availableGeometry()
        m = 18
        right = self.corner.endswith("right")
        rx = g.right() - Ring.S - m + 1 if right else g.left() + m
        ry = g.top() + m if self.corner.startswith("top") else g.bottom() - Ring.S - m
        self.ring.move(rx, ry)
        self.live.move(rx - LiveStrip.W - 4 if right else rx + Ring.S + 4, ry)
        self.panel.setFixedSize(Panel.W, g.height() - Ring.S - 3 * m)
        px = g.right() - Panel.W - m + 1 if right else g.left() + m
        self.panel.move(px, g.top() + Ring.S + 2 * m if self.corner.startswith("top") else g.top() + m)
        self.voice.move(g.left() + (g.width() - VoiceBar.W) // 2, g.bottom() - VoiceBar.H - 26)
        self.alert_card.move(g.left() + (g.width() - AlertCard.W) // 2, g.top() + 24)
        self.game.move(g.left() + 12, g.top() + 10)
        self._card_pos = (g.right() - ContextCard.W - Panel.W - 2 * m if right else g.left() + Panel.W + 2 * m,
                          g.top() + 140)
        self._action_pos = (g.right() - ActionCard.W - m, g.bottom() - 24)
        self._apply_saved()

    # ---- arrange mode: move the panels with the mouse; the places are remembered
    def movable(self) -> dict:
        tr = getattr(getattr(self.orch, "lang", None), "stt_language", "en") == "tr"
        L = (lambda a, b: a if tr else b)                                                    # noqa: E731
        return {"ring": (self.ring, L("Saat", "Clock")), "live": (self.live, L("Şu an çalan", "Now playing")),
                "panel": (self.panel, L("Sistem paneli", "System panel")), "voice": (self.voice, L("Ses çubuğu", "Voice bar")),
                "card": (self.card, L("Bilgi kartları", "Info cards")), "action": (self.action, L("Onay kartı", "Approval card"))}

    def screen_rect(self):
        return QGuiApplication.primaryScreen().virtualGeometry()

    def _saved(self, name: str):
        v = self.store.value(f"hud_pos/{name}")
        try:
            x, y = (int(float(n)) for n in str(v).split(","))
        except (TypeError, ValueError):
            return None
        v = self.screen_rect()                           # a monitor that's gone: keep it on the screens there are
        return (min(max(x, v.left()), v.right() - 80), min(max(y, v.top()), v.bottom() - 40))

    def _apply_saved(self):
        h = self.store.value("hud_pos/panel_h")
        if h:
            self.panel.setFixedHeight(max(260, min(int(float(h)), self.screen_rect().height())))
        for name, (layer, _) in self.movable().items():
            pos = self._saved(name)
            if pos is None:
                continue
            if name == "card":
                self._card_pos = pos
            elif name == "action":
                self._action_pos = (pos[0], pos[1] + self.action.height())
            layer.move(*pos)

    def save_place(self, name: str):
        layer = self.movable()[name][0]
        self.store.setValue(f"hud_pos/{name}", f"{layer.x()},{layer.y()}")
        if name == "panel":
            self.store.setValue("hud_pos/panel_h", self.panel.height())
        elif name == "card":
            self._card_pos = (layer.x(), layer.y())
        elif name == "action":
            self._action_pos = (layer.x(), layer.y() + layer.height())

    def reset_place(self, name: str):
        self.store.remove(f"hud_pos/{name}")
        if name == "panel":
            self.store.remove("hud_pos/panel_h")
        self._place()

    def reset_all(self):
        self.store.remove("hud_pos")
        self._place()

    def arrange(self, on: bool):
        """Arrange mode on / off (menu, voice). On: every panel shows with a frame you can drag; off: places kept and
        clicks go through the panels again."""
        on = bool(on)
        if on == self.arranging:
            return
        self.arranging = on
        tr = getattr(getattr(self.orch, "lang", None), "stt_language", "en") == "tr"
        if on:
            self.on = True
            self._voice_hide.stop()
            self._card_hide.stop()
            if not self.card.isVisible():
                self.card.set("Bilgi kartı" if tr else "Info card",
                              [{"label": "Hava, liste, git durumu…" if tr else "Weather, lists, git status…"}])
                self.card.move(*self._card_pos)
            if not self.action.isVisible():
                self.action.set("Onay istekleri burada çıkar." if tr else "Approval requests show up here.")
                self.action.move(self._action_pos[0], self._action_pos[1] - self.action.height())
            for name, (layer, label) in self.movable().items():
                layer.set_arrange(True, name, label)
            if self._bar is None:
                self._bar = ArrangeBar(self, tr)
            self._bar.adjustSize()
            g = QGuiApplication.primaryScreen().availableGeometry()
            self._bar.move(g.left() + (g.width() - self._bar.width()) // 2, g.top() + 12)
            self._bar.show()
            self._bar.raise_()
            log.info("HUD: arrange mode on")
        else:
            for name, (layer, _) in self.movable().items():
                layer.set_arrange(False)
            for layer in (self.card, self.action, self.voice):
                layer.fade(False)
            if self._bar is not None:
                self._bar.hide()
            log.info("HUD: arrange mode off")
            self._tick()

    # ---- the app's interface
    def setVisible(self, on: bool):
        if not on and self.arranging:
            self.arrange(False)
        self.on = bool(on)
        if self.on:
            self._tick()
        else:
            self.board.show(False)
            for layer in (self.ring, self.voice, self.panel, self.alert_card, self.game, self.live):
                layer.fade(False)

    def show(self):
        self.setVisible(True)

    def isVisible(self) -> bool:
        return self.on

    def toggle(self):
        self.setVisible(not self.on)

    def set_theme(self, name: str):
        self.accent, self.glass = THEMES.get(name, THEMES["kav"])
        for layer in (*self._layers, *self.board.items.values()):
            layer.update()

    def winIds(self) -> set[int]:
        return {int(layer.winId()) for layer in (*self._layers, *self.board.items.values()) if layer.isVisible()}

    # ---- state
    def state_color(self, voice: bool = False) -> QColor:
        if self.alerting and not voice:
            return RED if self.alert_card.level == "critical" else AMBER
        return STATE_COLORS.get(self.state, self.accent)

    def state_label(self) -> str:
        if self.alerting:
            return "ALERT"
        return {"idle": "ONLINE", "listening": "LISTENING", "thinking": "THINKING", "speaking": "SPEAKING",
                "confirm": "AWAITING OK", "loading": "BOOTING"}.get(self.state, self.state.upper())

    def subtitle(self) -> tuple[str, str]:
        if self.state == "listening":
            return "YOU", self.heard or "…"
        if self.state == "thinking":
            return "YOU", self.heard or "…"
        return self.cfg.assistant_name.upper(), self.said or "…"

    def _on_state(self, s: str):
        self.state = s
        if s in ("listening", "thinking"):
            if s == "listening":
                self.heard = ""
            self.said = ""
        if not self.on or self.gaming or self.arranging:
            return
        if s in ("listening", "speaking", "thinking"):
            self._voice_hide.stop()
            self.voice.fade(True)
        else:
            self._voice_hide.start(1800)        # let the last words be read
        self.ring.fade(True)

    def _on_level(self, v: float):
        self.level = float(v)

    # ---- approval
    def _on_confirm(self, description: str):
        if not self.on:
            return
        if self.arranging:
            self.arrange(False)                          # a real approval: out of arrange mode, so it can be clicked
        self.action.set(description)
        self.action.move(self._action_pos[0], self._action_pos[1] - self.action.height())
        self.action.fade(True)

    def answer(self, key: str):
        """y / n / e from the card or the global hotkeys (ignored when nothing waits for an answer)."""
        if not self.action.isVisible() and self.state != "confirm":
            return
        self.action.fade(False)
        if key == "y":
            self.orch.answer_confirm(True)
        elif key in ("n", "e"):
            self.orch.answer_confirm(False)
            if key == "e" and self.on_edit:
                self.on_edit()                   # type what to do instead

    # ---- context cards
    def show_card(self, title: str, rows, seconds: float = 10.0):
        if self.arranging:
            return
        self.card.set(title, list(rows or []))
        self.card.move(*self._card_pos)
        self.card.fade(True)
        self._card_hide.start(int(max(3.0, min(60.0, float(seconds or 10))) * 1000))

    # ---- alerts
    def alert(self, level: str, title: str, text: str, seconds: float = 9.0, key: str | None = None,
              every_s: float = 600):
        """Red / amber alert card; the same key isn't repeated within every_s seconds."""
        key = key or title
        if time.time() - self._alert_seen.get(key, 0) < every_s:
            return
        self._alert_seen[key] = time.time()
        self.alert_card.level, self.alert_card.title, self.alert_card.text = level, title, text
        self.alerting = True
        self.alert_card.fade(True)
        self.ring.fade(True) if self.on else None
        self._alert_hide.start(int(seconds * 1000))

    def _end_alert(self):
        self.alerting = False
        self.alert_card.fade(False)

    def _on_notify(self, title: str, message: str):
        low = f"{title} {message}".lower()
        if "security" in low or "güvenlik" in low or "stranger" in low or "someone" in low:
            self.alert("critical", title, message, 12, key="security", every_s=30)
        elif "calling" in low or "arıyor" in low:
            self.alert("warn", title, message, 8, key="call:" + message[:30], every_s=60)
        elif title.lower().startswith("background task") and ("fail" in low or "başarısız" in low):
            self.alert("warn", title, message, 8, key="bg:" + message[:30], every_s=60)

    # ---- the 1-second heartbeat
    def _tick(self):
        if not self.on:
            return
        import psutil
        own = self.winIds()
        gaming = fullscreen_app(own)
        if gaming != self.gaming:
            self.gaming = gaming
            log.info("HUD: %s", "game mode" if gaming else "normal mode")
        self.weather.maybe_refresh()
        self.gpu.maybe_refresh()
        self.panel.vals["cpu"] = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        self.panel.vals["ram"] = mem.percent
        self.panel.vals["third"] = self._third_value()
        self.sections = self._collect()
        self.board.show(not self.gaming)
        if not self.gaming:
            self.board.feed()
        if self.arranging:                               # everything stays on screen while you move it
            self.live.rows = self.live_rows()
            self.live.fit()
            self.panel.update()
            self.live.update()
            return
        self._check_alerts(mem)
        working = bool(self.execution_tree(only_live=True))
        if self.gaming:
            for layer in (self.ring, self.voice, self.panel, self.live):
                layer.fade(False)
            self.game.fade(True)
            return
        self.game.fade(False)
        self.ring.fade(True)
        self.live.rows = self.live_rows()
        self.live.fit()
        self.live.fade(bool(self.live.rows))
        self.live.update()
        self.panel.fade(self.style == "full" or working)
        self.panel.update()

    def _third_value(self) -> float:
        import psutil
        if self.gpu.load is not None:
            return self.gpu.load
        now = time.monotonic()
        c = psutil.net_io_counters()
        total = c.bytes_sent + c.bytes_recv
        if self._net is None:
            self._net = (now, total, 0.0)
        t0, b0, _ = self._net
        mbps = (total - b0) * 8 / 1e6 / max(0.001, now - t0)
        self._net = (now, total, mbps)
        return min(100.0, 100 * math.log10(1 + mbps) / 2)          # log scale, 100 Mbit/s = full

    def third_gauge(self):
        if self.gpu.load is not None:
            t = f"{self.gpu.load:3.0f}% {self.gpu.temp:3.0f}°C" if self.gpu.temp is not None else f"{self.gpu.load:5.1f} %"
            return "GPU", t, AMBER if (self.gpu.temp or 0) > 82 else QColor("#818CF8")
        mbps = self._net[2] if self._net else 0.0
        return "NET", f"{mbps:6.1f} Mb/s", QColor("#818CF8")

    def _check_alerts(self, mem):
        import psutil
        if mem.percent >= float((self.cfg.get("hud") or {}).get("ram_alert", 92)):
            self.alert("critical", "Memory almost full", f"RAM {mem.percent:.0f}% used "
                       f"({mem.available / 2**30:.1f} GB free). Close something heavy.", key="ram")
        bat = psutil.sensors_battery()
        if bat is not None and bat.percent <= 10 and not bat.power_plugged:
            self.alert("critical", "Battery low", f"{bat.percent:.0f}% left. Plug in the charger.", key="battery")
        if self.gpu.temp is not None and self.gpu.temp >= 88:
            self.alert("warn", "GPU running hot", f"{self.gpu.temp:.0f}°C", key="gputemp")
        sched = (getattr(self.orch, "ctx", None) and self.orch.ctx.extra.get("scheduler")) or None
        if sched is not None:
            soon = time.strftime("%Y-%m-%dT%H:%M", time.localtime(time.time() + 300))
            nowt = time.strftime("%Y-%m-%dT%H:%M")
            for j in sched.upcoming():
                w = str(j.get("when", ""))[:16]
                if nowt <= w <= soon:
                    who = ", ".join(j.get("contacts") or [])
                    self.alert("warn", "Coming up", f"{w[11:16]}  {j.get('kind', '')} {who}".strip(),
                               key="sched:" + w + who, every_s=3600)

    def execution_tree(self, only_live: bool = False) -> list[tuple]:
        """[(depth, text, right, colour, live)] of what's being worked on."""
        rows = []
        live_main = self.state in ("thinking", "speaking", "confirm") and self.status_text
        try:
            from ..tools.background import TASKS
            tasks = list(TASKS.items())
        except Exception:
            tasks = []
        running = [(i, t) for i, t in tasks if t["status"] == "running"]
        recent = [(i, t) for i, t in tasks if t["status"] != "running"][-2:]
        try:
            from ..tools.whatsapp import RELAY
            call = RELAY.state()
        except Exception:
            call = {"active": False}
        if only_live:
            return [1] if (running or call.get("active") or live_main) else []
        if not (running or recent or call.get("active") or live_main):
            return []
        rows.append((0, self.cfg.assistant_name, self.state_label().lower(), self.state_color(), bool(live_main)))
        if live_main:
            rows.append((1, self.status_text, "", self.state_color(), True))
        if call.get("active"):
            rows.append((1, f"call: {call.get('name', '')}", "on air", RED, True))
        for i, t in running + recent:
            started = t.get("started", "")
            tok = t.get("tokens")
            right = (f"{tok / 1000:.1f}k tok" if tok else started) if t["status"] == "running" else t["status"]
            col = AMBER if t["status"] == "running" else (RED if t["status"] == "failed" else alpha(SLATE, 0.9))
            rows.append((1, t["task"][:60], right, col, t["status"] == "running"))
            if t["status"] == "running" and t.get("steps"):
                rows.append((2, f"{t['steps']} web steps", "", alpha(SLATE, 0.8), False))
        return rows[:12]

    def live_rows(self) -> list[dict]:
        """The strip next to the ring: meeting recording, music, the nearest timer, location reminders."""
        rows = []
        tr = str(self.cfg.get("language_mode", "tr")) == "tr"
        try:
            from .. import focus
            fr = focus.hud_row(tr)
            if fr:
                fr["color"] = QColor(fr["color"])
                rows.append(fr)
        except Exception:
            log.debug("focus row", exc_info=True)
        try:
            from ..tools import meeting
            r = meeting.current()
            if r is not None:
                el = r.elapsed()
                last = r.lines[-1].split("] ", 1)[-1] if r.lines else ("dinliyorum…" if tr else "listening…")
                rows.append({"icon": "●", "title": ("Toplantı kaydı" if tr else "Recording meeting") +
                             (f" – {r.title}" if r.title else ""), "right": f"{int(el // 60)}:{int(el % 60):02d}",
                             "sub": last, "progress": r.level, "color": RED, "live": True})
        except Exception:
            log.debug("meeting row", exc_info=True)
        sched = (getattr(self.orch, "ctx", None) and self.orch.ctx.extra.get("scheduler")) or None
        if sched is not None:
            from datetime import datetime
            now = datetime.now()
            for j in sorted(sched.upcoming(), key=lambda j: j.get("when", "")):
                if j.get("kind") not in ("timer", "alarm", "reminder"):
                    continue
                try:
                    left = (datetime.fromisoformat(j["when"]) - now).total_seconds()
                except ValueError:
                    continue
                if 0 <= left <= 3600:
                    name = {"timer": ("Zamanlayıcı", "Timer"), "alarm": ("Alarm", "Alarm"),
                            "reminder": ("Hatırlatma", "Reminder")}[j["kind"]][0 if tr else 1]
                    length = float(j.get("length") or 0)
                    rows.append({"icon": "⏲", "title": name + (f" – {j['label']}" if j.get("label") else ""),
                                 "right": f"{int(left // 60)}:{int(left % 60):02d}",
                                 "sub": (f"{j['when'][11:16]}" + (f"  ·  {len(sched.upcoming())} " +
                                         ("planlı" if tr else "scheduled") if len(sched.upcoming()) > 1 else "")),
                                 "progress": (1 - left / length) if length else None, "color": AMBER,
                                 "live": left < 60})
                    break
        try:
            from .. import media
            media.want(8)
            for m in media.playing_all()[:3]:            # every video / song playing, one row each
                app = (m.get("app") or "").split("!")[0].replace(".exe", "").split(".")[-1]
                pos, ln = float(m.get("pos") or 0), float(m.get("len") or 0)
                right = f"{int(pos // 60)}:{int(pos % 60):02d}" if ln else ""
                rows.append({"icon": "♪" if m["status"] == "Playing" else "❚❚", "title": m["title"],
                             "sub": " · ".join(x for x in (m.get("artist"), app) if x), "right": right,
                             "progress": (pos / ln) if ln else None, "color": QColor("#34D399"),
                             "live": m["status"] == "Playing"})
        except Exception:
            log.debug("music row", exc_info=True)
        try:
            from .. import geo
            st = geo.status()
            if st["reminders"]:
                rows.append({"icon": "📍", "title": (f"{st['reminders']} konum hatırlatması" if tr else
                                                     f"{st['reminders']} location reminder(s)"),
                             "sub": ((("şu an: " if tr else "now at: ") + st["place"]) if st["place"] else ""),
                             "color": QColor("#818CF8")})
        except Exception:
            log.debug("geo row", exc_info=True)
        return rows

    def _collect(self):
        out = []
        o = self.orch
        tr = str(self.cfg.get("language_mode", "tr")) == "tr"
        today = [(time.strftime("%A %d %B  ·  %H:%M"), TEXT)]
        try:
            import psutil
            bat = psutil.sensors_battery()
            if bat is not None:
                left = "" if bat.power_plugged or bat.secsleft in (None, psutil.POWER_TIME_UNLIMITED,
                                                                   psutil.POWER_TIME_UNKNOWN) else \
                    f" · {bat.secsleft // 3600}h{bat.secsleft % 3600 // 60:02d} left"
                today.append((f"battery {bat.percent:.0f}% {'⚡' if bat.power_plugged else ''}{left}",
                              RED if bat.percent < 15 and not bat.power_plugged else SLATE))
            up = time.time() - psutil.boot_time()
            du = psutil.disk_usage("C:\\")
            today.append((f"up {int(up // 86400)}d {int(up % 86400 // 3600)}h  ·  disk {du.free / 2**30:.0f} GB free",
                          AMBER if du.free < 10 * 2**30 else SLATE))
        except Exception:
            pass
        out.append(("TODAY", today))
        if self.weather.text:
            out.append(("WEATHER", [(self.weather.text, TEXT)]))
        sched = (getattr(o, "ctx", None) and o.ctx.extra.get("scheduler")) or None
        nxt = []
        if sched is not None:
            for j in sorted(sched.upcoming(), key=lambda j: j.get("when", ""))[:4]:
                who = ", ".join(j.get("contacts") or []) or j.get("label") or ""
                nxt.append((f"{j.get('when', '')[5:16].replace('T', ' ')}  {j.get('kind', '')}: {who}"[:46], TEXT))
        if nxt:
            out.append(("NEXT", nxt))
        try:
            from .. import geo
            rs = geo.reminders()[:3]
            if rs:
                out.append(("PLACES", [(f"{'→' if r['on'] == 'arrive' else '←'} {r['place']}: {r['text']}"[:46], TEXT)
                                       for r in rs]))
        except Exception:
            pass
        try:
            from ..tools.everyday import _load_lists
            ls = {k: v for k, v in _load_lists().items() if v}
            if ls:
                out.append(("LISTS", [(f"{k}: {len(v)} · {', '.join(map(str, v[:3]))}"[:46], TEXT)
                                      for k, v in list(ls.items())[:3]]))
        except Exception:
            pass
        try:
            from ..tools.whatsapp_inbox import INBOX
            self.unread = bool(INBOX) and time.time() - INBOX[-1].get("at", time.time()) < 600
            if INBOX:
                m = INBOX[-1]
                out.append(("WHATSAPP", [(f"{m['time']}  {m['name'][:30]}", TEXT), ((m['text'] or '')[:44], SLATE)]))
        except Exception:
            pass
        modes = []
        if getattr(getattr(o, "guard", None), "on", False):
            modes.append(("◆ security mode", self.accent))
        if getattr(getattr(o, "call_answerer", None), "busy", False):
            modes.append(("◆ busy: answering calls", self.accent))
        if getattr(o, "silent", False):
            modes.append(("◆ silent", self.accent))
        if getattr(o, "call", None) is not None:
            modes.append(("◆ phone connected", self.accent))
        if modes:
            out.append(("MODES", modes))
        return out
