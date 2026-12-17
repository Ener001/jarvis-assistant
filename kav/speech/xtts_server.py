"""Kav's own voice: XTTS-v2 (Coqui), cloned from a short sample, on this PC's GPU.

It runs in its own Python environment (PyTorch is big and Kav's doesn't need it), started by Kav:
    <tts venv>\\Scripts\\python.exe -m kav.speech.xtts_server --port 18767 --ref data/voice/reference.wav
It listens on 127.0.0.1 only, on a plain socket (see serve): a JSON line in, int16 mono PCM at 24 kHz back.

The model (coqui/XTTS-v2, Coqui Public Model License: non-commercial use) is downloaded once into
data/voice/xtts_v2. The sample's voice is learned once at start (a few seconds) and kept.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "data" / "voice" / "xtts_v2"
PID_FILE = ROOT / "data" / "voice" / "server.pid"
FILES = ["config.json", "model.pth", "vocab.json", "speakers_xtts.pth"]
REPO = "https://huggingface.co/coqui/XTTS-v2/resolve/main/"
log = logging.getLogger("xtts")


def download():
    import urllib.request
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        p = MODEL_DIR / f
        if p.exists() and p.stat().st_size > 0:
            continue
        log.info("downloading %s ...", f)
        tmp = p.with_suffix(p.suffix + ".part")
        urllib.request.urlretrieve(REPO + f, tmp)
        tmp.replace(p)


def denoise(a, sr: int, strength: float = 1.0, floor_db: float = -22.0, noise=None):
    """Hum and hiss out, the voice kept: a high-pass under the voice (rumble, mains hum) and a spectral gate that
    learns the noise from the quietest moments (or takes `noise`, a magnitude profile) and turns down what's at
    or under it, smoothed so it doesn't "chirp". Returns (clean audio, noise profile)."""
    import numpy as np
    import scipy.ndimage as nd
    import scipy.signal as ss
    a = ss.sosfiltfilt(ss.butter(4, 85, "highpass", fs=sr, output="sos"), a).astype(np.float32)
    n_fft, hop = 1024, 256
    f, t, S = ss.stft(a, sr, nperseg=n_fft, noverlap=n_fft - hop)
    mag = np.abs(S)
    if noise is None:
        e = mag.mean(0)
        live = e > 1e-5                                   # not the digital silence between pieces
        q = np.percentile(e[live], 12) if live.any() else 0
        quiet = live & (e <= q)
        noise = mag[:, quiet].mean(1) if quiet.sum() >= 4 else np.percentile(mag, 10, axis=1)
    thr = noise[:, None] * (1.0 + 1.5 * strength)
    gain = np.clip(1.0 - (thr / (mag + 1e-9)) ** 2, 0.0, 1.0) ** 0.5
    gain = np.maximum(gain, 10 ** (floor_db / 20))
    gain = nd.uniform_filter(gain, size=(3, 5))           # across 3 frequency bins and ~5 frames
    _, y = ss.istft(S * gain, sr, nperseg=n_fft, noverlap=n_fft - hop)
    y = y[:len(a)].astype(np.float32)
    peak = float(np.abs(y).max()) or 1.0
    return y / peak * min(peak, 0.95) if peak > 0.95 else y, noise


