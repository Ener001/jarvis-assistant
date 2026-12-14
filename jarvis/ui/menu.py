"""Kav's right-click / tray menu, in the same night-sky colours as the phone app and the video-call picture:
deep indigo glass, starlight text, one accent colour, icons, grouped sections, and a live status header."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget, QWidgetAction

CYAN = "#5CE1FF"
ACCENTS = {"jarvis": ("#5CE1FF", "92, 225, 255", "#3DDC97", "7, 11, 26"),          # accent, rgb, dot, bg
           "private": ("#ff1f3d", "255, 31, 61", "#ff1f3d", "6, 0, 2"),
           "girlfriend": ("#ff5fa8", "255, 95, 168", "#ffc2e0", "20, 8, 16")}
SECTION = {"jarvis": "#8A94B8", "private": "#8a1a26", "girlfriend": "#b0628c"}
_accent = dict(color=CYAN, dot="#3DDC97")
ICON_FONT = "Segoe Fluent Icons"

# Segoe Fluent Icons code points
G = {
    "talk": "", "show": "", "new": "", "wake": "", "text": "", "type": "",
    "hud": "", "security": "", "busy": "", "silent": "", "voice": "",
    "face": "", "video": "", "phone": "", "mic": "", "takeover": "",
    "hangup": "", "config": "", "history": "", "logs": "", "quit": "",
}

def _style(rgb: str, bg: str) -> str:
    return STYLE_T.replace("@RGB@", rgb.replace(" ", "")).replace("@BG@", bg.replace(" ", ""))


STYLE_T = """
QMenu {
    background: rgba(@BG@,246);
    border: 1px solid rgba(30,40,72,255);
    border-radius: 16px;
    padding: 8px 6px 10px 6px;
    color: #E9EEFF;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 10pt;
    icon-size: 22px;
}
QMenu::item {
    padding: 6px 18px 6px 8px;
    margin: 1px 3px;
    border-radius: 10px;
    border: 1px solid transparent;
}
QMenu::item:selected {
    background: rgba(@RGB@,34);
    border: 1px solid rgba(@RGB@,70);
    color: #FFFFFF;
}
QMenu::item:disabled { color: #4A5378; }
QMenu::icon { padding-left: 8px; }
QMenu::indicator { width: 0px; height: 0px; }
QMenu::separator { height: 1px; margin: 7px 14px; background: rgba(30,40,72,255); }
QMenu::right-arrow { width: 8px; height: 8px; }
QToolTip { background: #0F1630; color: #E9EEFF; border: 1px solid #1E2848; padding: 6px 8px; border-radius: 8px; }
"""
STYLE = _style("92, 225, 255", "7, 11, 26")


def glyph_icon(code: str, on: bool | None = None, size: int = 40) -> QIcon:
    """A cyan Fluent glyph. on=True/False draws it as a toggle: lit with a glowing dot, or dimmed."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if on:
        p.setPen(Qt.NoPen)
        bg = QColor(_accent["color"])
        bg.setAlpha(55)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(1, 1, size - 2, size - 2), 9, 9)
    color = QColor(_accent["color"]) if on is not False else QColor(110, 122, 150)
    f = QFont(ICON_FONT)
    f.setPixelSize(int(size * 0.55))
    p.setFont(f)
    p.setPen(color)
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, code)
    if on:
        p.setBrush(QColor(_accent["dot"]))
        p.drawEllipse(QRectF(size - 11, 3, 8, 8))
    p.end()
    return QIcon(pm)


