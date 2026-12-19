"""HUD widgets: small cards and icons you add yourself (tray menu -> HUD widgets, or by voice: "sol üste WhatsApp
ikonu koy", "add a battery widget").

Each one is dragged with the mouse, clicked (an app icon opens the app, the player has buttons) and has a right-click
menu (size, remove). What you have and where it is lives in data/hud_widgets.json. They show and hide with the HUD, and
stay away during full-screen games. A new kind is a function that draws it, plus a line in KINDS.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from datetime import date, datetime

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPixmap, QPolygonF
from PySide6.QtWidgets import QMenu

from ..config import ROOT_DIR
from .hud import AMBER, RED, SLATE, TEXT, Layer, alpha, body, content_opacity, display, draw_card, mono

log = logging.getLogger(__name__)
STORE = ROOT_DIR / "data" / "hud_widgets.json"
SIZES = {"small": 0.8, "medium": 1.0, "large": 1.35}
CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right", "top", "bottom", "left", "right")
GREEN = QColor("#34D399")

# kind: (Turkish, English, width, height, only one of it)
KINDS = {
    "clock": ("Saat ve tarih", "Clock and date", 190, 84, True),
    "weather": ("Hava durumu", "Weather", 190, 76, True),
    "battery": ("Pil", "Battery", 150, 60, True),
    "system": ("CPU / RAM / GPU", "CPU / RAM / GPU", 220, 92, True),
    "network": ("İnternet hızı", "Network speed", 170, 70, True),
    "disk": ("Disk", "Disk space", 190, 64, True),
    "media": ("Müzik kumandası", "Music player", 270, 92, True),
    "messages": ("Son WhatsApp mesajı", "Latest WhatsApp message", 270, 78, True),
    "agenda": ("Sıradaki işler", "Coming up", 270, 112, True),
    "lists": ("Listelerim", "My lists", 220, 130, True),
    "talk": ("Kav'la konuş düğmesi", "Talk to Kav button", 72, 72, True),
    "app": ("Uygulama / site ikonu", "App / website icon", 72, 72, False),
    "note": ("Not", "Note", 220, 110, False),
    "countdown": ("Geri sayım", "Countdown", 200, 84, False),
}


def parse_date(text: str) -> datetime | None:
    """2027-01-05, 2027-01-05 14:00, 5.1.2027, 05/01/2027 14:00"""
    t = " ".join(str(text or "").replace("T", " ").split())
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.strptime(t, f)
        except ValueError:
            pass
    return None


def find_app(name: str) -> dict | None:
    """What an icon opens: {"name", "target"}. A web address, or an app from the Start menu. None = not found."""
    import difflib
    name = name.strip()
    if re.match(r"^https?://", name, re.I) or re.match(r"^[\w-]+(\.[\w-]+)*\.[a-z]{2,}(/\S*)?$", name, re.I):
        url = name if "://" in name else "https://" + name
        host = (urllib.parse.urlparse(url).hostname or url).removeprefix("www.")
        return {"name": host, "target": url}
    from ..tools.desktop import _get_start_apps
    apps = {a["Name"].lower(): a for a in _get_start_apps() if a.get("Name") and a.get("AppID")}
    key = name.lower()
    hit = apps.get(key)
    if hit is None:
        close = sorted((n for n in apps if key in n), key=len) or difflib.get_close_matches(key, list(apps), n=1, cutoff=0.6)
        hit = apps[close[0]] if close else None
    return {"name": hit["Name"], "target": f"shell:AppsFolder\\{hit['AppID']}"} if hit else None


# ---------------------------------------------------------------- icons
def app_icon(target: str, size: int = 96) -> QImage | None:
    """The app's own icon, as Windows shows it in the Start menu (Store apps too)."""
    import ctypes
    from ctypes import wintypes

    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class IShellItemImageFactory(comtypes.IUnknown):
        _iid_ = GUID("{bcc18b79-ba16-442f-80c4-8a59c30c463b}")
        _methods_ = [COMMETHOD([], HRESULT, "GetImage", (["in"], SIZE), (["in"], ctypes.c_int),
                               (["out"], ctypes.POINTER(wintypes.HBITMAP)))]
    try:
        fn = ctypes.windll.shell32.SHCreateItemFromParsingName
        fn.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(GUID),
                       ctypes.POINTER(ctypes.POINTER(IShellItemImageFactory))]
        fn.restype = ctypes.c_long
        item = ctypes.POINTER(IShellItemImageFactory)()
        if fn(target, None, ctypes.byref(IShellItemImageFactory._iid_), ctypes.byref(item)) != 0:
            return None
        bmp = item.GetImage(SIZE(size, size), 0x4)                     # SIIGBF_ICONONLY
        try:
            return _from_hbitmap(bmp)
        finally:
            ctypes.windll.gdi32.DeleteObject(wintypes.HGDIOBJ(bmp if isinstance(bmp, int) else bmp.value))
    except Exception:
        log.debug("no icon for %s", target, exc_info=True)
        return None


