"""The dashboard: what Kav did, what it cost and what went wrong. Everything is read from this PC's own logs."""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)

from .. import stats

BG, CARD, EDGE = "#070B1A", "#0B1126", "#1E2848"
INK, DIM, GRID = "#E9EEFF", "#97A1C4", "#1A2342"
BAR, BAR_HOT = "#2A9FC8", "#5CC4E8"            # one hue for every magnitude; checked for contrast on CARD
BAD = "#FF8A8A"
STYLE = f"""
QWidget#dash {{ background: {BG}; }}
QLabel {{ color: {INK}; font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 10pt; }}
QFrame#card {{ background: {CARD}; border: 1px solid {EDGE}; border-radius: 12px; }}
QPushButton {{ color: {DIM}; background: transparent; border: 1px solid {EDGE}; border-radius: 8px; padding: 6px 14px;
               font-family: 'Segoe UI'; font-size: 10pt; }}
QPushButton:hover {{ color: {INK}; border-color: {BAR}; }}
QPushButton:focus {{ border-color: {BAR_HOT}; }}
QPushButton:checked {{ color: {INK}; background: {EDGE}; }}
QTableWidget {{ background: {CARD}; color: {INK}; border: 1px solid {EDGE}; border-radius: 12px; gridline-color: {GRID};
                font-family: 'Segoe UI'; font-size: 10pt; }}
QHeaderView::section {{ background: {CARD}; color: {DIM}; border: none; border-bottom: 1px solid {EDGE}; padding: 6px; }}
QTableCornerButton::section {{ background: {CARD}; border: none; }}
"""


def _font(px: int, bold: bool = False) -> QFont:
    f = QFont("Segoe UI")
    f.setPixelSize(px)
    f.setBold(bold)
    return f


def nice_top(v: float) -> float:
    """A round number at or above v for the top of the axis."""
    if v <= 0:
        return 1
    p = 10 ** len(str(int(v))) / 10 if v >= 1 else 1.0
    while v < p:
        p /= 10
    return next(p * m for m in (1, 2, 5, 10) if v <= p * m * 1.0000001)


