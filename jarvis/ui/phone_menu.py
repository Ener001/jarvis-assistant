"""The tray menu, mirrored to the phone app: the phone asks for a snapshot (sections, toggles with their state,
sub-menus with their choices) and can trigger an entry; the same QAction runs as if it was clicked on the PC.
Qt objects are only touched on the GUI thread: requests from the phone server arrive through queued signals."""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QLabel, QWidgetAction

from .menu import G

log = logging.getLogger(__name__)

_NAMES = {code: name for name, code in G.items()}
EMOJI = {"talk": "🎙", "show": "👁", "new": "✨", "wake": "👂", "text": "💬", "type": "⌨️", "hud": "🧭",
         "security": "🛡", "busy": "📵", "silent": "🔇", "voice": "🗣", "face": "🙂", "video": "📷", "phone": "📱",
         "mic": "🎙", "takeover": "✋", "hangup": "📴", "config": "⚙️", "history": "🕘", "logs": "📄", "quit": "⏻"}
# entries that need a second tap on the phone
CONFIRM = ("Quit", "Restart")


def _label(a) -> str:
    return str(a.property("jarvis_label") or a.text().split("\t")[0]).replace("&", "")


def snapshot(menu) -> dict:
    sections = set(getattr(menu, "_sections", []))

    def walk(m, prefix: str) -> list[dict]:
        out = []
        for i, a in enumerate(m.actions()):
            if a.isSeparator() or not a.isVisible():
                continue
            if isinstance(a, QWidgetAction):
                w = a.defaultWidget()
                if isinstance(w, QLabel) and w in sections:
                    out.append({"kind": "section", "label": w.text()})
                continue
            aid, label = f"{prefix}{i}", _label(a)
            tip = a.toolTip()
            e = {"id": aid, "label": label, "enabled": a.isEnabled(),
                 "tip": "" if not tip or tip.split("\t")[0].replace("&", "") == label else tip,
                 "icon": EMOJI.get(_NAMES.get(a.property("jarvis_glyph") or "", ""), "")}
            if a.menu() is not None:
                e.update(kind="sub", items=walk(a.menu(), aid + "."))
            else:
                e.update(kind="toggle" if a.isCheckable() else "action", checked=a.isChecked(),
                         confirm=label in CONFIRM)
            out.append(e)
        return out

    # a sub-menu entry shows its current choice ("Brain: Fast")
    items = walk(menu, "")
    for e in items:
        if e.get("kind") == "sub":
            chosen = [c["label"] for c in e["items"] if c.get("checked")]
            e["value"] = ", ".join(chosen)
    status = getattr(menu, "_status", None)
    return {"status": status.text() if status is not None else "", "items": items}


def find(menu, aid: str):
    m, a = menu, None
    try:
        for part in aid.split("."):
            if m is None:
                return None
            a = m.actions()[int(part)]
            m = a.menu()
    except (ValueError, IndexError):
        return None
    return a


class PhoneMenu(QObject):
    """Lives on the GUI thread; request() / run() may be called from any thread."""
    _want = Signal(object)
    _run = Signal(str, object)

    def __init__(self, menu, audit=None):
        super().__init__()
        self.menu, self.audit = menu, audit
        self._want.connect(self._on_want)
        self._run.connect(self._on_run)

    def request(self, reply):
        self._want.emit(reply)

    def run(self, aid: str, reply):
        self._run.emit(aid, reply)

    def _send(self, reply):
        try:
            reply(snapshot(self.menu))
        except Exception:
            log.exception("phone menu snapshot failed")

    def _on_want(self, reply):
        self._send(reply)

    def _on_run(self, aid: str, reply):
        a = find(self.menu, aid)
        if a is None or a.menu() is not None or isinstance(a, QWidgetAction) or a.isSeparator() \
                or not a.isVisible() or not a.isEnabled():
            log.info("phone menu: %r is not an entry (menu changed?)", aid)
            self._send(reply)
            return
        log.info("phone menu: %s", _label(a))
        if self.audit is not None:
            try:
                self.audit.write(tool="phone_menu", args={"item": _label(a)}, decision="phone")
            except Exception:
                pass
        a.trigger()
        # some switches take a moment (camera, security mode): send the state again a bit later
        for ms in (250, 2500, 8000):
            QTimer.singleShot(ms, lambda: self._send(reply))