def _from_hbitmap(bmp) -> QImage | None:
    """32-bit bitmap with transparency -> QImage (QImage.fromHBITMAP drops the alpha of some icons)."""
    import win32gui
    import win32ui
    h = bmp if isinstance(bmp, int) else bmp.value
    info = win32gui.GetObject(h)
    if info.bmBitsPixel != 32:
        return QImage.fromHBITMAP(h)
    raw = win32ui.CreateBitmapFromHandle(h).GetBitmapBits(True)
    img = QImage(raw, info.bmWidth, abs(info.bmHeight), info.bmWidthBytes, QImage.Format.Format_ARGB32_Premultiplied).copy()
    return img


# ---------------------------------------------------------------- one widget
class Widget(Layer):
    def __init__(self, board: "Board", spec: dict):
        super().__init__(board.hud, interactive=True, continuous_fps=2)
        self.board, self.spec = board, spec
        self.kind = spec["kind"]
        self.data: dict = {}
        self.icon: QPixmap | None = None
        self._press: QPoint | None = None
        self._dragged = False
        self._over = False
        self.setMouseTracking(True)
        self.resize_to()
        if self.kind == "app":
            self._load_icon()
        self.setToolTip(spec.get("name") or board.label(self.kind))

    # ---- size
    @property
    def scale(self) -> float:
        return SIZES.get(self.spec.get("size", "medium"), 1.0)

    def resize_to(self):
        _, _, w, h, _ = KINDS[self.kind]
        self.setFixedSize(int(w * self.scale), int(h * self.scale))

    # ---- icon
    def _load_icon(self):
        target = self.spec.get("target", "")
        if target.startswith("shell:"):
            img = app_icon(target)
            if img is not None:
                self.icon = QPixmap.fromImage(img)
        elif target:
            threading.Thread(target=self._favicon, args=(target,), daemon=True).start()

    def _favicon(self, url: str):
        """The site's own icon, from the site itself."""
        try:
            import httpx
            u = urllib.parse.urlparse(url)
            r = httpx.get(f"{u.scheme}://{u.netloc}/favicon.ico", timeout=8, follow_redirects=True,
                          headers={"User-Agent": "Mozilla/5.0"})
            img = QImage.fromData(r.content) if r.status_code == 200 and len(r.content) < 500_000 else QImage()
            if not img.isNull():
                self.board.icon_ready.emit(self.spec["id"], img)
        except Exception:
            log.debug("no site icon", exc_info=True)

    # ---- mouse: drag anywhere, click = act, right click = menu
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press, self._dragged = e.globalPosition().toPoint() - self.pos(), False

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.LeftButton:
            to = e.globalPosition().toPoint() - self._press
            if self._dragged or (to - self.pos()).manhattanLength() > 6:
                self._dragged = True
                self.move(to)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self._press is None:
            return
        self._press = None
        if self._dragged:
            self.move(self.board.snap(self))
            self.spec["x"], self.spec["y"] = self.x(), self.y()
            self.board.save()
        else:
            self.clicked(e.position() / self.scale)

    def enterEvent(self, e):
        self._over = True
        self.update()

    def leaveEvent(self, e):
        self._over = False
        self.update()

    def contextMenuEvent(self, e):
        b = self.board
        m = QMenu()
        for key, tr, en in (("small", "Küçük", "Small"), ("medium", "Orta", "Medium"), ("large", "Büyük", "Large")):
            a = m.addAction(b.L(tr, en), lambda k=key: b.set_size(self.spec["id"], k))
            a.setCheckable(True)
            a.setChecked(self.spec.get("size", "medium") == key)
        m.addSeparator()
        m.addAction(b.L("Kaldır", "Remove"), lambda: b.remove(self.spec["id"]))
        m.exec(e.globalPos())

    def clicked(self, at: QPointF):
        if self.kind in ("app", "messages"):
            target = self.spec.get("target") or self.board.whatsapp_target()
            import os
            try:
                os.startfile(target)
            except OSError as err:
                self.hud.orch.bus.notify.emit(self.spec.get("name") or "HUD", str(err))
        elif self.kind == "talk":
            self.hud.orch.trigger("click")
        elif self.kind == "media":
            for action, r in self._buttons().items():
                if r.contains(at):
                    from .. import media
                    threading.Thread(target=media.control, args=(action,), daemon=True).start()

    @staticmethod
    def _buttons() -> dict[str, QRectF]:
        return {"previous": QRectF(84, 56, 30, 28), "toggle": QRectF(120, 56, 30, 28), "next": QRectF(156, 56, 30, 28)}

    # ---- drawing (in the widget's own coordinates: the size is a zoom)
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.scale(self.scale, self.scale)
        _, _, w, h, _ = KINDS[self.kind]
        acc = self.hud.accent
        draw_card(p, QRectF(3, 3, w - 6, h - 6), acc, self.hud.glass, self.k, 14,
                  border=alpha(acc, 1.0 if self._over else 0.55))
        p.setOpacity(content_opacity(self.k))
        try:
            getattr(self, f"_draw_{self.kind}")(p, w, h, acc)
        except Exception:
            log.debug("drawing %s failed", self.kind, exc_info=True)
        p.end()

    @staticmethod
    def _t(p, x, y, w, h, text, font, color, align=Qt.AlignLeft):
        p.setFont(font)
        p.setPen(color)
        p.drawText(QRectF(x, y, w, h), align | Qt.AlignVCenter, p.fontMetrics().elidedText(str(text), Qt.ElideRight, int(w)))

    @staticmethod
    def _bar(p, x, y, w, frac, color, h=5):
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(color, 0.18))
        p.drawRoundedRect(QRectF(x, y, w, h), h / 2, h / 2)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(x, y, max(h, w * max(0.0, min(1.0, frac))), h), h / 2, h / 2)

    def _draw_clock(self, p, w, h, acc):
        self._t(p, 0, 10, w, 40, time.strftime("%H:%M"), mono(24), TEXT, Qt.AlignHCenter)
        self._t(p, 0, 50, w, 20, self.board.day(), body(9.5), acc, Qt.AlignHCenter)

    def _draw_weather(self, p, w, h, acc):
        we = self.hud.weather
        if we.temp is None:
            self._t(p, 16, 0, w - 32, h, self.board.L("Şehri ayarla: hud.city", "Set the city: hud.city") if not we.city else "…",
                    body(9.5), SLATE)
            return
        self._t(p, 16, 10, 80, 40, f"{we.temp}°", mono(22), TEXT)
        self._t(p, 92, 14, w - 104, 18, self.board.sky(we.desc), body(9.5), acc)
        self._t(p, 92, 34, w - 104, 18, we.text.split("  ")[0], body(9), SLATE)

    def _draw_battery(self, p, w, h, acc):
        b = self.data.get("battery")
        if b is None:
            self._t(p, 16, 0, w - 32, h, self.board.L("Pil yok", "No battery"), body(9.5), SLATE)
            return
        col = RED if b.percent < 15 and not b.power_plugged else AMBER if b.percent < 30 and not b.power_plugged else GREEN
        self._t(p, 16, 8, 80, 26, f"{b.percent:.0f}%", mono(14), TEXT)
        self._t(p, w - 92, 8, 76, 26, self.board.L("şarjda", "charging") if b.power_plugged else "", body(9), GREEN, Qt.AlignRight)
        self._bar(p, 16, 40, w - 32, b.percent / 100, col)

    def _draw_system(self, p, w, h, acc):
        v = self.hud.panel.vals
        rows = [("CPU", v["cpu"]), ("RAM", v["ram"])] + ([("GPU", self.hud.gpu.load)] if self.hud.gpu.load is not None else [])
        for i, (name, x) in enumerate(rows):
            y = 12 + i * 24
            self._t(p, 16, y, 40, 20, name, display(8), SLATE)
            self._bar(p, 58, y + 8, w - 118, x / 100, RED if x > 90 else acc)
            self._t(p, w - 56, y, 42, 20, f"{x:.0f}%", mono(9), TEXT, Qt.AlignRight)

    def _draw_network(self, p, w, h, acc):
        down, up = self.data.get("net", (0.0, 0.0))
        for i, (arrow, x, col) in enumerate((("↓", down, acc), ("↑", up, GREEN))):
            self._t(p, 16, 10 + i * 25, 20, 24, arrow, body(12), col)
            self._t(p, 40, 10 + i * 25, w - 56, 24, speed(x), mono(11), TEXT)

    def _draw_disk(self, p, w, h, acc):
        d = self.data.get("disk")
        if d:
            free = d.free / 2 ** 30
            self._t(p, 16, 8, w - 32, 26, f"C:  {free:.0f} GB {self.board.L('boş', 'free')}", body(10), TEXT)
            self._bar(p, 16, 42, w - 32, d.percent / 100, AMBER if free < 15 else acc)

    def _draw_media(self, p, w, h, acc):
        m = self.data.get("media")
        self._t(p, 16, 10, w - 32, 22, m["title"] if m else self.board.L("Bir şey çalmıyor", "Nothing is playing"), body(10.5), TEXT)
        self._t(p, 16, 32, w - 32, 18, (m or {}).get("artist") or "", body(9), SLATE)
        playing = bool(m) and m.get("status") == "Playing"
        p.setPen(Qt.NoPen)
        for name, r in self._buttons().items():
            c = r.center()
            p.setBrush(alpha(acc, 0.16))
            p.drawRoundedRect(r, 9, 9)
            p.setBrush(TEXT)
            if name == "toggle" and playing:
                p.drawRect(QRectF(c.x() - 6, c.y() - 6, 4, 12))
                p.drawRect(QRectF(c.x() + 2, c.y() - 6, 4, 12))
                continue
            s = -1 if name == "previous" else 1
            p.drawPolygon(QPolygonF([QPointF(c.x() - 5 * s, c.y() - 6), QPointF(c.x() - 5 * s, c.y() + 6), QPointF(c.x() + 6 * s, c.y())]))
            if name != "toggle":
                p.drawRect(QRectF(c.x() + (5 if s > 0 else -7), c.y() - 6, 2, 12))

    def _draw_messages(self, p, w, h, acc):
        n, m = self.data.get("unread", 0), self.data.get("message")
        if m:
            self._t(p, 16, 8, w - 90, 24, m["name"], display(9.5), GREEN)
            self._t(p, w - 70, 8, 54, 24, m.get("time", ""), mono(9), SLATE, Qt.AlignRight)
            self._t(p, 16, 34, w - 32, 22, m.get("text") or "…", body(10), TEXT)
        else:
            self._t(p, 16, 0, w - 32, h, self.board.L(f"{n} okunmamış mesaj" if n else "Yeni mesaj yok",
                                                      f"{n} unread" if n else "No new messages"), body(10), TEXT if n else SLATE)

    def _rows(self, p, w, title, rows, empty, acc, top=10):
        self._t(p, 16, top, w - 32, 18, title, display(8.5), acc)
        for i, r in enumerate(rows or [empty]):
            self._t(p, 16, top + 22 + i * 21, w - 32, 20, r, body(9.5), TEXT if rows else SLATE)

    def _draw_agenda(self, p, w, h, acc):
        self._rows(p, w, self.board.L("Sırada", "Coming up"), self.data.get("agenda"), self.board.L("Planlı bir şey yok", "Nothing planned"), acc)

    def _draw_lists(self, p, w, h, acc):
        self._rows(p, w, self.data.get("list_name") or self.board.L("Listelerim", "My lists"), self.data.get("list"),
                   self.board.L("Liste boş", "The list is empty"), acc)

    def _draw_note(self, p, w, h, acc):
        p.setFont(body(10.5))
        p.setPen(TEXT)
        p.drawText(QRectF(16, 12, w - 32, h - 24), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.spec.get("text", ""))

    def _draw_countdown(self, p, w, h, acc):
        to = parse_date(self.spec.get("date", ""))
        self._t(p, 16, 54, w - 32, 20, self.spec.get("text") or self.spec.get("date", ""), body(9.5), acc, Qt.AlignHCenter)
        if to is None:
            return
        left = to - datetime.now()
        s = left.total_seconds()
        days = (to.date() - date.today()).days
        if s <= -86400 or (s <= 0 and (to.hour or to.minute)):
            txt = self.board.L("geçti", "passed")
        elif days >= 2:
            txt = f"{days} {self.board.L('gün', 'days')}"
        elif s > 0:
            txt = f"{int(s // 3600)}:{int(s % 3600 // 60):02d}"
        else:
            txt = self.board.L("bugün", "today")
        self._t(p, 8, 10, w - 16, 42, txt, mono(20), TEXT, Qt.AlignHCenter)

    def _draw_talk(self, p, w, h, acc):
        c = QPointF(w / 2, h / 2)
        col = self.hud.state_color(voice=True)
        p.setPen(Qt.NoPen)
        for r, a in ((22, 0.25), (16, 0.55), (10, 1.0)):
            p.setBrush(alpha(col, a))
            p.drawEllipse(c, r + 4 * self.hud.level, r + 4 * self.hud.level)

    def _draw_app(self, p, w, h, acc):
        r = QRectF(14, 14, w - 28, h - 28)
        if self.icon is not None:
            p.drawPixmap(r, self.icon, QRectF(self.icon.rect()))
        else:
            self._t(p, 0, 0, w, h, (self.spec.get("name") or "?")[:1].upper(), display(20), acc, Qt.AlignHCenter)
        n = self.data.get("unread", 0) if self.board.is_whatsapp(self.spec) else 0
        if n:
            txt = str(n) if n < 100 else "99+"
            p.setFont(mono(8.5))
            bw = max(20, p.fontMetrics().horizontalAdvance(txt) + 10)
            b = QRectF(w - bw - 4, 4, bw, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#EF4444"))
            p.drawRoundedRect(b, 10, 10)
            p.setPen(QColor("white"))
            p.drawText(b, Qt.AlignCenter, txt)


def speed(bytes_s: float) -> str:
    bits = bytes_s * 8
    return f"{bits / 1e6:.1f} Mbit/s" if bits >= 1e6 else f"{bits / 1e3:.0f} kbit/s"


# ---------------------------------------------------------------- all of them
class Board(QObject):
    """The widgets on the screen: adds, removes, places, saves and feeds them. Lives on the GUI thread; `do` takes
    requests from any thread (the voice tool)."""
    do = Signal(object)                    # {"action": "add" | "remove" | "clear", ...}
    icon_ready = Signal(str, QImage)
    changed = Signal()                     # the menu's ticks follow

    def __init__(self, hud, path=None):
        super().__init__()
        self.hud, self.path = hud, path or STORE
        self.tr = getattr(getattr(hud.orch, "lang", None), "stt_language", "en") == "tr"
        self.items: dict[str, Widget] = {}
        self.visible = False
        self._net = None
        self._slow = 0.0
        self._shared: dict = {}
        self.do.connect(self._do)
        self.icon_ready.connect(self._set_icon)
        for spec in self._load():
            self._create(spec)

    def L(self, tr: str, en: str) -> str:
        return tr if self.tr else en

    def label(self, kind: str) -> str:
        return KINDS[kind][0 if self.tr else 1]

    def day(self) -> str:
        n = datetime.now()
        if self.tr:
            from .video import DAYS_TR, MONTHS_TR
            return f"{DAYS_TR[n.weekday()]}, {n.day} {MONTHS_TR[n.month]}"
        return f"{n:%A}, {n.day} {n:%B}"

    def sky(self, desc: str) -> str:
        return {"clear": "açık", "mostly clear": "az bulutlu", "partly cloudy": "parçalı bulutlu", "overcast": "kapalı",
                "fog": "sisli", "drizzle": "çiseliyor", "light rain": "hafif yağmur", "rain": "yağmur",
                "heavy rain": "şiddetli yağmur", "light snow": "hafif kar", "snow": "kar", "heavy snow": "yoğun kar",
                "showers": "sağanak", "heavy showers": "kuvvetli sağanak", "thunderstorm": "fırtına"}.get(desc, desc) \
            if self.tr else desc

    # ---- which app is WhatsApp (its icon shows the unread count)
    @staticmethod
    def whatsapp_target() -> str:
        from ..tools.whatsapp import APP_ID
        return APP_ID

    @staticmethod
    def is_whatsapp(spec: dict) -> bool:
        return "whatsapp" in (spec.get("target", "") + spec.get("name", "")).lower()

    # ---- kept in data/hud_widgets.json
    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            log.warning("couldn't read %s", self.path, exc_info=True)
            return []
        return [s for s in data if isinstance(s, dict) and s.get("kind") in KINDS and s.get("id")]

    def save(self):
        try:
            self.path.parent.mkdir(exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps([w.spec for w in self.items.values()], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.warning("couldn't save the HUD widgets", exc_info=True)

    # ---- placing
    def _area(self) -> QRect:
        return QGuiApplication.primaryScreen().availableGeometry()

    def _others(self, skip=None) -> list[QRect]:
        h = self.hud
        fixed = [h.ring.geometry(), h.live.geometry()]
        return fixed + [w.geometry() for w in self.items.values() if w is not skip]

    def free_spot(self, w: int, h: int, corner: str = "top-left") -> QPoint:
        """The first free place, starting in that corner and going along the edge."""
        g, m = self._area(), 12
        right, bottom = "right" in corner, "bottom" in corner
        xs = list(range(g.left() + m, g.right() - w - m, 12))
        ys = list(range(g.top() + m, g.bottom() - h - m, 12))
        if corner in ("top", "bottom"):
            mid = g.center().x() - w // 2
            xs.sort(key=lambda x: abs(x - mid))
        elif right:
            xs.reverse()
        if corner in ("left", "right"):
            mid = g.center().y() - h // 2
            ys.sort(key=lambda y: abs(y - mid))
        elif bottom:
            ys.reverse()
        taken = [r.adjusted(-6, -6, 6, 6) for r in self._others()]
        for y in ys:
            for x in xs:
                if not any(r.intersects(QRect(x, y, w, h)) for r in taken):
                    return QPoint(x, y)
        return QPoint(g.left() + m, g.top() + m)

    def snap(self, widget: Widget) -> QPoint:
        """After a drag: lined up with the screen edge or a neighbour when it's close."""
        g, near, m = QGuiApplication.primaryScreen().virtualGeometry(), 14, 12
        x, y, w, h = widget.x(), widget.y(), widget.width(), widget.height()
        a = self._area()
        xs, ys = [a.left() + m, a.right() - w - m], [a.top() + m, a.bottom() - h - m]
        for r in self._others(widget):
            xs += [r.left(), r.right() + 1 - w, r.right() + 9, r.left() - w - 8]
            ys += [r.top(), r.bottom() + 1 - h, r.bottom() + 9, r.top() - h - 8]
        bx, by = min(xs, key=lambda v: abs(v - x)), min(ys, key=lambda v: abs(v - y))
        x, y = (bx if abs(bx - x) <= near else x), (by if abs(by - y) <= near else y)
        return QPoint(min(max(x, g.left()), g.right() - w), min(max(y, g.top()), g.bottom() - h))

    # ---- adding and removing
    def _create(self, spec: dict) -> Widget:
        w = Widget(self, spec)
        g = QGuiApplication.primaryScreen().virtualGeometry()
        if "x" in spec and "y" in spec:                      # a monitor that's gone: back onto what there is
            w.move(min(max(int(spec["x"]), g.left()), g.right() - w.width()),
                   min(max(int(spec["y"]), g.top()), g.bottom() - w.height()))
        else:
            w.move(self.free_spot(w.width(), w.height(), spec.pop("corner", "top-left")))
            spec["x"], spec["y"] = w.x(), w.y()
        self.items[spec["id"]] = w
        return w

    def add(self, kind: str, corner: str = "top-left", size: str = "medium", **extra) -> str:
        if KINDS[kind][4]:
            old = next((i for i, w in self.items.items() if w.kind == kind), None)
            if old:                                          # only one of these: asked again = move it there
                self._remove(old)
        spec = {"id": f"{kind}-{time.time_ns()}", "kind": kind, "size": size if size in SIZES else "medium",
                "corner": corner if corner in CORNERS else "top-left", **{k: v for k, v in extra.items() if v}}
        w = self._create(spec)
        self.save()
        self._slow = 0.0
        self.feed()
        if self.visible:
            w.fade(True)
        self.changed.emit()
        return spec["id"]

    def _remove(self, wid: str):
        w = self.items.pop(wid, None)
        if w is not None:
            w.timer.stop()
            w.hide()
            w.deleteLater()

    def remove(self, wid: str):
        self._remove(wid)
        self.save()
        self.changed.emit()

    def remove_like(self, kind: str = "", name: str = "") -> int:
        name = name.lower()
        hits = [i for i, w in self.items.items() if (not kind or w.kind == kind) and
                (not name or name in (w.spec.get("name", "") + " " + w.spec.get("text", "")).lower())]
        for i in hits:
            self._remove(i)
        self.save()
        self.changed.emit()
        return len(hits)

    def set_size(self, wid: str, size: str):
        w = self.items.get(wid)
        if w is not None:
            w.spec["size"] = size
            w.resize_to()
            w.update()
            self.save()

    def has(self, kind: str) -> bool:
        return any(w.kind == kind for w in self.items.values())

    def _do(self, req: dict):
        req = dict(req)
        action = req.pop("action", "")
        if action == "add":
            self.add(req.pop("kind"), **req)
        elif action == "remove":
            self.remove_like(**req)
        elif action == "clear":
            self.remove_like()

    def _set_icon(self, wid: str, img: QImage):
        w = self.items.get(wid)
        if w is not None:
            w.icon = QPixmap.fromImage(img)
            w.update()

    def add_app(self, name: str, corner: str = "top-left"):
        """From the menu: looking through the Start menu takes a second, so not on the GUI thread."""
        def go():
            app = find_app(name)
            if app is None:
                self.hud.orch.bus.notify.emit("HUD", self.L(f"“{name}” bulunamadı.", f"Couldn't find “{name}”."))
            else:
                self.do.emit({"action": "add", "kind": "app", "corner": corner, **app})
        threading.Thread(target=go, daemon=True).start()

    # ---- shown with the HUD, fed once a second
    def show(self, on: bool):
        if on != self.visible:
            self.visible = on
            for w in self.items.values():
                w.fade(on)

    def feed(self):
        """Read only what the widgets on the screen need."""
        kinds = {w.kind for w in self.items.values()}
        if not kinds:
            return
        now, d = time.monotonic(), self._shared
        import psutil
        if "network" in kinds:
            c = psutil.net_io_counters()
            if self._net is not None and now > self._net[0]:
                t, rx, tx = self._net
                d["net"] = (max(0, c.bytes_recv - rx) / (now - t), max(0, c.bytes_sent - tx) / (now - t))
            self._net = (now, c.bytes_recv, c.bytes_sent)
        if "media" in kinds:
            from .. import media
            media.want(6)
            d["media"] = media.latest()
        if kinds & {"app", "messages"}:
            from ..tools import whatsapp_inbox as wa
            d["unread"] = wa.unread_total()
            d["message"] = wa.INBOX[-1] if wa.INBOX else None
        if now - self._slow > 10:                            # these change slowly
            self._slow = now
            if "battery" in kinds:
                d["battery"] = psutil.sensors_battery()
            if "disk" in kinds:
                d["disk"] = psutil.disk_usage("C:\\")
            if "agenda" in kinds:
                d["agenda"] = self._agenda()
            if "lists" in kinds:
                d["list_name"], d["list"] = self._list()
        for w in self.items.values():
            w.data = d
            w.update()

    def _agenda(self) -> list[str]:
        sched = (getattr(self.hud.orch, "ctx", None) and self.hud.orch.ctx.extra.get("scheduler")) or None
        out = []
        for j in sorted(sched.upcoming(), key=lambda j: j.get("when", ""))[:3] if sched is not None else []:
            what = j.get("label") or ", ".join(j.get("contacts") or []) or j.get("kind", "")
            when = j.get("when", "")
            day = "" if when[:10] == date.today().isoformat() else f"{when[8:10]}.{when[5:7]} "
            out.append(f"{day}{when[11:16]}  {what}")
        return out

    @staticmethod
    def _list() -> tuple[str, list[str]]:
        try:
            from ..tools.everyday import _load_lists
            full = {k: v for k, v in _load_lists().items() if v}
            if full:
                name, items = next(iter(full.items()))
                return name.capitalize(), [f"•  {i}" for i in map(str, items[:4])]
        except Exception:
            log.debug("lists", exc_info=True)
        return "", []
