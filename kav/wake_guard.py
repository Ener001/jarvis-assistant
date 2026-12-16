"""Wake guard: a wake-up alarm that's hard to sleep through (wake_guard: in config.yaml; alarms only, not timers or
reminders).

While it rings:
- on the PC and on the phone (the phone app beeps and vibrates, whatever the ringer is set to), until it's stopped
  or `ring_minutes` pass: not ~2 minutes like a plain alarm;
- it gets louder: the tone grows, the PC volume is raised to at least `pc_volume` (put back afterwards), and Kav
  calls the owner by name every ~30 s, more urgently as time goes on;
- after `backup.after_min` minutes without being stopped, a WhatsApp message to `backup.contact`, once, only if
  `backup.agreed: true` (that person agreed to be woken up for this).

After it's stopped (Alt+Space, "Hey Kav", any command, or tapping the phone):
- at each of `checks` minutes (5 and 15) Kav asks "still up?" and listens; a spoken answer, the owner using the
  PC, or talking to Kav counts. No answer: the alarm starts again (and the checks with it);
- after the first check passes: a short morning briefing (today, weather, reminders).
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import time

log = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "ring_minutes": 30, "phone": True, "pc_volume": 70, "fire_volume": 100,
            "default_sound": "fire", "checks": [5, 15],
            "briefing": True, "backup": {"contact": "", "after_min": 20, "agreed": False}}


def settings(cfg) -> dict:
    g = dict(DEFAULTS)
    g.update({k: v for k, v in (cfg.get("wake_guard") or {}).items() if v is not None})
    b = dict(DEFAULTS["backup"])
    b.update(dict((cfg.get("wake_guard") or {}).get("backup") or {}))
    g["backup"] = b
    return g


def alarm_soon(jobs: list, hours: float = 14) -> dict | None:
    """The next alarm within `hours`, if any."""
    from datetime import datetime, timedelta
    now = datetime.now()
    soon = []
    for j in jobs:
        if j.get("kind") != "alarm":
            continue
        try:
            w = datetime.fromisoformat(str(j["when"]))
        except (KeyError, ValueError):
            continue
        if now - timedelta(minutes=2) <= w <= now + timedelta(hours=hours):
            soon.append((w, j))
    return min(soon, key=lambda x: x[0])[1] if soon else None


def keep_awake_for_alarms(orch, stop_event=None):
    """While an alarm is due within the next hours, keep Windows from going to sleep on its own (the screen may
    still turn off; closing the lid still puts it to sleep). One thread: SetThreadExecutionState is per thread."""
    import threading

    def run():
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        held = False
        while stop_event is None or not stop_event.is_set():
            try:
                sched = getattr(orch, "scheduler", None)
                want = settings(orch.cfg)["enabled"] and sched is not None and alarm_soon(sched.upcoming()) is not None
                if want != held:
                    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if want else 0))
                    held = want
                    log.info("wake guard: %s", "keeping the PC awake for the alarm" if want else "PC may sleep again")
            except Exception:
                log.debug("keep-awake check failed", exc_info=True)
            time.sleep(60)
    t = threading.Thread(target=run, name="alarm-keep-awake", daemon=True)
    t.start()
    return t


def idle_s() -> float:
    """Seconds since the last keyboard / mouse input on this PC."""
    class LII(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LII(ctypes.sizeof(LII), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return 1e9
    return (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0


def _volume_get() -> float | None:
    try:
        from .tools.everyday import _VOLUME_CS, _ps
        out = _ps("Add-Type -TypeDefinition @'\n" + _VOLUME_CS + "\n'@\n'{0}' -f [math]::Round([KavAudio]::Get()*100)")
        return float(out.splitlines()[-1]) / 100
    except Exception:
        log.debug("reading the volume failed", exc_info=True)
        return None


def _volume_set(v: float, unmute: bool = True):
    try:
        from .tools.everyday import _VOLUME_CS, _ps
        _ps("Add-Type -TypeDefinition @'\n" + _VOLUME_CS + "\n'@\n" + (
            "[KavAudio]::Mute($false)\n" if unmute else "") + f"[KavAudio]::Set({max(0.0, min(1.0, v)):.2f})")
    except Exception:
        log.debug("setting the volume failed", exc_info=True)


def fire_tone(rate: int):
    """A fire-alarm siren: a harsh tone sweeping 800 -> 2800 Hz and back (the ear is most sensitive there and
    laptop speakers are loudest), then three short shrill blasts, at full scale. ~2.4 s."""
    import numpy as np
    def sweep(f0, f1, dur):
        t = np.arange(int(rate * dur)) / rate
        f = f0 + (f1 - f0) * (t / dur)
        ph = 2 * np.pi * np.cumsum(f) / rate
        return np.tanh(3.0 * np.sin(ph)) * 0.95          # a square-ish wave: harsh and loud
    def blast(f, dur):
        t = np.arange(int(rate * dur)) / rate
        return np.tanh(3.0 * np.sin(2 * np.pi * f * t)) * 0.95
    gap = np.zeros(int(rate * 0.05))
    x = np.concatenate([sweep(800, 2800, 0.45), sweep(2800, 800, 0.45), sweep(800, 2800, 0.45),
                        sweep(2800, 800, 0.45), gap, blast(3100, 0.12), gap, blast(3100, 0.12), gap,
                        blast(3100, 0.12), gap])
    edge = int(rate * 0.004)                              # no clicks at the joins
    x[:edge] *= np.linspace(0, 1, edge)
    x[-edge:] *= np.linspace(1, 0, edge)
    return (x * 32000).astype(np.int16)


def soft_tone(rate: int):
    """A gentle alarm: two soft rising chimes. ~2 s."""
    import numpy as np
    out = []
    for f in (659, 784, 988, 1319):
        t = np.arange(int(rate * 0.35)) / rate
        env = np.minimum(1, t / 0.02) * np.exp(-t * 5)
        out.append((np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)) * env * 0.6)
    x = np.concatenate(out + [np.zeros(int(rate * 0.6))])
    return (x / np.abs(x).max() * 26000).astype(np.int16)


def lines(name: str, tr: bool) -> list[str]:
    """What Kav says while it rings, more urgent each time (the last one repeats)."""
    n = f" {name}" if name else ""
    if tr:
        return [f"Günaydın{n}, kalkma vakti.", f"Hadi{n}, uyan artık. Alarm çalıyor.",
                f"{name or 'Hey'}, kalkman lazım! Durdurmak için Hey Kav de ya da telefona dokun.",
                f"{name or 'Hey'}! Uzun zamandır çalıyorum, kalk!"]
    return [f"Good morning{n}, time to get up.", f"Come on{n}, wake up. The alarm's ringing.",
            f"{name or 'Hey'}, you need to get up! Say Hey Kav or tap your phone to stop me.",
            f"{name or 'Hey'}! I've been ringing for a long time, get up!"]


def backup_text(name: str, minutes: int, assistant: str, tr: bool) -> str:
    who = name or ("sahibim" if tr else "my owner")
    if tr:
        return (f"Merhaba, ben {who}'in asistanı {assistant}. {who} {minutes} dakikadır alarmına uyanmadı. "
                f"Müsaitsen onu arayıp uyandırabilir misin? Teşekkürler!")
    return (f"Hi, this is {assistant}, {who}'s assistant. {who} hasn't woken up to the alarm for {minutes} minutes. "
            f"Could you give them a call to wake them up? Thanks!")


def answered(text: str) -> bool:
    """A real answer, not a sleepy noise: at least two words."""
    return len([w for w in (text or "").split() if len(w) > 1]) >= 2


async def ring(orch, job: dict, stop, tone, rate: int) -> str:
    """Ring until stopped (-> "stopped") or ring_minutes pass (-> "timeout")."""
    import numpy as np
    g = settings(orch.cfg)
    tr = orch.lang.stt_language == "tr"
    name = ((orch.cfg.get("persona") or {}).get("owner_name", "") or "").strip()
    say = lines(name, tr)
    client = lambda: getattr(getattr(orch, "remote", None), "client", None)          # noqa: E731
    sound = job.get("sound") or g.get("default_sound") or "fire"
    fire = sound == "fire"
    tone = fire_tone(rate) if fire else soft_tone(rate)
    peak = float(np.abs(tone).max()) or 1.0
    want_vol = float(g["fire_volume"] if fire else g["pc_volume"]) / 100
    log.info("wake guard: %s alarm, PC volume >= %d%%", sound, want_vol * 100)
    old_vol = await asyncio.to_thread(_volume_get)
    if old_vol is not None and old_vol < want_vol:
        await asyncio.to_thread(_volume_set, want_vol)
    start, said, phone_at, backup_sent = time.monotonic(), -1, -999.0, False
    result = "timeout"
    try:
        while time.monotonic() - start < float(g["ring_minutes"]) * 60:
            if stop.is_set():
                result = "stopped"
                break
            el = time.monotonic() - start
            if g["phone"] and client() is not None and el - phone_at >= 44:      # the phone rings 45 s a time
                phone_at = el
                client().send_event(type="ring", alarm=True)
            # fire: loud at once, full after 20 s; soft: from quiet to full over ~3 min
            loud = min(1.0, 0.75 + el / 80.0) if fire else min(1.0, 0.3 + el / 250.0)
            orch.player.enqueue((tone.astype(np.float32) * (loud * 32000.0 / peak)).clip(-32767, 32767)
                                .astype(np.int16))
            await asyncio.sleep(len(tone) / rate + 0.3)
            idx = int(el // 30)
            if idx > said and not stop.is_set():
                said = idx
                orch.speaker.say(say[min(idx, len(say) - 1)])
                try:                                       # never hold the alarm up on the voice
                    await asyncio.wait_for(orch.speaker.wait_done(), 30)
                except asyncio.TimeoutError:
                    pass
            b = g["backup"]
            if (not backup_sent and b.get("agreed") is True and str(b.get("contact") or "").strip()
                    and el >= float(b.get("after_min", 20)) * 60):
                backup_sent = True
                asyncio.ensure_future(_message_backup(orch, str(b["contact"]), int(el // 60), name, tr))
            for _ in range(12):                                                    # ~1.2 s, stop at once
                if stop.is_set():
                    break
                await asyncio.sleep(0.1)
    finally:
        c = client()
        if c is not None:
            c.send_event(type="ring_stop")
        if old_vol is not None and old_vol < want_vol:
            await asyncio.to_thread(_volume_set, old_vol, False)
    log.info("wake guard: alarm %s after %.0f s", result, time.monotonic() - start)
    return result


async def _message_backup(orch, contact: str, minutes: int, name: str, tr: bool):
    """The backup person agreed (backup.agreed in config.yaml) to be messaged when the owner sleeps through."""
    from .tools.whatsapp import send_message
    text = backup_text(name, minutes, orch.cfg.assistant_name, tr)
    try:
        shown = await asyncio.to_thread(send_message, contact, text)
        log.info("wake guard: backup person messaged (%s)", shown)
        orch.audit.write(tool="wake_guard", args={"contact": shown}, decision="pre-approved in config",
                         result="backup message sent")
    except Exception as e:
        log.warning("wake guard: messaging the backup person failed: %s", e)


async def still_up(orch) -> bool:
    """Ask "still up?" and see if the owner answers (by voice, by using the PC, or by talking to Kav)."""
    from .orchestrator import State
    if orch.state != State.IDLE or idle_s() < 90:            # talking to Kav, or at the PC: awake
        return True
    tr = orch.lang.stt_language == "tr"
    name = ((orch.cfg.get("persona") or {}).get("owner_name", "") or "").strip()
    q = (f"{name + ', h' if name else 'H'}âlâ ayakta mısın? Bir şey söyle." if tr else
         f"{name + ', a' if name else 'A'}re you still up? Say something.")
    for attempt in range(2):
        await orch._say_and_wait(q)
        audio = await orch._listen(20, chime=False)
        orch.set_state(State.IDLE)
        if idle_s() < 30:
            return True
        if audio is not None:
            try:
                heard = await orch._transcribe(audio)
            except Exception:
                heard = ""
            log.info("wake guard: still-up check heard %d words", len(heard.split()))
            if answered(heard):
                await orch._say_and_wait("Süper, güne başlıyoruz." if tr else "Great, let's get the day going.")
                return True
    return False