class JarvisMenu(QMenu):
    def __init__(self, title: str):
        super().__init__()
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(STYLE)
        self.setToolTipsVisible(True)
        self.setMinimumWidth(330)
        self._toggles: list = []
        self._sections: list = []
        self._dot_color = "#3DDC97"
        self.aboutToShow.connect(self._refresh)
        # header: name + live status
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 8, 14, 6)
        lay.setSpacing(1)
        top = QHBoxLayout()
        dot = QLabel("●")
        dot.setStyleSheet("color:#3DDC97; font-size:9pt;")
        self._dot = dot
        name = QLabel(title)
        self._name = name
        name.setStyleSheet("color:#E9EEFF; font: 700 15pt 'Segoe UI Variable Display';")
        top.addWidget(name)
        top.addStretch(1)
        top.addWidget(dot)
        lay.addLayout(top)
        self._status = QLabel("")
        self._status.setStyleSheet("color:#8A94B8; font-size:9pt;")
        lay.addWidget(self._status)
        wa = QWidgetAction(self)
        wa.setDefaultWidget(w)
        self.addAction(wa)
        self.addSeparator()

    def _refresh(self):
        # states set with blockSignals (from voice / phone) don't emit toggled: redraw the toggles on open
        for a, code in self._toggles:
            self._paint_toggle(a, code)

    @staticmethod
    def _paint_toggle(a, code):
        """Lit icon + "● ON" for toggles that are on, dim icon + "off" for the rest (hotkey shown in front)."""
        on = a.isChecked()
        a.setIcon(glyph_icon(code, on))
        hint = a.property("jarvis_hint") or ""
        a.setText(f"{a.property('jarvis_label')}\t{hint + '    ' if hint else ''}{'On' if on else 'Off'}")

    def set_theme(self, name: str):
        """jarvis (cyan) | private (red and black) | girlfriend (pink)."""
        color, rgb, dot, bg = ACCENTS.get(name, ACCENTS["jarvis"])
        _accent["color"], _accent["dot"] = color, ("#ffffff" if name == "private" else dot)
        self.setStyleSheet(_style(rgb, bg))
        for sub in getattr(self, "_subs", []):
            sub.setStyleSheet(self.styleSheet())
        self._name.setStyleSheet(f"color:{'#E9EEFF' if name == 'jarvis' else color}; "
                                 "font: 700 15pt 'Segoe UI Variable Display';")
        self._dot_color = dot
        if self._status.text():
            self.set_status(self._status.text())
        for lbl in self._sections:
            lbl.setStyleSheet(lbl.styleSheet().split("color:")[0] + f"color:{SECTION.get(name, SECTION['jarvis'])};"
                              + lbl.styleSheet().split(";", 1)[1])
        for a in self.actions():
            code = a.property("jarvis_glyph")
            if code:
                a.setIcon(glyph_icon(code, a.isChecked() if a.isCheckable() else None))

    def set_status(self, text: str, color: str = "#2bffb8"):
        self._status.setText(text)
        if color in ("#2bffb8", "#3DDC97"):          # "online" green follows the theme
            color = self._dot_color
        self._last_status = (text, color)
        self._dot.setStyleSheet(f"color:{color}; font-size:9pt;")

    def section(self, title: str) -> QWidgetAction:
        lbl = QLabel(title)
        self._sections.append(lbl)
        lbl.setStyleSheet("color:#8A94B8; font: 600 8.5pt 'Segoe UI Variable Text'; padding: 10px 14px 3px 14px;")
        wa = QWidgetAction(self)
        wa.setDefaultWidget(lbl)
        self.addAction(wa)
        return wa

    def submenu(self, title: str, glyph: str = "", tip: str = "") -> QMenu:
        """A styled sub-menu (opens on hover/click). Checked choices in it show "●"."""
        sub = _SubMenu(self.styleSheet())
        self._subs = getattr(self, "_subs", [])
        self._subs.append(sub)
        act = sub.menuAction()
        act.setText(title)
        act.setIcon(glyph_icon(G.get(glyph, glyph)))
        if tip:
            act.setToolTip(tip)
        self.addAction(act)
        return sub

    def item(self, action, glyph: str, hint: str = "", tip: str = ""):
        """Add an existing QAction with an icon; checkable ones get a lit / dim toggle icon."""
        text = action.text().split("\t")[0].split(" (")[0]
        action.setProperty("jarvis_label", text)
        action.setProperty("jarvis_hint", hint)
        action.setText(f"{text}\t{hint}" if hint else text)
        if tip:
            action.setToolTip(tip)
        code = G.get(glyph, glyph)
        action.setProperty("jarvis_glyph", code)
        if action.isCheckable():
            self._toggles.append((action, code))
            self._paint_toggle(action, code)
            action.toggled.connect(lambda on, a=action, c=code: self._paint_toggle(a, c))
        else:
            action.setIcon(glyph_icon(code))
        self.addAction(action)
        return action


class _SubMenu(QMenu):
    """Sub-menu with the same dark-glass look; checked choices are marked with a dot."""

    def __init__(self, style: str):
        super().__init__()
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(style)
        self.setMinimumWidth(220)
        self.aboutToShow.connect(self._refresh)

    def addAction(self, action):
        action.setProperty("jarvis_label", action.property("jarvis_label") or action.text())
        super().addAction(action)
        if action.isCheckable():
            action.toggled.connect(lambda _on: self._refresh())
        self._refresh()
        return action

    def _refresh(self):
        for a in self.actions():
            label = a.property("jarvis_label") or a.text()
            a.setText(f"{label}\t●" if a.isCheckable() and a.isChecked() else label)
