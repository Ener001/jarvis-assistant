"""What's playing on this PC and controlling it, through Windows' media sessions (Spotify, browsers, media players):
title, artist, app, playing/paused, position. Plus finding a song, album, artist or playlist on Spotify so it can be
started directly (a web search for its open.spotify.com link: no Spotify account or API key needed)."""
from __future__ import annotations

import html
import json
import logging
import re
import subprocess
import threading
import time
import urllib.parse

log = logging.getLogger(__name__)
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_HEAD = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $null = $t.Wait(5000); $t.Result }
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$cur = $mgr.GetCurrentSession()
"""

# Players set the position only now and then (Chrome: when a video starts, pauses or is skipped), with the time they set
# it: while it plays, the time since then is added. Otherwise the counter jumps back to 0:00 at every read.
_POS = r"""
function PosNow($status, $rate, $pos, $len, $updated) {
  if ($status -eq 'Playing') {
    $age = ([DateTimeOffset]::UtcNow - $updated).TotalSeconds
    if ($age -gt 0 -and $age -lt 86400) { $pos += $age * $(if ($rate) { $rate } else { 1 }) }
  }
  if ($len -gt 0 -and $pos -gt $len) { $pos = $len }
  [int][Math]::Floor($pos)
}
"""

_LIST = _HEAD + _POS + r"""
$out = @()
foreach ($s in $mgr.GetSessions()) {
  $p = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
  $i = $s.GetPlaybackInfo(); $tl = $s.GetTimelineProperties()
  $out += [pscustomobject]@{app=$s.SourceAppUserModelId; title=$p.Title; artist=$p.Artist; album=$p.AlbumTitle;
    status=[string]$i.PlaybackStatus; pos=(PosNow ([string]$i.PlaybackStatus) $i.PlaybackRate $tl.Position.TotalSeconds $tl.EndTime.TotalSeconds $tl.LastUpdatedTime); len=[int]$tl.EndTime.TotalSeconds;
    current=($cur -ne $null -and $s.SourceAppUserModelId -eq $cur.SourceAppUserModelId)}
}
ConvertTo-Json -Compress -InputObject @($out)
"""

_CONTROL = _HEAD + r"""
$s = $cur
if ($env:KAV_APP) { $s = $mgr.GetSessions() | ? { $_.SourceAppUserModelId -like "*$($env:KAV_APP)*" } | Select-Object -First 1 }
if ($s -eq $null) { 'none' } else {
  $ok = switch ($env:KAV_ACT) {
    'play' { Await ($s.TryPlayAsync()) ([bool]) }
    'pause' { Await ($s.TryPauseAsync()) ([bool]) }
    'toggle' { Await ($s.TryTogglePlayPauseAsync()) ([bool]) }
    'next' { Await ($s.TrySkipNextAsync()) ([bool]) }
    'previous' { Await ($s.TrySkipPreviousAsync()) ([bool]) }
    'seek' { Await ($s.TryChangePlaybackPositionAsync([long]$env:KAV_POS * 10000000)) ([bool]) }
  }
  [string]$ok
}
"""


def _ps(script: str, env: dict | None = None, timeout: float = 10) -> str:
    import os
    e = dict(os.environ, **(env or {}))
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                        script], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=_NOWIN, env=e)
    return r.stdout.strip()


_cache: tuple[float, list] = (0.0, [])
_cache_lock = threading.Lock()


def sessions(max_age: float = 0.0) -> list[dict]:
    """All media sessions, the current one first. max_age > 0 allows a cached answer that old (seconds)."""
    global _cache
    with _cache_lock:
        if max_age and time.monotonic() - _cache[0] < max_age:
            return _cache[1]
    try:
        out = _ps(_LIST)
        data = json.loads(out.splitlines()[-1]) if out else []
        data = data if isinstance(data, list) else [data]
    except Exception as e:
        log.debug("media sessions unavailable: %s", e)
        data = []
    data.sort(key=lambda s: (not s.get("current"), s.get("status") != "Playing"))
    with _cache_lock:
        _cache = (time.monotonic(), data)
    return data


def now_playing(max_age: float = 0.0) -> dict | None:
    """The session that's playing (or the current one), or None."""
    ss = sessions(max_age)
    playing = [s for s in ss if s.get("status") == "Playing"]
    return (playing or ss or [None])[0]


def control(action: str, app: str = "", position: float | None = None) -> bool:
    env = {"KAV_ACT": action, "KAV_APP": app or ""}
    if position is not None:
        env["KAV_POS"] = str(int(position))
    res = _ps(_CONTROL, env)
    global _cache
    _cache = (0.0, [])
    return res.strip().lower() == "true"


# ---------------------------------------------------------------- Spotify
def spotify_installed() -> bool:
    import winreg
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\spotify").Close()
        return True
    except OSError:
        try:
            winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "spotify").Close()
            return True
        except OSError:
            return False


def find_spotify(query: str, kind: str = "track") -> tuple[str, str] | None:
    """(spotify URI, title) for the best web-search match, or None."""
    import httpx
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(f"site:open.spotify.com/{kind} {query}")
    try:
        r = httpx.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=10,
                      follow_redirects=True)
        ids = re.findall(rf"open\.spotify\.com(?:/intl-[a-z]+)?/{kind}/([A-Za-z0-9]{{22}})",
                         urllib.parse.unquote(r.text))
    except Exception as e:
        log.info("spotify lookup failed: %s", e)
        return None
    if not ids:
        return None
    sid = ids[0]
    title = query
    try:
        page = httpx.get(f"https://open.spotify.com/{kind}/{sid}", timeout=8, follow_redirects=True,
                         headers={"User-Agent": "Mozilla/5.0"}).text
        m = re.search(r'<meta property="og:title" content="([^"]+)"', page)
        d = re.search(r'<meta property="og:description" content="([^"]+)"', page)
        if m:
            title = html.unescape(m.group(1))
            if d and kind == "track":
                title += " – " + html.unescape(d.group(1)).split("·")[0].strip()
    except Exception:
        pass
    return f"spotify:{kind}:{sid}", title


