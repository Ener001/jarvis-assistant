"""Everyday assistant tools: timers, alarms, reminders, a stopwatch, lists (shopping, to-do), the weather,
PC controls (exact volume, brightness, lock, sleep, dark mode), playing a song, and finding the phone."""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from ..config import ROOT_DIR
from ..scheduler import parse_when
from . import ToolError, registry

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _ps(script: str, timeout: float = 20) -> str:
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, timeout=timeout, creationflags=_NOWIN)
    if r.returncode != 0 and r.stderr.strip():
        raise ToolError(r.stderr.strip().splitlines()[0][:200])
    return r.stdout.strip()


def _scheduler(ctx):
    s = ctx.extra.get("scheduler")
    if s is None:
        raise ToolError("Scheduling isn't available.")
    return s


# ---------------------------------------------------------------- timers, alarms, reminders
@registry.tool(
    "set_timer",
    "Start a countdown timer ('5 dakikalık zamanlayıcı', 'set a timer for 10 minutes', 'remind me in 20 "
    "minutes to take the pasta out'). When it ends it rings and says the label on the PC (and the phone). "
    "Several timers can run at once; list_scheduled shows the time left, cancel_scheduled stops one.",
    {"seconds": {"type": "integer", "description": "Total length in seconds (e.g. 5 minutes = 300)"},
     "label": {"type": "string", "description": "Optional: what it's for, said when it rings ('pasta')"}},
    ["seconds"])
def set_timer(ctx, seconds: int, label: str = "") -> str:
    if not 1 <= int(seconds) <= 7 * 86400:
        raise ToolError("A timer can be 1 second to 7 days.")
    when = datetime.now() + timedelta(seconds=int(seconds))
    job = _scheduler(ctx).add({"kind": "timer", "when": when.isoformat(timespec="seconds"), "label": label.strip(),
                               "length": int(seconds), "contacts": []})
    return f"Timer {job['id']} set: rings at {when:%H:%M:%S}" + (f" ({label})" if label else "") + "."


@registry.tool(
    "set_alarm",
    "Set an alarm or a reminder for a clock time. kind 'alarm' rings until the user stops it (wake-up "
    "alarms); kind 'reminder' chimes once and says the text ('remind me at 6 to call mom'). `when` is local "
    "time on the user's PC, ISO 8601 like 2026-12-11T07:00: work it out from the current date/time (a time "
    "already past today means tomorrow). repeat: none, daily, weekdays, weekends or weekly. Alarms and reminders "
    "need the PC on (not asleep) at that time; list_scheduled / cancel_scheduled manage them. For an ALARM, "
    "`sound`: 'fire' = a very loud fire-alarm siren that really wakes you, 'soft' = a gentle alarm. If the user "
    "didn't say which, ask ONE short question before setting it ('Yangın alarmı gibi sert mi olsun, yoksa normal "
    "yumuşak mı?'); 'uyandır', 'sert', 'yangın alarmı' or 'beni kesin kaldır' mean fire, 'normal' / 'yumuşak' mean "
    "soft.",
    {"kind": {"type": "string", "enum": ["alarm", "reminder"]},
     "sound": {"type": "string", "enum": ["fire", "soft"], "description": "alarms only: fire (very loud) or soft"},
     "when": {"type": "string", "description": "Local date and time, ISO 8601"},
     "label": {"type": "string", "description": "What to say (the reminder text, or the alarm's name)"},
     "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekends", "weekly"]}},
    ["kind", "when"])
def set_alarm(ctx, kind: str, when: str, label: str = "", repeat: str = "none", sound: str = "") -> str:
    try:
        dt = parse_when(when)
    except ValueError as e:
        raise ToolError(str(e))
    if dt <= datetime.now():
        if repeat in ("", "none") and datetime.now() - dt > timedelta(minutes=1):
            raise ToolError(f"{dt:%Y-%m-%d %H:%M} is already past. Use a future time (tomorrow?).")
        dt = max(dt, datetime.now() + timedelta(seconds=5))
    sound = sound if sound in ("fire", "soft") else ""
    job = _scheduler(ctx).add({"kind": kind, "when": dt.isoformat(timespec="minutes"), "label": label.strip(),
                               "repeat": repeat or "none", "contacts": [], **({"sound": sound} if sound and
                                                                              kind == "alarm" else {})})
    rep = "" if repeat in ("", "none") else f", repeats {repeat}"
    snd = {"fire": ", sound: loud fire alarm", "soft": ", sound: soft"}.get(job.get("sound", ""), "")
    if kind == "alarm":
        snd += (". Kav keeps the PC from sleeping until then (the screen may turn off); tell the user to keep it "
                "plugged in and not to close the lid, which still puts it to sleep")
    return f"{kind.capitalize()} {job['id']} set for {dt:%A %Y-%m-%d %H:%M}{rep}{snd}" + (f": {label}" if label else "") + "."


