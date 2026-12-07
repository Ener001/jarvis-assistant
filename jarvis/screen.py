"""Screen capture with coordinate bookkeeping.

A Capture remembers where the pixels came from (physical screen rect, monitor, scale),
so coordinates the model gives back in *screenshot pixels* can be mapped to real screen
positions for the annotation overlay and for clicks.

Jarvis's own windows are excluded from capture via SetWindowDisplayAffinity, so they
never show up in screenshots.
"""
from __future__ import annotations

import base64
import ctypes
import io
from ctypes import wintypes
from dataclasses import dataclass

import mss
import win32api
import win32con
import win32gui
from PIL import Image

_own_hwnds: set[int] = set()
WDA_EXCLUDEFROMCAPTURE = 0x11


def exclude_from_capture(hwnd: int):
    _own_hwnds.add(int(hwnd))
    ctypes.windll.user32.SetWindowDisplayAffinity(wintypes.HWND(int(hwnd)), WDA_EXCLUDEFROMCAPTURE)


@dataclass
class Capture:
    data_b64: str
    media_type: str
    width: int                 # size of the image sent to the model
    height: int
    left: int                  # physical screen rect that was captured
    top: int
    scale: float               # sent_pixels / physical_pixels
    monitor_device: str        # e.g. \\.\DISPLAY1 (matches QScreen.name())
    monitor_left: int
    monitor_top: int
    title: str

    def to_physical(self, x: float, y: float) -> tuple[int, int]:
        return int(self.left + x / self.scale), int(self.top + y / self.scale)

    def content_block(self) -> dict:
        return {"type": "image", "source": {"type": "base64", "media_type": self.media_type, "data": self.data_b64}}

    def describe(self) -> str:
        return (f"Screenshot of {self.title!r}: {self.width}x{self.height} px. "
                f"Use these pixel coordinates for highlight_on_screen / click.")


def foreground_window() -> int:
    hwnd = win32gui.GetForegroundWindow()
    return 0 if hwnd in _own_hwnds else hwnd


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS,
                                                  ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
        return rect.left, rect.top, rect.right, rect.bottom
    return win32gui.GetWindowRect(hwnd)


def capture(target: str = "active_window", hwnd: int | None = None, max_long_edge: int = 1568,
            jpeg_quality: int = 88) -> Capture:
    hwnd = hwnd or foreground_window()
    if hwnd and win32gui.IsWindow(hwnd):
        mon = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST))
        title = win32gui.GetWindowText(hwnd) or "window"
    else:
        mon = win32api.GetMonitorInfo(win32api.MonitorFromPoint(win32api.GetCursorPos(),
                                                                win32con.MONITOR_DEFAULTTONEAREST))
        title, target = "screen", "full_screen"
    ml, mt, mr, mb = mon["Monitor"]

    if target == "active_window" and not win32gui.IsIconic(hwnd):
        l, t, r, b = _window_rect(hwnd)
        l, t, r, b = max(l, ml), max(t, mt), min(r, mr), min(b, mb)   # clip to its monitor
        if r - l < 50 or b - t < 50:
            l, t, r, b = ml, mt, mr, mb
    else:
        l, t, r, b = ml, mt, mr, mb
        title = f"full screen ({title})"

    with mss.mss() as sct:
        shot = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    scale = min(1.0, max_long_edge / max(img.size))
    if scale < 1.0:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=jpeg_quality)
    return Capture(base64.standard_b64encode(buf.getvalue()).decode(), "image/jpeg", img.width, img.height,
                   l, t, scale, mon["Device"], ml, mt, title)
