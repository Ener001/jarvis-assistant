"""Call Jarvis from your phone.

A small aiohttp server on the engine's event loop serves a call screen (jarvis/remote/web)
and a WebSocket that carries the call: 16 kHz int16 microphone frames from the phone,
24 kHz int16 speech back, plus JSON events (state, transcript, answer, confirmations).

It listens on 127.0.0.1 only. `tailscale serve` publishes it, with HTTPS (browsers only
allow the microphone on HTTPS), to the devices on your own tailnet. Every connection must
also present the pairing token from data/remote_token.txt (in the QR code / link).
"""
from __future__ import annotations

import secrets

from ..speech.voiceprint import DATA_DIR

TOKEN_PATH = DATA_DIR / "remote_token.txt"


def get_token() -> str:
    try:
        tok = TOKEN_PATH.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    return new_token()


def new_token() -> str:
    """Create a fresh pairing token (old links/QR codes stop working)."""
    tok = secrets.token_urlsafe(32)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(tok, encoding="utf-8")
    return tok


def pairing_url(dns_name: str, token: str) -> str:
    return f"https://{dns_name}/#token={token}"
