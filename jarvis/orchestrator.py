"""The engine: an asyncio state machine on a background thread.

    IDLE --wake word / hotkey--> LISTENING --end of speech--> THINKING (STT, LLM, tools)
      ^                                                          |  first audio
      |                                                          v
      +--------- follow-up window / done <----------------- SPEAKING
                                  CONFIRM: waiting for the user's yes/no on a risky action

The UI thread calls the thread-safe methods at the top (trigger, answer_confirm, ...);
the engine reports back only through Bus signals.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import threading
import webbrowser
from datetime import datetime

from . import screen
from .audio.player import Player, earcon
from .audio.router import AudioRouter
from .config import LOG_DIR
from .events import Bus, State
from .i18n import LanguagePack, normalize
from .llm import AgentCallbacks, AuthError, RefusedError, make_agent
from .safety import AuditLog
from .speech import make_stt, make_tts, make_wake_detector
from .speech.speaker import SentenceSplitter, Speaker
from .tools import ToolContext, load_builtin_tools
from .tools.shell import run_powershell_command

log = logging.getLogger(__name__)


class Orchestrator:
    def __init__(self, cfg, lang: LanguagePack, bus: Bus):
        self.cfg, self.lang, self.bus = cfg, lang, bus
        self.loop: asyncio.AbstractEventLoop | None = None
        self.state = State.LOADING
        self.wake_enabled = bool(cfg.wake_word.enabled)
        self._task: asyncio.Task | None = None
        self._confirm_future: asyncio.Future | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ thread-safe API (UI thread)
    def start(self):
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="engine", daemon=True)
        self._thread.start()

    def _call(self, fn, *args):
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(fn, *args)

    def trigger(self, source: str = "hotkey", prompt: str | None = None, with_screen: bool = False):
        self._call(self._on_trigger, source, prompt, with_screen)

    def answer_confirm(self, ok: bool):
        self._call(self._resolve_confirm, ok)

    def set_wake_enabled(self, on: bool):
        self._call(self._set_wake, on)

    def new_conversation(self):
        self._call(lambda: self.agent.reset())

    def shutdown(self):
        self._call(lambda: self._stop.set())
        if self._thread:
            self._thread.join(timeout=3)

    # ------------------------------------------------------------ startup
    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        cfg = self.cfg
        self.set_state(State.LOADING)
        self.audit = AuditLog(LOG_DIR / "actions.jsonl", cfg.safety.audit_log)
        self.player = Player(cfg.audio.output_device, on_level=self.bus.speak_level.emit)
        self.speaker = Speaker(make_tts(cfg, self.lang), self.player, on_start=self._on_speech_start)
        self.speaker.start()
        self.registry = load_builtin_tools()
        self.agent = make_agent(cfg, self.lang, self.registry)
        self.ctx = ToolContext(cfg=cfg, bus=self.bus, audit=self.audit, confirm=self._confirm)
        self.stt = make_stt(cfg, self.lang)
        self.router = AudioRouter(cfg.audio.input_device, on_level=self._on_mic_level)
        self.router.on_wake = lambda: self.trigger("wake")
        try:
            self.router.start()
        except Exception as e:
            log.exception("microphone failed")
            self.bus.notify.emit("Microphone", f"Couldn't open the microphone: {e}")

        async def load_wake():
            try:
                self.router.wake_detector = await asyncio.to_thread(make_wake_detector, cfg)
            except Exception as e:
                log.exception("wake word unavailable")
                self.bus.notify.emit("Wake word", f"Wake word disabled ({e}). Use the hotkey.")

        try:
            await asyncio.gather(asyncio.to_thread(self.stt.load), load_wake())
        except Exception as e:
            log.exception("STT failed to load")
            self.bus.notify.emit("Speech recognition", f"Whisper failed to load: {e}")
        self.set_state(State.IDLE)
        self.speaker.say(self.lang.t("ready"))
        await self._stop.wait()
        self.router.stop()
        self.player.close()

    # ------------------------------------------------------------ state
    def set_state(self, state: State):
        self.state = state
        self.bus.state_changed.emit(state.value)
        if not hasattr(self, "router"):
            return
        if state == State.IDLE:
            self.router.set_mode(AudioRouter.MODE_WAKE if self.wake_enabled else AudioRouter.MODE_OFF)
        elif state == State.SPEAKING and self.cfg.wake_word.interrupt_while_speaking and self.wake_enabled:
            self.router.set_mode(AudioRouter.MODE_WAKE)
        elif state in (State.THINKING, State.SPEAKING):
            self.router.set_mode(AudioRouter.MODE_OFF)

    def _set_wake(self, on: bool):
        self.wake_enabled = on
        if self.state == State.IDLE:
            self.set_state(State.IDLE)

    def _on_mic_level(self, level: float):
        if self.state in (State.LISTENING, State.CONFIRM):
            self.bus.mic_level.emit(level)

    def _on_speech_start(self):
        if self.state == State.THINKING:
            self.set_state(State.SPEAKING)

    # ------------------------------------------------------------ triggers
    def _on_trigger(self, source: str, prompt: str | None, with_screen: bool):
        if self.state == State.LOADING:
            return
        if self.state == State.LISTENING and prompt is None:
            if source != "wake":
                self.router.finish_recording()   # hotkey while listening = "I'm done talking"
            return
        if self.state in (State.THINKING, State.SPEAKING, State.CONFIRM):
            self._interrupt()
            if source != "wake" and prompt is None:
                return                           # hotkey while busy = stop
        self.bus.clear_annotations.emit()
        self.bus.show_window.emit()
        self.ctx.fg_hwnd = screen.foreground_window()
        self._task = asyncio.create_task(self._interaction(prompt, with_screen))

    def _interrupt(self):
        if self._task and not self._task.done():
            self._task.cancel()
        self.speaker.interrupt()
        self.router.set_mode(AudioRouter.MODE_OFF)
        self.bus.status.emit(self.lang.t("interrupted"))

    # ------------------------------------------------------------ one interaction
    async def _interaction(self, prompt: str | None, with_screen: bool, follow_up: bool = False):
        try:
            text = prompt
            if text is None:
                audio = await self._listen(self.cfg.audio.follow_up_s if follow_up else self.cfg.audio.no_speech_timeout_s,
                                           chime=not follow_up)
                if audio is None:
                    return
                self.set_state(State.THINKING)
                text = await asyncio.to_thread(self.stt.transcribe, audio)
                if not text:
                    return
            self.bus.transcript.emit(text)
            self.bus.response.emit("")
            self.bus.status.emit("")
            self.set_state(State.THINKING)
            if not await self._run_custom_command(text):
                await self._ask_llm(text, with_screen or self.lang.mentions_screen(text))
            if self.cfg.audio.follow_up_s and self.cfg.audio.follow_up_s > 0:
                await self._interaction(None, False, follow_up=True)
        except asyncio.CancelledError:
            raise
        except AuthError:
            await self._say_and_wait(self.lang.t("no_api_key"))
        except RefusedError:
            await self._say_and_wait(self.lang.t("refused"))
        except Exception as e:
            log.exception("interaction failed")
            self.bus.status.emit(f"Error: {e}")
            await self._say_and_wait(self.lang.t("error", error=type(e).__name__))
        finally:
            if asyncio.current_task() is self._task:
                self.set_state(State.IDLE)

    async def _say_and_wait(self, text: str):
        self.speaker.say(text)
        await self.speaker.wait_done()

    async def _listen(self, timeout_s: float, chime: bool = True, show_state: bool = True):
        """Record one utterance. Returns int16 audio, or None if nobody spoke."""
        if show_state:
            self.set_state(State.LISTENING)
        if chime and self.cfg.audio.earcons:
            self.player.enqueue(earcon("start"))
            await self.player.wait_done()        # don't record our own chime
        fut = self.loop.create_future()

        def done(reason, audio):
            self.loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result((reason, audio)))

        a = self.cfg.audio
        self.router.record(a.silence_ms, a.max_utterance_s, timeout_s, done)
        try:
            reason, audio = await fut
        finally:
            if not fut.done():
                self.router.set_mode(AudioRouter.MODE_OFF)
        return audio if reason == "done" else None

    async def _ask_llm(self, text: str, attach_screen: bool):
        content: list[dict] = []
        if attach_screen:
            s = self.cfg.screen
            cap = await asyncio.to_thread(screen.capture, "active_window", self.ctx.fg_hwnd, s.max_long_edge, s.jpeg_quality)
            self.ctx.last_capture = cap
            content += [cap.content_block(), {"type": "text", "text": cap.describe()}]
        content.append({"type": "text", "text": f"[{datetime.now():%A %d %B %Y, %H:%M}] {text}"})

        splitter, shown = SentenceSplitter(), []

        def on_text(delta: str):
            shown.append(delta)
            self.bus.response.emit("".join(shown))
            for sentence in splitter.feed(delta):
                self.speaker.say(sentence)

        def on_tool_start(name: str, args: dict):
            self.bus.status.emit(self.lang.t("using_tool", tool=name.replace("_", " ")))
            if not self.player.busy and self.state == State.SPEAKING:
                self.set_state(State.THINKING)

        def on_tool_end(name: str, is_error: bool):
            self.bus.status.emit("")
            if shown and not "".join(shown).endswith("\n"):
                on_text("\n\n")

        await self.agent.run_turn(content, self.ctx, AgentCallbacks(on_text, on_tool_start, on_tool_end))
        for sentence in splitter.flush():
            self.speaker.say(sentence)
        await self.speaker.wait_done()

    # ------------------------------------------------------------ confirmation
    async def _confirm(self, description: str) -> bool:
        self.set_state(State.CONFIRM)
        self.bus.confirm_request.emit(description)
        self.bus.show_window.emit()
        await self.speaker.wait_done()
        await self._say_and_wait(self.lang.t("confirm_prompt"))
        fut = self._confirm_future = self.loop.create_future()
        voice = asyncio.create_task(self._voice_confirm())

        def from_voice(t: asyncio.Task):
            if not fut.done() and not t.cancelled() and t.exception() is None and t.result() is not None:
                fut.set_result(t.result())
        voice.add_done_callback(from_voice)
        try:
            ok = await asyncio.wait_for(fut, timeout=60)
        except asyncio.TimeoutError:
            ok = False
        finally:
            voice.cancel()
            self._confirm_future = None
            self.bus.confirm_done.emit()
        if not ok:
            self.speaker.say(self.lang.t("confirm_denied"))
        self.set_state(State.THINKING)
        return ok

    async def _voice_confirm(self) -> bool | None:
        for _ in range(3):
            audio = await self._listen(10, chime=False, show_state=False)
            if audio is None:
                continue
            heard = await asyncio.to_thread(self.stt.transcribe, audio)
            self.bus.status.emit(f"“{heard}”")
            if self.lang.is_no(heard):
                return False
            if self.lang.is_yes(heard):
                return True
        return None   # leave it to the buttons

    def _resolve_confirm(self, ok: bool):
        if self._confirm_future and not self._confirm_future.done():
            self._confirm_future.set_result(ok)

    # ------------------------------------------------------------ local voice commands
    async def _run_custom_command(self, text: str) -> bool:
        said = normalize(text)
        best, score = None, 0.0
        for cmd in self.cfg.commands or []:
            for phrase in cmd.phrases:
                r = difflib.SequenceMatcher(None, said, normalize(phrase)).ratio()
                if r > score:
                    best, score = cmd, r
        if best is None or score < 0.82:
            return False
        action = best.action
        log.info("custom command %r (%.2f) -> %s", text, score, action)
        if action.type == "prompt":
            await self._ask_llm(action.prompt, bool(action.get("with_screen", False)))
            return True
        if best.get("say"):
            self.speaker.say(best.say)
        if action.type == "open_app":
            await self.registry.execute("open_application", {"name": action.target}, self.ctx)
        elif action.type == "open_url":
            webbrowser.open(action.url)
        elif action.type == "powershell":   # written by the user in config.yaml -> trusted
            await asyncio.to_thread(run_powershell_command, action.command, float(self.cfg.safety.shell_timeout_s))
        elif action.type == "keys":
            import pyautogui
            await asyncio.to_thread(pyautogui.hotkey, *action["keys"])
        self.audit.write(tool="custom_command", args={"phrase": text, "action": dict(action)}, decision="config")
        await self.speaker.wait_done()
        return True
