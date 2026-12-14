"""WhatsApp voice calls placed by Jarvis on the user's behalf.

How it works:
  1. WhatsApp Desktop is driven through UI Automation: open the chat (search by name, or
     whatsapp://send?phone=...), read back which chat actually opened, ask the user to approve
     the call, then press "Voice call".
  2. Jarvis's voice goes into the call through a virtual audio cable: Jarvis plays to
     "CABLE Input", and WhatsApp's microphone is set to "CABLE Output" (VB-CABLE, free).
  3. The other person's voice is captured from the speakers WhatsApp plays to (WASAPI loopback)
     and transcribed with the same Whisper model as the user's speech.

Every call needs the user's approval, even with safety.never_ask, because a misheard name or
message can't be taken back.
"""
from __future__ import annotations

import asyncio
import collections
import difflib
import logging
import os
import queue
import re
import threading
import time

import numpy as np

from ..i18n import guess_language, load_language, normalize
from ..speech.voice_wake import find_name
from . import ToolError, registry

log = logging.getLogger(__name__)

APP_ID = r"shell:AppsFolder\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"
_VOICE_CALL = {"voice call", "sesli arama", "audio call"}
_END_CALL = {"end call", "leave call", "hang up", "end", "aramayı sonlandır", "aramayı bitir", "kapat", "sonlandır"}
_SEARCH = ("search", "ara")
_TIMER = re.compile(r"^\d{1,2}[:∶]\d{2}([:∶]\d{2})?$")     # WhatsApp writes "00∶05" with a ratio sign
_ENDED = ("call ended", "no answer", "unavailable", "declined", "busy", "cevap yok", "arama sona erdi",
          "meşgul", "reddedildi", "ulaşılamıyor")


def _wcfg(ctx):
    return ctx.cfg.get("whatsapp") or {}


# ---------------------------------------------------------------- WhatsApp window automation
def _windows():
    from pywinauto import Desktop
    return [w for w in Desktop(backend="uia").windows() if _is_wa(w)]


def _is_wa(w) -> bool:
    try:
        import psutil
        return psutil.Process(w.process_id()).name().lower() == "whatsapp.exe" or \
            "whatsapp" in psutil.Process(w.process_id()).exe().lower()
    except Exception:
        return False


def _main_window(timeout: float = 25):
    deadline = time.time() + timeout
    launched = False
    while time.time() < deadline:
        for w in _windows():
            if (w.window_text() or "").strip() == "WhatsApp":
                return w
        if not launched:
            os.startfile(APP_ID)
            launched = True
        time.sleep(1)
    raise ToolError("WhatsApp Desktop didn't open. Is it installed and signed in?")


def _find_all(w, control_type: str, pred=None) -> list:
    """Elements of one control type under `w`, found by UI Automation itself (fast: WhatsApp's tree is
    huge, and walking it from Python takes tens of seconds). `pred(name)` filters by name."""
    from pywinauto.controls.uiawrapper import UIAWrapper
    from pywinauto.uia_defines import IUIA
    from pywinauto.uia_element_info import UIAElementInfo
    uia = IUIA()
    cond = uia.iuia.CreatePropertyCondition(uia.UIA_dll.UIA_ControlTypePropertyId,
                                            uia.known_control_types[control_type])
    found = w.element_info.element.FindAll(uia.tree_scope["descendants"], cond)
    out = []
    for i in range(found.Length):
        el = found.GetElement(i)
        try:
            name = (el.CurrentName or "").strip()
        except Exception:
            continue
        if pred is None or pred(name):
            out.append(UIAWrapper(UIAElementInfo(el)))
    return out


def _find(w, control_type: str, pred):
    hits = _find_all(w, control_type, pred)
    return hits[0] if hits else None


def _find_named(w, control_type: str, names) -> object | None:
    """First element of this type whose name is exactly one of `names`, matched inside UI Automation
    (much faster than _find, which reads every element's name)."""
    from pywinauto.controls.uiawrapper import UIAWrapper
    from pywinauto.uia_defines import IUIA
    from pywinauto.uia_element_info import UIAElementInfo
    uia = IUIA()
    ia, dll = uia.iuia, uia.UIA_dll
    by_name = [ia.CreatePropertyConditionEx(dll.UIA_NamePropertyId, n, 1)   # 1 = ignore case
               for v in names for n in {v, v.title(), v.capitalize()}]
    any_name = by_name[0]
    for c in by_name[1:]:
        any_name = ia.CreateOrCondition(any_name, c)
    cond = ia.CreateAndCondition(
        ia.CreatePropertyCondition(dll.UIA_ControlTypePropertyId, uia.known_control_types[control_type]), any_name)
    el = w.element_info.element.FindFirst(uia.tree_scope["descendants"], cond)
    return UIAWrapper(UIAElementInfo(el)) if el else None


def _press(el):
    """Press a button through UI Automation (no mouse move, no focus change), so the user can keep working
    on the PC while Jarvis drives WhatsApp; falls back to a real click."""
    # WhatsApp's buttons expose Invoke or Toggle, list items SelectionItem; try them before the mouse
    for act in (lambda: el.iface_invoke.Invoke(), lambda: el.iface_toggle.Toggle(),
                lambda: el.iface_selection_item.Select()):
        try:
            act()
            return
        except Exception:
            pass
    import win32api
    pos = win32api.GetCursorPos()
    try:
        el.click_input()
    finally:
        win32api.SetCursorPos(pos)              # put the user's mouse back where it was


BACKGROUND = True    # whatsapp.background: work behind the user's windows (set from config by the tools)


