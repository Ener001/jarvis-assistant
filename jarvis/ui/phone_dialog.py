"""Tray menu -> "Connect phone…": Tailscale status, one-click `tailscale serve`, pairing QR code."""
from __future__ import annotations

import io
import threading
import webbrowser

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QVBoxLayout)

from ..remote import get_token, new_token, pairing_url
from ..remote import tailscale


def _qr_pixmap(text: str, size: int = 260) -> QPixmap:
    import qrcode
    img = qrcode.make(text, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    pm = QPixmap()
    pm.loadFromData(buf.getvalue(), "PNG")
    return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)


class _Worker(QObject):
    done = Signal(object)


def _box(parent, icon, title: str, text: str, buttons=QMessageBox.StandardButton.Ok) -> QMessageBox:
    """A message box that blocks only `parent`, not the orb, the tray menu or dragging, and stays on top.
    The orb is an always-on-top window, so a normal application-modal box can end up hidden behind it
    while still blocking every click in Jarvis."""
    box = QMessageBox(icon, title, text, buttons, parent)
    box.setWindowModality(Qt.WindowModality.WindowModal)
    box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    return box


class PhoneDialog(QDialog):
    def __init__(self, orch, port: int, parent=None):
        super().__init__(parent)
        self.orch, self.port = orch, port
        self.setWindowTitle("Connect phone")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)   # don't hide behind the orb
        self.setMinimumWidth(420)
        self._w = _Worker()
        self._w.done.connect(lambda fn: fn())

        lay = QVBoxLayout(self)
        intro = QLabel(
            "<b>Call Jarvis from your phone</b><br>"
            "1. Install <a href='https://tailscale.com/download'>Tailscale</a> on this PC and on your phone, "
            "signed in to the same account.<br>"
            "2. Click <i>Enable phone access</i> below (once).<br>"
            "3. Scan the QR code with your phone's camera, then tap <b>Call</b>.<br>"
            "<span style='color:gray'>Only your own Tailscale devices can reach it, and the link contains a secret "
            "pairing key — don't share it.</span>")
        intro.setWordWrap(True)
        intro.setOpenExternalLinks(True)
        lay.addWidget(intro)

        self.status = QLabel("Checking Tailscale…")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.status)

        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr.setMinimumHeight(270)
        lay.addWidget(self.qr)

        self.url = QLineEdit()
        self.url.setReadOnly(True)
        self.url.setEchoMode(QLineEdit.EchoMode.Password)   # it holds the pairing key
        lay.addWidget(self.url)

        row = QHBoxLayout()
        self.serve_btn = QPushButton("Enable phone access")
        self.serve_btn.clicked.connect(self._serve)
        copy = QPushButton("Copy link")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self._url or ""))
        reset = QPushButton("New pairing key")
        reset.setToolTip("Old links and QR codes stop working; connected phones are disconnected.")
        reset.clicked.connect(self._reset)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)
        for b in (self.serve_btn, copy, reset, refresh):
            row.addWidget(b)
        lay.addLayout(row)

        self._url = ""
        self.refresh()

    def _bg(self, work, then):
        """Run `work` off the UI thread, then `then(result)` back on it."""
        def run():
            try:
                res = work()
            except Exception as e:   # surfaced in the dialog
                res = e
            self._w.done.emit(lambda: then(res))
        threading.Thread(target=run, daemon=True).start()

    def refresh(self):
        self.status.setText("Checking Tailscale…")
        self._bg(tailscale.status, self._show)

    def _show(self, st):
        if isinstance(st, Exception):
            self.status.setText(f"Error: {st}")
            return
        if not st.installed:
            self.status.setText("Tailscale is not installed on this PC. "
                                "<a href='https://tailscale.com/download/windows'>Download it</a>, sign in, then Refresh.")
            self.status.setOpenExternalLinks(True)
            self.serve_btn.setEnabled(False)
            self.qr.clear()
            return
        self.serve_btn.setEnabled(st.running)
        if not st.dns_name:
            self.status.setText(st.message)
            self.qr.clear()
            return
        self._url = pairing_url(st.dns_name, get_token())
        self.url.setText(self._url)
        self.qr.setPixmap(_qr_pixmap(self._url))
        server = "running" if self.orch.remote else "NOT running (check remote.enabled in config.yaml)"
        self.status.setText(f"Tailscale: {st.message} as <b>{st.dns_name}</b><br>Call server: {server}")

    def _serve(self):
        self.serve_btn.setEnabled(False)
        self.status.setText("Running: tailscale serve --bg …")
        self._bg(lambda: tailscale.serve(self.port), self._served)

    def _served(self, res):
        self.serve_btn.setEnabled(True)
        if isinstance(res, Exception):
            ok, out = False, str(res)
        else:
            ok, out = res
        if ok:
            _box(self, QMessageBox.Icon.Information, "Phone access",
                 "Enabled. Scan the QR code with your phone.\n\n" + out).open()
        else:
            # Tailscale prints a login.tailscale.com link when Serve/HTTPS isn't enabled for the tailnet yet
            for word in out.split():
                if word.startswith("https://login.tailscale.com"):
                    webbrowser.open(word)
                    break
            _box(self, QMessageBox.Icon.Warning, "Phone access",
                 "Tailscale needs one more step (a page may have opened in your browser — "
                 "approve it, then click Enable again):\n\n" + out).open()
        self.refresh()

    def _reset(self):
        box = _box(self, QMessageBox.Icon.Question, "New pairing key",
                   "Create a new pairing key? Your phone will need to scan the new QR code.",
                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        tok = new_token()
        if self.orch.remote and self.orch.loop:
            import asyncio
            asyncio.run_coroutine_threadsafe(self.orch.remote.set_token(tok), self.orch.loop)
        self.refresh()
