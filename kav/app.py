"""Application entry point: wires config, UI, hotkeys, tray and the engine together."""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .config import LOG_DIR, ROOT_DIR, USER_PATH, load_config
from .events import Bus
from .i18n import load_language
from .orchestrator import Orchestrator
from .ui.hotkeys import HotkeyManager
from .ui.overlay import AnnotationManager
from .ui.window import KavWindow


def _setup_logging():
    LOG_DIR.mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(LOG_DIR / "kav.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")]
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
    _single_instance.mutex = win32event.CreateMutex(None, False, "Local\\KavAssistantSingleton")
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
    load_dotenv(ROOT_DIR / ".env", override=True)    # the key in .env wins over an old one left in the environment
    _setup_logging()
    log = logging.getLogger("kav")
    if not _single_instance():
        log.info("Kav is already running")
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
    window = KavWindow(cfg, lang, bus, orch, toggle_label.replace("+", " + ").title())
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
        elif action == "hud":
            hud_action.toggle()
        elif action in ("approve", "deny"):
            hud.answer("y" if action == "approve" else "n")   # only acts while an approval is waiting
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
    settings = QSettings("Kav", "Kav")
    if not settings.allKeys():                    # choices saved under the app's first name
        old = QSettings("Jarvis", "Jarvis")
        for k in old.allKeys():
            settings.setValue(k, old.value(k))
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

    # --- HUD panels (right edge of the screen; click-through; hide with the menu, the hotkey or by voice)
    from .ui.hud import Hud
    hud = Hud(cfg, orch)
    orch.hud = hud
    from .ui.kavcam import KavCamera                     # Kav's picture as a camera in WhatsApp video calls
    kav_camera = KavCamera(bus, cfg.assistant_name, orch.lang.stt_language)
    bus.kavcam.connect(kav_camera.set_on)               # a bound method: runs on the GUI thread (queued)                                       # the phone's video call HUD reads weather / GPU from it
    hud.on_edit = lambda: typebox.open(window)          # "Edit" on the approval card: type what to do instead
    orch.hud_card = hud.card_requested.emit             # show_card tool (any thread -> Qt thread)
    hud_keys = next((h["keys"] for h in hotkeys if h.get("action") == "hud"), "")
    hud_on = settings.value("hud", bool((cfg.get("hud") or {}).get("show", False)), type=bool)
    hud_action = QAction("HUD panels" + (f"  ({hud_keys.title()})" if hud_keys else ""), menu,
                         checkable=True, checked=hud_on)

    def on_hud(on: bool):
        hud.setVisible(on)
        settings.setValue("hud", on)
        hud_action.blockSignals(True)
        hud_action.setChecked(on)
        hud_action.blockSignals(False)
    hud_action.toggled.connect(on_hud)
    bus.hud_changed.connect(on_hud)                  # "Kav, HUD'u kapat" (hud tool)
    menu.addAction(hud_action)
    arrange_action = QAction("Move HUD panels…", menu)
    arrange_action.triggered.connect(lambda: (on_hud(True), hud.arrange(True)))
    bus.hud_arrange.connect(lambda on: (on_hud(True), hud.arrange(on)))   # "panelleri taşı"
    menu.addAction(arrange_action)

    # --- HUD widgets: add your own small cards and icons
    from .ui.widgets import KINDS, find_app, parse_date  # noqa: F401
    board = hud.board
    widget_actions: list[QAction] = []
    W = board.L

    def add_widget(kind: str, **extra):
        on_hud(True)
        board.add(kind, **extra)

    def ask(title: str, label: str) -> str:
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(None, title, label)
        return text.strip() if ok else ""

    def add_app_icon():
        name = ask(W("İkon ekle", "Add an icon"), W("Uygulama adı ya da site (ör. WhatsApp, youtube.com):",
                                                  "App name or website (e.g. WhatsApp, youtube.com):"))
        if name:
            on_hud(True)
            board.add_app(name)

    def add_note():
        text = ask(W("Not ekle", "Add a note"), W("Not:", "Note:"))
        if text:
            add_widget("note", text=text[:300])

    def add_countdown():
        when = ask(W("Geri sayım ekle", "Add a countdown"), W("Tarih (ör. 05.01.2027 ya da 05.01.2027 14:00):",
                                                           "Date (e.g. 2027-01-05 or 2027-01-05 14:00):"))
        if not when:
            return
        if parse_date(when) is None:
            tray.showMessage("HUD", W("Bu tarihi anlayamadım.", "I couldn't read that date."), QSystemTrayIcon.Warning, 5000)
            return
        add_widget("countdown", date=when, text=ask(W("Geri sayım ekle", "Add a countdown"), W("Ne için?", "What for?"))[:60])
    for w_kind, w_info in KINDS.items():
        if w_info[4]:
            a = QAction(board.label(w_kind), menu, checkable=True, checked=board.has(w_kind))
            a.setData(w_kind)
            a.triggered.connect(lambda on, k=w_kind: add_widget(k) if on else board.remove_like(k))
            widget_actions.append(a)
    board.changed.connect(lambda: [a.setChecked(board.has(a.data())) for a in widget_actions])
    for w_text, w_fn in ((W("Uygulama ya da site ikonu ekle…", "Add an app or website icon…"), add_app_icon),
                         (W("Not ekle…", "Add a note…"), add_note), (W("Geri sayım ekle…", "Add a countdown…"), add_countdown)):
        a = QAction(w_text, menu)
        a.triggered.connect(lambda _=False, f=w_fn: f())
        widget_actions.append(a)
    if hud_on:
        QTimer.singleShot(1200, hud.show)

    sec_action = QAction("Security mode (lock when I leave, alert on strangers)", menu, checkable=True, checked=False)
    sec_action.toggled.connect(orch.set_security)

    def on_security(on: bool):
        sec_action.blockSignals(True)
        sec_action.setChecked(on)
        sec_action.blockSignals(False)
    bus.security_changed.connect(on_security)
    menu.addAction(sec_action)

    busy_action = QAction(f"Busy mode ({cfg.assistant_name} answers my WhatsApp calls)", menu, checkable=True, checked=False)
    busy_action.toggled.connect(orch.set_busy)

    def on_busy(on: bool):
        busy_action.blockSignals(True)
        busy_action.setChecked(on)
        busy_action.blockSignals(False)
        settings.setValue("busy", on)
        tray.setToolTip(cfg.assistant_name + (" · busy mode: answering WhatsApp calls" if on else ""))
    bus.busy_changed.connect(on_busy)
    menu.addAction(busy_action)
    if settings.value("busy", False, type=bool):
        busy_action.setChecked(True)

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

    def train_voice(language: str):
        # run the enrollment in its own console window (pythonw has none)
        import subprocess
        from pathlib import Path
        exe = Path(sys.executable)
        console_python = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
        subprocess.Popen([str(console_python), "-m", "kav.enroll", "--lang", language], cwd=str(ROOT_DIR),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    train_tr = QAction("Türkçe eğit…", menu, triggered=lambda: train_voice("tr"))
    train_en = QAction("Train in English…", menu, triggered=lambda: train_voice("en"))

    def train_face():
        import subprocess
        from pathlib import Path
        exe = Path(sys.executable)
        console_python = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
        subprocess.Popen([str(console_python), "-m", "kav.face_enroll"], cwd=str(ROOT_DIR),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    menu.addAction(QAction("Train my face…", menu, triggered=train_face))

    # --- video conversation (webcam): tray toggle, voice ("görüntülü konuşalım"), preview window
    from .ui.video import VideoWindow
    video_win = VideoWindow(orch, (cfg.get("persona") or {}).get("owner_name", ""), hud=hud)
    video_action = QAction("Video conversation (camera)", menu, checkable=True, checked=False)
    video_action.toggled.connect(orch.set_video)

    def on_video(on: bool):
        video_win.set_on(on)
        video_action.blockSignals(True)
        video_action.setChecked(on)
        video_action.blockSignals(False)
    bus.video_changed.connect(on_video)
    menu.addAction(video_action)

    # hand menu: each hand opens its own ring with an open palm; move toward an item, pinch to pick, fist = back
    from .ui.gesture_menu import GestureMenu
    tr = orch.lang.stt_language == "tr"
    gesture_menu = GestureMenu(tr)
    _geo = QGuiApplication.primaryScreen().geometry()
    orch.gesture_aspect = _geo.width() / max(1, _geo.height())
    bus.gesture_state.connect(gesture_menu.show_state)
    gesture_action = QAction("Hand menu (camera)", menu, checkable=True, checked=False)
    gesture_action.toggled.connect(orch.set_gestures)

    def on_gestures(on: bool):
        gesture_action.blockSignals(True)
        gesture_action.setChecked(on)
        gesture_action.blockSignals(False)
    bus.gestures_changed.connect(on_gestures)
    if (cfg.get("gestures") or {}).get("enabled", False):
        QTimer.singleShot(3000, lambda: orch.set_gestures(True))

    def connect_phone():
        from .ui.phone_dialog import PhoneDialog
        dlg = PhoneDialog(orch, int((cfg.get("remote") or {}).get("port", 18765)))
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        window._phone_dialog = dlg   # keep a reference while it's open

    menu.addAction(QAction("Connect phone…", menu, triggered=connect_phone))
    if "--connect-phone" in sys.argv:              # python -m kav --connect-phone: open it right after starting
        QTimer.singleShot(2500, connect_phone)

    def connect_browser():
        from PySide6.QtWidgets import QApplication, QMessageBox
        from .browser_bridge import browser_token
        from .config import ROOT_DIR as ROOT
        ext = ROOT / "browser_extension"
        QApplication.clipboard().setText(browser_token())
        box = QMessageBox(QMessageBox.Icon.Information, "Connect browser",
                          f"{cfg.assistant_name} can read and use web pages in Chrome or Edge without touching your mouse.\n\n"
                          "1. Open chrome://extensions (or edge://extensions) and turn on Developer mode.\n"
                          "2. Click “Load unpacked” and choose the folder that opens now:\n"
                          f"     {ext}\n"
                          "3. Click the J icon in the toolbar, paste the pairing code (already copied) "
                          "and press Connect.", parent=window)
        box.setWindowModality(Qt.WindowModality.WindowModal)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        os.startfile(ext)
        box.show()

    menu.addAction(QAction("Connect browser…", menu, triggered=connect_browser))

    # --- a WhatsApp call Kav placed: join in / take over / end it from the PC (only shown during the call)
    from .tools.whatsapp import RELAY
    wa_talk = QAction("WhatsApp call: talk too (PC mic)", menu, checkable=True, visible=False)
    wa_take = QAction(f"WhatsApp call: take over ({cfg.assistant_name} stops talking)", menu, visible=False)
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
            wa_take.setText(f"Call with {name}: take over ({cfg.assistant_name} stops talking)")
            wa_end.setText(f"Call with {name}: end it")
    bus.wa_call.connect(on_wa_call)
    RELAY.listeners.append(bus.wa_call.emit)
    def open_history():
        path = LOG_DIR / "history.md"
        if not path.exists():
            path.write_text("# Conversation history\n\n", encoding="utf-8")
        os.startfile(path)
    cfg_action = QAction("Open config.yaml", menu, triggered=lambda: os.startfile(USER_PATH))
    hist_action = QAction("Conversation history", menu, triggered=open_history)
    logs_action = QAction("Logs", menu, triggered=lambda: os.startfile(LOG_DIR))
    quit_action = QAction("Quit", menu, triggered=app.quit)

    def restart():
        """Start a fresh Kav (after this one has exited and freed the single-instance lock), then quit."""
        import subprocess
        args = [a for a in sys.argv if a != "--connect-phone"]
        if args and args[0].endswith("__main__.py"):
            args = ["-m", "kav"] + args[1:]
        relaunch = "import time, subprocess, sys; time.sleep(4); subprocess.Popen(sys.argv[1:])"
        subprocess.Popen([sys.executable, "-c", relaunch, sys.executable, *args], cwd=str(ROOT_DIR),
                         creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS)
        app.quit()
    bus.restart_requested.connect(restart)
    restart_action = QAction("Restart", menu, triggered=restart)

    # --- personality: Kav / girlfriend / private (red and black), and a female voice
    from PySide6.QtGui import QActionGroup
    modes = QActionGroup(menu)
    modes.setExclusive(True)
    mode_actions = {}
    for m_key, m_text in (("kav", cfg.assistant_name), ("girlfriend", "Girlfriend mode"), ("private", "Private mode")):
        a = QAction(m_text, menu, checkable=True)
        a.setActionGroup(modes)
        a.triggered.connect(lambda _=False, k=m_key: orch.set_mode(k))
        mode_actions[m_key] = a
    from .speech import VOICE_CHOICES, own_voice_ready
    voices = QActionGroup(menu)
    voices.setExclusive(True)
    voice_actions = {}
    saved_voice = settings.value("voice", "own" if cfg.tts.engine == "xtts" else "", type=str)
    for v_key, v_text in VOICE_CHOICES:
        if v_key == "own" and not own_voice_ready(cfg):
            continue
        a = QAction(v_text, menu, checkable=True)
        a.setActionGroup(voices)
        a.triggered.connect(lambda _=False, k=v_key: (orch.set_voice(k), settings.setValue("voice", k)))
        voice_actions[v_key] = a
    saved_voice = saved_voice if saved_voice in voice_actions else ""
    voice_actions[saved_voice].setChecked(True)
    orch.set_voice(saved_voice, preview=False)
    female_on = settings.value("female_voice", False, type=bool)
    female_action = QAction("Female voice", menu, checkable=True, checked=female_on)
    female_action.toggled.connect(lambda on: (orch.set_female_voice(on), settings.setValue("female_voice", on)))
    orch.set_female_voice(female_on)

    backends = QActionGroup(menu)
    backends.setExclusive(True)
    backend_actions = {}
    for k_key, k_text in (("pro", "Claude Pro (subscription)"), ("api", "API tokens")):
        a = QAction(k_text, menu, checkable=True)
        a.setActionGroup(backends)
        a.triggered.connect(lambda _=False, k=k_key: (orch.set_backend(k), settings.setValue("backend", k)))
        backend_actions[k_key] = a
    saved_backend = settings.value("backend", (cfg.get("pro") or {}).get("default", "pro"), type=str)
    saved_backend = saved_backend if saved_backend in backend_actions else "pro"
    backend_actions[saved_backend].setChecked(True)
    orch.set_backend(saved_backend)

    def on_backend(k: str):                         # switched by itself (Pro limit -> you said yes to API)
        if k in backend_actions:
            backend_actions[k].setChecked(True)
            settings.setValue("backend", k)
    bus.backend_changed.connect(on_backend)

    brains = QActionGroup(menu)
    brains.setExclusive(True)
    brain_actions = {}
    for b_key, b_text in (("fast", "Fast (Haiku)"), ("balanced", "Balanced (Sonnet)"), ("smart", "Smart (Opus)")):
        a = QAction(b_text, menu, checkable=True)
        a.setActionGroup(brains)
        a.triggered.connect(lambda _=False, k=b_key: (orch.set_brain(k), settings.setValue("brain", k)))
        brain_actions[b_key] = a
    from .llm.claude import BRAINS
    default_brain = next((k for k, m in BRAINS.items() if m == cfg.llm.model), "fast")
    saved_brain = settings.value("brain", default_brain, type=str)
    saved_brain = saved_brain if saved_brain in brain_actions else "fast"
    brain_actions[saved_brain].setChecked(True)
    orch.set_brain(saved_brain)

    langs = QActionGroup(menu)
    langs.setExclusive(True)
    lang_actions = {}
    for l_key, l_text in (("tr", "Türkçe"), ("en", "English"), ("auto", "Auto (the one I speak)")):
        a = QAction(l_text, menu, checkable=True)
        a.setActionGroup(langs)
        a.triggered.connect(lambda _=False, k=l_key: (orch.set_language_mode(k), settings.setValue("language", k)))
        lang_actions[l_key] = a
    saved_lang = settings.value("language", str(cfg.get("language_mode", "tr")), type=str)
    if saved_lang not in lang_actions:
        saved_lang = cfg.language if cfg.language in lang_actions else "auto"
    lang_actions[saved_lang].setChecked(True)
    orch.set_language_mode(saved_lang)

    def on_language(code: str):                     # "speak English" said out loud
        if code in lang_actions:
            lang_actions[code].setChecked(True)
            settings.setValue("language", code)
    bus.language_changed.connect(on_language)

    watch_action = QAction("Watch my screen", menu, checkable=True, checked=False)
    watch_action.triggered.connect(lambda on: orch.set_screen_watch(on))

    def on_watch(on: bool):
        watch_action.blockSignals(True)
        watch_action.setChecked(on)
        watch_action.blockSignals(False)
    bus.screen_watch_changed.connect(on_watch)

    places = QActionGroup(menu)
    places.setExclusive(True)
    place_actions = {}
    for p_key, p_text in (("bottom-right", "Bottom right"), ("bottom-center", "Bottom center"),
                          ("bottom-left", "Bottom left"), ("center", "Center"),
                          ("top-right", "Top right"), ("top-left", "Top left")):
        a = QAction(p_text, menu, checkable=True)
        a.setActionGroup(places)
        a.triggered.connect(lambda _=False, k=p_key: (window.set_position(k), settings.setValue("position", k)))
        place_actions[p_key] = a
    saved_place = settings.value("position", cfg.ui.get("position", "bottom-right"), type=str)
    saved_place = saved_place if saved_place in place_actions else "bottom-right"
    place_actions[saved_place].setChecked(True)
    window.set_position(saved_place)

    # --- the styled menu (same actions, grouped; the plain `menu` only owns them)
    from .ui.menu import KavMenu
    acts = {a.text().split("  (")[0]: a for a in menu.actions()}
    nice = KavMenu(cfg.assistant_name)

    def key(action: str) -> str:
        return next((h["keys"] for h in hotkeys if h.get("action") == action), "").replace("+", " + ").title()
    nice.section("Voice")
    nice.item(acts["Talk"], "talk", key("toggle"), f"Start talking (or stop {cfg.assistant_name})")
    nice.item(type_action, "type", key("type"), "A box for typing commands instead of speaking")
    nice.item(wake, "wake", "", f"Listen for “Hey {cfg.assistant_name}”")
    nice.item(silent_action, "silent", "", "Answers only as text, no voice on the PC")
    nice.item(acts["New conversation"], "new", "", "Forget the current conversation")
    nice.section("Display")
    nice.item(acts["Show / hide"], "show", key("show_window"))
    nice.item(text_action, "text", "", "Status, what you said and the answer under the orb")
    nice.item(hud_action, "hud", key("hud"), "Clock, weather, schedule, calls and system on the screen edge")
    nice.item(arrange_action, "", "", "Drag the panels away from what you're working on")
    widget_menu = nice.submenu(W("HUD widget'ları", "HUD widgets"), "hud", W(
        "Kendi ikonlarını ve kartlarını ekle; sürükle, sağ tıkla: boyut / kaldır",
        "Add your own icons and cards; drag them, right-click one for its size or to remove it"))
    for a in widget_actions:
        widget_menu.addAction(a)
    nice.item(video_action, "video", "", f"{cfg.assistant_name} sees you through the webcam")
    nice.item(gesture_action, "video", "", "Open your palm to the webcam: a menu opens; point, pinch or hold to pick, "
                                           "fist to close")
    nice.item(watch_action, "show", "", "Sees what you show and scroll through, not just one screenshot "
                                        "(sent only with your next request)")
    place_menu = nice.submenu("Position", "", "Where the orb sits on the screen")
    for a in place_actions.values():
        place_menu.addAction(a)
    nice.section("Language")
    nice.item(lang_actions["tr"], "", "", "Always Turkish; no “Türkçe mi, İngilizce mi?”")
    nice.item(lang_actions["en"], "", "", "Always English")
    nice.item(lang_actions["auto"], "", "", "Answers in the language you spoke")
    nice.section("Personality")
    nice.item(mode_actions["kav"], "", "", "The usual butler")
    nice.item(mode_actions["girlfriend"], "", "", "Sweet, affectionate and flirty; female voice")
    nice.item(mode_actions["private"], "", "", "No butler manners, no lectures, plays along with roleplay; "
                                                    "PC actions run without asking (the block list still applies)")
    nice.item(female_action, "", "", "Use a female voice in every mode")
    voice_menu = nice.submenu(f"{cfg.assistant_name}'s voice", "", "How it sounds: its own cloned voice or a ready-made "
                                                                   "one; changes at once")
    for a in voice_actions.values():
        voice_menu.addAction(a)
    # settings: each a choice, applied at once and remembered (QSettings); the phone mirrors them
    tr_ = orch.lang.stt_language == "tr"
    L_ = (lambda t, e: t if tr_ else e)                                                          # noqa: E731
    setting_rows = [
        ("speech_rate", L_("Konuşma hızı", "Speaking speed"), "normal",
         [("slow", L_("Yavaş", "Slow")), ("normal", L_("Normal", "Normal")), ("fast", L_("Hızlı", "Fast"))]),
        ("reply_length", L_("Cevap uzunluğu", "Answer length"), "normal",
         [("short", L_("Kısa", "Short")), ("normal", L_("Normal", "Normal")), ("detailed", L_("Detaylı", "Detailed"))]),
        ("persona_style", L_("Kişilik tarzı", "Personality style"),
         str(((cfg.get("persona") or {}) if isinstance(cfg.get("persona"), dict) else {}).get("style", "classic")),
         [("classic", L_("Klasik", "Classic")), ("butler", L_("Uşak", "Butler")),
          ("friend", L_("Arkadaş", "Friend")), ("professional", L_("Profesyonel", "Professional"))]),
        ("follow_up", L_("Cevaptan sonra dinleme", "Keep listening after"), str(int(cfg.audio.get("follow_up_s", 8) or 0)),
         [("0", L_("Kapalı", "Off")), ("5", "5 s"), ("8", "8 s"), ("15", "15 s")]),
        ("meeting_auto", L_("Toplantı notu", "Meeting notes"), str((cfg.get("meeting") or {}).get("auto", "offer")),
         [("offer", L_("Teklif et", "Offer")), ("always", L_("Otomatik başlat", "Start by itself")),
          ("off", L_("Kapalı", "Off"))]),
    ]
    settings_menu = nice.submenu(L_("Ayarlar", "Settings"), "config", L_("Hız, cevap uzunluğu, kişilik, dinleme, "
                                                                        "toplantı; hemen uygulanır",
                                                                        "Speed, answer length, personality, listening, "
                                                                        "meetings; applied at once"))
    for s_key, s_title, s_default, s_opts in setting_rows:
        sm = settings_menu.addMenu(s_title)
        grp = QActionGroup(sm)
        grp.setExclusive(True)
        saved_v = settings.value("set_" + s_key, s_default, type=str)
        if saved_v not in [o for o, _ in s_opts]:
            saved_v = s_default if s_default in [o for o, _ in s_opts] else s_opts[0][0]
        for o_key, o_text in s_opts:
            a = QAction(o_text, sm, checkable=True, checked=(o_key == saved_v))
            a.setActionGroup(grp)
            a.triggered.connect(lambda _=False, k=s_key, v=o_key: (orch.apply_setting(k, v), settings.setValue("set_" + k, v)))
            sm.addAction(a)
        orch.apply_setting(s_key, saved_v)
    brain_menu = nice.submenu("Brain", "", "Fast is ~40x cheaper than Smart and enough for everyday commands")
    for a in brain_actions.values():
        brain_menu.addAction(a)
    account_menu = nice.submenu("Account", "", "Claude Pro uses your subscription's usage instead of API tokens; "
                                                "when it runs out, Kav asks before switching to tokens")
    for a in backend_actions.values():
        account_menu.addAction(a)
    nice.section("Modes")
    nice.item(sec_action, "security", "", "Lock the PC when you leave; photo alert if someone else uses it")
    nice.item(busy_action, "busy", "", f"{cfg.assistant_name} answers your WhatsApp calls and takes a message")
    call_head = nice.section("Live call")
    nice.item(wa_talk, "mic")
    nice.item(wa_take, "takeover")
    nice.item(wa_end, "hangup")
    call_head.setVisible(False)
    bus.wa_call.connect(lambda st: call_head.setVisible(bool(st.get("active"))))
    nice.section("Setup")
    nice.item(acts["Connect phone…"], "phone", "", "Pair your phone (QR code)")
    nice.item(acts["Connect browser…"], "", "", f"Let {cfg.assistant_name} use Chrome / Edge without your mouse")
    train_menu = nice.submenu("Train my voice", "voice", "Your voice, the wake phrase and the words it mishears")
    train_menu.addAction(train_tr)
    train_menu.addAction(train_en)
    nice.item(acts["Train my face…"], "face")
    from .ui.extras import Extras
    extras = Extras(nice, orch, bus, cfg, settings, app.quit, tr_)      # dashboard, connected apps, updates  # noqa: F841
    nice.item(cfg_action, "config")
    nice.item(hist_action, "history")
    nice.item(logs_action, "logs")
    nice.addSeparator()
    nice.item(restart_action, "", "", f"Restart {cfg.assistant_name} (loads changes to its code)")
    nice.item(quit_action, "quit")
    status_text = {"idle": (f"Online · say “Hey {cfg.assistant_name}”", "#2bffb8"), "listening": ("Listening…", "#00e5ff"),
                   "thinking": ("Thinking…", "#b36bff"), "speaking": ("Speaking…", "#4d8bff"),
                   "confirm": ("Waiting for your OK", "#ffb02e"), "loading": ("Starting up…", "#8794ad")}
    bus.state_changed.connect(lambda s: nice.set_status(*status_text.get(s, (s.title(), "#8794ad"))))
    nice.set_status(*status_text["loading"])
    plain_menu, menu = menu, nice                    # keep the owner of the actions alive
    from .ui.phone_menu import PhoneMenu
    orch.phone_menu = PhoneMenu(nice, getattr(orch, "audit", None))   # the same menu in the phone app (☰)

    def on_mode(mode: str):
        for k, a in mode_actions.items():
            a.blockSignals(True)
            a.setChecked(k == mode)
            a.blockSignals(False)
        settings.setValue("mode", mode)
        window.orb.set_theme(mode)
        nice.set_theme(mode)
        hud.set_theme(mode)
        gesture_menu.set_theme(mode)
        tray.setToolTip(cfg.assistant_name + {"girlfriend": " · girlfriend mode", "private": " · PRIVATE MODE"}.get(mode, ""))
    bus.mode_changed.connect(on_mode)
    saved_mode = settings.value("mode", "kav", type=str)
    if saved_mode not in ("girlfriend", "private"):
        saved_mode = "kav"
    on_mode(saved_mode)
    orch.set_mode(saved_mode)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: window.toggle_visible() if r == QSystemTrayIcon.Trigger else None)
    tray.show()
    window.setContextMenuPolicy(Qt.CustomContextMenu)
    window.customContextMenuRequested.connect(lambda pos: menu.exec(window.mapToGlobal(pos)))
    typebox.menu_requested.connect(lambda at: menu.exec(at))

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
