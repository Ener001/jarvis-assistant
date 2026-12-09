"""Voice enrollment: teach Jarvis your voice (about one minute).

    python -m jarvis.enroll

Records a few seconds of room noise, then you say "Hey Jarvis" five times and read five
sentences. Saves data/voice_profile.npz (never committed). Restart Jarvis afterwards.
"""
from __future__ import annotations

import sys
import time
import wave

import numpy as np
import sounddevice as sd

from .config import load_config
from .i18n import load_language
from .speech.voice_wake import _FILLER, find_name
from .speech.voiceprint import DATA_DIR, PROFILE_PATH, VoicePrint

RATE = 16000
SENTENCES = [
    "The quick brown fox jumps over the lazy dog near the river bank.",
    "Open my calendar and tell me what I have planned for tomorrow morning.",
    "Bugün hava çok güzel, akşam arkadaşlarımla dışarı çıkacağım.",
    "Can you find the presentation I worked on last week and open it?",
    "Müziği biraz kıs ve bana yarınki toplantıyı hatırlat.",
]


def record(seconds: float) -> np.ndarray:
    audio = sd.rec(int(seconds * RATE), samplerate=RATE, channels=1, dtype="int16")
    sd.wait()
    return audio[:, 0]


def rms(a: np.ndarray) -> float:
    return float(np.sqrt(np.mean(a.astype(np.float32) ** 2)) + 1e-9)


def trim(a: np.ndarray, floor: float) -> np.ndarray:
    """Keep the span between the first and last loud 80 ms frames (+ a little padding)."""
    frames = [a[i:i + 1280] for i in range(0, len(a) - 1280 + 1, 1280)]
    loud = [i for i, f in enumerate(frames) if rms(f) > max(floor * 2.5, 300)]
    if not loud:
        return a[:0]
    s, e = max(0, loud[0] - 2), min(len(frames), loud[-1] + 3)
    return np.concatenate(frames[s:e])


def countdown(prompt: str):
    print(f"\n  ➜  {prompt}")
    for n in (3, 2, 1):
        print(f"     {n}…", end="\r", flush=True)
        time.sleep(0.6)
    print("     🎙  speak now / şimdi konuşun", flush=True)


def save_wav(path, a: np.ndarray):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(a.tobytes())


def take(prompt: str, seconds: float, floor: float, min_s: float) -> np.ndarray:
    for attempt in range(3):
        countdown(prompt)
        clip = trim(record(seconds), floor)
        if clip.size >= min_s * RATE:
            print(f"     ✓ {clip.size / RATE:.1f}s")
            return clip
        print("     ✗ I didn't hear enough — please speak a bit louder / closer. Tekrar deneyelim.")
    sys.exit("Couldn't get a clear recording. Check the microphone and try again.")


def main():
    cfg = load_config()
    lang = load_language(cfg.language)
    dev = sd.query_devices(kind="input")["name"]
    print(f"\n{cfg.assistant_name} voice enrollment · microphone: {dev}")
    print("Do this somewhere quiet, at your normal distance from the mic.")
    print("Bunu sessiz bir yerde, mikrofona normal uzaklıkta yapın.\n")
    input("Press Enter to start / Başlamak için Enter'a basın… ")

    print("\n1/3  Stay quiet for 2 seconds / 2 saniye sessiz kalın…")
    floor = rms(record(2.0))
    print(f"     room noise: {floor:.0f}")

    print(f"\n2/3  Say “Hey {cfg.assistant_name}” the way you normally would (5×)")
    wake_clips = [take(f"“Hey {cfg.assistant_name}”  ({i + 1}/5)", 3.0, floor, 0.5) for i in range(5)]

    print("\n3/3  Read each sentence aloud / Her cümleyi sesli okuyun (5×)")
    sentences = [take(f"“{s}”", 6.0, floor, 1.5) for s in SENTENCES]

    print("\nBuilding your voice profile… / Ses profiliniz oluşturuluyor…")
    vp = VoicePrint()
    embeddings = [vp.embed(c) for c in sentences] + [vp.embed(c) for c in wake_clips]
    vp.ref, vp.threshold, loo = VoicePrint.calibrate(embeddings)
    print(f"     self-similarity: min {min(loo):.2f} · median {np.median(loo):.2f} → threshold {vp.threshold:.2f}")

    # How does Whisper hear *your* "Hey Jarvis"? Unusual spellings become wake aliases.
    from faster_whisper import WhisperModel
    from .speech.voice_wake import VoiceWake

    model = "base.en" if lang.stt_language == "en" else "base"
    vw = VoiceWake(vp, model, lang.stt_language, [cfg.assistant_name], on_wake=lambda r: None)
    vw.model = WhisperModel(model, device="cpu", compute_type="int8")
    heard, misses = [], {}
    for c in wake_clips:
        text = vw.transcribe(c)
        ok, _ = find_name(text, [cfg.assistant_name])
        heard.append((text, ok))
        if not ok:
            for w in text.lower().replace(",", " ").replace(".", " ").split():
                if len(w) >= min(4, len(cfg.assistant_name)) and w not in _FILLER:
                    misses[w] = misses.get(w, 0) + 1
    vp.wake_aliases = sorted(w for w, n in misses.items() if n >= 2)
    for text, ok in heard:
        print(f"     {'✓' if ok else '·'} heard: {text!r}")
    recognised = sum(ok for _, ok in heard)
    print(f"     name recognised in {recognised}/5" +
          (f"; also accepting: {vp.wake_aliases}" if vp.wake_aliases else ""))

    vp.save(PROFILE_PATH)
    clips_dir = DATA_DIR / "enroll"
    clips_dir.mkdir(parents=True, exist_ok=True)
    for i, c in enumerate(wake_clips):
        save_wav(clips_dir / f"hey_jarvis_{i + 1}.wav", c)
    for i, c in enumerate(sentences):
        save_wav(clips_dir / f"sentence_{i + 1}.wav", c)
    print(f"\n✓ Saved {PROFILE_PATH}")
    if recognised + sum(misses.get(a, 0) for a in vp.wake_aliases) < 3:
        print(f"  Note: Whisper struggled to hear the name. Try enrolling again and say “Hey {cfg.assistant_name}” a bit "
              "more slowly, or keep using Alt+Space.")
    print("Restart Jarvis to use it (tray → Quit, then start again).")
    print("Jarvis'i yeniden başlatın (tepsi → Quit, sonra tekrar başlatın).\n")


if __name__ == "__main__":
    import jarvis  # noqa: F401  (truststore for the model download)
    main()
