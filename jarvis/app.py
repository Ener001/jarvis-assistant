"""Application entry point: wires config, UI, hotkeys, tray and the engine together."""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .config import LOG_DIR, ROOT_DIR, USER_PATH, load_config
from .events import Bus
from .i18n import load_language
from .orchestrator import Orchestrator
from .ui.hotkeys import HotkeyManager
from .ui.overlay import AnnotationManager
from .ui.window import JarvisWindow


def _setup_logging():
    LOG_DIR.mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(LOG_DIR / "jarvis.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _single_instance() -> bool:
    import win32api
    import win32event
    import winerror
    _single_instance.mutex = win32event.CreateMutex(None, False, "Local\\JarvisAssistantSingleton")
    return win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS


def _tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QRadialGradient(26, 24, 34)
    g.setColorAt(0, QColor("#e9fbff"))
    g.setColorAt(0.45, QColor("#23d5ff"))
    g.setColorAt(1, QColor("#3a6df0"))
    p.setBrush(g)
    p.setPen(Qt.NoPen)
    p.drawEllipse(6, 6, 52, 52)
    p.end()
    return QIcon(pm)


def main():
    load_dotenv(ROOT_DIR / ".env")
    _setup_logging()
    log = logging.getLogger("jarvis")
    if not _single_instance():
        log.info("Jarvis is already running")
        return 0

    cfg = load_config()
    lang = load_language(cfg.language)

    app = QApplication(sys.argv)
    app.setApplicationName(cfg.assistant_name)
    app.setQuitOnLastWindowClosed(False)
    icon = _tray_icon()
    app.setWindowIcon(icon)

    bus = Bus()
    orch = Orchestrator(cfg, lang, bus)

    hotkeys = list(cfg.hotkeys or [])
    toggle_label = next((h["keys"] for h in hotkeys if h.get("action") == "toggle"), "the hotkey")
    window = JarvisWindow(cfg, lang, bus, orch, toggle_label.replace("+", " + ").title())
    annotations = AnnotationManager(int(cfg.screen.annotation_seconds))
    bus.annotations.connect(annotations.show)
    bus.clear_annotations.connect(annotations.clear)

    # --- hotkeys
    hk = HotkeyManager([h["keys"] for h in hotkeys])

    def on_hotkey(i: int):
        h = hotkeys[i]
        action = h.get("action", "toggle")
        if action == "toggle":
            orch.trigger("hotkey")
        elif action == "prompt":
            orch.trigger("hotkey", h.get("prompt", ""), bool(h.get("with_screen", False)))
        elif action == "show_window":
            window.toggle_visible()
        elif action == "hide":
            if window.isVisible():
                window.fade_out()
        elif action == "type":
            typebox.toggle(window)
    hk.activated.connect(on_hotkey)

    # --- tray
    tray = QSystemTrayIcon(icon)
    tray.setToolTip(cfg.assistant_name)
    menu = QMenu()
    menu.addAction(QAction("Talk", menu, triggered=lambda: orch.trigger("hotkey")))
    menu.addAction(QAction("Show / hide", menu, triggered=window.toggle_visible))
    menu.addAction(QAction("New conversation", menu, triggered=orch.new_conversation))
    wake = QAction("Wake word", menu, checkable=True, checked=bool(cfg.wake_word.enabled))
    wake.toggled.connect(orch.set_wake_enabled)
    menu.addAction(wake)
    # "Show text": remembered between runs (QSettings), default from ui.show_text
    settings = QSettings("Jarvis", "Jarvis")
    show_text = settings.value("show_text", bool(cfg.ui.get("show_text", True)), type=bool)
    window.set_show_text(show_text)
    text_action = QAction("Show text", menu, checkable=True, checked=show_text)

    def on_show_text(on: bool):
        window.set_show_text(on)
        settings.setValue("show_text", on)
    text_action.toggled.connect(on_show_text)
    menu.addAction(text_action)

    # --- typing instead of talking (a small box; hide it with Esc or the menu) and silent mode
    from .ui.typebox import TypeBox
    typebox = TypeBox(orch)
    type_keys = next((h["keys"] for h in hotkeys if h.get("action") == "type"), "")
    type_action = QAction("Type a command" + (f"  ({type_keys.title()})" if type_keys else ""), menu,
                          checkable=True, checked=False)
    type_action.toggled.connect(lambda on: typebox.open(window) if on else typebox.hide())

    def on_typebox(visible: bool):
        type_action.blockSignals(True)
        type_action.setChecked(visible)
        type_action.blockSignals(False)
        settings.setValue("type_box", visible)
    typebox.visibility_changed.connect(on_typebox)
    menu.addAction(type_action)

    silent = settings.value("silent", bool(cfg.ui.get("silent", False)), type=bool)
    silent_action = QAction("Silent mode (text only, no voice)", menu, checkable=True, checked=silent)

    def on_silent(on: bool):
        orch.set_silent(on)
        settings.setValue("silent", on)
        if on and not text_action.isChecked():
            text_action.setChecked(True)          # the answer has to show somewhere
    silent_action.toggled.connect(on_silent)
    orch.set_silent(silent)
    menu.addAction(silent_action)

    def train_voice():
        # run the enrollment in its own console window (pythonw has none)
        import subprocess
        from pathlib import Path
        exe = Path(sys.executable)
        console_python = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
        subprocess.Popen([str(console_python), "-m", "jarvis.enroll"], cwd=str(ROOT_DIR),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    menu.addAction(QAction("Train my voice…", menu, triggered=train_voice))

    def train_face():
        import subprocess
        from pathlib import Path
        exe = Path(sys.executable)
        console_python = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
        subprocess.Popen([str(console_python), "-m", "jarvis.face_enroll"], cwd=str(ROOT_DIR),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    menu.addAction(QAction("Train my face…", menu, triggered=train_face))

    # --- video conversation (webcam): tray toggle, voice ("görüntülü konuşalım"), preview window
    from .ui.video import VideoWindow
    video_win = VideoWindow(orch, (cfg.get("persona") or {}).get("owner_name", ""))
    video_action = QAction("Video conversation (camera)", menu, checkable=True, checked=False)
    video_action.toggled.connect(orch.set_video)

    def on_video(on: bool):
        video_win.set_on(on)
        video_action.blockSignals(True)
        video_action.setChecked(on)
        video_action.blockSignals(False)
    bus.video_changed.connect(on_video)
    menu.addAction(video_action)

    def connect_phone():
        from .ui.phone_dialog import PhoneDialog
        dlg = PhoneDialog(orch, int((cfg.get("remote") or {}).get("port", 18765)))
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        window._phone_dialog = dlg   # keep a reference while it's open

    menu.addAction(QAction("Connect phone…", menu, triggered=connect_phone))

    # --- a WhatsApp call Jarvis placed: join in / take over / end it from the PC (only shown during the call)
    from .tools.whatsapp import RELAY
    wa_talk = QAction("WhatsApp call: talk too (PC mic)", menu, checkable=True, visible=False)
    wa_take = QAction("WhatsApp call: take over (Jarvis stops talking)", menu, visible=False)
    wa_end = QAction("WhatsApp call: end it", menu, visible=False)
    wa_talk.toggled.connect(lambda on: RELAY.set_talk(on, "pc"))
    wa_take.triggered.connect(lambda: RELAY.take_over("pc"))
    wa_end.triggered.connect(RELAY.end_call)
    for a in (wa_talk, wa_take, wa_end):
        menu.addAction(a)

    def on_wa_call(st: dict):
        for a in (wa_talk, wa_take, wa_end):
            a.setVisible(bool(st.get("active")))
        wa_talk.blockSignals(True)
        wa_talk.setChecked(bool(st.get("talk")) and st.get("source") == "pc")
        wa_talk.blockSignals(False)
        wa_take.setEnabled(not st.get("takeover"))
        if st.get("active"):
            name = st.get("name", "")
            wa_talk.setText(f"Call with {name}: talk too (PC mic)")
            wa_take.setText(f"Call with {name}: take over (Jarvis stops talking)")
            wa_end.setText(f"Call with {name}: end it")
    bus.wa_call.connect(on_wa_call)
    RELAY.listeners.append(bus.wa_call.emit)
    menu.addSeparator()
    menu.addAction(QAction("Open config.yaml", menu, triggered=lambda: os.startfile(USER_PATH)))

    def open_history():
        path = LOG_DIR / "history.md"
        if not path.exists():
            path.write_text("# Conversation history\n\n", encoding="utf-8")
        os.startfile(path)
    menu.addAction(QAction("Open history", menu, triggered=open_history))
    menu.addAction(QAction("Open logs", menu, triggered=lambda: os.startfile(LOG_DIR)))
    menu.addSeparator()
    menu.addAction(QAction("Quit", menu, triggered=app.quit))
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: window.toggle_visible() if r == QSystemTrayIcon.Trigger else None)
    tray.show()
    window.setContextMenuPolicy(Qt.CustomContextMenu)
    window.customContextMenuRequested.connect(lambda pos: menu.exec(window.mapToGlobal(pos)))

    def notify(title: str, message: str):
        log.warning("%s: %s", title, message)
        tray.showMessage(f"{cfg.assistant_name} · {title}", message, QSystemTrayIcon.Warning, 6000)
    bus.notify.connect(notify)
    hk.failed.connect(lambda m: notify("Hotkey", m))

    def shutdown():
        hk.stop()
        orch.shutdown()
    app.aboutToQuit.connect(shutdown)

    hk.start()
    orch.start()
    window.reveal()
    if settings.value("type_box", False, type=bool):
        QTimer.singleShot(800, lambda: typebox.open(window))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
