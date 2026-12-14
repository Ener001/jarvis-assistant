"""Focus mode: work blocks with breaks (25 + 5 by default), Kav keeps quiet meanwhile, and nudges you when a
distracting app or site (YouTube, Instagram, games...) is in front. "strict" also minimizes it. At the end: how
long you focused, how often you drifted off, and where your time went.

Nothing is blocked system-wide (no hosts file, no settings changed): Kav only looks at the window in front.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

GAMES = ("league of legends", "valorant", "fortnite", "counter-strike", "roblox", "minecraft")   # never minimized
DISTRACTIONS = ["youtube", "instagram", "tiktok", "twitter", " / x", "x.com", "reddit", "facebook", "netflix",
                "twitch", "disney+", "prime video", "9gag", "steam", "epic games", "roblox", "minecraft",
                "league of legends", "valorant", "fortnite", "counter-strike", "discord"]

NICE = {"youtube": "YouTube", "tiktok": "TikTok", " / x": "X", "x.com": "X", "9gag": "9GAG", "disney+": "Disney+",
        "league of legends": "League of Legends", "counter-strike": "Counter-Strike"}

say = None          # set by the orchestrator: say(text) speaks (or queues) a short note
notify = None       # notify(title, text): HUD / phone


@dataclass
class Session:
    work_min: int = 25
    break_min: int = 5
    total_min: int = 50
    strict: bool = False
    goal: str = ""
    started: float = field(default_factory=time.time)
    phase: str = "work"                 # work | break
    phase_end: float = 0.0
    focused_s: float = 0.0
    drifts: int = 0
    apps: dict = field(default_factory=dict)     # app / site -> seconds in front while working
    drift_log: list = field(default_factory=list)
    messages_held: int = 0

    def left_s(self) -> float:
        return max(0.0, self.started + self.total_min * 60 - time.time())


_lock = threading.Lock()
_cur: Session | None = None
_last_summary = ""
_extra: list[str] = []


def configure(cfg):
    global _extra
    _extra = [str(x).lower() for x in ((cfg.get("focus") or {}).get("distractions") or [])]


def active() -> Session | None:
    return _cur


def _fg() -> tuple[int, str, str]:
    import psutil
    import win32gui
    import win32process
    hwnd = win32gui.GetForegroundWindow()
    title = win32gui.GetWindowText(hwnd) or ""
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc = psutil.Process(pid).name().lower().removesuffix(".exe")
    except Exception:
        proc = ""
    return hwnd, title, proc


def _label(title: str, proc: str) -> str:
    """'YouTube' for a browser tab, else the app."""
    low = title.lower()
    for d in DISTRACTIONS + _extra:
        if d.strip(" /") and d in low:
            return NICE.get(d, d.strip(" /").title())
    if proc in ("chrome", "msedge", "firefox", "brave", "opera"):
        return title.rsplit(" - ", 1)[0][-40:] or proc
    return proc or title[:40]


def _is_distraction(title: str, proc: str) -> bool:
    low, p = title.lower(), proc.lower()
    return any(d in low or d.strip(" /") == p for d in DISTRACTIONS + _extra if d.strip(" /"))


def start(minutes: int = 50, work_min: int = 25, break_min: int = 5, strict: bool = False, goal: str = "",
          tr: bool = True) -> Session:
    global _cur
    with _lock:
        s = Session(work_min=max(5, int(work_min)), break_min=max(0, int(break_min)),
                    total_min=max(5, int(minutes)), strict=bool(strict), goal=goal.strip())
        s.phase_end = time.time() + min(s.work_min, s.total_min) * 60
        _cur = s
    threading.Thread(target=_run, args=(s, tr), name="focus", daemon=True).start()
    log.info("focus mode: %d min (%d+%d), strict=%s", s.total_min, s.work_min, s.break_min, s.strict)
    return s


def stop(tr: bool = True) -> str:
    global _cur
    with _lock:
        s, _cur = _cur, None
    return summary(s, tr) if s else ""


def summary(s: Session, tr: bool = True) -> str:
    global _last_summary
    mins = int(s.focused_s // 60)
    top = sorted(s.apps.items(), key=lambda kv: -kv[1])[:4]
    where = ", ".join(f"{k} {int(v // 60)} dk" if tr else f"{k} {int(v // 60)} min" for k, v in top if v >= 60)
    if tr:
        txt = f"{mins} dakika odaklandın" + (f", {s.drifts} kez dağıldın" if s.drifts else ", hiç dağılmadın") + "."
        if where:
            txt += f" Zamanın en çok: {where}."
        if s.messages_held:
            txt += f" Odaktayken {s.messages_held} WhatsApp mesajı geldi."
    else:
        txt = f"You focused for {mins} minutes" + (f" and drifted off {s.drifts} times" if s.drifts else ", no drifting") + "."
        if where:
            txt += f" Most time: {where}."
        if s.messages_held:
            txt += f" {s.messages_held} WhatsApp messages came in meanwhile."
    _last_summary = txt
    return txt


def status(tr: bool = True) -> str:
    s = _cur
    if s is None:
        return (("Odak modu kapalı." if tr else "Focus mode is off.") +
                ((" Son oturum: " if tr else " Last session: ") + _last_summary if _last_summary else ""))
    left = s.phase_end - time.time()
    ph = ("çalışma" if s.phase == "work" else "mola") if tr else s.phase
    return (f"Odak modu açık: {ph}, bu bölümde {int(left // 60)} dk {int(left % 60)} sn, toplam {int(s.left_s() // 60)} dk "
            f"kaldı; şimdiye kadar {int(s.focused_s // 60)} dk odak, {s.drifts} dağılma." if tr else
            f"Focus mode on: {ph}, {int(left // 60)}:{int(left % 60):02d} left in this block, {int(s.left_s() // 60)} min "
            f"in all; {int(s.focused_s // 60)} min focused so far, {s.drifts} drifts.")


def hud_row(tr: bool = True) -> dict | None:
    s = _cur
    if s is None:
        return None
    left = max(0.0, s.phase_end - time.time())
    length = (s.work_min if s.phase == "work" else s.break_min) * 60 or 1
    title = ("Odak" if s.phase == "work" else "Mola") if tr else ("Focus" if s.phase == "work" else "Break")
    return {"icon": "◎" if s.phase == "work" else "☕", "title": title + (f" – {s.goal}" if s.goal else ""),
            "right": f"{int(left // 60)}:{int(left % 60):02d}",
            "sub": (f"{int(s.focused_s // 60)} dk odak · {s.drifts} dağılma" if tr else
                    f"{int(s.focused_s // 60)} min focused · {s.drifts} drifts"),
            "progress": 1 - left / length, "color": "#2bffb8" if s.phase == "work" else "#ffb02e", "live": left < 60}


def _say(text: str):
    try:
        if say:
            say(text)
    except Exception:
        log.debug("focus say failed", exc_info=True)


def _run(s: Session, tr: bool):
    global _cur
    last = time.time()
    drift_since = 0.0
    nudged = 0.0
    while _cur is s:
        time.sleep(2)
        now = time.time()
        dt, last = now - last, now
        if s.left_s() <= 0:
            with _lock:
                if _cur is s:
                    _cur = None
            _say(("Odak oturumu bitti. " if tr else "Focus session done. ") + summary(s, tr))
            return
        if now >= s.phase_end:                       # switch work <-> break
            if s.phase == "work" and s.break_min > 0:
                s.phase = "break"
                s.phase_end = now + min(s.break_min * 60, s.left_s())
                _say((f"Mola zamanı: {s.break_min} dakika. Kalk, biraz su iç." if tr else
                      f"Break time: {s.break_min} minutes. Stand up, have some water.") +
                     ((f" Bu arada {s.messages_held} WhatsApp mesajı geldi." if tr else
                       f" {s.messages_held} WhatsApp messages came in.") if s.messages_held else ""))
            else:
                s.phase = "work"
                s.phase_end = now + min(s.work_min * 60, s.left_s())
                _say("Mola bitti, tekrar odak." if tr else "Break's over, back to focus.")
            continue
        if s.phase != "work":
            continue
        try:
            hwnd, title, proc = _fg()
        except Exception:
            continue
        name = _label(title, proc)
        s.apps[name] = s.apps.get(name, 0.0) + dt
        if _is_distraction(title, proc):
            if not drift_since:
                drift_since = now
            elif now - drift_since > 10 and now - nudged > 120:      # 10 s on it: a nudge, at most every 2 min
                nudged = now
                s.drifts += 1
                s.drift_log.append((time.strftime("%H:%M"), name))
                left = int(s.left_s() // 60)
                # a game is only reminded about, never minimized (no fiddling with a game's window)
                game = any(g in name.lower() for g in GAMES)
                _say((f"{name}? Odak modundasın, {left} dakika kaldı." if tr else
                      f"{name}? You're in focus mode, {left} minutes to go.") +
                     ((" Kapatıyorum." if tr else " Minimizing it.") if s.strict and not game else ""))
                if s.strict and not game:
                    try:
                        import win32con
                        import win32gui
                        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
                    except Exception:
                        pass
        else:
            drift_since = 0.0
            s.focused_s += dt