_watch = {"start": None, "laps": [], "stopped_at": None}


@registry.tool("stopwatch", "A stopwatch: start, lap, stop, reset, or read the time.",
               {"action": {"type": "string", "enum": ["start", "lap", "stop", "read", "reset"]}}, ["action"])
def stopwatch(ctx, action: str) -> str:
    def fmt(s):
        return f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"
    now = time.monotonic()
    w = _watch
    if action == "start":
        if w["start"] is not None and w["stopped_at"] is not None:      # resume
            w["start"] += now - w["stopped_at"]
            w["stopped_at"] = None
            return "Stopwatch resumed."
        w.update(start=now, laps=[], stopped_at=None)
        return "Stopwatch started."
    if action == "reset":
        w.update(start=None, laps=[], stopped_at=None)
        return "Stopwatch reset."
    if w["start"] is None:
        return "The stopwatch isn't running."
    elapsed = (w["stopped_at"] or now) - w["start"]
    if action == "lap":
        w["laps"].append(elapsed)
        return f"Lap {len(w['laps'])}: {fmt(elapsed)}"
    if action == "stop":
        w["stopped_at"] = now
    laps = "".join(f"\nlap {i}: {fmt(t)}" for i, t in enumerate(w["laps"], 1))
    return ("Stopped at " if action == "stop" else "") + fmt(elapsed) + laps


# ---------------------------------------------------------------- lists
_LISTS = ROOT_DIR / "data" / "lists.json"
_lists_lock = threading.Lock()


def _load_lists() -> dict:
    try:
        return json.loads(_LISTS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


@registry.tool(
    "lists",
    "The user's lists, kept on this PC: shopping list, to-do list, packing list, anything ('add milk to the "
    "shopping list', 'what's on my to-do list', 'I bought the eggs'). list_name in the user's words, e.g. "
    "'alışveriş', 'yapılacaklar'.",
    {"action": {"type": "string", "enum": ["add", "remove", "show", "clear", "all_lists"]},
     "list_name": {"type": "string"},
     "items": {"type": "array", "items": {"type": "string"}, "description": "For add / remove"}},
    ["action"])
def lists(ctx, action: str, list_name: str = "", items: list | None = None) -> str:
    items = [str(i).strip() for i in (items or []) if str(i).strip()]
    with _lists_lock:
        data = _load_lists()
        if action == "all_lists":
            return "\n".join(f"- {k} ({len(v)} items)" for k, v in data.items()) or "No lists yet."
        key = next((k for k in data if k.casefold() == list_name.strip().casefold()), list_name.strip() or "list")
        cur = data.get(key, [])
        if action == "add":
            cur += [i for i in items if i.casefold() not in {c.casefold() for c in cur}]
        elif action == "remove":
            gone = {i.casefold() for i in items}
            cur = [c for c in cur if c.casefold() not in gone and not any(g in c.casefold() for g in gone)]
        elif action == "clear":
            cur = []
        if action != "show":
            if cur:
                data[key] = cur
            else:
                data.pop(key, None)
            _LISTS.parent.mkdir(exist_ok=True)
            _LISTS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"{key}: " + (", ".join(cur) if cur else "(empty)")


# ---------------------------------------------------------------- weather
_CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
          51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
          61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
          71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "rain showers",
          81: "rain showers", 82: "violent rain showers", 85: "snow showers", 86: "heavy snow showers",
          95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail"}


def _get(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "kav-voice-assistant/1.0"}),
                                timeout=10) as r:
        return json.load(r)


@registry.tool(
    "weather",
    "Weather now and the forecast (up to 14 days, or hour by hour for today/tomorrow) for a place, or where "
    "the user is when no place is given. Use for 'hava nasıl', 'will it rain tomorrow', 'şemsiye alayım mı'.",
    {"place": {"type": "string", "description": "City / place; empty = where the user is"},
     "days": {"type": "integer", "description": "Days of forecast, 1-14 (default 3)"},
     "hourly": {"type": "boolean", "description": "Hour by hour for the next 24 hours"}})
