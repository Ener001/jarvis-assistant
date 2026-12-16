"""Streaming speech: LLM text deltas -> sentences -> TTS -> gapless playback.

The first sentence starts playing while the model is still writing the rest, which is
what makes the assistant feel real-time. Code blocks and anything after a line that is
just '---' are display-only (shown in the UI panel, never spoken).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Callable

from ..audio.player import Player

log = logging.getLogger(__name__)

_BOUNDARY = re.compile(r"(?<=[.!?…])\s+|\n+")
_FENCE_OR_RULE = ("```", "---")


def clean_for_speech(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)      # links/images -> label
    text = re.sub(r"`([^`]*)`", r"\1", text)                     # inline code
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"^\s*([-•]|\d+\.)\s+", "", text, flags=re.M)  # bullets / numbering
    text = re.sub(r"[*_#>|~]+", " ", text)                       # markdown symbols
    return re.sub(r"\s+", " ", text).strip()


class SentenceSplitter:
    """Incrementally turns streamed markdown into speakable sentences."""

    def __init__(self):
        self.text = ""            # speakable text not yet emitted
        self.line = ""            # current line while we can't yet tell if it's a fence/rule
        self.committed = False    # current line known to be ordinary text
        self.in_code = False
        self.display_only = False

    def _speaking(self) -> bool:
        return not (self.in_code or self.display_only)

    def feed(self, delta: str) -> list[str]:
        for piece in re.split(r"(\n)", delta):
            if piece == "\n":
                self._end_line()
            elif self.committed:
                if self._speaking():
                    self.text += piece
            else:
                self.line += piece
                head = self.line.lstrip()
                if len(head) >= 4 and not head.startswith(_FENCE_OR_RULE):
                    if self._speaking():
                        self.text += self.line
                    self.line, self.committed = "", True
        return self._emit(final=False)

    def flush(self) -> list[str]:
        self._end_line()
        return self._emit(final=True)

    def _end_line(self):
        if not self.committed:
            s = self.line.strip()
            if s.startswith("```"):
                self.in_code = not self.in_code
            elif re.fullmatch(r"-{3,}", s):
                self.display_only = True
            elif self._speaking():
                self.text += self.line
        if self._speaking():
            self.text += "\n"
        self.line, self.committed = "", False

    def _emit(self, final: bool) -> list[str]:
        out, start = [], 0
        for m in _BOUNDARY.finditer(self.text):
            chunk = self.text[start:m.start()]
            if len(chunk.strip()) >= 12 or "\n" in m.group():
                out.append(chunk)
                start = m.end()
        self.text = self.text[start:]
        if final:
            out.append(self.text)
            self.text = ""
        return [c for c in map(clean_for_speech, out) if c]


class Speaker:
    def __init__(self, tts, player: Player, on_start: Callable[[], None] | None = None):
        self.tts, self.player, self.on_start = tts, player, on_start
        self._q: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
        self._gen = 0
        self._pending = 0
        self._worker: asyncio.Task | None = None
        self._play_end = 0.0                 # when what's queued in the player will have been heard (monotonic)
        self.quiet = False                   # the phone's screen went off mid-answer: nothing is said

    def start(self):
        self._worker = asyncio.create_task(self._run())

    def say(self, text: str):
        text = text.strip()
        if text:
            self._pending += 1
            self._q.put_nowait((self._gen, text))

    def interrupt(self):
        self._gen += 1
        while not self._q.empty():
            self._q.get_nowait()
        self._pending = 0
        self.player.stop()
        self._play_end = 0.0

    async def wait_done(self):
        while self._pending > 0:
            await asyncio.sleep(0.05)
        await self.player.wait_done()

    def _busy_voice(self) -> bool:
        tts = self.tts
        if hasattr(tts, "engines"):
            tts = tts.engines.get(tts.language) or next(iter(tts.engines.values()))
        return bool(getattr(tts, "prefer_stream", False))

    def _streamer(self):
        """The voice's streaming call, if it has one (the cloned voice)."""
        tts = self.tts
        if hasattr(tts, "engines"):
            tts = tts.engines.get(tts.language) or next(iter(tts.engines.values()))
        return getattr(tts, "synthesize_stream", None)

    async def _gather(self, gen: int, text: str) -> tuple[str, int]:
        """For voices that sound better with whole passages (tts.merge_chars): join the sentences waiting behind this
        one, and while the previous piece is still playing, wait a little for more of the answer. The first piece
        of an answer goes at once."""
        cap = int(getattr(self.tts, "merge_chars", 0) or 0)
        n = 1
        if not cap:
            return text, n
        rate = float(getattr(self.tts, "chars_per_s", 30.0))                # how fast this voice makes speech
        left = lambda: max(0.0, self._play_end - time.monotonic())          # noqa: E731  (still to be heard, s)
        # as much as can be made before what's playing runs out: short pieces first, longer ones once speech is
        # flowing (a long piece behind a short "Günaydın!" would leave a gap)
        limit = int(min(cap, max(70, left() * rate * 0.8)))
        waited = 0.0
        while len(text) < limit:
            if not self._q.empty():
                g, nxt = self._q._queue[0]                                  # peek
                if g != gen or len(text) + 1 + len(nxt) > limit:
                    break
                self._q.get_nowait()
                text, n = f"{text} {nxt}", n + 1
                continue
            # a moment for the next sentence of a reply still streaming in, never long: the answer may be over.
            # A very short opener ("Günaydın!") waits for its next sentence even with nothing playing: alone it
            # would end before the next piece is ready (a stutter), together they flow
            short_start = left() == 0 and len(text) < 30
            if waited >= 0.4 or (not short_start and left() < len(text) / rate + 0.8):
                break
            await asyncio.sleep(0.1)
            waited += 0.1
        return text, n

    async def _run(self):
        while True:
            gen, text = await self._q.get()
            n = 1
            try:
                if gen != self._gen:
                    continue
                if self.quiet or (self.player.muted and self.player.remote is None):
                    continue                 # silent mode: the answer is only shown as text
                text, n = await self._gather(gen, text)
                stream = self._streamer()
                if stream is not None and (time.monotonic() >= self._play_end or self._busy_voice()):
                    # nothing playing (an answer starts): play it as it's made, the first sound in ~0.5 s
                    async for chunk in stream(text):
                        if gen != self._gen:
                            break
                        if chunk.size:
                            if self.on_start and not self.player.busy:
                                self.on_start()
                            self.player.enqueue(chunk)
                            now = time.monotonic()
                            self._play_end = max(now, self._play_end) + chunk.size / 24000
                    continue
                pcm = await self.tts.synthesize(text)
                if gen == self._gen and pcm.size:
                    if self.on_start and not self.player.busy:
                        self.on_start()
                    self.player.enqueue(pcm)
                    now = time.monotonic()
                    self._play_end = max(now, self._play_end) + pcm.size / 24000
            except Exception:
                log.exception("TTS failed for %r", text[:60])
            finally:
                if gen == self._gen:
                    self._pending = max(0, self._pending - n)