class Columns(QWidget):
    """One value per day."""

    def __init__(self, fmt, tip):
        super().__init__()
        self.fmt, self.tip = fmt, tip
        self.rows: list[tuple[str, float]] = []
        self.hot = -1
        self.setMinimumHeight(190)
        self.setMouseTracking(True)

    def set_rows(self, rows):
        self.rows, self.hot = rows, -1
        self.setAccessibleDescription("; ".join(f"{d}: {self.fmt(v)}" for d, v in rows))
        self.update()

    def _plot(self) -> QRectF:
        top = nice_top(max((v for _, v in self.rows), default=0))
        left = QFontMetrics(_font(11)).horizontalAdvance(self.fmt(top)) + 12
        return QRectF(left, 18, max(1, self.width() - left - 4), self.height() - 42)

    def _at(self, x: float) -> int:
        r = self._plot()
        i = int((x - r.left()) / r.width() * len(self.rows)) if self.rows and x >= r.left() else -1
        return i if 0 <= i < len(self.rows) else -1

    def mouseMoveEvent(self, e):
        i = self._at(e.position().x())
        if i != self.hot:
            self.hot = i
            self.update()
        if i >= 0:
            d, v = self.rows[i]
            QToolTip.showText(e.globalPosition().toPoint(), self.tip(d, v), self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _e):
        self.hot = -1
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r, n = self._plot(), len(self.rows)
        if not n:
            return
        top = nice_top(max(v for _, v in self.rows))
        p.setFont(_font(11))
        for part in (0, 0.5, 1):
            y = r.bottom() - r.height() * part
            p.setPen(QColor(GRID))
            p.drawLine(int(r.left()), int(y), int(r.right()), int(y))
            p.setPen(QColor(DIM))
            p.drawText(QRectF(0, y - 8, r.left() - 8, 16), Qt.AlignRight | Qt.AlignVCenter, self.fmt(top * part))
        step = r.width() / n
        w = min(24.0, max(2.0, step - 2 if step < 12 else step * 0.6))
        best = max(range(n), key=lambda i: self.rows[i][1])
        every = max(1, -(-n // max(1, int(r.width() // 52))))
        for i, (day, v) in enumerate(self.rows):
            cx = r.left() + step * (i + 0.5)
            h = r.height() * v / top
            if v > 0:
                h = max(h, 2.0)
                path, rad = QPainterPath(), min(4.0, w / 2, h)
                x0, x1, y0, y1 = cx - w / 2, cx + w / 2, r.bottom() - h, r.bottom()
                path.moveTo(x0, y1)
                path.lineTo(x0, y0 + rad)
                path.quadTo(x0, y0, x0 + rad, y0)
                path.lineTo(x1 - rad, y0)
                path.quadTo(x1, y0, x1, y0 + rad)
                path.lineTo(x1, y1)
                path.closeSubpath()
                p.fillPath(path, QColor(BAR_HOT if i == self.hot else BAR))
                if i == best:                              # only the highest day carries its number
                    p.setPen(QColor(INK))
                    tw = QFontMetrics(p.font()).horizontalAdvance(self.fmt(v)) + 4
                    x = min(max(cx - tw / 2, r.left()), self.width() - tw)
                    p.drawText(QRectF(x, y0 - 17, tw, 15), Qt.AlignCenter, self.fmt(v))
            if (n - 1 - i) % every == 0:
                p.setPen(QColor(DIM))
                d = dt.date.fromisoformat(day)
                p.drawText(QRectF(min(cx - 20, self.width() - 40), r.bottom() + 5, 40, 16), Qt.AlignCenter, f"{d.day}.{d.month:02d}")


class Bars(QWidget):
    """Names with a bar and their number, longest first."""

    def __init__(self, empty: str):
        super().__init__()
        self.rows: list[tuple[str, int]] = []
        self.empty = empty
        self.setMinimumHeight(8 * 26 + 6)

    def set_rows(self, rows):
        self.rows = rows
        self.setAccessibleDescription("; ".join(f"{n}: {v}" for n, v in rows))
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(_font(12))
        if not self.rows:
            p.setPen(QColor(DIM))
            p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignTop, self.empty)
            return
        fm = QFontMetrics(_font(12))
        left = min(max(fm.horizontalAdvance(n) for n, _ in self.rows) + 12, self.width() * 0.5)
        right = fm.horizontalAdvance(str(self.rows[0][1])) + 10
        room = max(10.0, self.width() - left - right)
        for i, (name, v) in enumerate(self.rows):
            y = i * 26
            p.setPen(QColor(INK))
            p.drawText(QRectF(0, y, left - 10, 24), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(name, Qt.ElideRight, int(left - 10)))
            w = max(3.0, room * v / self.rows[0][1])
            path, rad = QPainterPath(), min(4.0, w)
            path.moveTo(left, y + 5)
            path.lineTo(left + w - rad, y + 5)
            path.quadTo(left + w, y + 5, left + w, y + 5 + rad)
            path.lineTo(left + w, y + 19 - rad)
            path.quadTo(left + w, y + 19, left + w - rad, y + 19)
            path.lineTo(left, y + 19)
            path.closeSubpath()
            p.fillPath(path, QColor(BAR))
            p.drawText(QRectF(left + w + 8, y, right + 20, 24), Qt.AlignLeft | Qt.AlignVCenter, str(v))


def _card(title: str, *widgets, note: str = "") -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 12, 16, 12)
    t = QLabel(title)
    t.setStyleSheet("font-weight: 600;")
    lay.addWidget(t)
    if note:
        n = QLabel(note)
        n.setStyleSheet(f"color:{DIM}; font-size: 9pt;")
        n.setWordWrap(True)
        lay.addWidget(n)
    for w in widgets:
        lay.addWidget(w)
    lay.addStretch(1)
    return f


