"""New versions: ask GitHub once a day, tell the user, and install only when they click.

Only a Kav installed with KavSetup.exe (it has installed.json) updates itself; a copy made with git is the user's own to pull.
The downloaded setup must match the SHA-256 GitHub lists for that file.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import __version__
from .config import ROOT_DIR

log = logging.getLogger(__name__)
REPO = "Ener001/kav-assistant"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
MARK = ROOT_DIR / "installed.json"
HEADERS = {"User-Agent": "Kav", "Accept": "application/vnd.github+json"}


def version(text: str) -> tuple[int, ...]:
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", str(text).strip())
    if not m:
        return (0,)
    nums = [int(x) for x in m[1].split(".")]
    while len(nums) > 1 and nums[-1] == 0:                 # 1.2.0 is 1.2
        nums.pop()
    return tuple(nums)


def installed() -> bool:
    return MARK.exists()


def check(client: httpx.Client | None = None, current: str = __version__) -> dict | None:
    """{"version", "page", "setup": {url, sha256} | None} when there's a newer release, else None."""
    with client or httpx.Client(timeout=20, headers=HEADERS) as c:
        r = c.get(LATEST)
        if r.status_code == 404:                           # no release yet
            return None
        r.raise_for_status()
        rel = r.json()
    if version(rel.get("tag_name", "")) <= version(current):
        return None
    setup = None
    for a in rel.get("assets") or []:
        url, digest = str(a.get("browser_download_url", "")), str(a.get("digest") or "")
        if a.get("name") == "KavSetup.exe" and digest.startswith("sha256:") and \
                url.startswith(f"https://github.com/{REPO}/releases/download/"):
            setup = {"url": url, "sha256": digest[7:].lower()}
    return {"version": str(rel["tag_name"]).lstrip("v"), "setup": setup,
            "page": f"https://github.com/{REPO}/releases/latest"}


def download(setup: dict, client: httpx.Client | None = None) -> Path:
    """The setup file, checked; raises ValueError if it isn't the file GitHub lists."""
    folder = Path(tempfile.mkdtemp(prefix="kav-update-"))
    target, h = folder / "KavSetup.exe", hashlib.sha256()
    with client or httpx.Client(timeout=60, headers={"User-Agent": "Kav"}, follow_redirects=True) as c, \
            c.stream("GET", setup["url"]) as r:
        r.raise_for_status()
        if urlparse(str(r.url)).scheme != "https":
            raise ValueError("not a secure download")
        with target.open("wb") as f:
            for part in r.iter_bytes():
                h.update(part)
                f.write(part)
    if h.hexdigest() != setup["sha256"]:
        target.unlink(missing_ok=True)
        raise ValueError("the downloaded file isn't the one GitHub lists; not installed")
    return target


def start(setup_file: Path):
    """Runs the setup (it waits for Kav to close); the caller quits Kav right after."""
    subprocess.Popen([str(setup_file), "/SILENT", "/NORESTART"], close_fds=True)


def mark_version() -> str:
    try:
        return str(json.loads(MARK.read_text("utf-8")).get("version", ""))
    except (OSError, ValueError):
        return ""
