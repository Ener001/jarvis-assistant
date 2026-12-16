"""The PC's screen on the phone, usable like a tablet ("bilgisayarın ekranına bağlan").

The screen is captured, scaled to the phone, JPEG-encoded and sent over the paired phone connection (the same
token-protected websocket the phone app already uses; nothing else listens). A frame goes only when the phone has
shown the last one (so a slow network never piles up a delay) and only when something changed. The phone sends
back touches, which become real mouse / keyboard input here: tap = click, long press = right click, drag = drag,
two fingers = scroll, a keyboard for typing, and keys (Enter, Esc, Ctrl+C...).

It ends when the phone closes it, disconnects, or after `idle_min` without touches. While it runs the PC shows it
(tray / HUD note), so whoever is at the PC can see it's being used.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import logging
import threading
import time
from ctypes import wintypes

log = logging.getLogger(__name__)
MAGIC = b"KAVSCRN1"                      # binary frames that are pictures, not speech (the phone checks this)

user32 = ctypes.windll.user32
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x0001, 0x8000, 0x4000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0002, 0x0004
VK = {"enter": 0x0D, "backspace": 0x08, "tab": 0x09, "esc": 0x1B, "space": 0x20, "left": 0x25, "up": 0x26,
      "right": 0x27, "down": 0x28, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
      "win": 0x5B, "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "f5": 0x74, "f11": 0x7A}
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    VK[_c] = ord(_c.upper())


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags, dx=0, dy=0, data=0):
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _key(vk=0, up=False, char=None):
    i = INPUT(type=INPUT_KEYBOARD)
    if char is not None:
        i.u.ki = KEYBDINPUT(0, ord(char), KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, 0)
    else:
        i.u.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    return i


def _draw_cursor(img, mon):
    """mss doesn't capture the pointer: draw a small arrow where it is (so taps can be aimed)."""
    try:
        from PIL import ImageDraw
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x, y = pt.x - mon["left"], pt.y - mon["top"]
        if not (0 <= x < mon["width"] and 0 <= y < mon["height"]):
            return
        s = img.width / mon["width"]
        x, y = x * s, y * s
        k = max(1.0, img.width / 900)
        poly = [(x, y), (x, y + 17 * k), (x + 4.5 * k, y + 13 * k), (x + 8 * k, y + 20 * k), (x + 11 * k, y + 18.5 * k),
                (x + 7.5 * k, y + 12 * k), (x + 13 * k, y + 12 * k)]
        d = ImageDraw.Draw(img)
        d.polygon(poly, fill=(255, 255, 255), outline=(0, 0, 0))
    except Exception:
        pass


