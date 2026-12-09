"""Voice training: teach the assistant your voice, your "Hey <name>" and the words it mishears (a few minutes).

    python -m jarvis.enroll --lang tr        (or --lang en; the tray menu has both)

1. a few seconds of room noise
2. "Hey <name>" six times (unusual spellings Whisper writes become wake aliases)
3. read 14 sentences in that language; where Whisper writes something else, you can keep that as a fix
4. your own words (names, places, jargon): say each one twice; Whisper is biased towards them from now on

Both languages are kept: the voice profile (data/voice_profile.npz) is built from the clips of every training
(data/enroll/<lang>/), and the learned words go to data/vocab.json. Nothing here is committed.
Restart the assistant afterwards.
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
import time
import wave

import numpy as np
import sounddevice as sd

from .config import load_config
from .i18n import load_language, normalize
from .speech.voice_wake import _FILLER, find_name
from .speech.voiceprint import DATA_DIR, PROFILE_PATH, VoicePrint

RATE = 16000
SENTENCES = {
    "tr": [
        "Bugün hava çok güzel, akşam arkadaşlarımla dışarı çıkacağım.",
        "Müziği biraz kıs ve bana yarınki toplantıyı hatırlat.",
        "WhatsApp'tan anneme mesaj at, akşam yemeğe geliyorum de.",
        "Spotify'ı aç ve sevdiğim şarkılardan bir liste çal.",
        "Yarın sabah saat yedide beni uyandır, alarmı kur.",
        "Masaüstündeki sunum dosyasını bul ve aç.",
        "Bu hafta sonu hava nasıl olacak, yağmur yağacak mı?",
        "Ekranda ne var, bana kısaca anlatır mısın?",
        "Tarayıcıyı aç ve en yakın eczaneyi ara.",
        "Bilgisayarın sesini sonuna kadar aç, sonra yarıya indir.",
        "Takvimime cuma günü saat üçte doktor randevusu ekle.",
        "Görüntülü konuşalım, kamerayı aç ve beni gör.",
        "Kardeşimi ara ve ona eve geç kalacağımı söyle.",
        "Şu an kaç derece, dışarı çıkarken mont giymeli miyim?",
    ],
    "en": [
        "The quick brown fox jumps over the lazy dog near the river bank.",
        "Open my calendar and tell me what I have planned for tomorrow morning.",
        "Can you find the presentation I worked on last week and open it?",
        "Send a WhatsApp message to my brother saying I'll be late tonight.",
        "Play some relaxing music on Spotify and turn the volume down a bit.",
        "Set an alarm for seven thirty tomorrow morning, please.",
        "What's the weather going to be like this weekend?",
        "Take a look at my screen and tell me what this error means.",
        "Search the web for the nearest pharmacy that's open right now.",
        "Remind me to call the dentist on Friday at three in the afternoon.",
        "Start a video conversation and turn on the camera.",
        "Close all the browser tabs except the one I'm using.",
        "How long will it take to drive to the airport right now?",
        "Read my latest messages and tell me if anything is urgent.",
    ],
}
TEXT = {
    "tr": {
        "title": "{name} ses eğitimi (Türkçe) · mikrofon: {dev}",
        "quiet_place": "Bunu sessiz bir yerde, mikrofona normal uzaklıkta yapın.",
        "start": "Başlamak için Enter'a basın… ",
        "noise": "\n1/5  2 saniye sessiz kalın…",
        "wake": "\n2/5  “Hey {name}” deyin, normalde nasıl söylüyorsanız öyle (6×)",
        "read": "\n3/5  Her cümleyi sesli okuyun (14×)",
        "words": ("\n4/5  Sık kullandığınız ve yanlış anlaşılan kelimeler (isimler, yerler, terimler).\n"
                  "     Virgülle yazın, boş bırakırsanız geçilir: "),
        "say_word": "“{w}” deyin ({i}/2)",
        "profile": "\n5/5  Ses profiliniz oluşturuluyor…",
        "heard": "     duyulan: {t!r}",
        "fixes": "\nWhisper bunları yanlış duydu. Bundan sonra düzeltilsin mi?",
        "keep": "Kaydedilsin mi? [E/h] ",
        "yes": ("", "e", "evet", "y", "yes"),
        "done": "\n✓ Kaydedildi. {name}'ı yeniden başlatın (menü → Restart).",
        "speak": "     🎙  şimdi konuşun",
        "louder": "     ✗ Yeterince duyamadım, biraz daha yüksek / yakından konuşun. Tekrar deneyelim.",
    },
    "en": {
        "title": "{name} voice training (English) · microphone: {dev}",
        "quiet_place": "Do this somewhere quiet, at your normal distance from the mic.",
        "start": "Press Enter to start… ",
        "noise": "\n1/5  Stay quiet for 2 seconds…",
        "wake": "\n2/5  Say “Hey {name}” the way you normally would (6×)",
        "read": "\n3/5  Read each sentence aloud (14×)",
        "words": ("\n4/5  Words you use that get misheard (names, places, jargon).\n"
                  "     Type them separated by commas, or leave empty to skip: "),
        "say_word": "Say “{w}” ({i}/2)",
        "profile": "\n5/5  Building your voice profile…",
        "heard": "     heard: {t!r}",
        "fixes": "\nWhisper misheard these. Correct them from now on?",
        "keep": "Save? [Y/n] ",
        "yes": ("", "y", "yes", "e", "evet"),
        "done": "\n✓ Saved. Restart {name} (menu → Restart).",
        "speak": "     🎙  speak now",
        "louder": "     ✗ I didn't hear enough — please speak a bit louder / closer. Let's try again.",
    },
}
T: dict = TEXT["en"]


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
    print(T["speak"], flush=True)


def save_wav(path, a: np.ndarray):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(a.tobytes())


def load_wav(path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


def take(prompt: str, seconds: float, floor: float, min_s: float) -> np.ndarray:
    for _ in range(3):
        countdown(prompt)
        clip = trim(record(seconds), floor)
        if clip.size >= min_s * RATE:
            print(f"     ✓ {clip.size / RATE:.1f}s")
            return clip
        print(T["louder"])
    sys.exit("Couldn't get a clear recording. Check the microphone and try again.")


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text).split()


def _words(text: str) -> list[str]:
    return [w.casefold() for w in _tokens(text)]     # split first: casefold("İ") adds a combining dot


def misheard(expected: str, heard: str, all_text: str) -> dict[str, str]:
    """Short spans Whisper wrote differently: {"what it wrote": "what was said"}. Spans that are real words
    in some other training sentence are skipped (a fix for them would break correct transcripts)."""
    exp_raw = _tokens(expected)
    a, b = _words(heard), _words(expected)
    out = {}
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "replace" or not (1 <= i2 - i1 <= 3 and 1 <= j2 - j1 <= 3):
            continue
        wrong, right = " ".join(a[i1:i2]), " ".join(exp_raw[j1:j2])
        if f" {wrong} " in all_text or not worth_fixing(wrong, right):
            continue
        out[wrong] = right
    return out


def worth_fixing(wrong: str, right: str) -> bool:
    """Only real mishearings: not numbers ("7 30"), not short words ("kız" is a word too), not spelling,
    spacing or suffix variants ("riverbank", "WhatsApp'dan") that the assistant understands anyway."""
    if len(wrong) <= 3 or any(ch.isdigit() for ch in wrong):
        return False
    a, b = (re.sub(r"[\W_]", "", x.casefold()) for x in (wrong, right))
    if a == b:
        return False                                  # only spacing / punctuation differs
    common = len(os.path.commonprefix([a, b]))
    return common < max(4, min(len(a), len(b)) - 3)   # same word, other ending ("WhatsApp'dan"): skip


def main():
    global T
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default=None, help="tr or en (default: the main language)")
    args = ap.parse_args()
    cfg = load_config()
    code = (args.lang or cfg.language).lower()
    if code not in SENTENCES:
        code = "en"
    T = TEXT[code]
    name = cfg.assistant_name
    dev = sd.query_devices(kind="input")["name"]
    print("\n" + T["title"].format(name=name, dev=dev))
    print(T["quiet_place"] + "\n")
    input(T["start"])

    print(T["noise"])
    floor = rms(record(2.0))
    print(f"     {floor:.0f}")

    print(T["wake"].format(name=name))
    wake_clips = [take(f"“Hey {name}”  ({i + 1}/6)", 3.0, floor, 0.5) for i in range(6)]

    print(T["read"])
    sentences = [take(f"({i + 1}/14) “{s}”", 7.0, floor, 1.5) for i, s in enumerate(SENTENCES[code])]

    typed = input(T["words"]).strip()
    own = [w.strip() for w in typed.split(",") if w.strip()][:20]
    word_clips = {w: [take(T["say_word"].format(w=w, i=i + 1), 3.5, floor, 0.3) for i in range(2)] for w in own}

    # ---- what does Whisper (the same model the assistant uses) make of it?
    from .speech import make_stt
    from .speech.vocab import learn
    lang = load_language(code)
    stt = make_stt(cfg, lang)
    print("\n…")
    stt.load()
    all_text = " " + " ".join(" ".join(_words(s)) for ss in SENTENCES.values() for s in ss) + " "
    fixes: dict[str, str] = {}
    for clip, said in zip(sentences, SENTENCES[code]):
        heard = stt.transcribe(clip)
        found = misheard(said, heard, all_text)
        if found:
            print(T["heard"].format(t=heard))
        fixes.update(found)
    for w, clips in word_clips.items():
        for c in clips:
            heard = stt.transcribe(c).strip(" .,!?")
            print(T["heard"].format(t=heard))
            if heard and worth_fixing(heard, w):
                fixes[heard] = w
    fixes = {k: v for k, v in fixes.items() if f" {' '.join(_words(k))} " not in all_text}
    if fixes:
        print(T["fixes"])
        for k, v in fixes.items():
            print(f"     “{k}”  →  “{v}”")
        if input(T["keep"]).strip().lower() not in T["yes"]:
            fixes = {}
    learn(code, own, fixes)

    # ---- save this language's clips, then build the profile from every training (both languages)
    clips_dir = DATA_DIR / "enroll" / code
    clips_dir.mkdir(parents=True, exist_ok=True)
    for old in clips_dir.glob("*.wav"):
        old.unlink()
    for i, c in enumerate(wake_clips):
        save_wav(clips_dir / f"wake_{i + 1}.wav", c)
    for i, c in enumerate(sentences):
        save_wav(clips_dir / f"sentence_{i + 1}.wav", c)

    print(T["profile"])
    vp = VoicePrint()
    all_clips = [*sentences, *wake_clips]
    other = [p for p in (DATA_DIR / "enroll").rglob("*.wav") if p.parent != clips_dir]
    all_clips += [load_wav(p) for p in other]
    embeddings = [vp.embed(c) for c in all_clips if c.size >= RATE * 0.5]
    vp.ref, vp.threshold, loo = VoicePrint.calibrate(embeddings)
    print(f"     {len(embeddings)} clips · min {min(loo):.2f} · median {np.median(loo):.2f} → threshold {vp.threshold:.2f}")

    # How does Whisper hear *your* "Hey <name>"? Unusual spellings become wake aliases (kept across trainings).
    from faster_whisper import WhisperModel
    from .speech.voice_wake import VoiceWake
    main_lang = load_language(cfg.language)
    model = "base.en" if main_lang.stt_language == "en" else "base"
    vw = VoiceWake(vp, model, main_lang.stt_language, [name], on_wake=lambda r, a: None)
    vw.model = WhisperModel(model, device="cpu", compute_type="int8")
    heard, misses = [], {}
    for c in wake_clips:
        text = vw.transcribe(c)
        ok, _ = find_name(text, [name])
        heard.append((text, ok))
        if not ok:
            for w in text.lower().replace(",", " ").replace(".", " ").replace("!", " ").split():
                if len(w) >= min(4, len(name)) and w not in _FILLER:
                    misses[w] = misses.get(w, 0) + 1
    before = []
    if PROFILE_PATH.exists():
        try:
            before = VoicePrint.load(PROFILE_PATH).wake_aliases
        except Exception:
            pass
    vp.wake_aliases = sorted(set(before) | {w for w, n in misses.items() if n >= 2})
    for text, ok in heard:
        print(f"     {'✓' if ok else '·'} {text!r}")
    print(f"     {sum(ok for _, ok in heard)}/6" + (f" · +{vp.wake_aliases}" if vp.wake_aliases else ""))

    vp.save(PROFILE_PATH)
    print(T["done"].format(name=name))
    input()


if __name__ == "__main__":
    import jarvis  # noqa: F401  (truststore for the model download)
    main()