def weather(ctx, place: str = "", days: int = 3, hourly: bool = False) -> str:
    lang = "tr" if str(ctx.cfg.get("language_mode", "tr")) == "tr" else "en"
    name = place.strip()
    if name:
        g = _get("https://geocoding-api.open-meteo.com/v1/search?" +
                 urllib.parse.urlencode({"name": name, "count": 1, "language": lang})).get("results") or []
        if not g:
            raise ToolError(f"Couldn't find a place called {name!r}.")
        lat, lon = g[0]["latitude"], g[0]["longitude"]
        name = ", ".join(x for x in (g[0].get("name"), g[0].get("admin1"), g[0].get("country")) if x)
    else:
        from .. import location
        fix = location.phone_fix(wait_s=4) or location.pc_fix()
        if "lat" not in (fix or {}):
            city = str((ctx.cfg.get("hud") or {}).get("city") or "")
            if not city:
                raise ToolError("I don't know where you are: no location and no hud.city in config. Name a place.")
            return weather(ctx, city, days, hourly)
        lat, lon = round(fix["lat"], 2), round(fix["lon"], 2)       # ~1 km is plenty for weather
        name = "your location"
    days = max(1, min(int(days or 3), 14))
    q = {"latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": max(days, 2),
         "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m,precipitation",
         "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                  "precipitation_sum,wind_speed_10m_max,sunrise,sunset,uv_index_max"}
    if hourly:
        q["hourly"] = "temperature_2m,precipitation_probability,weather_code"
    d = _get("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q))
    c = d["current"]
    out = [f"Weather for {name}:",
           f"Now: {c['temperature_2m']:.0f}°C (feels {c['apparent_temperature']:.0f}°C), "
           f"{_CODES.get(c['weather_code'], '?')}, wind {c['wind_speed_10m']:.0f} km/h, humidity "
           f"{c['relative_humidity_2m']}%" + (f", precipitation {c['precipitation']} mm" if c.get("precipitation") else "")]
    dd = d["daily"]
    for i in range(days):
        out.append(f"{dd['time'][i]}: {dd['temperature_2m_min'][i]:.0f}–{dd['temperature_2m_max'][i]:.0f}°C, "
                   f"{_CODES.get(dd['weather_code'][i], '?')}, rain chance {dd['precipitation_probability_max'][i]}%"
                   f" ({dd['precipitation_sum'][i]} mm), wind up to {dd['wind_speed_10m_max'][i]:.0f} km/h, "
                   f"UV {dd['uv_index_max'][i]}, sun {dd['sunrise'][i][-5:]}–{dd['sunset'][i][-5:]}")
    if hourly:
        h = d["hourly"]
        start = next((i for i, t in enumerate(h["time"]) if t >= c["time"][:13]), 0)
        out.append("Next hours: " + "; ".join(
            f"{h['time'][i][-5:]} {h['temperature_2m'][i]:.0f}°C {h['precipitation_probability'][i]}%"
            for i in range(start, min(start + 24, len(h["time"])), 2)))
    return "\n".join(out)


# ---------------------------------------------------------------- PC controls
_VOLUME_CS = r"""
using System; using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume { int f(); int g(); int h(); int i();
  int SetMasterVolumeLevelScalar(float fLevel, Guid pguidEventContext); int j();
  int GetMasterVolumeLevelScalar(out float pfLevel); int k(); int l(); int m(); int n();
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid pguidEventContext);
  int GetMute(out bool pbMute); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid id, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
public class KavAudio {
  static IAudioEndpointVolume Vol() {
    var e = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator; IMMDevice dev = null;
    Marshal.ThrowExceptionForHR(e.GetDefaultAudioEndpoint(0, 1, out dev));
    Guid iid = typeof(IAudioEndpointVolume).GUID; object o;
    Marshal.ThrowExceptionForHR(dev.Activate(ref iid, 23, IntPtr.Zero, out o)); return o as IAudioEndpointVolume; }
  public static float Get() { float v; Marshal.ThrowExceptionForHR(Vol().GetMasterVolumeLevelScalar(out v)); return v; }
  public static void Set(float v) { Marshal.ThrowExceptionForHR(Vol().SetMasterVolumeLevelScalar(v, Guid.Empty)); }
  public static bool Muted() { bool m; Marshal.ThrowExceptionForHR(Vol().GetMute(out m)); return m; }
  public static void Mute(bool m) { Marshal.ThrowExceptionForHR(Vol().SetMute(m, Guid.Empty)); }
}
"""


def _volume(cmd: str) -> str:
    script = "Add-Type -TypeDefinition @'\n" + _VOLUME_CS + "\n'@\n" + cmd + \
             "\n'{0}|{1}' -f [math]::Round([KavAudio]::Get()*100), [KavAudio]::Muted()"
    v, m = _ps(script).splitlines()[-1].split("|")
    return f"Volume {v}%" + (" (muted)" if m == "True" else "")


def _pc_risk(args, ctx):
    # asked first, unless the user turned approvals off (safety.never_ask)
    return "confirm" if args.get("action") in ("shutdown", "restart", "sleep") else "allow"


@registry.tool(
    "pc_control",
    "Control this PC: volume to an exact level / up / down / mute / unmute / read; screen brightness "
    "(laptop screens); lock the screen; sleep; shut down or restart (30 s delay, 'cancel_shutdown' stops it); "
    "dark or light mode.",
    {"action": {"type": "string", "enum": ["volume_set", "volume_up", "volume_down", "mute", "unmute", "volume_read",
                                           "brightness_set", "brightness_read", "lock", "sleep", "shutdown",
                                           "restart", "cancel_shutdown", "dark_mode", "light_mode"]},
     "level": {"type": "integer", "description": "0-100 for volume_set / brightness_set; step for up/down "
                                                 "(default 10)"}},
    ["action"], risk=_pc_risk,
    describe=lambda a: {"shutdown": "Shut down the PC in 30 seconds", "restart": "Restart the PC in 30 seconds",
                        "sleep": "Put the PC to sleep (I stop listening until it wakes)"}.get(a.get("action"), ""))
def pc_control(ctx, action: str, level: int | None = None) -> str:
    if action.startswith("volume") or action in ("mute", "unmute"):
        step = (level or 10) / 100
        cmd = {"volume_set": f"[KavAudio]::Set({max(0, min(int(level if level is not None else 50), 100)) / 100})",
               "volume_up": f"[KavAudio]::Mute($false); [KavAudio]::Set([math]::Min(1, [KavAudio]::Get() + {step}))",
               "volume_down": f"[KavAudio]::Set([math]::Max(0, [KavAudio]::Get() - {step}))",
               "mute": "[KavAudio]::Mute($true)", "unmute": "[KavAudio]::Mute($false)", "volume_read": ""}[action]
        if action == "volume_set":
            cmd += "; [KavAudio]::Mute($false)"
        return _volume(cmd)
    if action in ("brightness_set", "brightness_read"):
        if action == "brightness_set":
            lv = max(0, min(int(level if level is not None else 70), 100))
            _ps(f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -EA Stop)."
                f"WmiSetBrightness(1, {lv}) | Out-Null")
        try:
            cur = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -EA Stop).CurrentBrightness")
        except ToolError:
            return "This screen's brightness can't be set from Windows (external monitors use their own buttons)."
        return f"Brightness {cur.splitlines()[0] if cur else '?'}%"
    if action == "lock":
        subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"], creationflags=_NOWIN)
        return "Screen locked."
    if action == "sleep":
        threading.Timer(3, lambda: subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                                                    creationflags=_NOWIN)).start()
        return "Going to sleep in 3 seconds."
    if action in ("shutdown", "restart"):
        subprocess.run(["shutdown", "/s" if action == "shutdown" else "/r", "/t", "30"], creationflags=_NOWIN)
        return f"The PC will {'shut down' if action == 'shutdown' else 'restart'} in 30 seconds (say 'cancel' to stop it)."
    if action == "cancel_shutdown":
        r = subprocess.run(["shutdown", "/a"], capture_output=True, text=True, creationflags=_NOWIN)
        return "Shutdown cancelled." if r.returncode == 0 else "No shutdown was pending."
    if action in ("dark_mode", "light_mode"):
        v = 0 if action == "dark_mode" else 1
        key = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        _ps(f"Set-ItemProperty -Path '{key}' -Name AppsUseLightTheme -Value {v}; "
            f"Set-ItemProperty -Path '{key}' -Name SystemUsesLightTheme -Value {v}")
        return f"{'Dark' if v == 0 else 'Light'} mode on."
    raise ToolError(f"Unknown action {action}")


