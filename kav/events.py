"""Assistant states and the Qt signal bus between the engine thread and the UI thread.

The engine (asyncio, background thread) only ever *emits* these signals; Qt queues them
onto the GUI thread automatically. The UI talks back through Orchestrator's thread-safe
methods (trigger, answer_confirm, ...).
"""
from __future__ import annotations

from enum import Enum

from PySide6.QtCore import QObject, Signal


class State(str, Enum):
    LOADING = "loading"
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    CONFIRM = "confirm"
    ERROR = "error"


class Bus(QObject):
    state_changed = Signal(str)          # State value
    kavcam = Signal(bool)                # Kav's picture as a camera (WhatsApp video calls) on / off
    mic_level = Signal(float)            # 0..1
    speak_level = Signal(float)          # 0..1
    transcript = Signal(str)             # what the user said
    response = Signal(str)               # full markdown of the current answer (replace, not append)
    status = Signal(str)                 # small status line ("Using run_powershell…")
    confirm_request = Signal(str)        # description of the action awaiting approval
    confirm_done = Signal()
    annotations = Signal(object)         # list[dict] regions already mapped to screen coords
    clear_annotations = Signal()
    show_window = Signal()
    notify = Signal(str, str)            # title, message (tray balloon)
    video_changed = Signal(bool)         # video conversation (webcam) on/off
    restart_requested = Signal()         # self-repair: relaunch Kav to load the fixed code
    language_changed = Signal(str)       # tr / en / auto (the menu follows a spoken "speak English")
    screen_watch_changed = Signal(bool)  # active screen watching on / off (the menu follows)
    gesture_state = Signal(object)        # hands.MenuState for the hand menu overlay
    gestures_changed = Signal(bool)       # hand menu on / off (the tray menu follows)
    backend_changed = Signal(str)        # pro (Claude subscription) / api (tokens); the menu follows
    mode_changed = Signal(str)           # personality mode: kav | girlfriend | private (UI theme follows)
    security_changed = Signal(bool)      # security mode (webcam guard) on/off
    hud_changed = Signal(bool)           # HUD panels shown/hidden
    hud_arrange = Signal(bool)           # HUD arrange mode: move the panels with the mouse
    busy_changed = Signal(bool)          # busy mode: Kav answers incoming WhatsApp calls
    wa_call = Signal(object)             # WhatsApp call Kav placed: dict(active, name, talk, source, takeover)
