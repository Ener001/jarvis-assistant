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
_TIMER = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$")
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


def set_whatsapp_mic(wanted: str, exact: bool = False) -> str:
    """Select WhatsApp's microphone (the option containing `wanted`); returns the previous choice."""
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


def _wait_for_answer(main_handle: int, ring_timeout: float) -> tuple[str, object]:
    """Returns ('answered'|'no_answer'|'ended', call_window)."""
    deadline = time.time() + ring_timeout
    seen_window, cw = False, None
    while time.time() < deadline:
        cw = _call_window(main_handle)
        if cw is None:
            if seen_window:
                return "ended", None
        else:
            seen_window = True
            texts = _texts(cw)
            low = " | ".join(texts).lower()
            if any(_TIMER.match(t) for t in texts):
                log.info("whatsapp call connected (%s)", low[:200])
                return "answered", cw
            if any(k in low for k in _ENDED):
                log.info("whatsapp call not answered (%s)", low[:200])
                return "ended", cw
        time.sleep(0.5)
    if cw is not None:
        log.info("whatsapp call window at timeout: %s", " | ".join(_texts(cw))[:300])
    return "no_answer", cw


def _hang_up(main_handle: int):
    cw = _call_window(main_handle)
    if cw is None:
        return
    try:
        b = _button(cw, _END_CALL)
        if b is not None:
            b.click_input()
            return
        cw.close()
    except Exception:
        log.warning("couldn't hang up the WhatsApp call", exc_info=True)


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


def _play_into_call(pcm24: np.ndarray, device: int):
    import sounddevice as sd
    rate = int(sd.query_devices(device)["default_samplerate"]) or 48000
    x = np.arange(0, len(pcm24), 24000 / rate)
    pcm = np.interp(x, np.arange(len(pcm24)), pcm24.astype(np.float32)).astype(np.int16)
    sd.play(pcm, rate, device=device, blocking=True)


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
    "the script by inviting them to answer. The user is always asked to approve before dialing. Returns "
    "whether they answered and what they said, which you then relay to the user.",
    {"contact": {"type": "string", "description": "Who to call: a name as the user said it, or a phone number"},
     "script": {"type": "string", "description": "Exact words to say on the call"},
     "wait_for_reply": {"type": "boolean", "description": "Listen for and transcribe their reply (default true)"}},
    ["contact", "script"],
)
async def whatsapp_call(ctx, contact: str, script: str, wait_for_reply: bool = True):
    wcfg = _wcfg(ctx)
    if not wcfg.get("enabled", True):
        raise ToolError("WhatsApp calls are turned off (whatsapp.enabled in config.yaml).")
    device = _output_device(wcfg.get("audio_device", "CABLE Input"))
    if "cable" in (await asyncio.to_thread(_default_speaker_name)).lower():
        raise ToolError("Windows' default speaker is the virtual cable, so the other person's voice would go "
                        "into the cable instead of your speakers. Set Windows' sound output back to your "
                        "speakers or headphones (Settings -> System -> Sound -> Output).")
    status = ctx.bus.status.emit

    status(f"Opening WhatsApp: {contact}…")
    target = _resolve_contact(ctx, contact)
    shown = await asyncio.to_thread(_open_chat, target)

    # Always ask, whatever safety.never_ask says: a call to the wrong person can't be undone.
    if not await ctx.confirm(f"WhatsApp voice call to {shown}, saying:\n“{script}”"):
        ctx.audit.write(tool="whatsapp_call", args={"contact": shown, "script": script}, decision="denied")
        return "The user declined the call."

    # Route Jarvis's voice into WhatsApp just for this call, then put the user's microphone back
    cable_mic = wcfg.get("whatsapp_microphone", "CABLE Output")
    previous_mic = await asyncio.to_thread(set_whatsapp_mic, cable_mic)
    try:
        await asyncio.to_thread(_open_chat, target)   # the settings page replaced the chat list
        return await _place_call(ctx, wcfg, device, shown, script, wait_for_reply)
    finally:
        if previous_mic and cable_mic.lower() not in previous_mic.lower():
            # put the user's own microphone back in the background, so the reply isn't held up
            def restore():
                try:
                    set_whatsapp_mic(previous_mic, True)
                except Exception:
                    log.exception("couldn't switch WhatsApp's microphone back to %r", previous_mic)
                    ctx.bus.notify.emit("WhatsApp", f"Please set WhatsApp's microphone back to: {previous_mic}")
            threading.Thread(target=restore, name="wa-mic-restore", daemon=True).start()


async def _place_call(ctx, wcfg, device, shown, script, wait_for_reply):
    status = ctx.bus.status.emit
    # Synthesize before dialing so there's no silence once they pick up
    code = guess_language(script, ["en", "tr"], "tr" if re.search(r"[çğıöşü]", script.lower()) else "en")
    from ..speech.tts import EdgeTTS
    pcm = await EdgeTTS(load_language(code).edge_voice, ctx.cfg.tts.get("rate", "+0%")).synthesize(script)

    main = await asyncio.to_thread(_main_window)
    call_btn = await asyncio.to_thread(_button, main, _VOICE_CALL)
    if call_btn is None:
        raise ToolError("Couldn't find WhatsApp's voice call button for this chat.")
    status(f"Calling {shown}…")
    await asyncio.to_thread(call_btn.click_input)
    ctx.audit.write(tool="whatsapp_call", args={"contact": shown, "script": script}, decision="approved")

    try:
        result, _ = await asyncio.to_thread(_wait_for_answer, main.handle, float(wcfg.get("ring_timeout_s", 45)))
        if result != "answered":
            return f"{shown} didn't answer the WhatsApp call ({result.replace('_', ' ')})."
        await asyncio.sleep(1.2)                     # "Alo?" — let them settle in
        status(f"Talking to {shown}…")
        await asyncio.to_thread(_play_into_call, pcm, device)
        if not wait_for_reply:
            await asyncio.sleep(1.0)
            return f"Called {shown} and delivered the message. Didn't wait for a reply."
        status(f"Listening to {shown}…")
        reply = await asyncio.to_thread(_record_reply, float(wcfg.get("reply_max_s", 25)))
        stt = ctx.extra.get("stt")
        text = (await asyncio.to_thread(stt.transcribe, reply)) if stt is not None and reply.size else ""
        ctx.audit.write(tool="whatsapp_call", args={"contact": shown}, decision="reply", result=text[:300])
        return f"Called {shown} and delivered the message. Their reply: “{text}”" if text else \
            f"Called {shown} and delivered the message. They didn't say anything back (or it couldn't be heard)."
    finally:
        await asyncio.to_thread(_hang_up, main.handle)
        status("")