def trim(a, sr: int, lead_s: float = 0.03, tail_s: float = 0.16):
    """The model starts and ends each piece with a little silence / breath: cut it to a short, even lead-in and a
    natural pause after, with soft edges, so pieces follow each other like one stream of speech."""
    import numpy as np
    if len(a) < sr // 5:
        return a
    win = sr // 100                                       # 10 ms
    e = np.sqrt(np.convolve(a ** 2, np.ones(win) / win, mode="same"))
    thr = max(10 ** (-42 / 20), float(np.percentile(e, 95)) * 10 ** (-30 / 20))
    on = np.flatnonzero(e > thr)
    if not len(on):
        return a
    s = max(0, on[0] - int(lead_s * sr))
    t = min(len(a), on[-1] + int(0.06 * sr))             # the last sound's natural decay
    y = a[s:t].copy()
    f = min(len(y) // 4, int(0.008 * sr))
    if f > 1:
        y[:f] *= np.linspace(0, 1, f)
        y[-f:] *= np.linspace(1, 0, f)
    return np.concatenate([y, np.zeros(int(tail_s * sr), np.float32)])


class Voice:
    def __init__(self, ref: str, device: str = "cuda"):
        import torch
        # transformers loads scikit-learn at import for a feature the voice never uses; Windows' Smart App Control
        # blocks some of its files, and then the whole server couldn't start. So it isn't loaded at all.
        import transformers.utils.import_utils as _tiu
        _tiu._sklearn_available = False
        from TTS.tts.configs.xtts_config import XttsConfig
        from TTS.tts.models.xtts import Xtts
        self.torch = torch
        cfg = XttsConfig()
        cfg.load_json(str(MODEL_DIR / "config.json"))
        self.model = Xtts.init_from_config(cfg)
        self.model.load_checkpoint(cfg, checkpoint_dir=str(MODEL_DIR), use_deepspeed=False)
        self.device = device if torch.cuda.is_available() else "cpu"
        self.model.to(self.device)
        t = time.time()
        ref = self._clean_reference(ref)
        self.latent, self.speaker = self.model.get_conditioning_latents(audio_path=[ref], gpt_cond_len=30,
                                                                        max_ref_length=60, sound_norm_refs=True)
        log.info("voice learned from %s in %.1f s (device %s)", ref, time.time() - t, self.device)
        self.lock = threading.Lock()
        self.cache: dict = {}

    def _clean_reference(self, ref: str) -> str:
        """The sample without its background noise (made once, next to it): a clean sample gives a clean voice.
        The noise it learns is also used to tidy each sentence."""
        import numpy as np
        import soundfile as sf
        src = Path(ref)
        out = src.with_name(src.stem + ".clean.wav")
        a, sr = sf.read(str(src), dtype="float32")
        if a.ndim > 1:
            a = a.mean(1)
        clean, self.noise = denoise(a, sr, strength=1.0)
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            sf.write(str(out), clean, sr, subtype="PCM_16")
            log.info("cleaned the sample's background noise -> %s", out.name)
        return str(out)

    def _say(self, text: str, language: str) -> str:
        from kav.speech.tr_normalize import normalize
        return normalize(text, language, words=False)

    def stream(self, text: str, language: str, speed: float = 1.0, temperature: float = 0.1):
        """Yields int16 PCM (24 kHz), the piece made whole. Low temperature: tested on Turkish, it mispronounces and
        makes up far less than the defaults. A result far longer than the text needs (made-up speech) is made again
        once, then cut. Short phrases said again and again ("Tamam.", "Efendim?") come from a cache."""
        import numpy as np
        text = self._say(text, language)
        key = (text, language, round(speed, 2))
        if len(text) <= 40 and key in self.cache:
            yield self.cache[key]
            return
        # ~12 characters a second, generous; tighter for very short phrases, where babbling is most likely
        expect = (0.5 if len(text) <= 40 else 1.0) + len(text) / 12.0 / max(speed, 0.5)
        best = None
        tries = (temperature, max(0.05, temperature / 2), temperature) if len(text) <= 40 else \
            (temperature, max(0.05, temperature / 2))
        for attempt, temp in enumerate(tries):
            with self.lock, self.torch.inference_mode():
                # a hard cap on the speech codes (~21.5 a second): made-up speech can't run on for long
                out = self.model.inference(text, language, self.latent, self.speaker, temperature=temp, top_p=0.5,
                                           repetition_penalty=10.0, speed=speed, enable_text_splitting=True,
                                           max_new_tokens=int(expect * 1.6 * 21.5) + 20)
            a = np.asarray(out["wav"], dtype=np.float32)
            # measure the speech itself: without the silence / breath the model puts around it ("Tamam." is
            # ~0.8 s of speech in 2.3 s of audio; measured raw it looked made-up and was made again and again)
            a = trim(a, 24000, tail_s=0.0)
            dur = len(a) / 24000
            if best is None or len(a) < len(best):           # of a too-long first try and the retry: the shorter
                best = a
            if dur <= expect * 1.6:
                break
            log.info("too long (%.1f s of speech for %d chars): again", dur, len(text))
        if len(best) / 24000 > expect * 1.6:
            best = best[:int(expect * 1.6 * 24000)].copy()
            f = min(len(best) // 4, 2400)                    # cut: fade out over 0.1 s, no click
            if f > 1:
                best[-f:] *= np.linspace(1, 0, f)
        try:                                       # gentle: what's left of the hum (a stronger gate blurred words)
            best, _ = denoise(best, 24000, strength=0.25, floor_db=-10.0)
        except Exception:
            log.debug("cleaning a sentence failed", exc_info=True)
        best = np.concatenate([best, np.zeros(int(0.16 * 24000), np.float32)])   # the short pause after it
        pcm = (np.clip(best, -1, 1) * 32767).astype(np.int16).tobytes()
        if len(text) <= 40:
            self.cache[key] = pcm
            while len(self.cache) > 300:
                self.cache.pop(next(iter(self.cache)))
        yield pcm

    def live(self, text: str, language: str, speed: float = 1.0, temperature: float = 0.1):
        """Yields int16 PCM chunks as they're made: the first sound in ~0.5 s instead of after the whole piece.
        Used for the first piece of an answer (a little less exact than whole pieces, measured 84 vs 88 %)."""
        import numpy as np
        said = self._say(text, language)
        key = (said, language, round(speed, 2))
        if len(said) <= 15 or key in self.cache:
            # very short ones: whole, with the too-long guard and the cache (streamed, "Tamam." once came out 2.8 s
            # long); and anything already made
            yield from self.stream(text, language, speed, temperature)
            return
        text = said
        expect = 1.0 + len(text) / 12.0 / max(speed, 0.5)
        first = True
        with self.lock, self.torch.inference_mode():
            for c in self.model.inference_stream(text, language, self.latent, self.speaker, stream_chunk_size=20,
                                                 temperature=temperature, top_p=0.5, repetition_penalty=10.0,
                                                 speed=speed, enable_text_splitting=True,
                                                 max_new_tokens=int(expect * 1.6 * 21.5) + 20):
                a = c.detach().float().cpu().numpy()
                if first:                           # the model's lead-in silence / breath
                    first = False
                    win = 240
                    e = np.sqrt(np.convolve(a ** 2, np.ones(win) / win, mode="same"))
                    on = np.flatnonzero(e > max(10 ** (-42 / 20), float(e.max()) * 10 ** (-30 / 20)))
                    if len(on):
                        a = a[max(0, on[0] - 720):]
                        f = min(len(a) // 4, 192)
                        if f > 1:
                            a[:f] *= np.linspace(0, 1, f)
                yield (np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes()
        yield np.zeros(int(0.16 * 24000), np.int16).tobytes()     # the same short pause after it

    # short phrases Kav says all the time: made once at start, so they're instant (very short texts are also where
    # the model struggles most: "Tamam." alone took up to 6 s with its retries)
    COMMON = {"tr": ["Tamam.", "Tamamdır.", "Efendim?", "Hemen.", "Bir saniye.", "Olur.", "Tabii.", "Peki.",
                     "Anladım.", "Hallettim.", "Evet.", "Hayır.", "Görevi durdurdum.", "Tamam, iletiyorum."],
              "en": ["Okay.", "Yes?", "Sure.", "One moment.", "Done.", "Got it."]}

    def warm(self, languages=("tr",), speed: float = 1.05):
        """CUDA's first run is slow, so it's not the user's first answer; and the common short phrases."""
        t = time.time()
        for _ in self.live("Merhaba, bugün nasılsın? Senin için ne yapabilirim, söyle bakalım.", "tr", speed):
            pass
        n = 0
        for lang in languages:
            for p in self.COMMON.get(lang, []):
                b"".join(self.stream(p, lang, speed))
                n += 1
        log.info("warmed up and made %d common phrases in %.1f s", n, time.time() - t)


def serve(port: int, voice: Voice, speed: float):
    """A plain socket on 127.0.0.1, not HTTP: local HTTP replies with binary audio got cut off now and then
    (an antivirus inspecting them, like the tool bridge saw). One request per connection: a JSON line
    {"text", "language"[, "speed", "stream"]} or {"cmd": "health"}; the reply is a 4-byte length (big-endian) and
    that many bytes of int16 PCM at 24 kHz (b"ok" for health). With "stream": true, chunks follow one another as
    they're made, each with its length, and a 0 length ends the answer."""
    import socketserver
    import struct

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                body = json.loads(self.rfile.readline(1 << 16) or b"{}")
            except ValueError:
                return
            if body.get("cmd") == "health":
                self.wfile.write(struct.pack(">I", 2) + b"ok")
                return
            text = str(body.get("text", "")).strip()[:2000]
            lang = str(body.get("language", "tr"))[:5]
            t = time.time()
            if body.get("stream") and text:
                n, first = 0, None
                gen = voice.live(text, lang, float(body.get("speed", speed)))
                try:
                    for pcm in gen:
                        if first is None:
                            first = time.time() - t
                        n += len(pcm)
                        self.wfile.write(struct.pack(">I", len(pcm)) + pcm)
                    self.wfile.write(struct.pack(">I", 0))
                except OSError:
                    log.info("%d chars live: cut off by Kav after %.1f s of speech", len(text), n / 48000)
                    return                              # Kav was interrupted: fine
                except Exception:
                    log.exception("tts (live) failed for %r", text[:80])
                    try:
                        self.wfile.write(struct.pack(">I", 0))
                    except OSError:
                        pass
                    return
                finally:
                    gen.close()                         # frees the model (its lock) at once
                log.info("%d chars live: first sound %.2f s, %.1f s of speech in %.2f s", len(text), first or 0,
                         n / 48000, time.time() - t)
                return
            try:
                pcm = b"".join(voice.stream(text, lang, float(body.get("speed", speed)))) if text else b""
            except Exception:
                log.exception("tts failed for %r", text[:80])
                pcm = b""
            log.info("%d chars -> %.1f s of speech in %.2f s", len(text), len(pcm) / 48000, time.time() - t)
            try:
                self.wfile.write(struct.pack(">I", len(pcm)) + pcm)
            except OSError:
                pass                                    # Kav was interrupted: fine

    class S(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = False

    def warm():
        try:
            voice.warm(tuple(x for x in os.environ.get("KAV_LANGS", "tr").split(",") if x), speed)
        except Exception:
            log.warning("warm-up failed", exc_info=True)
    # in the background: answers are taken at once (between two warm-up phrases at worst)
    threading.Thread(target=warm, name="warm", daemon=True).start()
    srv = S(("127.0.0.1", port), H)
    PID_FILE.write_text(str(os.getpid()))
    log.info("XTTS voice ready on 127.0.0.1:%d", port)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18767)
    ap.add_argument("--ref", default=str(ROOT / "data" / "voice" / "reference.wav"))
    ap.add_argument("--speed", type=float, default=1.05)
    ap.add_argument("--download-only", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    os.environ.setdefault("COQUI_TOS_AGREED", "1")      # the owner accepted the CPML (non-commercial) for this
    download()
    if a.download_only:
        return
    serve(a.port, Voice(a.ref), a.speed)


if __name__ == "__main__":
    main()