class Dashboard(QWidget):
    def __init__(self, name: str, tr: bool):
        super().__init__()
        self.L = L = (lambda t, e: t) if tr else (lambda t, e: e)
        self.setObjectName("dash")
        self.setWindowTitle(L(f"{name} kontrol paneli", f"{name} dashboard"))
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE)
        self.resize(980, 760)
        self.days = 7
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 20)
        root.setSpacing(14)

        head = QHBoxLayout()
        title = QLabel(L("Kontrol paneli", "Dashboard"))
        title.setStyleSheet("font: 600 18pt 'Segoe UI Variable Display', 'Segoe UI';")
        head.addWidget(title)
        head.addStretch(1)
        group = QButtonGroup(self)
        for d in (7, 30, 90):
            b = QPushButton(L(f"{d} gün", f"{d} days"), checkable=True, checked=d == 7)
            b.clicked.connect(lambda _=False, n=d: self.show_days(n))
            group.addButton(b)
            head.addWidget(b)
        self.as_table = QPushButton(L("Tablo", "Table"), checkable=True)
        self.as_table.toggled.connect(lambda on: self.pages.setCurrentIndex(int(on)))
        head.addSpacing(12)
        head.addWidget(self.as_table)
        root.addLayout(head)

        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        self.tiles = {}
        for key, text in (("cost", L("API harcaması (tahmini)", "API cost (estimate)")),
                          ("requests", L("Claude'a istek", "Requests to Claude")),
                          ("actions", L("Yapılan işlem", "Actions done")), ("failed", L("Hata veren işlem", "Failed actions"))):
            num, sub = QLabel("–"), QLabel("")
            num.setStyleSheet("font: 600 20pt 'Segoe UI Variable Display', 'Segoe UI';")
            sub.setStyleSheet(f"color:{DIM}; font-size: 9pt;")
            self.tiles[key] = (num, sub)
            tiles.addWidget(_card(text, num, sub), 1)
        root.addLayout(tiles)

        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(12)
        self.cost = Columns(stats.money, lambda d, v: f"{d}\n{stats.money(v)}")
        self.acts = Columns(lambda v: f"{v:g}", lambda d, v: L(f"{d}\n{v:g} işlem", f"{d}\n{v:g} actions"))
        self.tools = Bars(L("Bu dönemde işlem yok.", "No actions in this period."))
        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setTextFormat(Qt.PlainText)
        self.problems.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.problems.setAlignment(Qt.AlignTop)
        grid.addWidget(_card(L("Günlük API harcaması", "API cost per day"), self.cost), 0, 0)
        grid.addWidget(_card(L("Günlük işlem", "Actions per day"), self.acts), 0, 1)
        grid.addWidget(_card(L("En çok kullanılan araçlar", "Most used tools"), self.tools), 1, 0)
        grid.addWidget(_card(L("Son hatalar", "Latest problems"), self.problems), 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.pages.addWidget(page)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([L("Gün", "Day"), L("API harcaması", "API cost"), L("İstek", "Requests"),
                                              L("İşlem", "Actions"), L("Hata", "Failed")])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.pages.addWidget(self.table)

        note = QLabel(L("Tutar Claude API fiyatlarına göre tahmindir; abonelikle yapılan istekler $0 sayılır. Sesler ve diğer "
                        "servisler dahil değil. Veriler bu bilgisayardaki kayıtlardan okunur.",
                        "The amount is an estimate from Claude API prices; requests on your subscription count as $0. Voices and "
                        "other services aren't included. Everything is read from the logs on this PC."))
        note.setStyleSheet(f"color:{DIM}; font-size: 9pt;")
        note.setWordWrap(True)
        root.addWidget(note)
        self.timer = QTimer(self, interval=15_000)
        self.timer.timeout.connect(self.refresh)

    def show_days(self, n: int):
        self.days = n
        self.refresh()

    def showEvent(self, e):
        self.refresh()
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def refresh(self):
        d, L = stats.load(self.days), self.L
        now = d["days"][-1]
        for key, (num, sub) in self.tiles.items():
            fmt = stats.money if key == "cost" else (lambda v: f"{v:,}")
            num.setText(fmt(d[key]))
            num.setStyleSheet(num.styleSheet().split(" color:")[0] + (f" color:{BAD};" if key == "failed" and d[key] else ""))
            sub.setText(L(f"bugün {fmt(now[key])}", f"{fmt(now[key])} today"))
        self.cost.set_rows([(x["date"], x["cost"]) for x in d["days"]])
        self.acts.set_rows([(x["date"], x["actions"]) for x in d["days"]])
        self.tools.set_rows(d["tools"])
        self.problems.setText("\n\n".join(f"{p['ts'][8:10]}.{p['ts'][5:7]} {p['ts'][11:16]}  {p['tool']}\n{p['error']}" for p in d["problems"][:5])
                              or L("Bu dönemde hata yok.", "No problems in this period."))
        self.table.setRowCount(len(d["days"]))
        for i, x in enumerate(reversed(d["days"])):
            for j, v in enumerate((x["date"], stats.money(x["cost"]), x["requests"], x["actions"], x["failed"])):
                it = QTableWidgetItem(str(v))
                it.setTextAlignment(Qt.AlignVCenter | (Qt.AlignLeft if j == 0 else Qt.AlignRight))
                self.table.setItem(i, j, it)
