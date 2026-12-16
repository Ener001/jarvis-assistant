"""Main floating window: orb + status, transcript, answer panel and approval card.

Frameless, translucent, always on top, and it never takes keyboard focus — so the app
you were using stays the "active window" for screenshots, typing and shortcuts.
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QTextBrowser,
                               QVBoxLayout, QWidget)

from .. import screen
from .orb import Orb

PANEL = "background: rgba(12, 15, 26, 225); border: 1px solid rgba(120, 170, 255, 60); border-radius: 14px;"
STYLE = f"""
QWidget {{ color: #e8eefc; font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 10.5pt; }}
#status {{ color: #9fb4e8; font-size: 9.5pt; letter-spacing: 0.5px; }}
#transcript {{ color: #c9d6f5; font-style: italic; font-size: 11pt; }}
QTextBrowser {{ {PANEL} padding: 10px 12px; selection-background-color: #3a6df0; }}
#confirm {{ background: rgba(40, 26, 8, 235); border: 1px solid rgba(255, 176, 46, 140); border-radius: 14px; }}
#confirmText {{ color: #ffe2b0; font-family: 'Cascadia Mono', Consolas, monospace; font-size: 9.5pt; }}
QPushButton {{ border-radius: 10px; padding: 6px 18px; font-weight: 600; }}
#allow {{ background: #ffb02e; color: #1b1203; }}
#allow:hover {{ background: #ffc25c; }}
#deny {{ background: rgba(255,255,255,0.08); color: #f3e7d4; border: 1px solid rgba(255,255,255,0.2); }}
#deny:hover {{ background: rgba(255,255,255,0.16); }}
QScrollBar:vertical {{ width: 6px; background: transparent; }}
QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.25); border-radius: 3px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
"""


def short(text: str, n: int = 170) -> str:
    """What you said, for under the orb: a pasted page is cut to its start and its length."""
    text = " ".join(text.split())
    return text if len(text) <= n else f"{text[:n].rstrip()}…  ({len(text):,} characters)"


class KavWindow(QWidget):
    def __init__(self, cfg, lang, bus, orchestrator, hotkey_label: str):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus)
        self.cfg, self.lang, self.orch = cfg, lang, orchestrator
        self.hotkey_label = hotkey_label
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(STYLE)
        self.setFixedWidth(560)
        self._drag: QPoint | None = None
        self._user_moved = False
        self.show_text = True      # status / transcript / answer under the orb (approval card always shows)
        self._answer_md = ""

        self.orb = Orb(int(cfg.ui.orb_size))
        self.orb.clicked.connect(lambda: orchestrator.trigger("click"))
        self.status = QLabel(lang.t("loading"), objectName="status", alignment=Qt.AlignCenter)
        self.transcript = QLabel("", objectName="transcript", alignment=Qt.AlignCenter, wordWrap=True,
                                 textFormat=Qt.PlainText)
        self.transcript.hide()
        self.answer = QTextBrowser(openExternalLinks=True)
        self.answer.setMaximumHeight(300)
        self.answer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.answer.hide()

        self.confirm = QFrame(objectName="confirm")
        self.confirm_text = QLabel("", objectName="confirmText", wordWrap=True,
                                   textInteractionFlags=Qt.TextSelectableByMouse)
        allow = QPushButton(lang.t("allow"), objectName="allow")
        deny = QPushButton(lang.t("deny"), objectName="deny")
        allow.clicked.connect(lambda: orchestrator.answer_confirm(True))
        deny.clicked.connect(lambda: orchestrator.answer_confirm(False))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(deny)
        buttons.addWidget(allow)
        cl = QVBoxLayout(self.confirm)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.addWidget(self.confirm_text)
        cl.addLayout(buttons)
        self.confirm.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 12)
        layout.setSpacing(6)
        layout.addWidget(self.orb, 0, Qt.AlignHCenter)
        layout.addWidget(self.status)
        layout.addWidget(self.transcript)
        layout.addWidget(self.answer)
        layout.addWidget(self.confirm)

        self._hide_timer = QTimer(self, singleShot=True, timeout=self.fade_out)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setEasingCurve(QEasingCurve.InOutQuad)
        self._fade.finished.connect(self._on_fade_finished)

        bus.state_changed.connect(self.on_state)
        bus.mic_level.connect(self.orb.set_level)
        bus.speak_level.connect(self.orb.set_level)
        bus.transcript.connect(self.on_transcript)
        bus.response.connect(self.on_response)
        bus.status.connect(self.on_status)
        bus.confirm_request.connect(self.on_confirm)
        bus.confirm_done.connect(self.confirm.hide)
        bus.confirm_done.connect(self._reposition)
        bus.show_window.connect(self.reveal)

        screen.exclude_from_capture(int(self.winId()))

    # ------------------------------------------------------------ bus slots
    def on_state(self, state: str):
        self.orb.set_state(state)
        self._state = state
        self.status.setText(self.lang.t("idle", hotkey=self.hotkey_label, name=self.cfg.assistant_name) if state == "idle" else self.lang.t(state))
        idle_s = int(self.cfg.ui.hide_when_idle_s or 0)
        if state == "idle" and idle_s > 0:
            self._hide_timer.start(idle_s * 1000)
        else:
            self._hide_timer.stop()
            if state != "loading":
                self.reveal()

    def set_show_text(self, on: bool):
        self.show_text = bool(on)
        self._apply_text_visibility()
        self._reposition()

    def _apply_text_visibility(self):
        self.status.setVisible(self.show_text)
        self.transcript.setVisible(self.show_text and bool(self.transcript.text()))
        self.answer.setVisible(self.show_text and bool(self._answer_md.strip()))

    def on_transcript(self, text: str):
        self.transcript.setText(f"“{short(text)}”" if text.strip() else "")
        self._apply_text_visibility()
        self._reposition()

    def on_response(self, markdown: str):
        self._answer_md = markdown
        self._apply_text_visibility()
        if markdown.strip():
            self.answer.setMarkdown(markdown)
            doc_h = int(self.answer.document().size().height()) + 26
            self.answer.setFixedHeight(min(300, max(48, doc_h)))
            sb = self.answer.verticalScrollBar()
            sb.setValue(sb.maximum())
        self._reposition()

    def on_status(self, text: str):
        if text:
            self.status.setText(text)
        elif hasattr(self, "_state"):
            self.on_state(self._state)

    def on_confirm(self, description: str):
        lines = description.strip().splitlines()
        text = "\n".join(ln[:300] for ln in lines[:16])
        self.confirm_text.setText(text + ("\n…" if len(lines) > 16 or any(len(ln) > 300 for ln in lines[:16]) else ""))
        self.confirm.show()
        self._reposition()

    # ------------------------------------------------------------ showing / placement
    def reveal(self):
        self._hide_timer.stop()
        self._fade.stop()
        self.setWindowOpacity(1.0)
        if not self.isVisible():
            self.show()
        self.raise_()
        self._reposition()

    def fade_out(self):
        self._fade.stop()
        self._fade.setDuration(600)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _on_fade_finished(self):
        # reveal() stops the animation without emitting finished, so this only runs after a full fade-out
        if self.windowOpacity() <= 0.01:
            self.hide()

    def toggle_visible(self):
        self.fade_out() if self.isVisible() else self.reveal()

    def set_position(self, pos: str):
        """bottom-right | bottom-center | bottom-left | center | top-right | top-left (from the menu)."""
        self.position = pos
        self._user_moved = False
        self._reposition()

    def _reposition(self):
        self.adjustSize()
        if self._user_moved:
            return
        geo = (QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()).availableGeometry()
        pos = getattr(self, "position", None) or self.cfg.ui.position
        if pos == "center":
            x, y = geo.center().x() - self.width() // 2, geo.center().y() - self.height() // 2
        elif pos == "top-right":
            x, y = geo.right() - self.width() - 16, geo.top() + 16
        elif pos == "top-left":
            x, y = geo.left() + 16, geo.top() + 16
        elif pos == "bottom-right":
            x, y = geo.right() - self.width() - 16, geo.bottom() - self.height() - 16
        elif pos == "bottom-left":
            x, y = geo.left() + 16, geo.bottom() - self.height() - 16
        else:  # bottom-center
            x, y = geo.center().x() - self.width() // 2, geo.bottom() - self.height() - 16
        self.move(x, y)

    # ------------------------------------------------------------ drag to move
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
            self._user_moved = True

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        self._user_moved = False   # double-click snaps back to the configured position
        self._reposition()
