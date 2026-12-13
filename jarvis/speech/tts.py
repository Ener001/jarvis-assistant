"""Text-to-speech engines. All return int16 mono PCM at 24 kHz."""
from __future__ import annotations

import os

import numpy as np

RATE = 24000


class PerLanguageTTS:
    """Several TTS engines, one per language; set .language before speaking."""

    def __init__(self, engines: dict, language: str):
        self.engines, self.language = engines, language

    async def synthesize(self, text: str) -> np.ndarray:
        engine = self.engines.get(self.language) or next(iter(self.engines.values()))
        return await engine.synthesize(text)

    @property
    def merge_chars(self) -> int:
        engine = self.engines.get(self.language) or next(iter(self.engines.values()))
        return getattr(engine, "merge_chars", 0)

    @property
    def chars_per_s(self) -> float:
        engine = self.engines.get(self.language) or next(iter(self.engines.values()))
        return getattr(engine, "chars_per_s", 30.0)


class EdgeTTS:
    """Microsoft Edge neural voices: free, natural, needs internet. `edge-tts --list-voices` lists them."""

    def __init__(self, voice: str, rate: str = "+0%"):
        self.voice, self.rate = voice, rate

    async def synthesize(self, text: str) -> np.ndarray:
        import edge_tts
        import miniaudio

        mp3 = bytearray()
        async for chunk in edge_tts.Communicate(text, self.voice, rate=self.rate).stream():
            if chunk["type"] == "audio":
                mp3 += chunk["data"]
        if not mp3:
            return np.zeros(0, np.int16)
        decoded = miniaudio.decode(bytes(mp3), output_format=miniaudio.SampleFormat.SIGNED16,
                                   nchannels=1, sample_rate=RATE)
        return np.frombuffer(decoded.samples, dtype=np.int16)


class ElevenLabsTTS:
    """ElevenLabs REST API, raw 24 kHz PCM output (no decoding needed)."""

    def __init__(self, voice_id: str, model_id: str, language: str):
        self.voice_id, self.model_id, self.language = voice_id, model_id, language
        self.key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not self.key:
            raise RuntimeError("ELEVENLABS_API_KEY is not set")

    async def synthesize(self, text: str) -> np.ndarray:
        import httpx

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}?output_format=pcm_24000"
        body = {"text": text, "model_id": self.model_id, "language_code": self.language}
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(url, json=body, headers={"xi-api-key": self.key})
            r.raise_for_status()
            return np.frombuffer(r.content, dtype=np.int16)


def _ask_voice(port: int, msg: dict, timeout: float) -> bytes:
    """One request to the voice server (plain socket, see xtts_server.serve)."""
    import json
    import socket
    import struct
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        s.settimeout(timeout)
        s.sendall(json.dumps(msg).encode("utf-8") + b"\n")
        head = b""
        while len(head) < 4:
            got = s.recv(4 - len(head))
            if not got:
                raise ConnectionError("the voice server closed the connection")
            head += got
        n = struct.unpack(">I", head)[0]
        buf = bytearray()
        while len(buf) < n:
            got = s.recv(min(1 << 16, n - len(buf)))
            if not got:
                raise ConnectionError("cut off")
            buf += got
        return bytes(buf)


def _stream_voice(port: int, msg: dict, timeout: float, on_socket=None):
    """Chunks of a streamed answer (see xtts_server.serve), as they arrive; a generator run in a thread."""
    import json
    import socket
    import struct

    def exact(s, n):
        buf = bytearray()
        while len(buf) < n:
            got = s.recv(min(1 << 16, n - len(buf)))
            if not got:
                raise ConnectionError("cut off")
            buf += got
        return bytes(buf)
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        if on_socket is not None:
            on_socket(s)
        s.settimeout(timeout)
        s.sendall(json.dumps({**msg, "stream": True}).encode("utf-8") + b"\n")
        while True:
            n = struct.unpack(">I", exact(s, 4))[0]
            if n == 0:
                return
            yield exact(s, n)


