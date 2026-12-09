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
import difflib
import logging
import os
import queue
import re
import threading
import time

import numpy as np

from ..i18n import guess_language, load_language, normalize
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


def _open_chat(target: str) -> str:
    """Open the chat for a name or phone number; returns the name WhatsApp shows for it."""
    from pywinauto.keyboard import send_keys
    w = _main_window()
    w.set_focus()
    digits = re.sub(r"[^\d]", "", target)
    if len(digits) >= 8 and re.fullmatch(r"[\d\s+()\-]+", target.strip()):
        os.startfile(f"whatsapp://send?phone={digits}")
        time.sleep(3)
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
        search.click_input()
        send_keys("^a{BACKSPACE}")
        _paste_text(target)
        time.sleep(1.8)
        send_keys("{ENTER}")
        time.sleep(1.5)
    prefixes = ("Contact info ", "Group info ", "Kişi bilgisi ", "Grup bilgisi ")
    for _ in range(4):
        b = _find(_main_window(), "Button", lambda n: n.startswith(prefixes))
        if b is not None:
            t = b.window_text() or ""
            return next(t[len(p):].strip() for p in prefixes if t.startswith(p))
        time.sleep(0.7)
    raise ToolError(f"Couldn't open a WhatsApp chat for {target!r}.")


# ---------------------------------------------------------------- WhatsApp microphone switching
_SETTINGS_BTN = {"you", "settings", "ayarlar", "sen"}
_AV_ITEM = ("video & voice", "video ve ses", "görüntü ve ses", "görüntülü ve sesli")
_MIC_LABEL = {"microphone", "mikrofon"}
_CHATS_BTN = {"chats", "sohbetler"}


def _click_named(w, names: set[str], types=("Button",)) -> bool:
    for ct in types:
        c = _find_named(w, ct, names)
        if c is not None:
            c.click_input()
            return True
    return False


def _mic_button(w):
    label = _find_named(w, "Text", _MIC_LABEL)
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
                item.click_input()
                for _ in range(6):
                    time.sleep(0.7)
                    btn = _mic_button(_main_window())
                    if btn is not None:
                        return btn
                break
        _click_named(_main_window(), _CHATS_BTN)      # reset and try again
        time.sleep(0.8)
    raise ToolError("Couldn't reach WhatsApp's microphone setting (Settings -> Video & voice).")


UI_LOCK = threading.RLock()     # one WhatsApp UI automation at a time (call setup vs. background restore)


def set_whatsapp_mic(wanted: str, exact: bool = False) -> str:
    """Select WhatsApp's microphone (the option containing `wanted`); returns the previous choice."""
    with UI_LOCK:
        return _set_whatsapp_mic(wanted, exact)


def _set_whatsapp_mic(wanted: str, exact: bool) -> str:
    from pywinauto.keyboard import send_keys
    btn = _open_av_settings()
    previous = (btn.window_text() or "").strip()
    if exact:   # restoring: same label (WhatsApp may cut long names short, so compare the start)
        match = lambda t: t == wanted or (len(t) > 20 and t[:40] == wanted[:40])   # noqa: E731
    else:
        match = lambda t: wanted.lower() in t.lower()                              # noqa: E731
    if not match(previous):
        btn.click_input()
        time.sleep(1.2)
        option = None
        for win in _windows():
            option = _find(win, "ListItem", match)
            if option is not None:
                break
        if option is None:
            send_keys("{ESC}")
            raise ToolError(f"WhatsApp has no microphone called '{wanted}'.")
        option.click_input()
        time.sleep(0.8)
        log.info("WhatsApp microphone: %r -> %r", previous, wanted)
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
            for w in _windows():
                if w.handle != main_handle and any(n.lower() in ("end call", "aramayı sonlandır")
                                                    for n in _names(w)):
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
                c.click_input()
                time.sleep(1.2)
            b = next((x for w in _windows() for x in [_find_named(w, "Button", {"end call", "aramayı sonlandır"})]
                      if x is not None), None)
        if b is not None:
            b.click_input()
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
            cw.set_focus()
            edit = next(iter(_find_all(cw, "Edit")), None)
            if edit is None:
                btn = _find_named(cw, "Button", _ADD_PEOPLE)
                if btn is None:
                    log.warning("no 'Add people' button in the call window: %s", " | ".join(_names(cw))[:300])
                    missing.append(name)
                    continue
                btn.click_input()
                time.sleep(1.5)
                edit = next(iter(_find_all(cw, "Edit")), None)
            if edit is None:
                missing.append(name)
                continue
            edit.click_input()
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
            best.click_input()
            time.sleep(1.0)
            for w in _windows():                       # some versions ask to confirm
                ok = _find_named(w, "Button", _ADD_CONFIRM)
                if ok is not None:
                    ok.click_input()
                    time.sleep(0.8)
                    break
            log.info("added %r to the WhatsApp call", shown)
            added.append(shown)
        except Exception:
            log.warning("couldn't add %r to the call", name, exc_info=True)
            missing.append(name)
    send_keys("{ESC}")                                   # close the people panel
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
        box.click_input()
        _paste_text(text)
        time.sleep(0.4)
        send_keys("{ENTER}")
        time.sleep(0.8)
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


