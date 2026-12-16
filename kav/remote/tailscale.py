"""Thin wrapper around the Tailscale CLI (status + `tailscale serve`)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_exe() -> str | None:
    exe = shutil.which("tailscale")
    if exe:
        return exe
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        p = os.path.join(base, "Tailscale", "tailscale.exe") if base else ""
        if p and os.path.exists(p):
            return p
    return None


@dataclass
class Status:
    installed: bool
    running: bool = False
    dns_name: str = ""        # e.g. my-pc.tail1234.ts.net
    message: str = ""


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=_NO_WINDOW, encoding="utf-8", errors="replace")


def status() -> Status:
    exe = find_exe()
    if not exe:
        return Status(False, message="Tailscale is not installed on this PC.")
    try:
        r = _run([exe, "status", "--json"], 10)
        data = json.loads(r.stdout or "{}")
    except Exception as e:
        return Status(True, message=f"Couldn't read Tailscale status: {e}")
    state = data.get("BackendState", "")
    dns = (data.get("Self") or {}).get("DNSName", "").rstrip(".")
    if state != "Running":
        return Status(True, False, dns, f"Tailscale is {state or 'not running'} — open it and sign in.")
    if not dns:
        return Status(True, True, "", "Tailscale has no DNS name for this PC (enable MagicDNS in the admin console).")
    return Status(True, True, dns, "Connected")


def serve(port: int) -> tuple[bool, str]:
    """Publish http://127.0.0.1:<port> on https://<this-pc>.ts.net (tailnet only). Persists across reboots."""
    exe = find_exe()
    if not exe:
        return False, "Tailscale is not installed."
    try:
        r = _run([exe, "serve", "--bg", f"http://127.0.0.1:{port}"], 25)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "") if isinstance(e.stdout, str) else ""
        return False, ("Tailscale is waiting for you to enable Serve/HTTPS for your tailnet.\n" + out).strip()
    out = (r.stdout + r.stderr).strip()
    return r.returncode == 0, out or "OK"
