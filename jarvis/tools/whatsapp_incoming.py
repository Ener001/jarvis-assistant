"""Busy mode: Jarvis answers your incoming WhatsApp calls (and ordinary phone calls shown by Phone Link, see
phone_link.py), says you can't come to the phone, takes a message and tells you afterwards. You can join in or take over from the phone / tray like on Jarvis's own calls.

While busy mode is on, WhatsApp's microphone is Jarvis's virtual cable (switched once when you turn it on, so a
call can be answered at once); turning it off puts your own microphone back.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time

from . import ToolError, registry

log = logging.getLogger(__name__)

_ACCEPT = {"accept", "answer", "accept call", "answer call", "kabul et", "cevapla", "yanıtla", "aramayı kabul et"}
_DECLINE = {"decline", "reject", "decline call", "reddet", "aramayı reddet"}
_NOT_CALLER = _ACCEPT | _DECLINE | {"whatsapp", "minimize", "maximize", "close", "incoming call", "incoming voice call",
                                    "voice call", "video call", "gelen arama", "sesli arama", "görüntülü arama",
                                    "message", "mesaj", "non client input sink window", "appwindow custom title bar",
                                    "end-to-end encrypted", "uçtan uca şifreli"}


def find_incoming(main_handle: int):
    """(window, caller, names) of a ringing incoming call, or None. Small windows only (the main one is skipped)."""
    from .whatsapp import _names, _windows
    for w in _windows():
        if w.handle == main_handle:
            continue
        try:
            names = _names(w)
        except Exception:
            continue
        low = [n.lower().strip() for n in names]
        if any(n in _ACCEPT for n in low) and any(n in _DECLINE for n in low):
            caller = next((n.strip() for n in names
                           if 1 < len(n.strip()) <= 60 and n.lower().strip() not in _NOT_CALLER
                           and not any(k in n.lower() for k in ("encrypt", "şifre", "calling", "arıyor"))), "")
            return w, caller, names
    return None


def _press_named(win, names: set) -> bool:
    from .whatsapp import _find_named, _press
    b = _find_named(win, "Button", names)
    if b is None:
        return False
    _press(b)
    return True


class CallAnswerer:
    """Runs on the engine loop. busy=True: watch for incoming calls and answer them with a conversation."""

    def __init__(self, orch):
        self.orch = orch
        self.busy = False
        self._task: asyncio.Task | None = None
        self._prev_mic = ""
        self._lock = asyncio.Lock()

    @property
    def wcfg(self) -> dict:
        return self.orch.cfg.get("whatsapp") or {}

    async def set_busy(self, on: bool) -> str:
        from .whatsapp import _remember_mic, set_whatsapp_mic
        async with self._lock:
            if bool(on) == self.busy:
                return "Busy mode is already " + ("on." if on else "off.")
            cable = self.wcfg.get("whatsapp_microphone", "CABLE Output")
            if on:
                try:
                    self._prev_mic = await asyncio.to_thread(set_whatsapp_mic, cable)
                except Exception as e:              # WhatsApp not open: phone calls are still answered
                    log.info("busy mode: WhatsApp's microphone not switched (%s)", e)
                    self._prev_mic = ""
                if self._prev_mic and cable.lower() in self._prev_mic.lower():
                    self._prev_mic = str(self.wcfg.get("user_microphone") or "Default")   # stuck on the cable
                if self._prev_mic and cable.lower() not in self._prev_mic.lower():
                    _remember_mic(self._prev_mic)
                self.busy = True
                self._task = asyncio.create_task(self._watch())
                log.info("busy mode on: Jarvis answers WhatsApp calls")
            else:
                self.busy = False
                if self._task:
                    self._task.cancel()
                if self._prev_mic and cable.lower() not in self._prev_mic.lower():
                    try:
                        await asyncio.to_thread(set_whatsapp_mic, self._prev_mic, self._prev_mic.lower() != "default")
                        _remember_mic(None)
                    except Exception as e:          # noted: put back at the next start (restore_mic_after_crash)
                        log.warning("busy mode off: WhatsApp's microphone not put back yet (%s)", e)
                log.info("busy mode off")
            self.orch.bus.busy_changed.emit(self.busy)
            return "Busy mode is on: I'll answer your WhatsApp calls and take messages." if on else \
                "Busy mode is off; your own microphone is back in WhatsApp."

    async def _watch(self):
        from .whatsapp import RELAY, UI_LOCK, _main_window
        poll = float((self.wcfg.get("incoming") or {}).get("call_poll_s", 1.5))
        while self.busy:
            await asyncio.sleep(poll)
            if RELAY.active:                         # Jarvis is already on a call
                continue
            if (self.wcfg.get("incoming") or {}).get("phone_calls", True):
                from . import phone_link
                try:
                    ring = await asyncio.to_thread(phone_link.find_incoming)
                except Exception:
                    log.debug("looking for Phone Link calls failed", exc_info=True)
                    ring = None
                if ring:
                    try:
                        await self._answer_phone(*ring)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception("answering the phone call failed")
                    continue

            def look():
                if not UI_LOCK.acquire(blocking=False):
                    return None
                try:
                    return find_incoming(_main_window(5).handle)
                finally:
                    UI_LOCK.release()
            try:
                found = await asyncio.to_thread(look)
            except Exception:
                log.debug("looking for incoming calls failed", exc_info=True)
                continue
            if found:
                win, caller, names = found
                log.info("whatsapp: incoming call (%s); window: %s", caller or "unknown", " | ".join(names)[:300])
                try:
                    await self._answer(win, caller or "someone")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("answering the WhatsApp call failed")

    async def _answer(self, win, caller: str):
        from ..i18n import load_language
        from ..speech.tts import EdgeTTS
        from .whatsapp import (RELAY, UI_LOCK, PhoneMonitor, _converse, _hang_up, _main_window, _output_device,
                               _wait_for_answer)
        from .whatsapp_inbox import INBOX
        o, ctx, wcfg = self.orch, self.orch.ctx, self.wcfg
        inc = wcfg.get("incoming") or {}
        owner = (o.cfg.get("persona") or {}).get("owner_name", "") or "the owner"
        code = o.lang.stt_language if o.lang.stt_language in ("tr", "en") else "en"
        await asyncio.sleep(float(inc.get("answer_after_s", 3)))     # a moment to pick it up yourself
        main = await asyncio.to_thread(_main_window)
        from .whatsapp import _send_back, _user_window
        user_fg = _user_window()
        def accept():
            with UI_LOCK:
                return _press_named(win, _ACCEPT)
        if not await asyncio.to_thread(accept):
            log.info("incoming call: no Accept button any more (picked up or gone)")
            return
        result, cw = await asyncio.to_thread(_wait_for_answer, main.handle, 15)
        _send_back(cw, user_fg)
        if result != "answered":
            return
        ctx.bus.status.emit(f"Answering {caller}…")
        o.bus.notify.emit("WhatsApp", f"{caller} is calling; Jarvis answered. Join in or take over from the phone.")
        device = _output_device(wcfg.get("audio_device", "CABLE Input"))
        if code == "tr":
            opening = (f"Merhaba, ben {o.cfg.assistant_name}, {owner} adına cevap veriyorum. "
                       f"Kendisi şu an müsait değil. Not almamı ister misiniz?")
        else:
            opening = (f"Hello, this is {o.cfg.assistant_name}, answering for {owner}. They can't come to the "
                       f"phone right now. Can I take a message?")
        goal = (f"{owner} is busy and can't take this call. You already said so. Find out who is calling (if you don't "
                f"know), what it's about and whether it's urgent, and take a message. Say {owner} will get back to "
                f"them, without promising a time. Then say goodbye. Caller as shown by WhatsApp: {caller}.")
        monitor = PhoneMonitor.for_ctx(ctx)
        if monitor is not None:
            monitor.start()
        RELAY.begin(device, caller)
        try:
            pcm = await EdgeTTS(load_language(code).edge_voice, o.cfg.tts.get("rate", "+0%")).synthesize(opening)
            if monitor is not None:
                monitor.feed(pcm, 24000)
            from .whatsapp import _play_into_call
            await asyncio.to_thread(_play_into_call, pcm, device)
            summary = await _converse(ctx, wcfg, device, cw, caller, opening, goal, code, monitor, "")
            if RELAY.takeover and not RELAY.hangup:
                from .whatsapp import _user_has_call
                async def rejoin(heard, who="them"):
                    return await _converse(ctx, wcfg, device, cw, caller, opening, goal, code, monitor, "", heard, who)
                summary += await _user_has_call(ctx, cw, caller, rejoin=rejoin)
        finally:
            RELAY.end()
            await asyncio.to_thread(_hang_up, main.handle)
            if monitor is not None:
                monitor.clear()
                await asyncio.to_thread(monitor.stop)
            ctx.bus.status.emit("")
        outcome = summary.split("Outcome:", 1)[-1].split("\nTranscript:", 1)[0].strip()
        INBOX.append({"name": caller, "text": f"(call answered by Jarvis) {outcome}", "count": 0, "group": False,
                      "muted": False, "time": time.strftime("%H:%M")})
        ctx.audit.write(tool="busy_mode_call", args={"caller": caller}, decision="answered", result=summary[:2000])
        o.bus.notify.emit("WhatsApp call", f"{caller}: {outcome}")
        o.announce_call_note(caller, outcome)

    async def _answer_phone(self, win, caller: str):
        """A call ringing in Phone Link: let it ring a little, then answer it with Kav's voice as the microphone."""
        from ..audio import devices
        from ..i18n import load_language
        from ..speech.tts import EdgeTTS
        from . import phone_link
        from .whatsapp import RELAY, PhoneMonitor, _converse, _output_device, _play_into_call
        from .whatsapp_inbox import INBOX
        o, ctx, wcfg = self.orch, self.orch.ctx, self.wcfg
        inc = wcfg.get("incoming") or {}
        shown = caller or ("bilinmeyen numara" if o.lang.stt_language == "tr" else "unknown caller")
        log.info("phone: incoming call in Phone Link")
        o.bus.notify.emit("Phone", f"{shown} is calling; Kav answers in a moment unless you pick up.")
        await asyncio.sleep(float(inc.get("phone_answer_after_s", 6)))
        if await asyncio.to_thread(phone_link.find_incoming) is None:
            log.info("phone: the call isn't ringing any more (picked up or gone)")
            return
        owner = (o.cfg.get("persona") or {}).get("owner_name", "") or "the owner"
        code = o.lang.stt_language if o.lang.stt_language in ("tr", "en") else "en"
        swap = devices.Swap(wcfg.get("whatsapp_microphone", "CABLE Output"))
        try:
            await asyncio.to_thread(swap.__enter__)
        except Exception as e:
            log.warning("phone: can't route Kav's voice into the call (%s); not answering", e)
            return
        summary, cw = "", None
        try:
            fresh = await asyncio.to_thread(phone_link.find_incoming)
            if fresh is None or not await asyncio.to_thread(phone_link.accept, fresh[0]):
                return
            cw = await asyncio.to_thread(phone_link.call_window, 10)
            if cw is not None:
                cw.kav_alive = phone_link.alive        # whatsapp._call_alive asks this for a Phone Link window
            await asyncio.sleep(1.0)                   # Bluetooth audio settles
            ctx.bus.status.emit(f"Answering {shown}…")
            device = _output_device(wcfg.get("audio_device", "CABLE Input"))
            if code == "tr":
                opening = (f"Merhaba, ben {o.cfg.assistant_name}, {owner} adına cevap veriyorum. "
                           f"Kendisi şu an telefona gelemiyor. Not almamı ister misiniz?")
            else:
                opening = (f"Hello, this is {o.cfg.assistant_name}, answering for {owner}. They can't come to the "
                           f"phone right now. Can I take a message?")
            goal = (f"{owner} is busy and can't take this phone call. You already said so. Find out who is calling "
                    f"(if you don't know), what it's about and whether it's urgent, and take a message. Say {owner} "
                    f"will get back to them, without promising a time. Then say goodbye. Never give out personal "
                    f"details, codes or confirm anything for {owner}. Caller as shown by the phone: {shown}.")
            monitor = PhoneMonitor.for_ctx(ctx)
            if monitor is not None:
                monitor.start()
            RELAY.begin(device, shown)
            try:
                pcm = await EdgeTTS(load_language(code).edge_voice, o.cfg.tts.get("rate", "+0%")).synthesize(opening)
                if monitor is not None:
                    monitor.feed(pcm, 24000)
                await asyncio.to_thread(_play_into_call, pcm, device)
                summary = await _converse(ctx, wcfg, device, cw, shown, opening, goal, code, monitor, "")
            finally:
                taken = RELAY.takeover and not RELAY.hangup
                RELAY.end()
                if not taken:
                    await asyncio.to_thread(phone_link.hang_up, cw)
                if monitor is not None:
                    monitor.clear()
                    await asyncio.to_thread(monitor.stop)
                ctx.bus.status.emit("")
        finally:
            await asyncio.to_thread(swap.__exit__, None, None, None)
        if not summary:
            return
        outcome = summary.split("Outcome:", 1)[-1].split("\nTranscript:", 1)[0].strip()
        INBOX.append({"name": shown, "text": f"(phone call answered by Kav) {outcome}", "count": 0, "group": False,
                      "muted": False, "time": time.strftime("%H:%M")})
        ctx.audit.write(tool="busy_mode_phone_call", args={"caller": shown}, decision="answered", result=summary[:2000])
        o.bus.notify.emit("Phone call", f"{shown}: {outcome}")
        o.announce_call_note(shown, outcome)


@registry.tool(
    "busy_mode",
    "Turn busy mode on or off. While on, Jarvis answers the user's incoming WhatsApp calls and ordinary phone "
    "calls (those reach the PC through Phone Link), says they can't come to the phone, takes a message and tells "
    "them afterwards.",
    {"on": {"type": "boolean"}}, ["on"],
)
async def busy_mode(ctx, on: bool):
    ans: CallAnswerer | None = ctx.extra.get("call_answerer")
    if ans is None:
        raise ToolError("WhatsApp isn't set up (whatsapp.enabled in config.yaml).")
    return await ans.set_busy(bool(on))