# ---------------------------------------------------------------- music
@registry.tool(
    "play_music",
    "Play music on this PC: a song, artist, album or playlist ('çal Tarkan Şımarık', 'play some lo-fi', "
    "'rahatlatıcı bir şey çal', a Spotify / YouTube link). For a mood or genre, pick a fitting playlist query "
    "yourself (kind 'playlist', e.g. 'chill lofi'). Uses Spotify when it's installed (starts it right away), "
    "otherwise the top YouTube result in the browser. music_control pauses / skips / tells what's playing.",
    {"query": {"type": "string", "description": "What to play, or a Spotify / YouTube link"},
     "kind": {"type": "string", "enum": ["track", "album", "artist", "playlist"],
              "description": "Spotify: what to look for (default track)"},
     "app": {"type": "string", "enum": ["auto", "youtube", "spotify"]}},
    ["query"])
def play_music(ctx, query: str, kind: str = "track", app: str = "auto") -> str:
    import os
    import re
    from .. import media
    q = query.strip()
    if not q:
        raise ToolError("What should I play?")
    want_spotify = app == "spotify" or q.startswith("https://open.spotify.com/") or (
        app == "auto" and not q.startswith(("https://www.youtube.com/", "https://youtu.be/")) and media.spotify_installed())
    if want_spotify:
        m = re.match(r"https://open\.spotify\.com/(?:intl-[a-z]+/)?(track|album|artist|playlist)/([A-Za-z0-9]{22})", q)
        found = (f"spotify:{m.group(1)}:{m.group(2)}", q) if m else media.find_spotify(q, kind or "track")
        if found:
            uri, title = found
            ok = media.play_spotify(uri)
            return (f"Playing on Spotify: {title}" if ok else
                    f"Opened {title} in Spotify, but it didn't report playing (is Spotify signed in?).")
        if app == "spotify":
            os.startfile("spotify:search:" + urllib.parse.quote(q))
            return f"Couldn't find {q!r} directly; opened Spotify's search for it (the user picks, or try other words)."
    url = q if q.startswith(("https://www.youtube.com/", "https://youtu.be/", "https://music.youtube.com/")) else None
    title = q
    if url is None:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True, "extract_flat": True, "noplaylist": True}) as y:
            info = y.extract_info(f"ytsearch1:{q}", download=False)
        entries = info.get("entries") or []
        if not entries:
            raise ToolError(f"Nothing found on YouTube for {q!r}.")
        url, title = f"https://www.youtube.com/watch?v={entries[0]['id']}", entries[0].get("title") or q
    os.startfile(url)
    return f"Playing on YouTube: {title}"


