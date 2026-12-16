"""Busy mode for ordinary phone calls: the phone rings, Phone Link shows the call on the PC, and Kav answers it
there like a WhatsApp call: says you can't come to the phone, takes a message, tells you afterwards.

Phone Link carries the call over Bluetooth and uses Windows' default microphone and speaker, so for the length
of the call the default microphone becomes Kav's virtual cable (put back afterwards, also after a crash).
"""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger(__name__)

PROCS = ("phoneexperiencehost.exe", "yourphone.exe")
ACCEPT = {"accept", "answer", "accept call", "answer call", "accepteren", "beantwoorden", "opnemen",
          "kabul et", "cevapla", "yanıtla", "annehmen", "accepter", "répondre", "aceptar", "contestar"}
DECLINE = {"decline", "reject", "decline call", "weigeren", "afwijzen", "reddet", "ablehnen", "refuser", "rechazar"}
END = {"end call", "hang up", "end", "ophangen", "gesprek beëindigen", "beëindigen", "aramayı sonlandır",
       "aramayı bitir", "sonlandır", "auflegen", "raccrocher", "colgar"}
_NOT_CALLER = ACCEPT | DECLINE | END | {
    "phone link", "telefoonkoppeling", "telefon bağlantısı", "smartphone-link", "lien avec windows", "close",
    "minimize", "maximize", "message", "bericht", "mesaj", "send message", "incoming call", "inkomende oproep",
    "gelen arama", "eingehender anruf", "appel entrant", "llamada entrante", "notification", "new notification",
    "nieuwe melding", "yeni bildirim", "dismiss", "sluiten", "kapat", "more options", "settings", "mute", "dempen",
    "sessiz", "keypad", "toetsenblok", "tuş takımı", "audio", "speaker"}
_INCOMING_HINT = ("incoming", "inkomend", "gelen", "eingehend", "entrant", "entrante", "calling", "belt",
                  "arıyor", "ruft an")
_TIMER = re.compile(r"^\d{1,2}[:∶]\d{2}([:∶]\d{2})?$")


def parse_incoming(names: list[str]) -> str | None:
    """The caller ('' when not shown) if these element names are a ringing call, else None."""
    low = [n.lower().strip() for n in names]
    if not (any(n in ACCEPT for n in low) and any(n in DECLINE for n in low)):
        return None
    for n in names:
        s, l = n.strip(), n.lower().strip()
        if 1 < len(s) <= 60 and l not in _NOT_CALLER and not any(h in l for h in _INCOMING_HINT) \
                and not _TIMER.match(s):
            return s
    return ""


def _candidates() -> list[int]:
    """Visible top-level windows that can hold a ringing call: Phone Link's own, and the toast pop-ups."""
    import psutil
    import win32gui
    import win32process
    out = []

    def each(h, _):
        if not win32gui.IsWindowVisible(h):
            return True
        try:
            name = psutil.Process(win32process.GetWindowThreadProcessId(h)[1]).name().lower()
        except Exception:
            return True
        if name in PROCS or (name == "shellexperiencehost.exe" and win32gui.GetClassName(h) == "Windows.UI.Core.CoreWindow"
                             and win32gui.GetWindowText(h)):
            out.append(h)
        return True
    win32gui.EnumWindows(each, None)
    return out


def _wrap(h):
    from pywinauto import Desktop
    return Desktop(backend="uia").window(handle=h).wrapper_object()


def find_incoming():
    """(window, caller) of a call ringing in Phone Link, or None."""
    from .whatsapp import _names
    for h in _candidates():
        try:
            w = _wrap(h)
            caller = parse_incoming(_names(w))
        except Exception:
            continue
        if caller is not None:
            return w, caller
    return None


def accept(win) -> bool:
    from .whatsapp import _find_named, _press
    b = _find_named(win, "Button", ACCEPT)
    if b is None:
        return False
    _press(b)
    return True


def call_window(timeout: float = 10.0):
    """Phone Link's window for the call in progress (it has a hang-up button), or None."""
    from .whatsapp import _names
    end = time.time() + timeout
    while time.time() < end:
        for h in _candidates():
            try:
                w = _wrap(h)
                low = [n.lower().strip() for n in _names(w)]
            except Exception:
                continue
            if any(n in END for n in low):
                return w
        time.sleep(0.5)
    return None


def hang_up(cw):
    from .whatsapp import _find_named, _press
    try:
        if cw is None:
            cw = call_window(2)
        b = _find_named(cw, "Button", END) if cw is not None else None
        if b is not None:
            _press(b)
    except Exception:
        log.warning("couldn't hang up the Phone Link call", exc_info=True)


def alive(cw) -> bool:
    """The call is on while its window is there and still has the hang-up button."""
    import win32gui
    from .whatsapp import _names
    if cw is None:
        return True
    try:
        if not win32gui.IsWindow(cw.handle):
            return False
        return any(n.lower().strip() in END for n in _names(cw))
    except Exception:
        return True