class XttsTTS:
    """Kav's own cloned voice (XTTS-v2), served by jarvis.speech.xtts_server in its own Python environment on this
    PC. Kav starts the server the first time it's needed and keeps it running. If it can't answer (not installed,
    still loading, crashed), the sentence is spoken with the Edge fallback voice instead, so Kav never goes quiet."""

    _proc = None                      # one server for every language
    languages: list = []              # the languages Kav speaks (the server pre-makes common phrases in them)
    load = 0.4                        # recent time to make / length of speech (a game on the GPU pushes it up)

    @property
    def prefer_stream(self) -> bool:
        """When making a piece takes nearly as long as saying it (the GPU is busy, e.g. a game), whole pieces would
        leave gaps: then every piece is streamed (plays while it's made)."""
        return XttsTTS.load > 0.6
    # several sentences in one go: within one piece the voice keeps a flowing intonation instead of starting over
    # at every sentence (the Speaker gathers what's ready while the previous piece plays)
    merge_chars = 220                 # under XTTS's own split length (tr 226, en 250): one piece, one flow
    chars_per_s = 30.0                # text it turns into speech per second on this GPU (measured ~35-45)

    def __init__(self, cfg_xtts: dict, language: str, fallback):
        self.c, self.language, self.fallback = cfg_xtts, language, fallback
        self.speed = float(cfg_xtts.get("speed", 1.05) or 1.05)            # the menu's speaking speed changes it
        if language not in XttsTTS.languages:
            XttsTTS.languages.append(language)
        self.port = int(cfg_xtts.get("port", 18767))
        self._ready = False
        self._warned = False

    @classmethod
    def shutdown(cls):
        """Another voice was picked, or Kav quits: free the GPU memory the cloned voice holds."""
        p, cls._proc = cls._proc, None
        if p is not None and p.poll() is None:
            p.terminate()
        cls._stop_leftover()

    @staticmethod
    def _stop_leftover(port: int = 18767):
        """A voice server Kav started before it was restarted or crashed (its pid in data/voice/server.pid, or
        whatever voice server holds its port): stop it, but only a process that really is Kav's voice server.
        A leftover one keeps the port, the new one can't start, and Kav would speak with the fallback voice."""
        from ..config import ROOT_DIR
        pid_file = ROOT_DIR / "data" / "voice" / "server.pid"
        pids = set()
        try:
            pids.add(int(pid_file.read_text().strip()))
        except (OSError, ValueError):
            pass
        try:
            import psutil
            for c in psutil.net_connections("tcp"):
                if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
                    pids.add(c.pid)
            for pid in pids:
                try:
                    p = psutil.Process(pid)
                    if "jarvis.speech.xtts_server" in " ".join(p.cmdline()) and \
                            (XttsTTS._proc is None or p.pid != XttsTTS._proc.pid):
                        p.terminate()
                        p.wait(5)
                        import logging
                        logging.getLogger(__name__).info("stopped a leftover voice server (pid %s)", pid)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            pid_file.unlink()
        except OSError:
            pass

    def _python(self) -> str:
        p = str(self.c.get("python") or "auto")
        if p == "auto":
            p = os.path.join(os.path.expanduser("~"), "venvs", "kavtts", "Scripts", "python.exe")
        return p

    def _start(self):
        import subprocess
        from ..config import ROOT_DIR
        if XttsTTS._proc is not None and XttsTTS._proc.poll() is None:
            return
        XttsTTS._stop_leftover(self.port)             # one from before a restart would hold the port
        py = self._python()
        if not os.path.exists(py):
            raise RuntimeError(f"the voice environment isn't installed ({py})")
        ref = str(ROOT_DIR / str(self.c.get("reference") or "data/voice/reference.wav"))
        logf = open(ROOT_DIR / "logs" / "xtts.log", "ab")
        XttsTTS._proc = subprocess.Popen(
            [py, "-m", "jarvis.speech.xtts_server", "--port", str(self.port), "--ref", ref,
             "--speed", str(self.c.get("speed", 1.05))],
            cwd=str(ROOT_DIR), stdout=logf, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONPATH": str(ROOT_DIR), "KAV_LANGS": ",".join(XttsTTS.languages or [self.language])},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    async def _health(self, wait_s: float) -> bool:
        import asyncio
        end = asyncio.get_running_loop().time() + wait_s
        while True:
            try:
                if await asyncio.to_thread(_ask_voice, self.port, {"cmd": "health"}, 2) == b"ok":
                    return True
            except OSError:
                pass
            if asyncio.get_running_loop().time() > end or (XttsTTS._proc is not None and XttsTTS._proc.poll() is not None):
                return False
            await asyncio.sleep(0.5)

    async def warm_up(self):
        """Start the server early (Kav's startup) so the first answer doesn't wait for the model."""
        try:
            if not await self._health(0.5):
                self._start()
                self._ready = await self._health(120)
            else:
                self._ready = True
        except Exception:
            import logging
            logging.getLogger(__name__).warning("Kav's own voice didn't start", exc_info=True)

    async def synthesize_stream(self, text: str):
        """The piece as it's made (async generator of int16 arrays): the first sound in ~0.5 s. Falls back to the
        whole piece / the fallback voice when the server isn't ready."""
        import asyncio
        import queue
        import threading
        if not self._ready or XttsTTS._proc is None and not await self._health(0.2):
            yield await self.synthesize(text)
            return
        q: queue.Queue = queue.Queue()
        stop = threading.Event()
        sock: list = []

        def run():
            gen = _stream_voice(self.port, {"text": text, "language": self.language, "speed": self.speed}, 60,
                                sock.append)
            try:
                for chunk in gen:
                    if stop.is_set():                # cut off (barge-in): drop the connection, the server stops
                        break
                    q.put(chunk)
                q.put(None)
            except Exception as e:                  # noqa: BLE001
                q.put(e)
            finally:
                gen.close()
        threading.Thread(target=run, daemon=True, name="voice-stream").start()
        got_any = False
        t0, samples = asyncio.get_running_loop().time(), 0
        try:
            while True:
                item = await asyncio.to_thread(q.get)
                if item is None:
                    if samples > 24000:                             # how busy the GPU is, from this piece too
                        took = asyncio.get_running_loop().time() - t0
                        XttsTTS.load = 0.6 * XttsTTS.load + 0.4 * (took / (samples / 24000))
                    return
                if isinstance(item, Exception):
                    if not got_any:
                        yield await self.synthesize(text)     # whole piece, or the fallback voice
                    return
                got_any = True
                samples += len(item) // 2
                yield np.frombuffer(item[:len(item) // 2 * 2], dtype=np.int16)
        finally:
            stop.set()
            for s in sock:                          # cut off: close now, so the server stops making the rest
                try:
                    import socket as _s
                    s.shutdown(_s.SHUT_RDWR)
                except OSError:
                    pass

    async def synthesize(self, text: str) -> np.ndarray:
        import logging
        try:
            if not self._ready:
                if not await self._health(0.3):
                    self._start()
                    if not await self._health(3):
                        raise RuntimeError("the voice is still loading")
                self._ready = True
            import asyncio

            def post() -> bytes:
                for attempt in (1, 2):
                    try:
                        return _ask_voice(self.port, {"text": text, "language": self.language, "speed": self.speed}, 60)
                    except OSError:
                        if attempt == 2:
                            raise
                return b""
            t_start = asyncio.get_running_loop().time()
            pcm = await asyncio.to_thread(post)
            if len(pcm) < 2:
                raise RuntimeError("no audio")
            took = asyncio.get_running_loop().time() - t_start
            if took > 0.15:                          # from the cache it's instant: that says nothing about the GPU
                XttsTTS.load = 0.6 * XttsTTS.load + 0.4 * (took / max(0.3, len(pcm) / 48000))
            return np.frombuffer(bytes(pcm[:len(pcm) // 2 * 2]), dtype=np.int16)
        except Exception as e:
            self._ready = False
            lg = logging.getLogger(__name__)
            if "still loading" in str(e):                   # normal for ~15-30 s after Kav starts
                if not getattr(self, "_told_loading", False):
                    self._told_loading = True
                    lg.info("own voice still loading; the fallback voice speaks meanwhile")
            elif not self._warned:                          # a real problem: said once (not every sentence)
                self._warned = True
                lg.warning("own voice unavailable (%r); using the fallback voice", e)
            return await self.fallback.synthesize(text)