def play_spotify(uri: str, wait_s: float = 6.0) -> bool:
    """Open a Spotify URI and make sure it plays. True when Spotify reports playing."""
    import os
    os.startfile(uri)
    deadline = time.monotonic() + wait_s
    pressed = False
    while time.monotonic() < deadline:
        time.sleep(1.0)
        s = next((x for x in sessions() if "spotify" in (x.get("app") or "").lower()), None)
        if s and s.get("status") == "Playing":
            return True
        if s and not pressed and time.monotonic() > deadline - wait_s + 2.5:
            control("play", "Spotify")             # opened on the page but not started
            pressed = True
    return False


# ---------------------------------------------------------------- a background reader for the HUD / hand menu
_want_until = 0.0
_poller: threading.Thread | None = None


def want(seconds: float = 6.0):
    """Keep `latest()` fresh for the next few seconds (a thread reads the sessions every ~2.5 s)."""
    global _want_until, _poller
    _want_until = max(_want_until, time.monotonic() + seconds)
    if _poller is None or not _poller.is_alive():
        _poller = threading.Thread(target=_poll, name="media-poll", daemon=True)
        _poller.start()


_bridge = None                        # Kav's browser extension (set by the orchestrator): which tabs play sound
_loop = None
_tabs: tuple[float, list] = (0.0, [])


def set_browser(bridge, loop):
    global _bridge, _loop
    _bridge, _loop = bridge, loop


def _read_tabs():
    """Chrome tells Windows about one media session only, however many tabs play: the extension lists them all."""
    global _tabs
    if _bridge is None or _loop is None or not getattr(_bridge, "connected", False):
        _tabs = (0.0, [])
        return
    try:
        import asyncio
        got = asyncio.run_coroutine_threadsafe(_bridge.request("tabs", timeout=3), _loop).result(4)
        _tabs = (time.monotonic(), [t for t in got or [] if t.get("audible") and not t.get("muted")])
    except Exception as e:
        log.debug("audible tabs unavailable: %s", e)
        _tabs = (0.0, [])


def _poll():
    while time.monotonic() < _want_until:
        sessions()
        _read_tabs()
        time.sleep(2.5)


def _tab_title(t: dict) -> tuple[str, str]:
    """('song title', 'YouTube') from a tab."""
    title = re.sub(r"^\(\d+\)\s*", "", t.get("title") or "")                 # "(3) " unread counts
    host = urllib.parse.urlparse(t.get("url") or "").hostname or ""
    site = {"youtube.com": "YouTube", "music.youtube.com": "YouTube Music", "soundcloud.com": "SoundCloud",
            "open.spotify.com": "Spotify", "twitch.tv": "Twitch", "netflix.com": "Netflix"}.get(
        host.removeprefix("www.").removeprefix("m."), host.removeprefix("www."))
    for tail in (" - YouTube Music", " - YouTube", " | Twitch", " - SoundCloud"):
        title = title.removesuffix(tail)
    return title.strip(), site


def playing_all() -> list[dict]:
    """Everything playing (or paused) right now, one entry each: every Chrome tab that plays sound (from the
    extension) and the other players (Spotify, another browser...). Without the extension, Windows' sessions only."""
    t, ss = _cache
    tt, tabs = _tabs
    fresh_tabs = tabs and time.monotonic() - tt < 15
    out = []
    for s in ss:
        if s.get("status") not in ("Playing", "Paused") or not s.get("title"):
            continue
        if fresh_tabs and "chrome" in (s.get("app") or "").lower():
            continue                                  # Chrome's tabs come from the extension below
        s = dict(s)
        if s.get("status") == "Playing" and s.get("len"):
            s["pos"] = min(s["len"], s.get("pos", 0) + (time.monotonic() - t))
        out.append(s)
    if fresh_tabs:
        chrome = next((s for s in ss if "chrome" in (s.get("app") or "").lower()), None)
        for tab in tabs:
            title, site = _tab_title(tab)
            row = {"app": site, "title": title, "artist": "", "status": "Playing", "pos": 0, "len": 0, "tab": tab.get("id")}
            if chrome and chrome.get("title") and chrome["title"] in title:     # Windows knows this one's progress
                row.update(artist=chrome.get("artist") or "", pos=chrome.get("pos", 0), len=chrome.get("len", 0),
                           status=chrome.get("status") or "Playing")
                if row["status"] == "Playing" and row["len"]:
                    row["pos"] = min(row["len"], row["pos"] + (time.monotonic() - t))
            out.append(row)
    out.sort(key=lambda s: s.get("status") != "Playing")
    return out


def latest() -> dict | None:
    """The last known playing / current session, without waiting (None if unknown). `pos` is advanced by the time
    since it was read when it's playing."""
    t, ss = _cache
    if not ss:
        return None
    playing = [s for s in ss if s.get("status") == "Playing"]
    s = dict((playing or ss)[0])
    if s.get("status") == "Playing" and s.get("len"):
        s["pos"] = min(s["len"], s.get("pos", 0) + (time.monotonic() - t))
    return s