class ScreenShare:
    def __init__(self, client, on_end=None, monitor: int = 1, max_w: int = 1600, quality: int = 60,
                 fps: float = 15, idle_min: float = 15):
        self.client, self.on_end = client, on_end
        self.monitor, self.max_w, self.quality, self.fps = monitor, max_w, quality, fps
        self.idle_s = idle_min * 60
        self.last_touch = time.time()
        self._stop = threading.Event()
        self._acked = threading.Event()
        self._acked.set()
        self._force = True
        self.frame_id = 0
        self.mon = None
        self._down = False
        self.step = 1
        self._rtts: list = []
        self._sent_at = time.time()

    # ---------------------------------------------------------------- frames
    def start(self):
        threading.Thread(target=self._run, name="screenshare", daemon=True).start()
        return self

    def stop(self, why: str = ""):
        if not self._stop.is_set():
            self._stop.set()
            log.info("screen share ended%s", f" ({why})" if why else "")
            try:
                self.client.send_event(type="screen_end", why=why)
            except Exception:
                pass
            if self.on_end:
                self.on_end(self)

    # quality steps: (JPEG quality, share of the phone-sized width); a slow connection steps down, a fast one up
    STEPS = [(70, 1.0), (60, 1.0), (50, 0.85), (42, 0.7), (35, 0.55)]

    def ack(self, frame_id: int):
        if frame_id >= self.frame_id:
            rtt = time.time() - self._sent_at
            self._rtts = (self._rtts + [rtt])[-6:]
            avg = sum(self._rtts) / len(self._rtts)
            if len(self._rtts) >= 4:                # adapt to the connection (mobile data vs Wi-Fi)
                if avg > 0.35 and self.step < len(self.STEPS) - 1:
                    self.step += 1; self._rtts = []
                elif avg < 0.12 and self.step > 0:
                    self.step -= 1; self._rtts = []
            self._acked.set()

    def resize(self, w: int, h: int):
        """The phone's screen size in device pixels: frames no bigger than it can show."""
        self.max_w = int(max(640, min(1920, max(w, h) * 1.25)))
        self._force = True

    def _run(self):
        import mss
        from PIL import Image
        last_hash, last_sent = None, 0.0
        try:
            with mss.mss() as sct:
                mons = sct.monitors
                shown = None
                while not self._stop.is_set():
                    if shown != self.monitor:                         # first frame, or another monitor picked
                        self.monitor = self.monitor if 0 < self.monitor < len(mons) else 1
                        self.mon, shown = mons[self.monitor], self.monitor
                        self.client.send_event(type="screen_start", w=self.mon["width"], h=self.mon["height"],
                                               monitors=len(mons) - 1, monitor=self.monitor)
                        self._force = True
                    if time.time() - self.last_touch > self.idle_s:
                        self.stop("idle")
                        break
                    # only when the phone has shown the last frame (or it's been a while: a lost ack)
                    if not self._acked.wait(1.5) and time.time() - last_sent < 3:
                        continue
                    t0 = time.time()
                    shot = sct.grab(self.mon)
                    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                    q, share = self.STEPS[self.step]
                    w = int(self.max_w * share)
                    if img.width > w:
                        img = img.resize((w, round(img.height * w / img.width)), Image.BILINEAR)
                    _draw_cursor(img, self.mon)
                    h = hashlib.blake2b(img.resize((96, 54)).tobytes(), digest_size=8).digest()
                    if h == last_hash and not self._force and time.time() - last_sent < 5:
                        time.sleep(max(0.0, 1 / self.fps - (time.time() - t0)))
                        continue                                       # nothing changed: nothing to send
                    self._force = False
                    buf = io.BytesIO()
                    img.save(buf, "JPEG", quality=q)
                    self.frame_id += 1
                    self._acked.clear()
                    self._sent_at = time.time()
                    self.client.send_screen(MAGIC + self.frame_id.to_bytes(4, "big") + buf.getvalue())
                    last_hash, last_sent = h, time.time()
                    time.sleep(max(0.0, 1 / self.fps - (time.time() - t0)))
        except Exception:
            log.exception("screen share failed")
            self.stop("error")

    # ---------------------------------------------------------------- input from the phone
    def _abs(self, x: float, y: float):
        """Phone coordinates (0..1 of the picture) -> the absolute input space over the whole virtual desktop."""
        m = self.mon
        px = m["left"] + min(max(x, 0.0), 1.0) * (m["width"] - 1)
        py = m["top"] + min(max(y, 0.0), 1.0) * (m["height"] - 1)
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)       # virtual desktop origin
        vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        return int((px - vx) * 65535 / max(1, vw - 1)), int((py - vy) * 65535 / max(1, vh - 1))

    def _move(self, x, y):
        ax, ay = self._abs(x, y)
        _send(_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay))

    def handle(self, m: dict):
        if self.mon is None:
            return
        self.last_touch = time.time()
        k = m.get("kind")
        x, y = float(m.get("x", 0)), float(m.get("y", 0))
        if k == "move":
            self._move(x, y)
        elif k == "down":
            self._move(x, y)
            _send(_mouse(MOUSEEVENTF_LEFTDOWN))
            self._down = True
        elif k == "up":
            self._move(x, y)
            _send(_mouse(MOUSEEVENTF_LEFTUP))
            self._down = False
        elif k == "click":
            self._move(x, y)
            right = m.get("button") == "right"
            dn, up = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if right else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
            for _ in range(max(1, min(3, int(m.get("count", 1))))):
                _send(_mouse(dn), _mouse(up))
        elif k == "scroll":
            dy, dx = int(m.get("dy", 0)), int(m.get("dx", 0))
            if m.get("x") is not None:
                self._move(x, y)
            if dy:
                _send(_mouse(MOUSEEVENTF_WHEEL, data=max(-1200, min(1200, dy))))
            if dx:
                _send(_mouse(MOUSEEVENTF_HWHEEL, data=max(-1200, min(1200, dx))))
        elif k == "text":
            s = str(m.get("text", ""))[:500]
            seq = []
            for ch in s:
                if ch == "\n":
                    seq += [_key(VK["enter"]), _key(VK["enter"], up=True)]
                else:
                    seq += [_key(char=ch), _key(char=ch, up=True)]
            if seq:
                _send(*seq)
        elif k == "key":
            names = [n for n in str(m.get("keys", "")).lower().split("+") if n in VK][:4]
            if names:
                _send(*[_key(VK[n]) for n in names], *[_key(VK[n], up=True) for n in reversed(names)])
        elif k == "monitor":                    # next monitor (wraps around)
            self.monitor = self.monitor + 1
            import mss
            with mss.mss() as sct:
                if self.monitor >= len(sct.monitors):
                    self.monitor = 1
        self._force = True                      # show the result of the touch at once
