"""Fetch a song's audio so Jarvis can play it into a call.

A song name, a YouTube link or a Spotify link. Spotify streams are DRM-protected, so for a Spotify link
the track's title and artist are read from its public page and the song is looked up on YouTube.
The audio is downloaded with yt-dlp to a temp folder, decoded with PyAV and deleted afterwards.
"""
from __future__ import annotations

import html
import logging
import re
import shutil
import tempfile
from pathlib import Path

import numpy as np

from . import ToolError

log = logging.getLogger(__name__)

_SPOTIFY = re.compile(r"https?://open\.spotify\.com/(intl-[a-z]+/)?(track|album|playlist)/\w+", re.I)
_YOUTUBE = re.compile(r"https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/\S+", re.I)


def spotify_title(url: str) -> str:
    """'Song Artist' from a Spotify link's public page."""
    import httpx
    r = httpx.get(url, follow_redirects=True, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    m = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    desc = re.search(r'<meta property="og:description" content="([^"]+)"', r.text)
    if not m:
        raise ToolError("Couldn't read that Spotify link.")
    title = html.unescape(m.group(1))
    artist = ""
    if desc:   # "Artist · Song · Song · 2021"
        artist = html.unescape(desc.group(1)).split("·")[0].strip()
    return f"{title} {artist}".strip()


def resolve(query: str) -> str:
    """What to hand yt-dlp: a YouTube URL as is, otherwise a YouTube search."""
    q = query.strip()
    if _YOUTUBE.match(q):
        return q
    if _SPOTIFY.match(q):
        q = spotify_title(q)
        log.info("spotify link -> %r", q)
    return f"ytsearch1:{q} audio"


def fetch_song(query: str, max_seconds: float, rate: int = 48000) -> tuple[np.ndarray, str]:
    """Download and decode a song: (mono int16 PCM at `rate`, title)."""
    import yt_dlp
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-song-"))
    try:
        opts = {"format": "bestaudio[ext=m4a]/bestaudio/best", "outtmpl": str(tmp / "song.%(ext)s"),
                "noplaylist": True, "quiet": True, "no_warnings": True, "noprogress": True,
                "match_filter": yt_dlp.utils.match_filter_func("duration < 1200")}   # no 3-hour mixes
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(resolve(query), download=True)
        if info and "entries" in info:
            info = (info.get("entries") or [None])[0]
        files = list(tmp.glob("song.*"))
        if not info or not files:
            raise ToolError(f"Couldn't find a song for '{query}'.")
        title = info.get("title") or query
        pcm = _decode(files[0], rate, max_seconds)
        log.info("song ready: %r (%.0f s)", title, len(pcm) / rate)
        return pcm, title
    except yt_dlp.utils.DownloadError as e:
        raise ToolError(f"Couldn't get that song: {e}") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _decode(path: Path, rate: int, max_seconds: float) -> np.ndarray:
    import av
    out, total, limit = [], 0, int(rate * max_seconds)
    with av.open(str(path)) as f:
        stream = f.streams.audio[0]
        res = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in f.decode(stream):
            for r in res.resample(frame):
                a = r.to_ndarray().reshape(-1)
                out.append(a)
                total += len(a)
            if total >= limit:
                break
    if not out:
        raise ToolError("The song's audio couldn't be decoded.")
    pcm = np.concatenate(out)[:limit].astype(np.int16)
    fade = min(len(pcm), rate)                                # 1 s fade-out if it was cut short
    if total >= limit:
        pcm[-fade:] = (pcm[-fade:] * np.linspace(1, 0, fade)).astype(np.int16)
    return pcm
