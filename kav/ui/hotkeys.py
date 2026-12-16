"""System-wide hotkeys via Win32 RegisterHotKey (no keyboard hook, no admin rights needed)."""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

from PySide6.QtCore import QObject, Signal

log = logging.getLogger(__name__)
user32 = ctypes.windll.user32

MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
NAMED = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
         "pause": 0x13, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21,
         "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "`": 0xC0,
         ";": 0xBA, "/": 0xBF, ".": 0xBE, ",": 0xBC}


def parse(combo: str) -> tuple[int, int]:
    mods, vk = 0, None
    for part in combo.lower().replace(" ", "").split("+"):
        if part in MODS:
            mods |= MODS[part]
        elif part in NAMED:
            vk = NAMED[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x6F + int(part[1:])
        else:
            raise ValueError(f"unknown key {part!r} in hotkey {combo!r}")
    if vk is None:
        raise ValueError(f"hotkey {combo!r} has no main key")
    return mods | MOD_NOREPEAT, vk


class HotkeyManager(QObject):
    activated = Signal(int)        # index into the registered list (emitted on the GUI thread)
    failed = Signal(str)

    def __init__(self, combos: list[str]):
        super().__init__()
        self.combos = combos
        self._thread_id = None
        self._thread = threading.Thread(target=self._run, name="hotkeys", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _run(self):
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        for i, combo in enumerate(self.combos):
            try:
                mods, vk = parse(combo)
            except ValueError as e:
                self.failed.emit(str(e))
                continue
            if not user32.RegisterHotKey(None, i + 1, mods, vk):
                self.failed.emit(f"{combo} is already used by another app; change it in config.yaml")
            else:
                log.info("hotkey registered: %s", combo)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.activated.emit(int(msg.wParam) - 1)
        for i in range(len(self.combos)):
            user32.UnregisterHotKey(None, i + 1)
