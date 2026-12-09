"""A small always-on-top box for typing commands to Jarvis instead of speaking them.

Shown/hidden from the tray menu ("Type a command") or the type hotkey (default Ctrl+Alt+T).
Enter sends, Esc hides, ↑/↓ walk through what you typed before.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QWidget

STYLE = """
QWidget#typebox { background: rgba(10, 14, 24, 235); border: 1px solid rgba(35, 213, 255, 0.45);
                  border-radius: 14px; }
QLineEdit { background: transparent; border: 0; color: #e6edf7; font-size: 15px; padding: 6px 4px; }
QPushButton { background: #1a2338; color: #e6edf7; border: 0; border-radius: 9px; padding: 6px 12px; font-size: 13px; }
QPushButton:hover { background: #24314f; }
QPushButton#hide { background: transparent; color: #8794ad; padding: 6px 6px; }
"""


class TypeBox(QWidget):
    visibility_changed = Signal(bool)

    def __init__(self, orchestrator, placeholder: str = ""):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.orch = orchestrator
        self.setObjectName("typebox")
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(STYLE)
        self.setFixedWidth(560)
        self._history: list[str] = []
        self._hist_i = 0
        self._drag = None

        name = getattr(getattr(orchestrator, "cfg", None), "assistant_name", "Jarvis")
        self.edit = QLineEdit(placeholderText=placeholder or f"Type a command for {name}…  (Enter = send, Esc = hide)")
        self.edit.returnPressed.connect(self._send)
        send = QPushButton("Send")
        send.clicked.connect(self._send)
        hide = QPushButton("✕", objectName="hide", toolTip="Hide (Esc)")
        hide.clicked.connect(self.hide)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 8, 6)
        lay.addWidget(self.edit, 1)
        lay.addWidget(send)
        lay.addWidget(hide)
        self._placed = False

    # ------------------------------------------------------------ show / hide
    def open(self, near: QWidget | None = None):
        if not self._placed:
            self._place(near)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus()

    def toggle(self, near: QWidget | None = None):
        self.hide() if self.isVisible() else self.open(near)

    def _place(self, near: QWidget | None):
        geo = (QGuiApplication.screenAt(near.pos()) if near else None) or QGuiApplication.primaryScreen()
        g = geo.availableGeometry()
        self.adjustSize()
        x = g.center().x() - self.width() // 2
        y = g.bottom() - self.height() - 16
        if near is not None and near.isVisible():
            ng = near.frameGeometry()
            x = ng.center().x() - self.width() // 2
            # under the orb window if there's room, else above it
            y = ng.bottom() + 6 if ng.bottom() + 6 + self.height() < g.bottom() else ng.top() - self.height() - 6
        self.move(max(g.left(), x), max(g.top(), y))

    def showEvent(self, e):
        super().showEvent(e)
        self.visibility_changed.emit(True)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.visibility_changed.emit(False)

    # ------------------------------------------------------------ typing
    def _send(self):
        text = self.edit.text().strip()
        if not text:
            return
        if not self._history or self._history[-1] != text:
            self._history.append(text)
        self._hist_i = len(self._history)
        self.edit.clear()
        self.orch.trigger("typed", text)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            self.hide()
        elif k in (Qt.Key_Up, Qt.Key_Down) and self._history:
            self._hist_i = max(0, min(len(self._history), self._hist_i + (-1 if k == Qt.Key_Up else 1)))
            self.edit.setText(self._history[self._hist_i] if self._hist_i < len(self._history) else "")
        else:
            super().keyPressEvent(e)

    # ------------------------------------------------------------ drag to move (grab the edge)
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
            self._placed = True

    def mouseReleaseEvent(self, e):
        self._drag = None
