"""Streaming speech: LLM text deltas -> sentences -> TTS -> gapless playback.

The first sentence starts playing while the model is still writing the rest, which is
what makes the assistant feel real-time. Code blocks and anything after a line that is
just '---' are display-only (shown in the UI panel, never spoken).
"""
from __future__ import annotations

import asyncio
import logging
import re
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

    async def wait_done(self):
        while self._pending > 0:
            await asyncio.sleep(0.05)
        await self.player.wait_done()

    async def _run(self):
        while True:
            gen, text = await self._q.get()
            try:
                if gen != self._gen:
                    continue
                if self.player.muted and self.player.remote is None:
                    continue                 # silent mode: the answer is only shown as text
                pcm = await self.tts.synthesize(text)
                if gen == self._gen and pcm.size:
                    if self.on_start and not self.player.busy:
                        self.on_start()
                    self.player.enqueue(pcm)
            except Exception:
                log.exception("TTS failed for %r", text[:60])
            finally:
                if gen == self._gen:
                    self._pending = max(0, self._pending - 1)