def _post_click(w, el) -> None:
    """Click an element with a window message: no cursor move, no focus change, WhatsApp stays behind."""
    import win32api
    import win32con
    import win32gui
    r = el.rectangle()
    cx, cy = win32gui.ScreenToClient(w.handle, ((r.left + r.right) // 2, (r.top + r.bottom) // 2))
    lp = win32api.MAKELONG(cx & 0xFFFF, cy & 0xFFFF)
    win32gui.PostMessage(w.handle, win32con.WM_MOUSEMOVE, 0, lp)
    win32gui.PostMessage(w.handle, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lp)
    win32gui.PostMessage(w.handle, win32con.WM_LBUTTONUP, 0, lp)


class _Ghost:
    """For the few steps that need the keyboard (typing a message): make the WhatsApp window fully transparent,
    give it focus for a moment, then put back the user's window, mouse position and clipboard and send WhatsApp
    to the back. The screen doesn't change; the user only loses the keyboard for about a second."""

    def __init__(self, w):
        self.w = w

    def __enter__(self):
        import win32api
        import win32con
        import win32gui
        self.fg = win32gui.GetForegroundWindow()
        self.cursor = win32api.GetCursorPos()
        self.clip = _get_clipboard()
        self.ex = win32gui.GetWindowLong(self.w.handle, win32con.GWL_EXSTYLE)
        self.was_fg = self.fg == self.w.handle
        if BACKGROUND and not self.was_fg:
            win32gui.SetWindowLong(self.w.handle, win32con.GWL_EXSTYLE, self.ex | win32con.WS_EX_LAYERED)
            win32gui.SetLayeredWindowAttributes(self.w.handle, 0, 0, win32con.LWA_ALPHA)
        self.w.set_focus()
        return self

    def __exit__(self, *exc):
        import win32api
        import win32con
        import win32gui
        from pywinauto.controls.hwndwrapper import HwndWrapper
        if not BACKGROUND or self.was_fg:
            return False
        try:
            if self.fg and win32gui.IsWindow(self.fg):
                HwndWrapper(self.fg).set_focus()
        except Exception:
            log.debug("couldn't give the focus back", exc_info=True)
        try:
            win32api.SetCursorPos(self.cursor)
            win32gui.SetWindowPos(self.w.handle, win32con.HWND_BOTTOM, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
        finally:
            win32gui.SetLayeredWindowAttributes(self.w.handle, 0, 255, win32con.LWA_ALPHA)
            win32gui.SetWindowLong(self.w.handle, win32con.GWL_EXSTYLE, self.ex)
            if self.clip is not None:
                _set_clipboard(self.clip)
        return False


def _send_back(win, user_fg: int | None = None):
    """A WhatsApp window (a call that just opened) jumped in front: put it behind and refocus the user's window."""
    import win32con
    import win32gui
    from pywinauto.controls.hwndwrapper import HwndWrapper
    if not BACKGROUND or win is None:
        return
    try:
        win32gui.SetWindowPos(win.handle, win32con.HWND_BOTTOM, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
        if user_fg and win32gui.IsWindow(user_fg) and win32gui.GetForegroundWindow() != user_fg:
            HwndWrapper(user_fg).set_focus()
    except Exception:
        log.debug("couldn't send the WhatsApp window back", exc_info=True)


def _user_window() -> int | None:
    """The window the user is working in (not WhatsApp)."""
    import win32gui
    h = win32gui.GetForegroundWindow()
    try:
        from pywinauto.controls.hwndwrapper import HwndWrapper
        return None if _is_wa(HwndWrapper(h)) else h
    except Exception:
        return h


def _get_clipboard():
    import win32clipboard
    try:
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        pass
    return None


def _set_clipboard(text: str):
    import win32clipboard
    try:
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        pass


def _texts(w) -> list[str]:
    out = []
    try:
        for c in w.descendants():
            t = (c.window_text() or "").strip()
            if t:
                out.append(t)
    except Exception:
        pass
    return out


def _button(w, names: set[str]):
    def ok(name):
        t = normalize(name)
        return t in names or any(t.startswith(n + " ") for n in names)
    return _find(w, "Button", ok)


def _paste_text(text: str):
    import win32clipboard
    from pywinauto.keyboard import send_keys
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    send_keys("^v")


_CHAT_HEADER = ("Contact info ", "Group info ", "Kişi bilgisi ", "Grup bilgisi ")


def _open_chat(target: str) -> str:
    """Open the chat for a name or phone number; returns the name WhatsApp shows for it."""
    from pywinauto.keyboard import send_keys
    w = _main_window()
    if not BACKGROUND:
        w.set_focus()
    digits = re.sub(r"[^\d]", "", target)
    by_number = len(digits) >= 8 and re.fullmatch(r"[\d\s+()\-]+", target.strip())
    before = None
    if by_number:
        before = _open_chat_title()             # to notice WhatsApp staying on the old chat
        user_fg = _user_window()
        os.startfile(f"whatsapp://send?phone={digits}")
        time.sleep(3)
        _send_back(_main_window(), user_fg)
    else:
        search = None
        for _ in range(4):                          # the chat list is rebuilt lazily after settings
            _click_named(w, _CHATS_BTN)
            # the search box is the topmost text box (its name is whatever was last typed into it)
            edits = [e for e in _find_all(_main_window(), "Edit") if e.rectangle().height() > 0]
            if edits:
                search = min(edits, key=lambda e: (e.rectangle().top, e.rectangle().left))
                break
            time.sleep(0.8)
        if search is None:
            raise ToolError("Couldn't find WhatsApp's search box.")
        with _Ghost(w):
            search.set_focus()
            send_keys("^a{BACKSPACE}")
            _paste_text(target)
            time.sleep(1.6)
            send_keys("{ENTER}")
            time.sleep(0.3)
        time.sleep(1.2)
    prefixes =("Contact info ", "Group info ", "Kişi bilgisi ", "Grup bilgisi ")
    for _ in range(4):
        b = _find(_main_window(), "Button", lambda n: n.startswith(prefixes))
        if b is not None:
            t = b.window_text() or ""
            _clear_search()                  # back to the normal chat list (the inbox watcher reads it)
            title = next(t[len(p):].strip() for p in prefixes if t.startswith(p))
            if by_number:
                # A number that isn't on WhatsApp leaves the previous chat open: never take that one for it.
                shown_digits = re.sub(r"[^\d]", "", title)
                wrong = (len(shown_digits) >= 8 and not (shown_digits.endswith(digits[-9:]) or
                                                         digits.endswith(shown_digits[-9:])))
                if wrong or (before is not None and title == before and not shown_digits.endswith(digits[-9:])):
                    raise ToolError(f"WhatsApp couldn't open a chat for {target} (the number may not be on "
                                    "WhatsApp, or be mistyped). Nothing was sent or called.")
            return title
        time.sleep(0.7)
    _clear_search()
    raise ToolError(f"Couldn't open a WhatsApp chat for {target!r}.")


def _open_chat_title() -> str | None:
    """The name of the chat open right now, if any."""
    try:
        b = _find(_main_window(), "Button", lambda n: n.startswith(("Contact info ", "Group info ", "Kişi bilgisi ",
                                                                     "Grup bilgisi ")))
        t = (b.window_text() or "") if b is not None else ""
        return t.split(" ", 2)[-1].strip() if t else None
    except Exception:
        return None


def _clear_search():
    try:
        edits = [e for e in _find_all(_main_window(), "Edit") if e.rectangle().height() > 0]
        if edits:
            min(edits, key=lambda e: (e.rectangle().top, e.rectangle().left)).iface_value.SetValue("")
    except Exception:
        log.debug("couldn't clear WhatsApp's search box", exc_info=True)


# ---------------------------------------------------------------- WhatsApp microphone switching
_SETTINGS_BTN = {"you", "settings", "ayarlar", "sen"}
_AV_ITEM = ("video & voice", "video ve ses", "görüntü ve ses", "görüntülü ve sesli")
_MIC_LABEL = {"microphone", "mikrofon"}
_CAM_LABEL = {"camera", "kamera"}
_VIDEO_CALL = {"video call", "görüntülü arama", "videogesprek", "videobellen"}
_CHATS_BTN = {"chats", "sohbetler"}


def _click_named(w, names: set[str], types=("Button",)) -> bool:
    for ct in types:
        c = _find_named(w, ct, names)
        if c is not None:
            _press(c)
            return True
    return False


def _mic_button(w, which=None):
    label = _find_named(w, "Text", which or _MIC_LABEL)
    if label is None:
        return None
    lr = label.rectangle()
    area = label.parent() or w                      # the settings pane, not the whole window
    if area.parent() is not None:
        area = area.parent()
    below = [b for b in _find_all(area, "Button")
             if 0 <= b.rectangle().top - lr.bottom < 80 and abs(b.rectangle().left - lr.left) < 40]
    return min(below, key=lambda b: b.rectangle().top) if below else None


def _open_av_settings():
    w = _main_window()
    if not BACKGROUND:
        w.set_focus()
    btn = _mic_button(w)
    if btn is not None:
        return btn
    # WhatsApp builds these pages lazily, so look a few times before giving up
    for _ in range(4):
        if not _click_named(_main_window(), _SETTINGS_BTN):
            raise ToolError("Couldn't open WhatsApp's settings.")
        for _ in range(6):
            time.sleep(0.7)
            w = _main_window()
            btn = _mic_button(w)
            if btn is not None:
                return btn
            item = _find(w, "ListItem", lambda n: n.lower().startswith(_AV_ITEM))
            if item is not None:
                _press(item)
                for _ in range(6):
                    time.sleep(0.7)
                    btn = _mic_button(_main_window())
                    if btn is not None:
                        return btn
                break
        _click_named(_main_window(), _CHATS_BTN)      # reset and try again
        time.sleep(0.8)
    raise ToolError("Couldn't reach WhatsApp's microphone setting (Settings -> Video & voice).")


_MIC_MARK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         "data", "whatsapp_mic_to_restore.txt")


def _remember_mic(name: str | None):
    """Note the user's own WhatsApp microphone while a Jarvis call uses the cable (None = put back)."""
    try:
        if name:
            os.makedirs(os.path.dirname(_MIC_MARK), exist_ok=True)
            with open(_MIC_MARK, "w", encoding="utf-8") as f:
                f.write(name)
        elif os.path.exists(_MIC_MARK):
            os.remove(_MIC_MARK)
    except OSError:
        log.warning("couldn't update %s", _MIC_MARK, exc_info=True)


def restore_mic_after_crash():
    """At startup: if Jarvis was closed during/after a call before WhatsApp's mic was put back, do it now."""
    if not os.path.exists(_MIC_MARK):
        return
    try:
        with open(_MIC_MARK, encoding="utf-8") as f:
            name = f.read().strip()
        if name:
            set_whatsapp_mic(name, True)
            log.info("WhatsApp microphone put back after an earlier call: %r", name)
        _remember_mic(None)
    except Exception:
        log.warning("couldn't put WhatsApp's microphone back at startup", exc_info=True)


UI_LOCK = threading.RLock()     # one WhatsApp UI automation at a time (call setup vs. background restore)


def set_whatsapp_mic(wanted: str, exact: bool = False) -> str:
    """Select WhatsApp's microphone (the option containing `wanted`); returns the previous choice."""
    with UI_LOCK:
        return _set_whatsapp_mic(wanted, exact)


_DEFAULT_PREFIX = re.compile(r"^(default|communications|standaard|communicatie|varsayılan|iletişim)\s*-\s*", re.I)
_DEFAULT_ITEM = re.compile(r"^(default|standaard|varsayılan)\b", re.I)


def _mic_core(name: str) -> str:
    """The device itself, however WhatsApp / Windows label it: 'Default - Microfoonmatrix (Intel® Smart…)',
    'microfoonmatrix (intel® smart sound technology for d', 'CABLE Output (VB-Audio Virtual Cable)' -> 'microfoonmatrix',
    'cable output'. WhatsApp cuts long names short and shows the default device under another label."""
    n = _DEFAULT_PREFIX.sub("", (name or "").strip()).lower()
    n = re.sub(r"\s*\(.*$", "", n)                  # the driver part in brackets (often cut short)
    return re.sub(r"\s+", " ", n).strip()


def _mic_matches(label: str, wanted: str, exact: bool) -> bool:
    lab, want = (label or "").strip(), (wanted or "").strip()
    if not lab or not want:
        return False
    if lab == want or (len(lab) > 20 and lab[:40] == want[:40]):
        return True
    lc, wc = _mic_core(lab), _mic_core(want)
    if not wc:
        return False
    if exact:   # restoring the user's own: the same device (name core), or "default" for a "Default - …" choice
        plain_default = bool(_DEFAULT_ITEM.match(lab)) and "communication" not in lab.lower() and \
            lc in ("", wc, "default", "standaard", "varsayılan")
        return lc == wc or (bool(_DEFAULT_PREFIX.match(want)) and plain_default) or \
            (len(lc) > 12 and (lc.startswith(wc) or wc.startswith(lc)))
    if wc == "default":                         # the plain Windows-default item, not "Default communications device"
        return bool(_DEFAULT_ITEM.match(lab)) and "communication" not in lab.lower()
    return wc in lab.lower()


def _comm_default_is(wanted: str) -> bool:
    """WhatsApp set to 'Default communications device' and that device (Windows) is the wanted one?"""
    try:
        from ..audio import devices
        found = devices.find(wanted, capture=True)
        return found is not None and devices.get_default(devices.CAPTURE, devices.COMMUNICATIONS) == found[0]
    except Exception:
        return False


def _settings_names(which=None) -> list[str]:
    """The names on WhatsApp's Video & voice settings pane only (the whole window has thousands: ~5 s to read)."""
    w = _main_window()
    label = _find_named(w, "Text", which or _MIC_LABEL)
    if label is None:
        return []
    area = label.parent() or w
    if area.parent() is not None:
        area = area.parent()
    return _names(area)


def _current_mic(btn, which=None) -> str:
    """The microphone WhatsApp has selected. Its button often has no name of its own (the device name is a text
    inside it), so: the button's name, else the first name inside it, else the name that follows the
    "Microphone" label on the settings page."""
    try:
        t = (btn.window_text() or "").strip()
        if t:
            return t
    except Exception:
        pass
    try:
        inner = [n for n in _names(btn) if n.strip() and n.strip().lower() not in (which or _MIC_LABEL)]
        if inner:
            return inner[0].strip()
    except Exception:
        pass
    try:
        names = _settings_names(which)
        for i, n in enumerate(names[:-1]):
            if n.strip().lower() in (which or _MIC_LABEL):
                return names[i + 1].strip()
    except Exception:
        pass
    return ""


def set_whatsapp_camera(wanted: str, exact: bool = False) -> str:
    """Select WhatsApp's camera (e.g. "OBS Virtual Camera": Kav's picture in a video call); returns the previous."""
    with UI_LOCK:
        return _set_whatsapp_mic(wanted, exact, _CAM_LABEL)


def _set_whatsapp_mic(wanted: str, exact: bool, which=None) -> str:
    from pywinauto.keyboard import send_keys
    which = which or _MIC_LABEL
    btn = _open_av_settings()
    if which is not _MIC_LABEL:
        b2 = _mic_button(_main_window(), which)       # the camera's button on the same page
        if b2 is None:
            raise ToolError("Couldn't find WhatsApp's camera setting.")
        btn = b2
    # the microphone button, checked by the page's own order (the name right after "Microphone"): finding it by
    # position alone picked the speaker button when the window was maximized, and then "CABLE Output" wasn't
    # in that (speaker) list although WhatsApp already used it
    try:
        names = _settings_names(which)
        after = next((names[i + 1].strip() for i, n in enumerate(names[:-1]) if n.strip().lower() in which), "")
        if after and after != (btn.window_text() or "").strip():
            real = _find(_main_window(), "Button", lambda n: n.strip() == after)
            if real is not None:
                log.info("WhatsApp microphone button: %r (not %r)", after, btn.window_text())
                btn = real
    except Exception:
        log.debug("checking the microphone button failed", exc_info=True)
    previous = _current_mic(btn, which)
    match = lambda t: _mic_matches(t, wanted, exact)                                # noqa: E731
    already = match(previous) or (_DEFAULT_ITEM.match(previous or "") and "communications" in previous.lower()
                                  and not exact and _comm_default_is(wanted))
    if not already:
        _press(btn)
        time.sleep(1.2)
        option = None
        for _ in range(2):                         # the list can take a moment to fill in
            for win in _windows():
                for ct in ("ListItem", "MenuItem", "RadioButton", "Button"):   # WhatsApp versions differ
                    option = next((o for o in _find_all(win, ct, match)
                                   if not (ct == "Button" and o.rectangle() == btn.rectangle())), None)
                    if option is not None:
                        break
                if option is not None:
                    break
            if option is not None:
                break
            time.sleep(0.8)
        if option is None:
            names = []
            for win in _windows():
                names += [n for n in _names(win) if len(n) < 90][:40]
            with _Ghost(_main_window()):
                send_keys("{ESC}")
            log.warning("WhatsApp microphone %r not in its list; it offers: %s", wanted,
                        " | ".join(n for n in names if "microphone" not in n.lower())[:400])
            raise ToolError(f"WhatsApp has no microphone called '{wanted}'.")
        _press(option)
        time.sleep(0.8)
        now = ""
        try:                                        # check that it took
            b2 = _mic_button(_main_window(), which)
            now = _current_mic(b2, which) if b2 is not None else ""
        except Exception:
            pass
        if now and not match(now):
            log.warning("WhatsApp microphone still shows %r after choosing %r", now, wanted)
            raise ToolError(f"WhatsApp didn't switch its microphone to '{wanted}' (it shows '{now}').")
        log.info("WhatsApp microphone: %r -> %r%s", previous, wanted, "" if now else " (not re-read)")
    _click_named(_main_window(), _CHATS_BTN)          # back to the chat list
    time.sleep(0.8)
    return previous


def _call_window(main_handle: int):
    for w in _windows():
        if w.handle != main_handle:
            return w
    return None


def _names(w) -> list[str]:
    """Every non-empty element name under `w`, read by UI Automation in one go (fast)."""
    from pywinauto.uia_defines import IUIA
    uia = IUIA()
    try:
        found = w.element_info.element.FindAll(uia.tree_scope["descendants"], uia.true_condition)
    except Exception:
        return []
    out = []
    for i in range(found.Length):
        try:
            t = (found.GetElement(i).CurrentName or "").strip()
        except Exception:
            continue
        if t:
            out.append(t)
    return out


_RINGING = ("calling", "ringing", "connecting", "aranıyor", "çalıyor", "bağlanıyor", "arıyor")


def _wait_for_answer(main_handle: int, ring_timeout: float) -> tuple[str, object]:
    """Returns ('answered'|'no_answer'|'ended', call_window) as soon as the other person picks up.

    WhatsApp's call window shows "Calling…/Ringing…" and then a running timer ("00∶00"). Only that window is
    read (pop-ups such as the audio menu are skipped), so one check takes a fraction of a second."""
    deadline = time.time() + ring_timeout
    cw, seen_ringing, last = None, False, None
    while time.time() < deadline:
        if cw is None:
            # look for the "End call" button with UI Automation's own search: reading every name of every
            # WhatsApp window (the main one has thousands with many chats) took seconds a round, and an
            # answered call was noticed ~20 s late, so Kav never spoke
            for w in _windows():
                if w.handle != main_handle and _find_named(w, "Button", {"end call", "aramayı sonlandır",
                                                                         "leave call"}) is not None:
                    cw = w
                    break
            if cw is None:
                time.sleep(0.15)
                continue
        try:
            texts = _names(cw) if cw.is_visible() else []
        except Exception:
            texts = []
        if not texts:
            return ("ended" if seen_ringing else "no_answer"), None
        low = " | ".join(texts).lower()
        if low != last:
            log.info("whatsapp call window: %s", low[:300])
            last = low
        if any(_TIMER.match(t) for t in texts):
            log.info("whatsapp call connected (timer)")
            return "answered", cw
        if any(k in low for k in _ENDED):
            return "ended", cw
        if any(k in low for k in _RINGING):
            seen_ringing = True
        elif seen_ringing:
            log.info("whatsapp call connected (ringing stopped)")
            return "answered", cw
        time.sleep(0.15)
    return "no_answer", cw


def _hang_up(main_handle: int):
    cw = _call_window(main_handle)
    if cw is None:
        return
    try:
        b = _button(cw, _END_CALL)
        if b is None:                       # a side panel can hide the toolbar: close the window instead,
            c = _find_named(cw, "Button", {"close"})              # WhatsApp then asks "End call?"
            if c is not None:
                _press(c)
                time.sleep(1.2)
            b = next((x for w in _windows() for x in [_find_named(w, "Button", {"end call", "aramayı sonlandır"})]
                      if x is not None), None)
        if b is not None:
            _press(b)
    except Exception:
        log.warning("couldn't hang up the WhatsApp call", exc_info=True)


# ---------------------------------------------------------------- group calls and messages
_ADD_PEOPLE = {"add people", "add members", "add participants", "kişi ekle", "kişileri ekle", "katılımcı ekle"}
_ADD_CONFIRM = {"add", "add to call", "ring", "invite", "done", "ekle", "davet et", "tamam"}


def _wait_call_window(main_handle: int, timeout: float = 12.0):
    end = time.time() + timeout
    while time.time() < end:
        for w in _windows():
            if w.handle != main_handle and _find_named(w, "Button", {"end call", "aramayı sonlandır"}) is not None:
                return w
        time.sleep(0.3)
    return None


def _add_to_call(main_handle: int, names: list[str]) -> tuple[list[str], list[str]]:
    """Ring more people into the running call ("Add people" in the call window). Returns (added, not_found)."""
    from pywinauto.keyboard import send_keys
    added, missing = [], []
    cw = _wait_call_window(main_handle)
    if cw is None:
        return added, list(names)
    for name in names:
        try:
            if not BACKGROUND:
                cw.set_focus()
            edit = next(iter(_find_all(cw, "Edit")), None)
            if edit is None:
                btn = _find_named(cw, "Button", _ADD_PEOPLE)
                if btn is None:
                    log.warning("no 'Add people' button in the call window: %s", " | ".join(_names(cw))[:300])
                    missing.append(name)
                    continue
                _press(btn)
                time.sleep(1.5)
                edit = next(iter(_find_all(cw, "Edit")), None)
            if edit is None:
                missing.append(name)
                continue
            items = []
            if BACKGROUND:
                try:
                    edit.iface_value.SetValue(name)         # no focus needed
                    time.sleep(1.5)
                    items = [i for i in _find_all(cw, "ListItem", lambda n: bool(n)) if i.rectangle().top > 0]
                except Exception:
                    items = []
            if not items:
                with _Ghost(cw):
                    edit.set_focus()
                    send_keys("^a{BACKSPACE}")
                    _paste_text(name)
                    time.sleep(1.5)
                items = [i for i in _find_all(cw, "ListItem", lambda n: bool(n)) if i.rectangle().top > 0]
            key = normalize(name)
            best, score = None, 0.0
            for it in items:
                r = difflib.SequenceMatcher(None, key, normalize(it.window_text())).ratio()
                if normalize(it.window_text()).startswith(key):
                    r = max(r, 0.9)
                if r > score:
                    best, score = it, r
            if best is None or score < 0.6:
                missing.append(name)
                continue
            shown = best.window_text()
            if BACKGROUND:
                _post_click(cw, best)
            else:
                best.click_input()
            time.sleep(1.0)
            for w in _windows():                       # some versions ask to confirm
                ok = _find_named(w, "Button", _ADD_CONFIRM)
                if ok is not None:
                    _press(ok)
                    time.sleep(0.8)
                    break
            log.info("added %r to the WhatsApp call", shown)
            added.append(shown)
        except Exception:
            log.warning("couldn't add %r to the call", name, exc_info=True)
            missing.append(name)
    with _Ghost(cw):                                     # close the people panel (not the user's window)
        send_keys("{ESC}")
    return added, missing


def send_message(target: str, text: str) -> str:
    """Send a WhatsApp text message; returns the chat name it went to."""
    from pywinauto.keyboard import send_keys
    with UI_LOCK:
        shown = _open_chat(target)
        w = _main_window()
        edits = [e for e in _find_all(w, "Edit") if e.rectangle().height() > 0]
        if not edits:
            raise ToolError("Couldn't find WhatsApp's message box.")
        box = max(edits, key=lambda e: e.rectangle().top)          # the compose box is at the bottom
        with _Ghost(w):                    # invisible for ~1 s; the user's window, mouse and clipboard come back
            box.set_focus()
            send_keys("^a{BACKSPACE}")
            _paste_text(text)
            time.sleep(0.4)
            send_keys("{ENTER}")
            time.sleep(0.6)
        return shown


# ---------------------------------------------------------------- audio
def _output_device(name: str) -> int:
    import sounddevice as sd
    best = None
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0 and name.lower() in d["name"].lower():
            api = sd.query_hostapis(d["hostapi"])["name"]
            if best is None or api == "Windows WASAPI":
                best = i
    if best is None:
        raise ToolError(f"Audio device '{name}' not found. Install VB-CABLE (vb-audio.com/Cable) and set "
                        "WhatsApp's microphone to 'CABLE Output'.")
    return best


def _play_into_call(pcm_in: np.ndarray, device: int, src_rate: int = 24000, call_window=None,
                    stop: threading.Event | None = None) -> bool:
    """Play mono int16 audio into the call. With `call_window`, stops early (returns False) if the call ends;
    with `stop`, stops as soon as it's set (the other side interrupted)."""
    import sounddevice as sd
    rate = int(sd.query_devices(device)["default_samplerate"]) or 48000
    pcm = pcm_in
    if src_rate != rate:
        x = np.arange(0, len(pcm_in), src_rate / rate)
        pcm = np.interp(x, np.arange(len(pcm_in)), pcm_in.astype(np.float32)).astype(np.int16)
    if call_window is None and stop is None:
        sd.play(pcm, rate, device=device, blocking=True)
        return True
    sd.play(pcm, rate, device=device)
    end = time.time() + len(pcm) / rate + 1.0
    next_check = time.time() + 0.5
    try:
        while time.time() < end:
            time.sleep(0.05)
            if stop is not None and stop.is_set():
                return True                          # interrupted: the caller handles it
            if time.time() >= next_check:
                next_check = time.time() + 0.5
                if RELAY.hangup or (call_window is not None and not _call_alive(call_window, tries=2)):
                    log.info("whatsapp call ended during playback")
                    return False
            if not sd.get_stream().active:
                break
        return True
    finally:
        sd.stop()


class _Cutter:
    """Cuts a stream of 80 ms frames into short speech bursts (for the name check)."""

    def __init__(self, submit):
        self.submit, self.burst, self.quiet = submit, [], 0
        self.prev = collections.deque(maxlen=3)

    def push(self, pcm: np.ndarray, loud: bool):
        if loud:
            if not self.burst:
                self.burst = list(self.prev)             # a little lead-in
            self.burst.append(pcm)
            self.quiet = 0
        elif self.burst:
            self.burst.append(pcm)
            self.quiet += 1
            if self.quiet >= 4:                          # 0.32 s pause: the burst is over
                n = len(self.burst) - self.quiet
                if 3 <= n <= 40:                         # 0.25 – 3.2 s: could be "Hey Kav"
                    self.submit(np.concatenate(self.burst))
                self.burst, self.quiet = [], 0
        if len(self.burst) > 45:
            self.burst, self.quiet = [], 0
        self.prev.append(pcm)


def _loud(pcm: np.ndarray) -> bool:
    return float(np.sqrt(np.mean((pcm.astype(np.float32) / 32768.0) ** 2))) > 0.012


class _Ears:
    """Listens while Jarvis is talking in the call, to the other side (the PC's speaker loopback) and to the
    user's own voice when they talk in the call from the phone or the PC (RELAY.tap). When someone says
    "Hey <name>" (or "Hey Jarvis", or the other side talks over Jarvis for a while), `hit` is set so playback
    stops; it keeps recording that person until they pause, and `audio()` returns what they said, including
    the moments just before. `who` is "them" or "user"."""
    FRAME = 1280                                     # 80 ms at 16 kHz (openWakeWord's frame size)

    def __init__(self, detector=None, talk_over_s: float = 1.6, quiet_s: float = 1.2, max_s: float = 25.0,
                 name_ear=None):
        self.det, self.talk_over_s, self.quiet_s, self.max_s = detector, talk_over_s, quiet_s, max_s
        self.name_ear = name_ear                     # hears the assistant's name ("Hey Kav") in short bursts
        self.hit, self._done, self._stop = threading.Event(), threading.Event(), threading.Event()
        self._named = ""                             # set by the name check: "them" / "user"
        self._bursts: queue.Queue = queue.Queue(maxsize=3)
        self._user_q: queue.Queue = queue.Queue(maxsize=200)
        self.reason, self.who, self._audio = "", "them", np.zeros(0, np.int16)
        self._meanwhile: list = []                   # the other side while Kav talks (no interruption)
        self._tap_t = 0.0                            # last time the relay handed over the user's voice
        self._meanwhile_loud = 0

    def start(self):
        if self.det is not None:
            try:
                self.det.reset()
            except Exception:
                pass
        if self.name_ear is not None:
            RELAY.tap = self._user_audio
            threading.Thread(target=self._check_names, name="wa-ears-name", daemon=True).start()
            self._own_mic(True)
        threading.Thread(target=self._run, name="wa-ears", daemon=True).start()
        return self

    def _own_mic(self, on: bool):
        """The user's PC microphone, listen-only: "Hey Kav" works even while their voice isn't going into the call
        (they only listen, or Kav plays a song). Nothing from it is sent into the call."""
        old, self._mic = getattr(self, "_mic", None), None
        if old is not None:
            try:
                old.stop(); old.close()
            except Exception:
                pass
        if not on:
            return
        try:
            import sounddevice as sd
            rate = int(sd.query_devices(kind="input")["default_samplerate"]) or 48000

            def cb(d, f, t, s):
                if time.monotonic() - self._tap_t > 0.3:      # the relay isn't already handing the voice over
                    try:
                        self._user_q.put_nowait((d[:, 0].copy(), rate))
                    except queue.Full:
                        pass
            self._mic = sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=rate // 25, callback=cb)
            self._mic.start()
        except Exception:
            log.warning("couldn't listen to the PC microphone during the call", exc_info=True)
            self._mic = None

    def stop(self):
        self._stop.set()
        self._own_mic(False)
        self._untap()
        try:
            self._bursts.put_nowait(None)
        except queue.Full:
            pass

    def audio(self, timeout: float = 30.0) -> np.ndarray:
        self._done.wait(timeout)
        return self._audio

    def meanwhile(self, timeout: float = 3.0) -> np.ndarray:
        """What the other side said while Kav was talking, when it didn't interrupt (after stop())."""
        self._done.wait(timeout)
        if self._meanwhile_loud < 6:                 # under ~0.5 s of speech: just noise or "hı hı"
            return np.zeros(0, np.int16)
        return np.concatenate(self._meanwhile)

    def _untap(self):
        if RELAY.tap == self._user_audio:
            RELAY.tap = None

    def _user_audio(self, pcm: np.ndarray, rate: int):
        """The user's voice on its way into the call (relay thread): just queue it."""
        self._tap_t = time.monotonic()
        try:
            self._user_q.put_nowait((pcm, rate))
        except queue.Full:
            pass

    def _submit(self, who):
        def put(audio):
            try:
                self._bursts.put_nowait((who, audio))
            except queue.Full:
                pass
        return put

    def _check_names(self):
        """Transcribe each short burst said while Kav talks; "Hey <name>" in it counts as the wake word."""
        while not self._stop.is_set() and not self.hit.is_set():
            item = self._bursts.get()
            if item is None:
                return
            who, burst = item
            try:
                if self.name_ear.heard_name(burst):
                    self._named = who
                    return
            except Exception:
                log.warning("name check during a call failed", exc_info=True)
                return

    def _user_frames(self, carry: np.ndarray) -> tuple[list, np.ndarray]:
        """Drain the user's queued voice, resampled to 16 kHz, as whole 80 ms frames."""
        parts = [carry]
        while True:
            try:
                pcm, rate = self._user_q.get_nowait()
            except queue.Empty:
                break
            if rate != 16000:
                x = np.arange(0, len(pcm), rate / 16000)
                pcm = np.interp(x, np.arange(len(pcm)), pcm.astype(np.float32)).astype(np.int16)
            parts.append(pcm.astype(np.int16))
        buf = np.concatenate(parts)
        n = len(buf) // self.FRAME
        frames = [buf[i * self.FRAME:(i + 1) * self.FRAME] for i in range(n)]
        return frames, buf[n * self.FRAME:]

    def _run(self):
        try:
            import soundcard as sc                   # own thread: see _record_reply
            mic = sc.get_microphone(sc.default_speaker().name, include_loopback=True)
            before = collections.deque(maxlen=40)    # ~3.2 s before the trigger (them)
            ubefore = collections.deque(maxlen=40)   # the same for the user
            got, loud_run, quiet, t_hit, spoke_after = [], 0, 0.0, 0.0, True
            cut_them, cut_user = _Cutter(self._submit("them")), _Cutter(self._submit("user"))
            carry = np.zeros(0, np.int16)
            with mic.recorder(samplerate=16000, channels=1) as rec:
                while not (self._stop.is_set() and not self.hit.is_set()):
                    f = rec.record(numframes=self.FRAME)[:, 0]
                    pcm = (np.clip(f, -1, 1) * 32767).astype(np.int16)
                    ufr, carry = self._user_frames(carry)
                    if not self.hit.is_set():
                        loud = _loud(pcm)
                        before.append(pcm)
                        if len(self._meanwhile) < 500:   # 40 s at most
                            self._meanwhile.append(pcm)
                            self._meanwhile_loud += loud
                        ubefore.extend(ufr)
                        loud_run = loud_run + 1 if loud else max(0, loud_run - 2)
                        if self.name_ear is not None:
                            cut_them.push(pcm, loud)
                            for u in ufr:
                                cut_user.push(u, _loud(u))
                        wake = False
                        if self.det is not None:
                            try:
                                wake = self.det.process(pcm)
                            except Exception:
                                self.det = None
                        named = self._named
                        if wake or named or loud_run * 0.08 >= self.talk_over_s:
                            self.reason = "wake word" if (wake or named) else "talking over"
                            self.who = named or "them"
                            got = list(ubefore if self.who == "user" else before)
                            t_hit, spoke_after = time.time(), not named   # "Hey Kav" … then the request
                            self.hit.set()
                            if self.who == "them":
                                self._untap()
                            log.info("whatsapp call: %s interrupted Jarvis (%s)",
                                     "the user" if self.who == "user" else "they", "name" if named else self.reason)
                        continue
                    frames = ufr if self.who == "user" else [pcm]
                    for fr in frames:
                        got.append(fr)
                        loud = _loud(fr)
                        if not spoke_after:                      # wait (up to 3 s) for the request itself
                            spoke_after = loud
                            continue
                        quiet = 0.0 if loud else quiet + 0.08
                    if not spoke_after and time.time() - t_hit > 3.0:
                        break
                    if (spoke_after and quiet >= self.quiet_s) or time.time() - t_hit > self.max_s:
                        break
            if got:
                self._audio = np.concatenate(got)
        except Exception:
            log.warning("listening during playback failed", exc_info=True)
        finally:
            self._own_mic(False)
            self._untap()
            self._done.set()


_CALL_WAKE = None


def _call_wake_detector(cfg):
    """A separate "Hey Jarvis" detector for the other side of calls (the router's own one is busy with the PC mic)."""
    global _CALL_WAKE
    if _CALL_WAKE is None:
        try:
            from ..speech.wake import OpenWakeWordDetector
            ww = cfg.get("wake_word") or {}
            _CALL_WAKE = OpenWakeWordDetector(list(ww.get("models") or ["hey_jarvis"]),
                                              float(ww.get("threshold", 0.5)))
        except Exception:
            log.warning("no wake word detector for calls; only talking over Jarvis interrupts it", exc_info=True)
            _CALL_WAKE = False
    return _CALL_WAKE or None


def _wake_names(cfg) -> list[str]:
    """The assistant's name plus its extra spellings (wake_word.names), and "Jarvis" as a fallback."""
    extra = [str(n) for n in ((cfg.get("wake_word") or {}).get("names") or [])]
    return list(dict.fromkeys([cfg.assistant_name, *extra, "Jarvis"]))


class _NameEar:
    """A small Whisper model that checks whether a short burst from the other side contains the assistant's
    name. The stock wake model only knows "Hey Jarvis", so this is what makes "Hey Kav" work in calls."""
    _model = None
    _lock = threading.Lock()

    def __init__(self, names: list[str], language: str, model: str = "base"):
        self.names, self.language, self.model_name = names, language, model

    def load(self):
        with _NameEar._lock:
            if _NameEar._model is None:
                from faster_whisper import WhisperModel
                _NameEar._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        return self

    def heard_name(self, audio: np.ndarray) -> bool:
        segs, _ = _NameEar._model.transcribe(audio.astype(np.float32) / 32768.0, language=self.language,
                                             beam_size=1, vad_filter=False, condition_on_previous_text=False,
                                             hotwords=" ".join(self.names))
        text = " ".join(s.text.strip() for s in segs).strip()
        found = self.called(text)
        log.info("whatsapp call: burst %r -> name %s", text, found)
        return found

    def called(self, text: str) -> bool:
        """'Hey Kav' / 'Heykav' / 'Ey Kav'. A short name alone doesn't count: Whisper hears "Kahve" as "Kav ve"."""
        words = normalize(text).replace("'", " ").split()
        names = [normalize(n) for n in self.names]
        greet = ("hey", "hei", "hay", "ey", "hi", "he")
        for i, w in enumerate(words):
            if any(w == g + n for g in greet for n in names):
                return True
            nxt = words[i + 1] if i + 1 < len(words) else ""
            if w in greet and nxt in names:
                return True
            if w in names and len(w) >= 5:                # a long name ("Jarvis") is clear enough on its own
                return True
        return False


async def _call_name_ear(ctx, code: str | None = None):
    """Load the name check for calls (once; a few seconds the first time). None if it can't load."""
    try:
        lang = load_language(code or ctx.cfg.language)
        return await asyncio.to_thread(_NameEar(_wake_names(ctx.cfg), lang.stt_language).load)
    except Exception:
        log.warning("no name check for calls; only the wake word and talking over interrupt", exc_info=True)
        return None


def _default_speaker_name() -> str:
    """Name of Windows' default playback device (own thread: see _record_reply)."""
    out: queue.Queue = queue.Queue()

    def run():
        try:
            import soundcard as sc
            out.put(sc.default_speaker().name)
        except Exception:
            out.put("")
    threading.Thread(target=run, daemon=True).start()
    return out.get()


def _record_reply(max_s: float, start_timeout: float = 8.0, quiet_s: float = 1.6) -> np.ndarray:
    """Record the other person (speaker loopback) until they stop talking. Own thread: soundcard
    needs a thread whose COM apartment pywinauto hasn't set up."""
    out: queue.Queue = queue.Queue()

    def run():
        try:
            import soundcard as sc
            spk = sc.default_speaker()
            mic = sc.get_microphone(spk.name, include_loopback=True)
            frames, started, quiet, t0 = [], False, 0.0, time.time()
            with mic.recorder(samplerate=16000, channels=1) as rec:
                while time.time() - t0 < max_s:
                    data = rec.record(numframes=1600)[:, 0]          # 100 ms
                    frames.append(data)
                    loud = float(np.sqrt(np.mean(data ** 2))) > 0.01
                    if loud:
                        started, quiet = True, 0.0
                    elif started:
                        quiet += 0.1
                        if quiet >= quiet_s:
                            break
                    elif time.time() - t0 > start_timeout:
                        break
            audio = np.concatenate(frames) if frames and started else np.zeros(0, np.float32)
            out.put((np.clip(audio, -1, 1) * 32767).astype(np.int16))
        except Exception as e:
            out.put(e)

    threading.Thread(target=run, name="wa-reply", daemon=True).start()
    res = out.get()
    if isinstance(res, Exception):
        raise res
    return res


# ---------------------------------------------------------------- hear the call on the phone
class PhoneMonitor:
    """Streams a WhatsApp call to the user's phone while they're on a Jarvis phone call: the other side
    (speaker loopback) mixed with what Jarvis plays into the call, in real time (100 ms blocks)."""
    RATE, BLOCK = 24000, 2400

    def __init__(self, client):
        self.client = client
        self._out: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def for_ctx(ctx) -> "PhoneMonitor | None":
        srv = ctx.extra.get("remote")
        c = getattr(srv, "client", None)
        if srv is None or c is None or not c.in_call or not getattr(srv, "listen_calls", False):
            return None
        return PhoneMonitor(c)

    def feed(self, pcm: np.ndarray, rate: int):
        """Audio Jarvis is playing into the call right now (mixed in as it plays)."""
        if rate != self.RATE:
            x = np.arange(0, len(pcm), rate / self.RATE)
            pcm = np.interp(x, np.arange(len(pcm)), pcm.astype(np.float32)).astype(np.int16)
        with self._lock:
            self._out.append(pcm.astype(np.int16))

    def clear(self):
        with self._lock:
            self._out.clear()

    def _take(self, n: int) -> np.ndarray:
        got = np.zeros(n, np.float32)
        i = 0
        with self._lock:
            while i < n and self._out:
                a = self._out[0]
                k = min(n - i, len(a))
                got[i:i + k] = a[:k] / 32768.0
                i += k
                if k == len(a):
                    self._out.pop(0)
                else:
                    self._out[0] = a[k:]
        return got

    def start(self):
        self._thread = threading.Thread(target=self._run, name="wa-phone-monitor", daemon=True)
        self._thread.start()
        log.info("streaming the WhatsApp call to the phone")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self):
        try:
            import soundcard as sc                      # own thread: see _record_reply
            spk = sc.default_speaker()
            mic = sc.get_microphone(spk.name, include_loopback=True)
            with mic.recorder(samplerate=self.RATE, channels=1) as rec:
                while not self._stop.is_set():
                    them = rec.record(numframes=self.BLOCK)[:, 0]
                    mix = np.clip(them + self._take(len(them)), -1, 1)
                    self.client.send_audio((mix * 32767).astype(np.int16).tobytes())
        except Exception:
            log.warning("streaming the call to the phone stopped", exc_info=True)


class CallRelay:
    """Lets the user speak in a WhatsApp call Jarvis placed, from the phone (Jarvis phone call) or the PC mic.

    Their voice is played into the call's virtual cable next to Jarvis's own voice:
      talk      - the user joins in; Jarvis keeps talking too
      take over - Jarvis stops talking and leaves the call to the user (it isn't hung up)
      end       - hang up
    State changes go to `listeners` (the tray menu and the phone), from any thread."""
    RATE = 16000

    def __init__(self):
        self.listeners: list = []
        self._lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.active, self.name, self.talk, self.source = False, "", False, ""
        self.takeover = self.hangup = False
        self._buf = np.zeros(0, np.int16)
        self._heard = False
        self._out = self._pcmic = None
        self._rate = 48000
        self.tap = None

    def state(self) -> dict:
        return {"active": self.active, "name": self.name, "talk": self.talk, "source": self.source,
                "takeover": self.takeover}

    def _notify(self):
        st = self.state()
        for cb in list(self.listeners):
            try:
                cb(st)
            except Exception:
                log.debug("call relay listener failed", exc_info=True)

    # ---- call lifetime (whatsapp tool) ----
    def begin(self, device, name: str):
        import sounddevice as sd
        with self._lock:
            self._reset()
            try:
                self._rate = int(sd.query_devices(device)["default_samplerate"]) or 48000
                self._out = sd.OutputStream(samplerate=self._rate, channels=1, dtype="int16", device=device,
                                            blocksize=self._rate // 50, callback=self._play)
                self._out.start()
            except Exception:
                log.warning("couldn't open the call relay", exc_info=True)
                self._out = None
            self.active, self.name = True, name
        self._notify()

    def end(self):
        # streams are closed outside the lock: their callbacks take it, so closing under it would deadlock
        streams = (self._pcmic, self._out)
        self._pcmic = self._out = None
        for s in streams:
            try:
                if s is not None:
                    s.stop(); s.close()
            except Exception:
                pass
        with self._lock:
            self._reset()
        self._notify()

    # ---- user controls (phone / tray) ----
    def set_talk(self, on: bool, source: str = "phone"):
        if not self.active:
            return
        with self._lock:
            self.talk, self.source = bool(on), (source if on else "")
            self._buf = np.zeros(0, np.int16)
            self._heard = False
        self._pc_mic(on and source == "pc")          # outside the lock (see end)
        log.info("whatsapp call: user %s (%s)", "talks too" if on else "stopped talking", source)
        self._notify()

    def take_over(self, source: str = "phone"):
        if not self.active:
            return
        self.takeover = True
        log.info("whatsapp call: user took over (%s)", source)
        self.set_talk(True, source)

    def end_call(self):
        if self.active:
            self.hangup = True
            self._notify()

    # ---- audio ----
    def feed(self, pcm: np.ndarray, rate: int = 16000):
        """The user's voice (int16 mono)."""
        if not (self.active and self.talk) or not pcm.size:
            return
        tap = self.tap
        if tap is not None:
            tap(pcm, rate)                           # Kav listens for its name in the user's voice
        if not self._heard:
            self._heard = True
            log.info("whatsapp call: the user's voice (%s) is reaching the call", self.source)
        if rate != self._rate:
            x = np.arange(0, len(pcm), rate / self._rate)
            pcm = np.interp(x, np.arange(len(pcm)), pcm.astype(np.float32)).astype(np.int16)
        with self._lock:
            self._buf = np.concatenate([self._buf, pcm])[-self._rate:]     # never lag more than 1 s

    def overhear(self, pcm: np.ndarray, rate: int = 16000):
        """The user's phone voice while they only listen to the call: not sent into the call, but Kav still
        hears its name ("Hey Kav") in it."""
        tap = self.tap
        if self.active and tap is not None and pcm.size:
            tap(pcm, rate)

    def _play(self, outdata, frames, time_info, status):
        with self._lock:
            k = min(frames, len(self._buf))
            outdata[:k, 0] = self._buf[:k]
            outdata[k:, 0] = 0
            self._buf = self._buf[k:]

    def _pc_mic(self, on: bool):
        import sounddevice as sd
        old, self._pcmic = self._pcmic, None
        if old is not None:
            try:
                old.stop(); old.close()
            except Exception:
                pass
        if not on:
            return
        try:
            rate = int(sd.query_devices(kind="input")["default_samplerate"]) or 48000
            self._pcmic = sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=rate // 50,
                                         callback=lambda d, f, t, s: self.feed(d[:, 0].copy(), rate))
            self._pcmic.start()
        except Exception:
            log.warning("couldn't open the PC microphone for the call", exc_info=True)
            self._pcmic = None


RELAY = CallRelay()


def _resolve_contact(ctx, contact: str) -> str:
    contacts = dict(_wcfg(ctx).get("contacts") or {})
    if not contacts:
        return contact
    key = normalize(contact)
    names = {normalize(k): v for k, v in contacts.items()}
    if key in names:
        return str(names[key])
    if sum(c.isdigit() for c in contact) >= 6:      # a phone number: exactly that number, never a "close" contact
        return contact
    m = difflib.get_close_matches(key, list(names), n=1, cutoff=0.8)
    return str(names[m[0]]) if m else contact


# ---------------------------------------------------------------- the tool
@registry.tool(
    "whatsapp_call",
    "Place a WhatsApp voice call from the user's PC and speak a message to the person, then (optionally) "
    "listen to their reply. Use when the user asks you to call someone and tell/ask them something. "
    "`script` is exactly what you will say on the call: first introduce yourself as the user's AI assistant "
    "(use the user's name if you know it), then give the message naturally and briefly, in the language the "
    "other person speaks (Turkish for Turkish contacts unless told otherwise). If wait_for_reply is true, end "
    "the script by inviting them to answer. With wait_for_reply (default) Jarvis then holds a real two-way "
    "conversation (listens, answers, asks follow-ups) toward `goal` and hangs up only when it's finished; put "
    "the user's limits in `goal`. To play them a song (the user says e.g. 'call Ali and play him "
    "this song'), pass `song`: a song name and artist, a YouTube link or a Spotify link; the script then "
    "introduces it briefly (e.g. '<user> wanted you to hear this song') and the song plays after it. The user is "
    "always asked to approve before dialing. Returns whether they answered and what they said, which you "
    "then relay to the user.",
    {"contact": {"type": "string", "description": "Who to call: a name as the user said it, or a phone number"},
     "script": {"type": "string", "description": "Exact words to say on the call"},
     "wait_for_reply": {"type": "boolean", "description": "Listen for and transcribe their reply (default true)"},
     "song": {"type": "string", "description": "Optional: a song to play on the call (name + artist, YouTube "
                                               "or Spotify link)"},
     "song_seconds": {"type": "number", "description": "Optional: play at most this many seconds of the song"},
     "goal": {"type": "string", "description": "What the conversation should achieve, with the user's limits. "
                                               "Jarvis keeps talking (asks follow-ups, answers, agrees within "
                                               "these limits) and hangs up when it's done. E.g. 'Book a haircut "
                                               "for the user on Friday 11:30. If that's taken, ask when they're free; "
                                               "Friday or Saturday after 14:00 is fine. Confirm day and time.'"},
     "others": {"type": "array", "items": {"type": "string"},
                "description": "Optional: more people to ring into the same call (group call). Everyone hears "
                               "the script once the first person answers."},
     "video": {"type": "boolean", "description": "A VIDEO call ('görüntülü ara'): the other side sees Kav (its "
                                                 "orb on a starry night sky, with what it's doing), never the "
                                                 "user's webcam"}},
    ["contact", "script"],
)
async def whatsapp_call(ctx, contact: str, script: str, wait_for_reply: bool = True, song: str = "",
                        song_seconds: float = 0, others: list | None = None, goal: str = "", video: bool = False):
    # A scheduled run was approved when it was scheduled. The flag lives in the scheduler's own context,
    # never in the tool's arguments, so the model can't skip the approval.
    approved = bool(ctx.extra.get("scheduled_approved"))
    wcfg = _wcfg(ctx)
    if not wcfg.get("enabled", True):
        raise ToolError("WhatsApp calls are turned off (whatsapp.enabled in config.yaml).")
    device = _output_device(wcfg.get("audio_device", "CABLE Input"))
    if "cable" in (await asyncio.to_thread(_default_speaker_name)).lower():
        raise ToolError("Windows' default speaker is the virtual cable, so the other person's voice would go "
                        "into the cable instead of your speakers. Set Windows' sound output back to your "
                        "speakers or headphones (Settings -> System -> Sound -> Output).")
    status = ctx.bus.status.emit

    song_data = None
    if song.strip():                                   # get the song first: no dead air on the call
        from .music import fetch_song
        status(f"Finding the song: {song}…")
        limit = float(song_seconds or 0) or float(wcfg.get("song_max_s", 300))
        song_data = await asyncio.to_thread(fetch_song, song, min(limit, float(wcfg.get("song_max_s", 300))))

    status(f"Opening WhatsApp: {contact}…")
    target = _resolve_contact(ctx, contact)
    shown = await asyncio.to_thread(_open_chat, target)

    others = [str(o) for o in (others or []) if str(o).strip()]
    others_resolved = [_resolve_contact(ctx, o) for o in others]
    # Always ask, whatever safety.never_ask says: a call to the wrong person can't be undone.
    # (A scheduled call was approved when it was scheduled.)
    extra = f"\nthen playing: {song_data[1]} ({len(song_data[0]) / 48000:.0f} s)" if song_data else ""
    who = shown + (" + " + ", ".join(others) if others else "")
    extra += f"\nGoal of the conversation: {goal}" if goal.strip() and wait_for_reply else ""
    kind = "video" if video else "voice"
    if not approved and not await ctx.confirm(f"WhatsApp {kind} call to {who}, saying:\n“{script}”{extra}"
                                              + ("\n(they see Kav's picture, not your camera)" if video else "")):
        ctx.audit.write(tool="whatsapp_call", args={"contact": shown, "script": script}, decision="denied")
        return "The user declined the call."

    # Route Jarvis's voice into WhatsApp just for this call, then put the user's microphone back
    cable_mic = wcfg.get("whatsapp_microphone", "CABLE Output")
    previous_mic = await asyncio.to_thread(set_whatsapp_mic, cable_mic)
    if not previous_mic or cable_mic.lower() in previous_mic.lower():
        # already on the cable (left there by an earlier call that couldn't put it back): afterwards, the user's
        # own microphone, not the cable again, or their own WhatsApp calls stay silent
        previous_mic = str(wcfg.get("user_microphone") or "Default")
    _remember_mic(previous_mic)                     # in case Jarvis is closed before it's put back
    previous_cam = ""
    orch = ctx.extra.get("orch")
    if video:                                       # Kav's picture as the camera, never the user's webcam
        try:
            from ..ui import kavcam
            why = await asyncio.to_thread(kavcam.available)
            if why:
                raise ToolError(f"The virtual camera isn't available ({why}); install OBS Studio.")
            orch.bus.kavcam.emit(True)
            await asyncio.sleep(1.0)
            previous_cam = await asyncio.to_thread(set_whatsapp_camera, "OBS Virtual Camera")
        except ToolError:
            raise
        except Exception as e:
            orch.bus.kavcam.emit(False)
            raise ToolError(f"Couldn't set Kav's picture as WhatsApp's camera: {e}")
    try:
        await asyncio.to_thread(_open_chat, target)   # the settings page replaced the chat list
        return await _place_call(ctx, wcfg, device, shown, script, wait_for_reply, song_data, others_resolved,
                                 goal, video)
    finally:
        if video:
            orch.bus.kavcam.emit(False)
            if previous_cam and "obs virtual" not in previous_cam.lower():
                def restore_cam():
                    try:
                        set_whatsapp_camera(previous_cam, True)
                        log.info("WhatsApp camera restored")
                    except Exception:
                        log.warning("restoring WhatsApp's camera failed", exc_info=True)
                threading.Thread(target=restore_cam, name="wa-cam-restore", daemon=True).start()
        if previous_mic and cable_mic.lower() not in previous_mic.lower():
            # put the user's own microphone back in the background, so the reply isn't held up
            def restore():
                for attempt in range(3):
                    try:
                        set_whatsapp_mic(previous_mic, previous_mic.lower() != "default")
                        _remember_mic(None)
                        log.info("WhatsApp microphone restored")
                        return
                    except Exception:
                        log.warning("restoring WhatsApp's microphone failed (attempt %d)", attempt + 1, exc_info=True)
                        time.sleep(2)
                ctx.bus.notify.emit("WhatsApp", f"Please set WhatsApp's microphone back to: {previous_mic}")
            threading.Thread(target=restore, name="wa-mic-restore", daemon=True).start()


async def _place_call(ctx, wcfg, device, shown, script, wait_for_reply, song=None, others=None, goal="",
                      video: bool = False):
    status = ctx.bus.status.emit
    # Synthesize before dialing so there's no silence once they pick up
    code = guess_language(script, ["en", "tr"], "tr" if re.search(r"[çğıöşü]", script.lower()) else "en")
    from ..speech.tts import EdgeTTS
    pcm = await EdgeTTS(load_language(code).edge_voice, ctx.cfg.tts.get("rate", "+0%")).synthesize(script)

    main = await asyncio.to_thread(_main_window)
    song_pcm, song_title = song if song else (None, "")
    call_btn = await asyncio.to_thread(_button, main, _VIDEO_CALL if video else _VOICE_CALL)
    if call_btn is None:
        raise ToolError(f"Couldn't find WhatsApp's {'video' if video else 'voice'} call button for this chat.")
    status(f"{'Video' if video else ''} calling {shown}…".strip().capitalize())
    user_fg = _user_window()
    await asyncio.to_thread(_press, call_btn)

    async def keep_behind():                           # the call window pops up in front: send it back
        cw0 = await asyncio.to_thread(_wait_call_window, main.handle, 8.0)
        _send_back(cw0, user_fg)
    asyncio.ensure_future(keep_behind())
    ctx.audit.write(tool="whatsapp_call", args={"contact": shown, "script": script}, decision="approved")
    monitor = PhoneMonitor.for_ctx(ctx)                # the user listens in from their phone
    if monitor is not None:
        monitor.start()
    group_note = ""
    if others:                                         # ring the others into the same call right away
        status(f"Adding {', '.join(others)} to the call…")
        added, missing = await asyncio.to_thread(_add_to_call, main.handle, others)
        shown = ", ".join([shown] + added)
        if missing:
            group_note = f" (couldn't add: {', '.join(missing)})"

    try:
        result, cw = await asyncio.to_thread(_wait_for_answer, main.handle, float(wcfg.get("ring_timeout_s", 45)))
        _send_back(cw, user_fg)
        if result != "answered":
            return f"{shown} didn't answer the WhatsApp call ({result.replace('_', ' ')}).{group_note}"
        await asyncio.sleep(float(wcfg.get("answer_delay_s", 0.4)))   # audio path needs a moment to open
        RELAY.begin(device, shown)                     # the user can join in / take over from now on
        status(f"Talking to {shown}…")
        log.info("whatsapp: speaking to %s", shown)
        if monitor is not None:
            monitor.feed(pcm, 24000)
        await asyncio.to_thread(_play_into_call, pcm, device)
        if song_pcm is not None:
            status(f"Playing “{song_title}” to {shown}…")
            log.info("whatsapp: playing %r to %s", song_title, shown)
            await asyncio.sleep(0.6)
            if monitor is not None:
                monitor.feed(song_pcm, 48000)
            if not await asyncio.to_thread(_play_into_call, song_pcm, device, 48000, cw):
                if monitor is not None:
                    monitor.clear()
                return f"Called {shown}, delivered the message and played “{song_title}”; they hung up during the song."
            if not wait_for_reply:
                return f"Called {shown}, delivered the message and played “{song_title}”."
        if not wait_for_reply:
            await asyncio.sleep(1.0)
            return f"Called {shown} and delivered the message. Didn't wait for a reply."
        result = await _converse(ctx, wcfg, device, cw, shown, script, goal, code, monitor,
                                 song_title if song_pcm is not None else "") + group_note
        if RELAY.takeover and not RELAY.hangup:
            async def rejoin(heard, who="them"):
                return await _converse(ctx, wcfg, device, cw, shown, script, goal, code, monitor, "", heard, who)
            result += await _user_has_call(ctx, cw, shown, rejoin=rejoin)
        return result
    finally:
        RELAY.end()
        await asyncio.to_thread(_hang_up, main.handle)
        if monitor is not None:
            monitor.clear()
            await asyncio.to_thread(monitor.stop)
        status("")


async def _user_has_call(ctx, cw, shown, max_minutes: float = 120, rejoin=None) -> str:
    """The user took over: keep the call (and their voice relay) open until they or the other side end it.
    With `rejoin`, Jarvis keeps listening to the other side meanwhile: if they say the wake word, it hears them
    out and talks with them again (rejoin(audio) runs the conversation and returns its outcome)."""
    ctx.bus.status.emit(f"You're on the call with {shown}")
    ctx.bus.notify.emit("WhatsApp call", f"You have the call with {shown}. End it from WhatsApp, the phone or the tray.")
    wcfg = _wcfg(ctx)
    conv = wcfg.get("conversation") or {}
    detector = await asyncio.to_thread(_call_wake_detector, ctx.cfg) \
        if rejoin is not None and conv.get("interrupt_on_wake", True) else None
    name_ear = await _call_name_ear(ctx) if detector is not None else None
    end = time.time() + 60 * max_minutes
    ears, said = None, ""
    try:
        while time.time() < end and not RELAY.hangup:
            if detector is not None and ears is None:  # wake word only: the user talking isn't an interruption
                ears = _Ears(detector, 1e9, float(conv.get("pause_s", 1.2)),
                             float(wcfg.get("reply_max_s", 25)), name_ear).start()
            await asyncio.sleep(1.0)
            if ears is not None and ears.hit.is_set():
                heard, who = await asyncio.to_thread(ears.audio), ears.who
                ears = None
                log.info("whatsapp call: %s called Jarvis back into the call", "the user" if who == "user" else shown)
                RELAY.takeover = False
                RELAY._notify()
                said += f" Then {'the user' if who == 'user' else shown} called you back in: " + await rejoin(heard, who)
                if RELAY.hangup or not RELAY.takeover:
                    return said
                ctx.bus.status.emit(f"You're on the call with {shown}")
                continue
            if not await asyncio.to_thread(_call_alive, cw, 2):
                return said + " The user talked with them until the call ended."
        return said + " The user talked with them, then ended the call."
    finally:
        if ears is not None:
            ears.stop()


def _call_alive(cw, tries: int = 3) -> bool:
    """Is the call still on? While the user works in other windows (or minimizes the call), WhatsApp may stop
    exposing the timer, so only a closed window or an explicit "call ended" counts as over."""
    if cw is None:
        return True
    if getattr(cw, "kav_alive", None) is not None:
        return cw.kav_alive(cw)
    import win32gui
    for i in range(tries):
        try:
            if not win32gui.IsWindow(cw.handle):
                return False
            low = " | ".join(_names(cw)).lower()
            if any(k in low for k in _ENDED):
                return False
            if any(_TIMER.match(t) for t in _names(cw)) or "end call" in low or "aramayı sonlandır" in low:
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return win32gui.IsWindow(cw.handle)      # nothing readable right now: trust the window


async def _converse(ctx, wcfg, device, cw, shown, script, goal, code, monitor, song_title, heard=None,
                    heard_from: str = "them") -> str:
    """Talk back and forth until the conversation is done, then return the outcome and transcript."""
    from ..speech.tts import EdgeTTS
    from .call_chat import CallChat
    status = ctx.bus.status.emit
    conv = wcfg.get("conversation") or {}
    owner = (ctx.cfg.get("persona") or {}).get("owner_name", "")
    chat = CallChat(
        goal=goal.strip() or (f"Deliver this message: “{script}”. Then, if they respond, talk briefly: answer "
                              f"simple questions, take a message for {owner or 'the owner'}, and end politely."),
        callee=shown, owner=owner, assistant=ctx.cfg.assistant_name, language=load_language(code).name,
        model=conv.get("model") or "claude-sonnet-5-5")
    chat.said(script)
    if song_title:
        chat.said(f"[played the song “{song_title}” to them]")
    tts = EdgeTTS(load_language(code).edge_voice, ctx.cfg.tts.get("rate", "+0%"))
    stt = ctx.extra.get("stt")
    deadline = time.time() + 60 * float(conv.get("max_minutes", 8))
    silent, they_hung_up = 0, False
    detector = await asyncio.to_thread(_call_wake_detector, ctx.cfg) \
        if conv.get("interrupt_on_wake", True) else None
    talk_over_s = float(conv.get("interrupt_after_s", 1.6) or 0) or 1e9
    name_ear = await _call_name_ear(ctx, code) if conv.get("interrupt_on_wake", True) else None
    pending, direct = heard, heard is not None         # what they said while interrupting Jarvis
    meanwhile = ""                                     # what they said while Kav talked (no interruption)
    from_user = heard is not None and heard_from == "user"   # the user said "Hey Kav" in the call
    for _ in range(int(conv.get("max_turns", 14))):
        if RELAY.takeover or RELAY.hangup:
            break
        status(f"Listening to {shown}…")
        if pending is not None:
            audio, pending = pending, None
        else:
            audio = await asyncio.to_thread(_record_reply, float(wcfg.get("reply_max_s", 25)), 9.0,
                                            float(conv.get("pause_s", 1.2)))
        if not await asyncio.to_thread(_call_alive, cw):
            they_hung_up = True
            break
        if RELAY.takeover or RELAY.hangup:
            break
        text = ""
        if stt is not None and audio.size:
            text = (await asyncio.to_thread(stt.transcribe, audio, code)).strip()
        log.info("whatsapp call - %s: %r", shown, text)
        silent = 0 if text else silent + 1
        if meanwhile:
            text = f"(While you were talking they said: “{meanwhile}”) {text}".strip()
            meanwhile, silent = "", 0
        if time.time() > deadline:
            text += " (Note: the call has gone on long. Wrap up and say goodbye now.)"
        if text and not from_user and (direct or find_name(text, [*_wake_names(ctx.cfg), "carvis", "cervis", "jervis"])[0]):
            text = f"[{shown} is talking to you directly]: {text}"
            log.info("whatsapp call - %s addressed Jarvis directly", shown)
        if from_user:
            log.info("whatsapp call - the user to Jarvis: %r", text)
            chat.owner_said(text)
        else:
            chat.heard(text)
        status(f"Thinking… ({shown})")
        line, end = await chat.next_line()
        end = end or silent >= 3
        log.info("whatsapp call - Jarvis: %r%s", line, " (end)" if end else "")
        pcm = await tts.synthesize(line)
        chat.said(line)
        if monitor is not None:
            monitor.feed(pcm, 24000)
        if RELAY.takeover or RELAY.hangup:
            break
        status(f"Talking to {shown}…")
        ears = _Ears(detector, talk_over_s, float(conv.get("pause_s", 1.2)),
                     float(wcfg.get("reply_max_s", 25)), name_ear).start()
        await asyncio.to_thread(_play_into_call, pcm, device, 24000, None, ears.hit)
        direct = from_user = False
        if ears.hit.is_set():                          # they cut in: stop talking and hear them out
            if monitor is not None:
                monitor.clear()
            chat.turns[-1] = ("you", line + " [they interrupted you here]")
            status(f"Listening to {shown}…")
            pending = await asyncio.to_thread(ears.audio)
            direct = ears.reason == "wake word"
            from_user = ears.who == "user"
            continue                                   # answer what they said, even after a goodbye
        ears.stop()
        said = await asyncio.to_thread(ears.meanwhile)
        if said.size and stt is not None:
            meanwhile = (await asyncio.to_thread(stt.transcribe, said, code)).strip()
            if meanwhile:
                log.info("whatsapp call - %s said while Jarvis talked: %r", shown, meanwhile)
        if end and not meanwhile:
            await asyncio.sleep(1.0)
            break
    ctx.audit.write(tool="whatsapp_call", args={"contact": shown}, decision="conversation",
                    result=chat.transcript()[:2000])
    head = f"Called {shown}" + (" (they hung up)" if they_hung_up else "") + \
        (" (the user took over the call)" if RELAY.takeover else "") + \
        (" (the user ended the call)" if RELAY.hangup and not RELAY.takeover else "")
    return f"{head}. Outcome: {chat.outcome or '(nothing agreed)'}\nTranscript:\n{chat.transcript()}"


# ---------------------------------------------------------------- meetings
@registry.tool(
    "whatsapp_meeting",
    "Start a WhatsApp group voice call (a meeting) now with several people, from the user's PC. The user talks "
    "in it themselves with their own microphone; Jarvis only rings everyone in and doesn't hang up. "
    "The user is asked to approve first. For a meeting at a later time use schedule_whatsapp.",
    {"contacts": {"type": "array", "items": {"type": "string"}, "description": "Everyone to ring"},
     "title": {"type": "string", "description": "Optional meeting topic (for the notification)"}},
    ["contacts"],
)
async def whatsapp_meeting(ctx, contacts: list, title: str = ""):
    approved = bool(ctx.extra.get("scheduled_approved"))
    contacts = [str(c) for c in contacts if str(c).strip()]
    if not contacts:
        raise ToolError("Who should be in the meeting?")
    if not _wcfg(ctx).get("enabled", True):
        raise ToolError("WhatsApp calls are turned off (whatsapp.enabled in config.yaml).")
    status = ctx.bus.status.emit
    first = _resolve_contact(ctx, contacts[0])
    status(f"Opening WhatsApp: {contacts[0]}…")
    shown = await asyncio.to_thread(_open_chat, first)
    names = [shown] + contacts[1:]
    if not approved and not await ctx.confirm(
            f"Start a WhatsApp group call{f' – {title}' if title else ''} with: {', '.join(names)}.\n"
            "You talk yourself (your own microphone)."):
        return "The user declined the meeting."
    main = await asyncio.to_thread(_main_window)
    call_btn = await asyncio.to_thread(_button, main, _VOICE_CALL)
    if call_btn is None:
        raise ToolError("Couldn't find WhatsApp's voice call button.")
    status(f"Starting the meeting: {', '.join(names)}…")
    await asyncio.to_thread(_press, call_btn)
    ctx.audit.write(tool="whatsapp_meeting", args={"contacts": names, "title": title}, decision="approved")
    added, missing = await asyncio.to_thread(_add_to_call, main.handle, [_resolve_contact(ctx, c)
                                                                          for c in contacts[1:]])
    status("")
    ctx.bus.notify.emit("Meeting", f"WhatsApp group call started: {', '.join([shown] + added)}")
    note = f" Couldn't add: {', '.join(missing)}." if missing else ""
    return f"Group call started; ringing {', '.join([shown] + added)}. The user talks themselves.{note}"