def _play_into_call(pcm_in: np.ndarray, device: int, src_rate: int = 24000, call_window=None) -> bool:
    """Play mono int16 audio into the call. With `call_window`, stops early (returns False) if the call ends."""
    import sounddevice as sd
    rate = int(sd.query_devices(device)["default_samplerate"]) or 48000
    pcm = pcm_in
    if src_rate != rate:
        x = np.arange(0, len(pcm_in), src_rate / rate)
        pcm = np.interp(x, np.arange(len(pcm_in)), pcm_in.astype(np.float32)).astype(np.int16)
    if call_window is None:
        sd.play(pcm, rate, device=device, blocking=True)
        return True
    sd.play(pcm, rate, device=device)
    end = time.time() + len(pcm) / rate + 1.0
    try:
        while time.time() < end:
            time.sleep(0.5)
            try:
                alive = call_window.is_visible() and any(_TIMER.match(t) for t in _names(call_window))
            except Exception:
                alive = False
            if not alive:
                log.info("whatsapp call ended during playback")
                return False
            if not sd.get_stream().active:
                break
        return True
    finally:
        sd.stop()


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


def _resolve_contact(ctx, contact: str) -> str:
    contacts = dict(_wcfg(ctx).get("contacts") or {})
    if not contacts:
        return contact
    key = normalize(contact)
    names = {normalize(k): v for k, v in contacts.items()}
    if key in names:
        return str(names[key])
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
    "the script by inviting them to answer. To play them a song (the user says e.g. 'call Ali and play him "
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
     "others": {"type": "array", "items": {"type": "string"},
                "description": "Optional: more people to ring into the same call (group call). Everyone hears "
                               "the script once the first person answers."}},
    ["contact", "script"],
)
async def whatsapp_call(ctx, contact: str, script: str, wait_for_reply: bool = True, song: str = "",
                        song_seconds: float = 0, others: list | None = None):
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
    if not approved and not await ctx.confirm(f"WhatsApp voice call to {who}, saying:\n“{script}”{extra}"):
        ctx.audit.write(tool="whatsapp_call", args={"contact": shown, "script": script}, decision="denied")
        return "The user declined the call."

    # Route Jarvis's voice into WhatsApp just for this call, then put the user's microphone back
    cable_mic = wcfg.get("whatsapp_microphone", "CABLE Output")
    previous_mic = await asyncio.to_thread(set_whatsapp_mic, cable_mic)
    try:
        await asyncio.to_thread(_open_chat, target)   # the settings page replaced the chat list
        return await _place_call(ctx, wcfg, device, shown, script, wait_for_reply, song_data, others_resolved)
    finally:
        if previous_mic and cable_mic.lower() not in previous_mic.lower():
            # put the user's own microphone back in the background, so the reply isn't held up
            def restore():
                for attempt in range(3):
                    try:
                        set_whatsapp_mic(previous_mic, True)
                        log.info("WhatsApp microphone restored")
                        return
                    except Exception:
                        log.warning("restoring WhatsApp's microphone failed (attempt %d)", attempt + 1, exc_info=True)
                        time.sleep(2)
                ctx.bus.notify.emit("WhatsApp", f"Please set WhatsApp's microphone back to: {previous_mic}")
            threading.Thread(target=restore, name="wa-mic-restore", daemon=True).start()


async def _place_call(ctx, wcfg, device, shown, script, wait_for_reply, song=None, others=None):
    status = ctx.bus.status.emit
    # Synthesize before dialing so there's no silence once they pick up
    code = guess_language(script, ["en", "tr"], "tr" if re.search(r"[çğıöşü]", script.lower()) else "en")
    from ..speech.tts import EdgeTTS
    pcm = await EdgeTTS(load_language(code).edge_voice, ctx.cfg.tts.get("rate", "+0%")).synthesize(script)

    main = await asyncio.to_thread(_main_window)
    song_pcm, song_title = song if song else (None, "")
    call_btn = await asyncio.to_thread(_button, main, _VOICE_CALL)
    if call_btn is None:
        raise ToolError("Couldn't find WhatsApp's voice call button for this chat.")
    status(f"Calling {shown}…")
    await asyncio.to_thread(call_btn.click_input)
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
        if result != "answered":
            return f"{shown} didn't answer the WhatsApp call ({result.replace('_', ' ')}).{group_note}"
        await asyncio.sleep(float(wcfg.get("answer_delay_s", 0.4)))   # audio path needs a moment to open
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
        status(f"Listening to {shown}…")
        reply = await asyncio.to_thread(_record_reply, float(wcfg.get("reply_max_s", 25)))
        stt = ctx.extra.get("stt")
        text = (await asyncio.to_thread(stt.transcribe, reply)) if stt is not None and reply.size else ""
        ctx.audit.write(tool="whatsapp_call", args={"contact": shown}, decision="reply", result=text[:300])
        played = f" and played “{song_title}”" if song_pcm is not None else ""
        return (f"Called {shown}, delivered the message{played}. Their reply: “{text}”" if text else
                f"Called {shown}, delivered the message{played}. They didn't say anything back (or it couldn't "
                f"be heard).") + group_note
    finally:
        await asyncio.to_thread(_hang_up, main.handle)
        if monitor is not None:
            monitor.clear()
            await asyncio.to_thread(monitor.stop)
        status("")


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
    await asyncio.to_thread(call_btn.click_input)
    ctx.audit.write(tool="whatsapp_meeting", args={"contacts": names, "title": title}, decision="approved")
    added, missing = await asyncio.to_thread(_add_to_call, main.handle, [_resolve_contact(ctx, c)
                                                                          for c in contacts[1:]])
    status("")
    ctx.bus.notify.emit("Meeting", f"WhatsApp group call started: {', '.join([shown] + added)}")
    note = f" Couldn't add: {', '.join(missing)}." if missing else ""
    return f"Group call started; ringing {', '.join([shown] + added)}. The user talks themselves.{note}"