@registry.tool(
    "music_control",
    "What's playing on this PC and controlling it (Spotify, YouTube in the browser, any player): 'status' = "
    "title, artist, app, position; play, pause, toggle, next, previous; 'seek' to `seconds`; 'restart' the song. "
    "app = optional part of the app name ('spotify', 'chrome') when several play. Volume: pc_control / media_control.",
    {"action": {"type": "string", "enum": ["status", "play", "pause", "toggle", "next", "previous", "seek", "restart"]},
     "app": {"type": "string"},
     "seconds": {"type": "number"}},
    ["action"])
def music_control(ctx, action: str, app: str = "", seconds: float = 0) -> str:
    from .. import media
    def fmt(x):
        return f"{int(x // 60)}:{int(x % 60):02d}"
    if action == "status":
        ss = media.sessions()
        if not ss:
            return "Nothing is playing (no media apps open)."
        out = []
        for x in ss[:4]:
            appname = (x.get("app") or "?").split("!")[0].replace(".exe", "")
            pos = f" {fmt(x['pos'])}/{fmt(x['len'])}" if x.get("len") else ""
            out.append(f"- {appname}: {x.get('title') or '?'}" + (f" – {x['artist']}" if x.get("artist") else "")
                       + f" [{x.get('status')}{pos}]")
        return "\n".join(out)
    if action == "restart":
        action, seconds = "seek", 0
    ok = media.control(action, app, seconds if action == "seek" else None)
    if not ok:
        if action in ("toggle", "next", "previous"):          # some players only listen to media keys
            import pyautogui
            pyautogui.press({"toggle": "playpause", "next": "nexttrack", "previous": "prevtrack"}[action])
            return f"{action} (media key)"
        return "No player accepted that (nothing playing?)."
    if action in ("next", "previous"):
        import time
        time.sleep(1.2)
        np_ = media.now_playing()
        if np_:
            return f"Now: {np_.get('title')}" + (f" – {np_['artist']}" if np_.get("artist") else "")
    return f"{action}: done"


# ---------------------------------------------------------------- the phone
@registry.tool(
    "find_my_phone",
    "Make the user's phone ring loudly to find it. Works while the phone app (Kav's web page on the phone) is "
    "open or in the background; otherwise say so and suggest Google's Find My Device.",
    {})
def find_my_phone(ctx) -> str:
    from .. import location
    server = ctx.extra.get("remote")
    client = getattr(server, "client", None) if server else None
    if client is None:
        return ("The phone app isn't connected, so I can't ring it. Use https://www.google.com/android/find "
                "(Android) or https://www.icloud.com/find (iPhone).")
    client.send_event(type="ring")
    fix = location.phone_fix(max_age_s=1800, wait_s=4)
    where = f" Its last location: https://www.google.com/maps?q={fix['lat']:.5f},{fix['lon']:.5f}" if fix else ""
    return "Ringing the phone now (tap the screen to stop)." + where
